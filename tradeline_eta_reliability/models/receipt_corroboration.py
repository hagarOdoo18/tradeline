"""Fresh, independent buyer evidence for the scoped, receipt-only review."""
import json
import re
from datetime import datetime
from decimal import Decimal

from odoo import fields, models

from .certificate_recovery import document_signature
from .historical_recovery import confirmed_receiver_pair, fiscal
from .staff_workflow import StatusClient
from .valid_receipt_match import _exact_numbers, _signed_archive


def _bound_sale(move, raw):
    """Check a signed, currently valid sale against its own ledger and Cairo issue day."""
    doc = raw['document']
    if isinstance(doc, str):
        doc = json.loads(doc)
    if (move.state != 'posted' or move.move_type != 'out_invoice' or not move.invoice_date
            or move.invoice_date.year != 2026 or not move.partner_id or not move.name
            or raw['status'] != 'Valid' or not re.fullmatch(r'[A-Z0-9]{26}', raw['uuid'])
            or not (raw['internalId'] == doc['internalID'] == move.name)
            or doc['documentType'] != 'I' or not isinstance(doc['invoiceLines'], list) or not doc['invoiceLines']
            or any(u and u != raw['uuid'] for u in (move.e_invoice_uuid, move.l10n_eg_uuid))):
        return False
    issued = datetime.strptime(doc['dateTimeIssued'], '%Y-%m-%dT%H:%M:%SZ')
    if fields.Datetime.context_timestamp(move.with_context(tz='Africa/Cairo'), issued).date() != move.invoice_date:
        return False
    issuer = doc['issuer']
    signature = document_signature(doc)
    if (not isinstance(signature, str) or not signature.strip()
            or issuer['type'] != 'B' or not issuer['name'] or issuer['address']['country'] != 'EG'
            or not issuer['address']['branchID'] or not re.fullmatch(r'[0-9]{9}', issuer['id'])
            or issuer['id'] != re.sub(r'\D', '', move.company_id.vat or '')):
        return False
    net, total = move._eta_posted_amounts()
    for key, posted in (('netAmount', net), ('totalAmount', total)):
        if (type(doc[key]) not in (float, int) or not Decimal(str(posted)).is_finite()
                or Decimal(str(doc[key])) != Decimal(str(posted))):
            return False
    return doc


def _buyer_difference(job, original, current):
    """Apply the existing confirmed-receiver policy to copies, before spending a GET."""
    old, new = original['receiver'], current['receiver']
    if (old == new or not old['name'].strip() or not new['name'].strip()
            or old['type'] != new['type'] or old['address']['country'] != new['address']['country']
            or not isinstance(old['id'], str) or not isinstance(new['id'], str)
            or (old['id'] and old['id'] != new['id']) or not _exact_numbers(original, current)):
        return False
    # The established policy handles only ordinary contact-address drift.
    # Never discard a branch or an unknown address extension in that process.
    mutable = {'street', 'regionCity', 'governate', 'buildingNumber', 'postalCode',
               'floor', 'room', 'landmark', 'additionalInformation'}
    preserved = [{k: v for k, v in receiver['address'].items() if k not in mutable}
                 for receiver in (old, new)]
    if preserved[0] != preserved[1]:
        return False
    country, kind = old['address']['country'], old['type']
    optional = (country == 'EG' and kind == 'P' and old['id'] == ''
                and old['name'] == new['name'] and re.fullmatch(r'[0-9]{14}', new['id'])
                and len(set(new['id'])) > 1 and job._optional_person_id_scope(original)
                and job._optional_person_id_scope(current))
    business = (country == 'EG' and kind == 'B' and re.fullmatch(r'[0-9]{9}', old['id'])
                and len(set(old['id'])) > 1)
    singapore = (country == 'SG' and kind == 'F' and old['name'] == new['name']
                 and re.fullmatch(r'(19|20)[0-9]{7}[A-Z]', old['id']))
    if not (optional or business or singapore):
        return False
    left, right, foreign = confirmed_receiver_pair(original, current, confirmed=True, optional_person=optional)
    if singapore and not foreign:
        return False
    if optional:
        # The original is anonymous. Compare with the optional ID omitted only
        # on this local copy, after requiring independent proof of the new ID.
        right['receiver']['id'] = ''
    if business:
        for item in (left, right):
            item['receiver']['address'] = {'country': 'EG'}
    # Domestic issuer street and city may change. All identity and branch
    # fields stay exact. Any drift requires an independent issuer proof below.
    for item in (left, right):
        for field in ('street', 'regionCity'):
            item['issuer']['address'].pop(field, None)
    return fiscal(left) == fiscal(right)


class ReceiptCorroboration(models.Model):
    _inherit = 'tradeline.eta.job'

    def _corroborate_receiver(self, client, raw, current):
        """Return the corroborating authority response or False. No local or remote writes."""
        self.ensure_one()
        move = self.move_id
        if (not isinstance(client, StatusClient) or client.company != self.company_id
                or move.company_id != self.company_id):
            return False
        try:
            doc = _bound_sale(move, raw)
            if not doc or not _buyer_difference(self, doc, current):
                return False
            archived = _signed_archive(self, raw['uuid'], doc, document_signature(doc))
            if not archived and (self.payload or self.payload_hash or move.static_signature
                                 or move.l10n_eg_eta_json_doc_id or move.e_invoice_json):
                return False
            moves = self.env['account.move'].sudo()
            candidates = moves.search([
                ('id', '!=', move.id), ('partner_id', '=', move.partner_id.id),
                ('company_id', '=', self.company_id.id), ('state', '=', 'posted'),
                ('move_type', '=', 'out_invoice'), ('invoice_date', '>=', '2026-01-01'),
                ('invoice_date', '<=', '2026-12-31'), ('e_invoice_status', '=', 'Valid'),
                ('e_invoice_uuid', '!=', False)], order='invoice_date desc, id desc', limit=20)
            for other in candidates:
                uuid = other.e_invoice_uuid
                if (other == move or other.name == move.name or other.partner_id != move.partner_id
                        or other.company_id != self.company_id or other.e_invoice_status != 'Valid'
                        or not uuid or uuid == raw['uuid'] or not re.fullmatch(r'[A-Z0-9]{26}', uuid)
                        or other.state != 'posted' or other.move_type != 'out_invoice'
                        or other.eta_submission_pending):
                    continue
                job = other.eta_job_ids
                if (not job or job.state != 'valid' or job._saved_receipt_queue_state() != 'valid'
                        or job.receipt_reconciliation_required or job.receipt_recheck_pending):
                    continue
                saved = other._eta_saved_vat_document()
                local = saved[1] if saved and saved[0] == uuid else other._eta_saved_document()
                if (not local or local.get('receiver') != current['receiver']
                        or local.get('internalID') != other.name or not local.get('signatures')):
                    continue
                issuer = local['issuer']
                if (any(issuer[k] != doc['issuer'][k] for k in ('id', 'type', 'name'))
                        or (not archived and doc['issuer'] != current['issuer'] and issuer != current['issuer'])
                        or not _signed_archive(job, uuid, local, document_signature(local))
                        or moves.search_count([('id', '!=', other.id), '|', ('e_invoice_uuid', '=', uuid),
                                               ('l10n_eg_uuid', '=', uuid)])):
                    continue
                # At most one extra paced lookup. Let transport failures and
                # cooldowns propagate to the existing receipt review worker.
                proof = client.request('GET', '/api/v1.0/documents/%s/raw' % uuid)
                fresh = _bound_sale(other, proof)
                if (fresh and proof['uuid'] == uuid and fresh == local
                        and _exact_numbers(fresh, local) and fresh['receiver'] == current['receiver']):
                    return proof
                return False
        except (AttributeError, IndexError, KeyError, TypeError, ValueError, ArithmeticError):
            return False
        return False
