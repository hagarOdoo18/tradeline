"""Read-only comparison for an independently verified, sole Valid receipt."""
import hashlib
import json
import re
from copy import deepcopy
from datetime import datetime

from odoo import fields, models

from .certificate_recovery import document_signature
from .historical_recovery import fiscal, leaf_codes


def _exact_numbers(left, right):
    """Disallow even the historical matcher's sub-cent allocation tolerance."""
    if isinstance(left, dict) and isinstance(right, dict):
        return all(_exact_numbers(left[k], right[k]) for k in left.keys() & right.keys())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_exact_numbers(a, b) for a, b in zip(left, right))
    if type(left) in (int, float) or type(right) in (int, float):
        return type(left) in (int, float) and type(right) in (int, float) and left == right
    return True


def _local_presentation(document):
    result = deepcopy(fiscal(document))
    for role in ('issuer', 'receiver'):
        address = result[role]['address']
        if address['country'] == 'EG':
            for field in ('street', 'regionCity', 'governate', 'buildingNumber', 'postalCode',
                          'floor', 'room', 'landmark', 'additionalInformation'):
                address.pop(field, None)
    for line in result['invoiceLines']:
        if isinstance(line.get('description'), str):
            line['description'] = ' '.join(line['description'].split())
    return result


def _signed_archive(job, uuid, document, signature):
    """All retained evidence must agree with the entire original, including issue time."""
    move = job.move_id
    if any(value and value != uuid for value in (move.e_invoice_uuid, move.l10n_eg_uuid)):
        return False
    if move.static_signature and move.static_signature != signature:
        return False
    originals = []
    if job.payload or job.payload_hash:
        if not job.payload or hashlib.sha256(job.payload.encode()).hexdigest() != job.payload_hash:
            return False
        signed, = json.loads(job.payload)['documents']
        originals.append(signed)
    if move.l10n_eg_eta_json_doc_id:
        saved = move._eta_saved_vat_document()
        if not saved or saved[0] != uuid:
            return False
        originals.append(saved[1])
    if move.e_invoice_json:
        saved = move._eta_saved_document()
        if not saved or (saved.get('signatures') and saved != document):
            return False
        if move.invoice_signed and move.static_signature and move.e_invoice_uuid == uuid:
            originals.append(saved)
    return bool(originals) and all(item == document and _exact_numbers(item, document) for item in originals)


def _address_archive_proof(job, raw, document, receipts):
    """A missing local UUID or an explicitly referenced duplicate, never a guessed match."""
    move = job.move_id
    if (move.move_type != 'out_invoice' or document['documentType'] != 'I'
            or document['issuer']['type'] != 'B' or document['receiver']['type'] not in ('B', 'P')
            or any(document[r]['address']['country'] != 'EG' for r in ('issuer', 'receiver'))
            or move.l10n_eg_uuid or move.l10n_eg_eta_json_doc_id
            or not move.e_invoice_json or [r for r in receipts if r.get('status') == 'Valid'] != [raw]):
        return False
    def posted_day(item):
        issued = datetime.strptime(item['dateTimeIssued'], '%Y-%m-%dT%H:%M:%SZ')
        return fields.Datetime.context_timestamp(move.with_context(tz='Africa/Cairo'), issued).date() == move.invoice_date

    # Historical batches may have been issued after the sale. A later date
    # requires the same issue SECOND in both signed requests, a later DS301
    # receipt and local, timestamped evidence of that exact rejected copy.
    delayed = not posted_day(document)
    if delayed and not (getattr(job, 'receipt_audit_baseline', False) and len(receipts) == 2):
        return False
    saved = move._eta_saved_document()
    signature = document_signature(saved)
    if not isinstance(signature, str) or not signature.strip() or (
            move.static_signature and move.static_signature != signature):
        return False
    if not move.e_invoice_uuid or move.e_invoice_uuid == raw['uuid']:
        # Require the entire signed archive, even the issue second and the
        # signature itself. A label or an unsigned draft never proves receipt.
        if (len(receipts) == 1 and not job.payload and not job.payload_hash
                and saved == document and _exact_numbers(saved, document)):
            return ('Exact signed invoice and recorded UUID' if move.e_invoice_uuid
                    else 'Exact signed invoice archive without local UUID')
        return False

    # A different saved UUID must be an independently fetched, signed
    # DS301 rejection pointing specifically to the sole original Valid UUID.
    if (len(receipts) != 2 or move.e_invoice_status != 'Invalid'
            or move.e_invoice_uuid == raw['uuid']
            or not all(re.fullmatch(r'[A-Z0-9]{26}', u) for u in (move.e_invoice_uuid, raw['uuid']))):
        return False
    duplicate, = [r for r in receipts if r.get('status') == 'Invalid']
    if (duplicate['uuid'] != move.e_invoice_uuid or duplicate['internalId'] != move.name
            or leaf_codes(duplicate['validationResults']) != ['DS301']):
        return False
    def messages(node):
        if isinstance(node, dict):
            if node.get('errorCode') == 'DS301':
                yield node['error']
            for value in node.values():
                yield from messages(value)
        elif isinstance(node, list):
            for value in node:
                yield from messages(value)
    message, = messages(duplicate['validationResults'])
    if message != ('Duplicated submitted document with UUID %s where the values of configured '
                   'attributes match with values for the document with UUID: %s'
                   % (duplicate['uuid'], raw['uuid'])):
        return False
    prior = duplicate['document']
    if isinstance(prior, str):
        prior = json.loads(prior)
    if (saved != prior or not _exact_numbers(saved, prior)
            or ((job.payload or job.payload_hash) and not _signed_archive(job, duplicate['uuid'], prior, signature))
            or fiscal(prior) != fiscal(document) or not _exact_numbers(prior, document)):
        return False
    # Only the issue second and signatures may differ. Both original
    # addresses, every line and reference must agree before considering
    # subsequent domestic address changes in the posted preview.
    if delayed:
        if (not move.e_invoice_date or not move.e_invoice_sent or not move.invoice_date
                or move.invoice_date.year != 2026 or job.attempts or job.attempted_at
                or document['dateTimeIssued'] != prior['dateTimeIssued']
                or not all(r.get('dateTimeReceived') for r in (raw, duplicate))):
            return False
        def utc(value):
            if not value.endswith('Z'):
                raise ValueError('Missing UTC suffix')
            return datetime.fromisoformat(value[:-1]).replace(microsecond=0)
        issued, received, refused = map(utc, (document['dateTimeIssued'],
                                              raw['dateTimeReceived'], duplicate['dateTimeReceived']))
        local = move.with_context(tz='Africa/Cairo')
        day = fields.Datetime.context_timestamp(local, issued).date()
        if not (day.year == 2026 and move.invoice_date < day
                and issued <= received <= refused
                and fields.Datetime.context_timestamp(local, refused).date() == day
                and move.e_invoice_date == refused):
            return False
        return 'Identical signed issue time and recorded duplicate of original'
    if not posted_day(prior):
        return False
    return 'Signed duplicate explicitly identifies the original'


class EtaValidReceiptMatch(models.Model):
    _inherit = 'tradeline.eta.job'

    def _receipt_stock_archive_consistent(self, raw, document):
        """A proven stock identifier cannot override contradictory signed evidence."""
        move = self.move_id
        if move.e_invoice_json:
            saved = move._eta_saved_document()
            if not saved or (saved.get('signatures') and (
                    saved != document or not _exact_numbers(saved, document))):
                return False
        if move.static_signature and move.static_signature != document_signature(document):
            return False
        if self.payload or self.payload_hash or move.l10n_eg_eta_json_doc_id:
            return _signed_archive(self, raw['uuid'], document, document_signature(document))
        return True

    @staticmethod
    def _receipt_difference_reason(document, current):
        """Give staff a safe lead without disclosing recipient values or amending either source."""
        old, new = document.get('receiver') or {}, current.get('receiver') or {}
        reasons = []
        if old.get('type') != new.get('type'):
            reasons.append('buyer type')
        if old.get('id') != new.get('id'):
            reasons.append('different buyer IDs' if old.get('id') and new.get('id') else 'buyer ID on one record only')
        if old.get('name') != new.get('name'):
            reasons.append('buyer name')
        address = old.get('address') or {}
        proposed = new.get('address') or {}
        if address.get('country') != proposed.get('country'):
            reasons.append('buyer country')
        elif address != proposed:
            reasons.append('buyer address')
        if document.get('issuer') != current.get('issuer'):
            reasons.append('issuer details')
        if document.get('invoiceLines') != current.get('invoiceLines'):
            reasons.append('invoice lines')
        if not _exact_numbers(document, current):
            reasons.append('numerical differences')
        return 'One valid receipt. Check ' + (', '.join(reasons) or 'full signed document') + '.'

    def _verified_existing_match(self, raw, current, receipts=()):
        """Called only after full history, ownership and ledger checks. Never enable a send."""
        self.ensure_one()
        try:
            doc = raw['document']
            if isinstance(doc, str):
                doc = json.loads(doc)
            if (raw['status'] != 'Valid' or not raw['uuid'] or not doc['dateTimeIssued']
                    or not (raw['internalId'] == self.move_id.name == doc['internalID'] == current['internalID'])
                    or not doc['invoiceLines'] or not _exact_numbers(doc, current)):
                return False
            signature = document_signature(doc)
            for role in ('issuer', 'receiver'):
                old, new = doc[role], current[role]
                if (not old['name'] or any(old[k] != new[k] for k in ('type', 'id', 'name'))
                        or not old['address']['country'] or old['address']['country'] != new['address']['country']):
                    return False
            branch = doc['issuer']['address']['branchID']
            if (not isinstance(signature, str) or not signature.strip()
                    or not branch or branch != current['issuer']['address']['branchID']
                    or not re.fullmatch(r'[0-9]{9}', doc['issuer']['id'])):
                return False
            buyer = doc['receiver']
            if buyer['type'] == 'P' and not buyer['id']:
                if not (self._optional_person_id_scope(doc) and self._optional_person_id_scope(current)):
                    return False
            elif not buyer['id'] or buyer['type'] not in ('P', 'B', 'F'):
                return False
            if self._historical_matches(raw, current):
                return 'Verified posted source'
            if (getattr(self, 'receipt_audit_baseline', False) and len(receipts) == 2
                    and doc['invoiceLines'] != current['invoiceLines']
                    and self._receipt_product_proof(raw, current, receipts)):
                return 'Posted stock codes and signed duplicate identify the original'
            if _local_presentation(doc) == _local_presentation(current):
                if _signed_archive(self, raw['uuid'], doc, signature):
                    return 'Exact signed archive and posted transaction'
                if receipts and fiscal(doc) != fiscal(current) and doc['invoiceLines'] == current['invoiceLines']:
                    return _address_archive_proof(self, raw, doc, receipts)
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return False
        return False
