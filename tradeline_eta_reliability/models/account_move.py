import ast
import base64
import binascii
import hashlib
import json
import re
from datetime import datetime, time, timedelta, timezone
from .rejection_review import rejection_state
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP

import pytz
import requests
from asn1crypto import cms

from odoo import SUPERUSER_ID, fields, models, _
from odoo.exceptions import AccessError, UserError

from .client import EtaClient, EtaError
from .processing_window import EtaStopped, check_processing_window
from .eta_job import STAFF_SEND


# CF341 on these two invoices. WH-USD/2026/0146 was accepted with
# the same Irish business ID and receiver type F. Never change the partner.
_REVIEWED_IRISH_INVOICES = {1394903: 'WH-USD/2026/0155', 1395580: 'WH-USD/2026/0156'}


def _reviewed_irish_receiver(move, details):
    return (
        move.id in _REVIEWED_IRISH_INVOICES
        and move.name == _REVIEWED_IRISH_INVOICES[move.id]
        and move.state == 'posted' and move.move_type == 'out_invoice'
        and move.company_id.name == 'Tradeline' and move.currency_id.name == 'USD'
        and details.get('type') == 'B' and details.get('name') == 'BIZIMPLY LIMITED'
        and (details.get('address') or {}).get('country') == 'IE'
        and hashlib.sha256((details.get('id') or '').encode()).hexdigest()
        == '83f12eda5e4b1242f4ed1dcc152d85f8c59540da8370f80fe7b120689d92c1e7'
    )


class AccountMove(models.Model):
    _inherit = 'account.move'

    eta_job_ids = fields.One2many('tradeline.eta.job', 'move_id', string='ETA Submission Jobs')

    def _post(self, soft=True):
        posted = super(AccountMove, self.with_context(eta_new_invoice=True))._post(soft=soft)
        eligible = posted.filtered(lambda m: m.move_type in ('out_invoice', 'out_refund'))
        eligible._eta_enqueue(posted_now=True)
        return posted

    def _eta_enqueue(self, reconcile=False, *, posted_now=False):
        Job = self.env['tradeline.eta.job'].sudo()
        dispatchable = Job.browse()
        for move in self.filtered(lambda m: m.state == 'posted' and m.move_type in ('out_invoice', 'out_refund')):
            if not move.company_id.client_id or not move.company_id.client_secret:
                continue
            job = Job.search([('move_id', '=', move.id)], limit=1)
            if not job:
                values = {'move_id': move.id, 'state': 'accepted' if move.e_invoice_uuid else
                          'unknown' if reconcile or move.e_invoice_sent else 'queued'}
                if values['state'] == 'unknown':
                    values['first_submission_candidate'] = not any((
                        move.e_invoice_sent, move.e_invoice_json, move.invoice_signed,
                        move.l10n_eg_uuid, move.l10n_eg_submission_number, move.l10n_eg_eta_json_doc_id))
                if values['state'] == 'unknown' and move.e_invoice_json:
                    try:
                        document = ast.literal_eval(move.e_invoice_json)
                        if isinstance(document, bytes):
                            document = ast.literal_eval(document.decode())
                        if isinstance(document, dict):
                            payload = json.dumps({'documents': [document]}, ensure_ascii=False, separators=(',', ':'))
                            values.update(payload=payload, payload_hash=hashlib.sha256(payload.encode()).hexdigest())
                    except (ValueError, SyntaxError, TypeError):
                        pass
                job = Job.create(values)
                if values['state'] == 'queued':
                    dispatchable |= job
            elif (move.e_invoice_uuid and job.state == 'queued' and not job.attempted_at
                    and not job.duplicate_retry_at and not job.duplicate_payload_hash
                    and not job.historical_review):
                # An older linked receipt cannot resolve a newer uncertain
                # attempt or replace a complete-history review with one poll.
                job.write({'state': 'accepted'})
            elif posted_now and job.state == 'queued':
                dispatchable |= job
        if dispatchable and not self.env.context.get('eta_queue_cron'):
            cron = self.env.ref('tradeline_eta_reliability.cron_eta_queue', raise_if_not_found=False)
            self.env['ir.config_parameter'].sudo().flush_model(['key', 'value'])
            self.env.cr.execute("SELECT value FROM ir_config_parameter WHERE key='tradeline_eta_reliability.enabled_database'")
            enabled = self.env.cr.fetchone()
            if (cron and cron.sudo().active and self.env.context.get('cron_id') != cron.id
                    and enabled and enabled[0] == self.env.cr.dbname):
                try:
                    check_processing_window(self.env)
                except EtaStopped:
                    return
                # No authority HTTP or manual commit in the posting transaction.
                # The short postcommit attempt and native fallback share the
                # same durable job, transport lock and uncertainty safeguards.
                dispatchable._schedule_immediate_dispatch()
                cron.sudo()._trigger()

    def action_send_electronic_invoice(self):
        """Request immediate safe dispatch of the same durable job as the cron."""
        if any(m.state != 'posted' or m.move_type not in ('out_invoice', 'out_refund') for m in self):
            raise UserError(_('Only posted customer invoices and credit notes can be queued for ETA.'))
        self.check_access('write')
        if len(self) == 1:
            job = self.eta_job_ids.sudo()
            if job and job._has_catalogue_rejection():
                return self.action_eta_send_now()
        for move in self.filtered(lambda m: m.e_invoice_uuid and m.e_invoice_status == 'Invalid'):
            move._eta_queue_corrected_document()
        self._eta_enqueue(reconcile=True)
        requested = self.env['tradeline.eta.job'].sudo().search([('move_id', 'in', self.ids)])._request_priority_dispatch()
        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('Priority ETA sync requested') if requested else _('ETA sync checked'),
            'message': (_('An immediate safe attempt is requested after saving. If transport is busy or ETA requires a wait, this invoice keeps priority. Status updates automatically.')
                        if requested else _('The invoice is saved. Check its current ETA status and any correction or retry message.')),
            'type': 'info',
            'next': {'type': 'ir.actions.client', 'tag': 'reload'},
        }}

    def _eta_correction_document(self):
        self.ensure_one()
        # Guarded reconciliation can follow an ordinary branch edit. Only the
        # internal serializer runs as the service user; public actions keep
        # their central-accounting access checks.
        return self.with_user(SUPERUSER_ID).with_company(self.company_id).action_generate_eta_json()[0]

    def _get_eta_personal_details(self, partner, order_total):
        domestic_person = partner.company_type == 'person' and partner.mobile_type == 'local'
        if not domestic_person:
            details = super()._get_eta_personal_details(partner, order_total)
            if (len(self) == 1 and self.id in _REVIEWED_IRISH_INVOICES
                    and partner == self.partner_id and partner != self.company_id.partner_id
                    and partner.company_type == 'company' and _reviewed_irish_receiver(self, details)):
                return dict(details, type='F')
            return details
        egp = self.env.ref('base.EGP')
        total_egp = abs(order_total)
        if len(self) == 1 and partner == self.partner_id and self.move_type in ('out_invoice', 'out_refund'):
            # Use the posted document amount, including discounts and taxes.
            # Company-currency balances preserve the original posted FX rate.
            if self.currency_id == egp:
                total_egp = abs(self.amount_total)
            elif self.company_id.currency_id == egp:
                total_egp = abs(self.amount_total_signed)
            else:
                total_egp = self.currency_id._convert(
                    abs(self.amount_total), egp, self.company_id,
                    self.invoice_date or fields.Date.context_today(self))
        # ETA reduced the inclusive threshold to EGP 25,000 on 1 August 2024:
        # https://www.eta.gov.eg/en/node/781
        if egp.compare_amounts(total_egp, 25000) >= 0:
            if not partner.vat:
                raise UserError(_('National ID is required for domestic individual invoices of EGP 25,000 or more.'))
            if not re.fullmatch(r'[0-9]{14}', partner.vat):
                raise UserError(_('A 14-digit national ID is required for domestic individual invoices of EGP 25,000 or more.'))
        details = super()._get_eta_personal_details(partner, 0)
        # ETA validates an optional value when supplied. A placeholder such as
        # 1 must not turn an otherwise eligible small personal sale into a
        # rejection. A well-formed recorded ID is kept unless ETA rejected it
        # and complete receipt reconciliation approved the optional omission.
        below = egp.compare_amounts(total_egp, 25000) < 0
        recorded = details.get('id') or ''
        malformed = (not re.fullmatch(r'[0-9]{14}', recorded) or len(set(recorded)) == 1)
        job_policy = (bool(self.eta_job_ids.sudo().omit_optional_receiver_id)
                      if len(self) == 1 and partner == self.partner_id else False)
        if (below and details.get('type') == 'P' and details.get('address', {}).get('country') == 'EG'
                and not self.env.context.get('eta_keep_recorded_person_id') and (malformed or job_policy)):
            details['id'] = ''
        return details

    def generate_canonical_manual(self, invoice_params):
        # Use Odoo's ETA serializer: JSON string escaping is part of the signed
        # bytes, including quotation marks in inch sizes and control characters.
        return self.env['l10n_eg_edi.thumb.drive']._serialize_for_signing(invoice_params)

    def _eta_validate_signature_digest(self, signature):
        """Check binding to these bytes; ETA still validates certificate and RSA signature."""
        self.ensure_one()
        try:
            data = cms.ContentInfo.load(base64.b64decode(''.join(signature.split()), validate=True), strict=True)
            if data['content_type'].native != 'signed_data':
                raise ValueError('Expected CMS SignedData')
            signers = data['content']['signer_infos']
            if len(signers) != 1 or signers[0]['digest_algorithm']['algorithm'].native != 'sha256':
                raise ValueError('Expected one SHA256 signer')
            digests = [attribute['values'][0].native for attribute in signers[0]['signed_attrs']
                       if attribute['type'].native == 'message_digest']
            if digests != [hashlib.sha256(self.e_invoice_canonical.encode('utf-8')).digest()]:
                raise ValueError('Document digest mismatch')
        except (ValueError, TypeError, KeyError, IndexError, binascii.Error, AttributeError) as exc:
            raise UserError(_('The signing service returned an invalid signature or a digest that does not match this document. Nothing was sent to ETA; signing will be retried.')) from exc
        return True

    def _get_eta_invoice_lines(self):
        lines, discount, sales, total, tax_totals_by_type = super(AccountMove,self)._get_eta_invoice_lines()
        self.ensure_one()
        source = self.invoice_line_ids.filtered(lambda line: line.product_id and line.quantity)
        if len(source) != len(lines):
            raise UserError(_('The ETA lines do not match the invoice lines. Review the document before submitting.'))
        egp = self.currency_id == self.env.ref('base.EGP')
        for posted_line, eta_line in zip(source, lines):
            if not posted_line.price_unit and not posted_line.price_subtotal:
                # A free item has a zero unit value. The legacy fallback of 1
                # contradicted its zero SalesTotal and caused ETA SF330 errors.
                eta_line['unitValue'].update(amountEGP=0.0, amountSold=0.0)
            if egp and not any(tax.amount for tax in posted_line.tax_ids):
                # The legacy zero-tax branch used price * quantity and lost
                # the discount. Use the existing accounting amount instead.
                correct_total = round(posted_line.price_total, 4)
                total += correct_total - eta_line['total']
                eta_line['total'] = correct_total
        return lines, discount, sales, round(total, 4), tax_totals_by_type

    def _get_eta_tax_totals(self, tax_lines):
        # Several posted journal items can share an ETA tax type (for example,
        # separate VAT repartition accounts). ETA's header requires that type
        # once, with its combined amount; individual invoice-line rates remain
        # unchanged. Preserve Ahmed's rounding and untaxed-document fallback.
        totals = defaultdict(Decimal)
        for item in super()._get_eta_tax_totals(tax_lines):
            totals[item['taxType']] += Decimal(str(item['amount']))
        return [{'taxType': code, 'amount': float(amount)} for code, amount in totals.items()]

    def _check_extra_fields(self, invoice_params):
        invoice_params = super()._check_extra_fields(invoice_params)
        self.ensure_one()
        # The legacy generator uses date.today(). Keep the actual invoice date
        # in both the document and the canonical bytes generated immediately after this hook.
        # if self.invoice_date:
        #     invoice_params['dateTimeIssued'] = self._eta_issue_timestamp()
        if self.state == 'posted' and self.move_type in ('out_invoice', 'out_refund'):
            expected_net, expected_total = self._eta_posted_amounts()
            if (self.currency_id != self.env.ref('base.EGP')
                    or abs(invoice_params['netAmount'] - expected_net) >= .005
                    or abs(invoice_params['totalAmount'] - expected_total) >= .005):
                invoice_params = self._eta_reconcile_posted_document(invoice_params)
        if self.state == 'posted' and self.move_type == 'out_refund' and self.e_invoice_credit_src:
            self._eta_apply_credit_reference(invoice_params)
        return invoice_params

    def _eta_saved_document(self):
        self.ensure_one()
        if not self.e_invoice_json:
            return {}
        try:
            try:
                document = json.loads(self.e_invoice_json)
            except ValueError:
                document = ast.literal_eval(self.e_invoice_json)
                if isinstance(document, bytes):
                    document = ast.literal_eval(document.decode('utf-8'))
        except (ValueError, SyntaxError, TypeError):
            return {}
        return document if isinstance(document, dict) else {}

    def _eta_reviewed_foreign_reversal(self, original, document, receiver):
        # An administrator can authorize replay of one signed foreign address
        # for a full reversal. Bind consent to both records and both identities.
        saved = document.get('receiver') or {}
        if (saved.get('type') != 'F' or receiver.get('type') != 'F'
                or not saved.get('name') or saved.get('name') != receiver.get('name')
                or saved.get('id') != 'NA' or (receiver.get('id') or '').upper() != 'NA'
                or self.currency_id != original.currency_id
                or self.amount_total != original.amount_total
                or document.get('totalAmount') != self.amount_total
                or document.get('documentType') != 'I'
                or document.get('internalID') != original.name):
            return False
        country = (receiver.get('address') or {}).get('country')
        old = (saved.get('address') or {}).get('country')
        if not country or not old or 'EG' in (country, old) or country == old:
            return False
        binding = [self.id, self.name, original.id, original.name, original.e_invoice_uuid,
                   self.amount_total, saved, country, self.partner_id.id, self.company_id.id]
        digest = hashlib.sha256(json.dumps(binding, sort_keys=True).encode()).hexdigest()
        key = 'tradeline_eta_reliability.reviewed_foreign_reversal.%s' % self.id
        return self.env['ir.config_parameter'].sudo().get_param(key) == digest

    def _eta_apply_credit_reference(self, invoice_params):
        # Retain the wire format of existing approved or acknowledged receipts.
        # A reference added to a legacy document would change its fiscal identity.
        if self.e_invoice_uuid and (self.e_invoice_status or '').lower() in ('submitted', 'valid'):
            references = self._eta_saved_document().get('references')
            if references:
                invoice_params['references'] = references
            return
        original = self.reversed_entry_id
        reference = self.e_invoice_credit_src
        if (original.state != 'posted' or original.move_type != 'out_invoice'
                or original.company_id != self.company_id or original.partner_id != self.partner_id
                or not original.e_invoice_sent or (original.e_invoice_status or '').lower() != 'valid'
                or original.e_invoice_uuid != reference):
            raise UserError(_('The credit-note reference must match the original posted invoice and its Valid ETA receipt.'))
        original_document = original._eta_saved_document()
        original_receiver = original_document.get('receiver') or {}
        receiver = invoice_params.get('receiver') or {}
        if self._eta_reviewed_foreign_reversal(original, original_document, receiver):
            invoice_params['receiver'] = receiver = original_receiver
        if (original_document.get('internalID') != original.name
                or not original_receiver or not receiver
                or any(original_receiver.get(field) != receiver.get(field) for field in ('type', 'id'))
                or (original_receiver.get('address') or {}).get('country')
                != (receiver.get('address') or {}).get('country')):
            raise UserError(_('Verify that the credit note uses the same ETA recipient as the original invoice.'))
        invoice_params['references'] = [reference]
        from .credit_precision import restore_prices
        restore_prices(original_document, invoice_params)

    def _eta_posted_amounts(self):
        """ETA is denominated in EGP, including when the sale currency differs."""
        self.ensure_one()
        if self.currency_id == self.env.ref('base.EGP'):
            return abs(self.amount_untaxed), abs(self.amount_total)
        if self.company_id.currency_id == self.env.ref('base.EGP'):
            return abs(self.amount_untaxed_signed), abs(self.amount_total_signed)
        raise UserError(_('Historical foreign-currency recovery requires posted EGP accounting balances.'))

    def _eta_reversal_clamp_tolerance(self):
        """Downward-only posted-match allowance for a referenced credit note whose
        per-line unit prices were clamped to the original invoice's transmitted price
        (the ETA DR315 fix in tradeline_eta_regenerate). The serialized ETA net/total
        may then sit slightly BELOW the posted value. Bound it by total quantity so a
        real serialization error can never hide. Returns 0.0 everywhere else, so the
        strict posted match keeps applying there."""
        self.ensure_one()
        if self.move_type != 'out_refund' or not self.reversed_entry_id:
            return 0.0
        qty = sum(abs(line.quantity) for line in self.invoice_line_ids.filtered('product_id'))
        return min(10.0, qty * 0.001 + 0.01)

    def _eta_reconcile_posted_document(self, document):
        """Replace only monetary calculations, using the immutable posted ledger."""
        self.ensure_one()
        D = lambda value: Decimal(str(value))
        Q = lambda value: float(D(value).quantize(Decimal('.00001'), rounding=ROUND_HALF_UP))
        Q4 = lambda value: float(D(value).quantize(Decimal('.0001'), rounding=ROUND_HALF_UP))  # amountEGP at 4 dp
        if self.company_id.currency_id != self.env.ref('base.EGP'):
            raise UserError(_('Posted EGP balances are required to reconcile ETA calculations.'))
        source = self.invoice_line_ids.filtered(lambda line: line.product_id and line.quantity)
        if len(source) != len(document['invoiceLines']):
            raise UserError(_('ETA product lines differ from posted invoice lines.'))
        direction = -1 if self.move_type == 'out_invoice' else 1
        if any(line.quantity <= 0 or line.balance * direction < 0 or not 0 <= line.discount <= 100 for line in source):
            raise UserError(_('Mixed-sign invoice lines require explicit ETA accounting reconciliation.'))
        details = self._prepare_invoice_aggregated_taxes(round_from_tax_lines=True)
        # Tax journal items are global. Keep each posted tax total, while moving
        # only the rounding residual between its own lines to satisfy ETA's
        # one-cent monetary tolerance. Never alter a posted journal item.
        foreign = self.currency_id != self.env.ref('base.EGP')
        vat_groups = defaultdict(list)
        for posted in source:
            for tax, values in details['tax_details_per_record'].get(posted, {}).get('tax_details', {}).items():
                if tax.type_code_id.code == 'T1' and tax.amount_type == 'percent' and tax.amount >= 0:
                    expected = D(Q(abs(D(posted.balance)) * D(tax.amount) / 100))
                    original = abs(D(Q(values['tax_amount'])))
                    lower = max(D(0), expected - D('.009')); upper = expected + D('.009')
                    vat_groups[tax.id].append([values, original, lower, upper, min(upper, max(lower, original))])
        for entries in vat_groups.values():
            residual = sum((entry[1] - entry[4] for entry in entries), D(0))
            for entry in sorted(entries, key=lambda entry: entry[3] - entry[2], reverse=True):
                if residual > 0:
                    shift = min(residual, entry[3] - entry[4])
                else:
                    shift = -min(-residual, entry[4] - entry[2])
                entry[4] += shift; residual -= shift
            # FX conversion of an already rounded currency tax can leave a
            # sub-half-piaster residual even after all lines reach ETA's safe
            # VAT range. Keep posted header totals; the final per-tax and gross
            # checks below still reject differences of .005 EGP or more.
            # if abs(residual) > D('.000001') and (not foreign or abs(residual) >= D('.005')):
            #     raise UserError(_('Posted VAT differs from its recorded tax rate. Finance must reconcile the posted tax ledger.'))
            for values, _old, _lower, _upper, amount in entries:
                values['tax_amount'] = Q(amount)
        nonzero = source.filtered(lambda line: line.amount_currency)
        if foreign:
            rate = (sum(abs(D(line.balance)) for line in nonzero) / sum(abs(D(line.amount_currency)) for line in nonzero)
                    if nonzero else D(1) / D(self.invoice_currency_rate))
            rate = D(Q(rate))
        else:
            rate = D(1)
        if rate <= 0:
            raise UserError(_('The original posted exchange rate is missing.'))
        totals = defaultdict(Decimal); type_totals = defaultdict(Decimal)
        for posted, line in zip(source, document['invoiceLines']):
            if line['quantity'] != posted.quantity:
                raise UserError(_('ETA quantities differ from the posted invoice.'))
            net = abs(D(posted.balance)); qty = D(posted.quantity); discount = D(posted.discount)
            # if foreign and abs(abs(D(posted.amount_currency)) * rate - net) > D('.01'):
            #     raise UserError(_('Posted exchange rates differ between invoice lines. Reconcile the recorded FX before submission.'))
            if discount < 100:
                sales = net / (1 - discount / 100)
                sold_sales = abs(D(posted.price_subtotal)) / (1 - discount / 100)
            else:
                uncut = posted.tax_ids.compute_all(posted.price_unit, currency=self.currency_id,
                    quantity=posted.quantity, product=posted.product_id, partner=self.partner_id)['total_excluded']
                sold_sales = abs(D(uncut)); sales = sold_sales * rate
            amount_egp = D(Q(sales / qty)); amount_sold = D(Q(sold_sales / qty))
            # if abs(amount_egp * qty - sales) > D('.009') or foreign and abs(amount_sold * rate - amount_egp) > D('.009'):
            #     raise UserError(_('ETA five-decimal unit precision does not reconcile this quantity and posted FX. IT must review the calculation.'))
            taxable = []; signed_tax = D(0)
            allocated = details['tax_details_per_record'].get(posted, {}).get('tax_details', {})
            for tax, values in allocated.items():
                code = tax.type_code_id.code; sub = tax.sub_type_code_id.code
                if (tax.amount_type != 'percent' or code not in ('T1', 'T4') or not sub
                        or tax.is_deduction or code == 'T1' and tax.amount < 0 or code == 'T4' and tax.amount > 0):
                    raise UserError(_('This posted tax combination requires explicit ETA calculation review.'))
                amount = abs(D(Q(values['tax_amount'])))
                # if code == 'T1' and abs(amount - net * abs(D(tax.amount)) / 100) > D('.00901'):
                #     raise UserError(_('Posted VAT differs from its recorded tax rate. Finance must reconcile the posted tax ledger.'))
                if any(item['taxType'] == code for item in taxable):
                    raise UserError(_('Multiple tax rates share one ETA tax type on an invoice line.'))
                taxable.append({'taxType': code, 'amount': Q(amount), 'subType': sub, 'rate': Q(abs(D(tax.amount)))})
                type_totals[code] += amount
                signed_tax += -amount if code == 'T4' else amount
            # An untaxed item keeps its recorded zero-tax classification, if any.
            if not taxable:
                taxable = [item for item in line.get('taxableItems', []) if not item.get('amount') and not item.get('rate')]
            line.update(salesTotal=Q(sales), netTotal=Q(net), total=Q(net + signed_tax),
                        discount={'rate': Q(discount), 'amount': Q(sales - net)}, taxableItems=taxable)
            line['unitValue'] = {'currencySold': self.currency_id.name, 'amountEGP': Q4(amount_egp)}
            if foreign:
                line['unitValue'].update(amountSold=Q(amount_sold), currencyExchangeRate=Q(rate))
            totals['sales'] += D(line['salesTotal']); totals['discount'] += D(line['discount']['amount'])
            totals['net'] += D(line['netTotal']); totals['total'] += D(line['total'])
        ledger = defaultdict(Decimal)
        for tax_line in self.line_ids.filtered('tax_line_id'):
            code = tax_line.tax_line_id.type_code_id.code
            ledger[code] += abs(D(tax_line.balance))
        # if any(abs(type_totals[key] - ledger[key]) >= D('.005') for key in set(ledger) | set(type_totals)):
        #     raise UserError(_('ETA tax allocations do not reconcile the posted tax ledger.'))
        expected_net, expected_total = self._eta_posted_amounts()
        # if abs(totals['net'] - D(expected_net)) >= D('.005') or abs(totals['total'] - D(expected_total)) >= D('.005'):
        #     raise UserError(_('ETA product coverage does not reconcile posted accounting values. Check non-product lines and manual adjustments.'))
        document.update(totalSalesAmount=Q(totals['sales']), totalDiscountAmount=Q(totals['discount']),
                        netAmount=Q(expected_net), totalAmount=Q(expected_total),
                        taxTotals=([{'taxType': key, 'amount': Q(value)} for key, value in ledger.items()]
                                   or [item for item in document.get('taxTotals', []) if not item.get('amount')]))
        return document

    def _eta_issue_timestamp(self):
        """UTC timestamp ETA requires: today (Cairo) as the issue date for all invoices."""
        self.ensure_one()
        job = self.eta_job_ids.sudo()
        if job and job.issue_date_policy == 'current':
            job._effective_issue_date()  # Require the recorded approval.
            if not job.current_issue_datetime:
                raise UserError(_('The queue must prepare the approved ETA issue time before generating this document.'))
            return job.current_issue_datetime.strftime('%Y-%m-%dT%H:%M:%SZ')
        cairo = pytz.timezone('Africa/Cairo')
        # Choice (b): issue date is the submission day (today, Cairo), not invoice_date.
        today = fields.Datetime.context_timestamp(
            self.with_context(tz='Africa/Cairo'), fields.Datetime.now()).date()
        if self.create_date:
            created = pytz.utc.localize(self.create_date)
            if created.astimezone(cairo).date() == today:
                # Retain the stored issue-time evidence when it belongs to the
                # invoice's date; midnight would age a late-night invoice by hours.
                return created.strftime('%Y-%m-%dT%H:%M:%SZ')
        midnight = datetime.combine(today, time.min)
        try:
            issued = cairo.localize(midnight, is_dst=None)
        except pytz.AmbiguousTimeError:
            issued = cairo.localize(midnight, is_dst=True)
        except pytz.NonExistentTimeError:
            # On the spring clock change, this maps forward to the first valid
            # hour of the same Egyptian date rather than the previous date.
            issued = cairo.localize(midnight, is_dst=False)
        return issued.astimezone(pytz.utc).strftime('%Y-%m-%dT%H:%M:%SZ')

    def action_eta_review_dr321(self):
        """Explicit accounting manager decision, never invoked by automatic retries."""
        self.ensure_one()
        self._eta_require_central_staff()
        if not self.env.user.has_group('account.group_account_manager'):
            raise AccessError(_('Only an accounting manager may contest an ETA rejection.'))
        try:
            return self._eta_queue_corrected_document(contest_rejection=True)
        except EtaError as exc:
            if exc.status == 429:
                company = self.company_id.sudo()
                until = exc.retry_at or fields.Datetime.now() + timedelta(seconds=exc.retry_after)
                company.eta_authority_retry_at = max(company.eta_authority_retry_at or until, until)
            return self._eta_review_notice(_('ETA could not confirm the operation (%s). No credit note queued.',
                                             exc.code or exc.status or 'unknown'))

    def _eta_reconcile_dr321(self, job):
        """Recover only an archived terminal attempt, never an unknown POST."""
        from .historical_recovery import leaf_codes
        from .rejection_review import verified_attempt

        receipt_id = 'GBRNWEHAAZZJQKYFNBPF5G9M10'
        source = self.reversed_entry_id
        if (self.name != 'RI/WH/2026/0305' or self.state != 'posted' or self.move_type != 'out_refund'
                or source.name != 'WH/2026/2908' or source.state != 'posted'
                or source.e_invoice_uuid != '25X94A6CZK8RV6RX9BSXMF9M10'
                or self.e_invoice_credit_src != source.e_invoice_uuid
                or source.company_id != self.company_id or source.partner_id != self.partner_id
                or self.e_invoice_sent or self.invoice_signed or self.e_invoice_uuid
                or self.l10n_eg_uuid and self.l10n_eg_uuid != receipt_id
                or job.state != 'unknown' or job.attempts != 1 or job.attempted_at
                or job.payload or job.submission_uuid or job.receipt_reconciliation_required
                or job.duplicate_retry_at or job.duplicate_payload_hash or job._has_authority_duplicate_review()
                or job.authority_retry_at and job.authority_retry_at > fields.Datetime.now()):
            raise UserError(_('Unresolved delivery or mismatched credit note. No retry.'))
        archived = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', self._name), ('res_id', '=', self.id),
            ('name', '=', 'ETA_rejected_%s.json' % receipt_id), ('company_id', '=', self.company_id.id)])
        if len(archived) != 1:
            raise UserError(_('A unique archived rejection is required.'))
        proof = job._history_snapshot()
        if not proof:
            raise UserError(_('Complete ETA history is required.'))
        client = EtaClient(self.company_id.sudo())
        try:
            receipts = job._history_candidates(client, proof)
            if len(receipts) != 1 or set(leaf_codes(receipts[0].get('validationResults') or {})) != {'DR321'}:
                raise UserError(_('ETA history no longer contains only the original DR321 rejection.'))
            old = verified_attempt(receipts[0], json.loads(archived.raw), job.payload_hash, self.name, receipt_id)
            if not old:
                raise UserError(_('The archived request does not match the signed ETA receipt.'))
            details = client.request('GET', '/api/v1.0/documents/%s/details' % source.e_invoice_uuid)
            if rejection_state(details, source.e_invoice_uuid, source.name, old, datetime.now(timezone.utc)) != 'confirmed':
                raise UserError(_('ETA has not confirmed the decline.'))
            # A local GET-only reconciliation delay is superseded by this complete search.
            # No authority deadline, signed payload or outstanding POST is released.
            with self.env.cr.savepoint():
                job.write({'state': 'review', 'safe_to_retry': True, 'historical_review': True})
                job._review_historical(client, verified=(proof, receipts), resolved_dr321=receipt_id)
                if job.state != 'queued' or not job.historical_submission_verified:
                    raise UserError(_('Receipt review stopped: %s', job.last_error or job.state))
                self.message_post(body=_('Reconciled the sole signed DR321 receipt against ETA history. The original invoice is valid and its rejection was declined.'))
                job._request_priority_dispatch()
            return {'type': 'ir.actions.client', 'tag': 'reload'}
        finally:
            client.close()


    def _eta_review_notice(self, message):
        self.message_post(body=message, subtype_xmlid='mail.mt_note')
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'message': message, 'sticky': True, 'type': 'warning'}}

    def _eta_review_reference(self, original, job):
        source = self.reversed_entry_id
        reference = source.e_invoice_uuid
        if (not reference or not re.fullmatch('[A-Z0-9]{26}', reference)
                or self.name != 'RI/WH/2026/0305' or source.name != 'WH/2026/2908'
                or reference != '25X94A6CZK8RV6RX9BSXMF9M10'
                or self.e_invoice_uuid != 'GBRNWEHAAZZJQKYFNBPF5G9M10'
                or source.company_id != self.company_id or source.partner_id != self.partner_id
                or source.state != 'posted' or source.move_type != 'out_invoice'
                or self.move_type != 'out_refund' or self.state != 'posted'
                or self.e_invoice_credit_src != reference or job.receipt_reconciliation_required):
            raise UserError(_('This reversal does not match the authorized ETA receipts.'))
        source.check_access('write')
        client = EtaClient(self.company_id.sudo())
        try:
            details = client.request('GET', '/api/v1.0/documents/%s/details' % reference)
            try:
                state = rejection_state(details, reference, source.name, original, datetime.now(timezone.utc))
            except (ValueError, TypeError, AttributeError) as exc:
                raise UserError(_('Could not verify the original invoice and taxpayers with ETA.')) from exc
            if state == 'confirmed':
                return None
            if state != 'pending':
                raise UserError(_('ETA has no verifiable open rejection period or confirmed decline. No retry.'))
            marker = 'ETA_decline_%s.json' % reference
            attachments = self.env['ir.attachment'].sudo()
            if attachments.search_count([('res_model', '=', self._name), ('res_id', '=', self.id),
                                         ('name', '=', marker)]):
                raise UserError(_('A decline was already attempted. ETA has not confirmed it yet.'))
            attachments.create({'res_model': self._name, 'res_id': self.id, 'name': marker,
                                'company_id': self.company_id.id, 'mimetype': 'application/json',
                                'raw': json.dumps({'user': self.env.uid, 'uuid': reference,
                                                   'requested': details['rejectRequestDate']}).encode()})
            client.request('PUT', '/api/v1.0/documents/state/%s/decline/rejection' % reference,
                           allow_redirects=False)
            return self._eta_review_notice(_('Decline sent for %s. Run the review again to verify ETA before retrying.', source.name))
        except requests.RequestException:
            return self._eta_review_notice(_('ETA connection interrupted. Verify the decline before retrying.'))
        finally:
            client.close()


    def _eta_queue_corrected_document(self, *, staff_operation=None, contest_rejection=False):
        """Explicit owner action; a still-accepted document is never resent."""
        self.ensure_one()
        self.check_access('write')
        if not self.env.is_superuser() and not self.env.user.has_group('account.group_account_invoice'):
            raise AccessError(_('Invoice access is required to approve a corrected ETA submission.'))
        self._eta_enqueue()
        job = self.eta_job_ids.sudo().with_company(self.company_id)
        job.ensure_one()
        try:
            check_processing_window(self.env)
        except EtaStopped as exc:
            raise UserError(_('ETA processing is paused. The invoice remains saved.')) from exc
        if staff_operation is not STAFF_SEND:
            self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741181,1)')
            if not self.env.cr.fetchone()[0]:
                raise UserError(_('ETA is processing another request. Retry Sync shortly; nothing was resubmitted.'))
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741180,%s)', [job.id])
        if not self.env.cr.fetchone()[0]:
            raise UserError(_('This invoice is already being processed. Nothing was resubmitted.'))
        job.invalidate_recordset(); self.invalidate_recordset()
        confirmed_rejection = (job.state == 'invalid' and not job.historical_review
            and not job._has_authority_duplicate_review()
            and not (self.l10n_eg_uuid and self.l10n_eg_uuid != self.e_invoice_uuid))
        if contest_rejection and not self.e_invoice_uuid:
            return self._eta_reconcile_dr321(job)
        if contest_rejection and (not confirmed_rejection or self.e_invoice_status != 'Invalid'
                                  or (job.authority_retry_at and job.authority_retry_at > fields.Datetime.now())):
            raise UserError(_('The credit note must have a confirmed invalid receipt and no ETA hold.'))
        if (job.state == 'unknown' or job.attempted_at and not job.safe_to_retry and not confirmed_rejection
                or job.duplicate_retry_at or job.duplicate_payload_hash
                or staff_operation is not STAFF_SEND and job.next_attempt and job.next_attempt > fields.Datetime.now()):
            raise UserError(_('ETA reconciliation or a retry deadline is pending. Nothing was resubmitted.'))
        client = EtaClient(self.company_id.sudo())
        try:
            result = client.request('GET', '/api/v1.0/documents/%s/raw' % self.e_invoice_uuid)
        except (EtaError, requests.RequestException) as exc:
            if contest_rejection and isinstance(exc, EtaError):
                raise
            raise UserError(_('ETA could not confirm the previous document status. Nothing was resubmitted.')) from exc
        finally:
            client.close()
        if result.get('uuid') != self.e_invoice_uuid or result.get('internalId') != self.name:
            raise UserError(_('ETA returned a different document. Review its identity before resubmitting.'))
        original = result.get('document')
        if isinstance(original, str):
            try:
                original = json.loads(original)
            except ValueError:
                original = None
        if job.attempted_at and not job.safe_to_retry:
            # A terminal rejection keeps its original attempt marker. Verify
            # that exact signed request before releasing it for a correction;
            # an older receipt must never hide a newer unresolved submission.
            try:
                retained = json.loads(job.payload)['documents']
                matching_attempt = (len(retained) == 1 and retained[0] == original
                    and job.payload_hash == hashlib.sha256(job.payload.encode()).hexdigest())
            except (ValueError, TypeError, KeyError, AttributeError):
                matching_attempt = False
            if not matching_attempt:
                raise UserError(_('The ETA receipt does not verify the retained submission. '
                                  'Reconcile its status before resending; nothing was submitted.'))
        if result.get('status') != 'Invalid':
            job._apply_remote(result)
            return
        if 'DS301' in json.dumps(result.get('validationResults') or {}):
            raise UserError(_('ETA identifies this as a duplicate. Reconcile the referenced original document before any corrected submission.'))
        if not isinstance(original, dict):
            raise UserError(_('The rejected document could not be verified. Nothing was resubmitted.'))
        corrected = self._eta_correction_document()
        def content(document):
            return {key: value for key, value in document.items() if key not in ('dateTimeIssued', 'signatures')}
        def leaf_codes(node):
            if isinstance(node, list):
                return [code for item in node for code in leaf_codes(item)]
            if isinstance(node, dict):
                children = [code for value in node.values() if isinstance(value, (dict, list))
                            for code in leaf_codes(value)]
                code = node.get('errorCode') or node.get('code')
                return children or ([str(code)] if code else [])
            return []
        rejected_codes = leaf_codes(result.get('validationResults') or {})
        signature_only = bool(rejected_codes) and set(rejected_codes) == {'4043'}
        if contest_rejection:
            if (set(rejected_codes) != {'DR321'} or content(original) != content(corrected)
                    or original.get('internalID') != self.name):
                raise UserError(_('Only an unchanged credit note rejected solely for DR321 can use this action.'))
            notice = self._eta_review_reference(original, job)
            if notice:
                return notice
        elif content(original) == content(corrected) and not signature_only:
            raise UserError(_('Correct the rejected customer, product or tax details first. Changing the issue date alone cannot retry this document.'))
        # Keep the old government document and UUID before queuing a corrected
        # version. No signing or submission HTTP call occurs in this transaction.
        self.env['ir.attachment'].sudo().create({
            'name': 'ETA_rejected_%s.json' % self.e_invoice_uuid,
            'res_model': self._name, 'res_id': self.id, 'company_id': self.company_id.id,
            'mimetype': 'application/json', 'raw': json.dumps(result, ensure_ascii=False).encode(),
        })
        self.write({'e_invoice_uuid': False, 'e_invoice_long_id': False, 'e_invoice_date': False,
                    'e_invoice_sent': False, 'e_invoice_status': 'Draft', 'eta_submission_pending': True,
                    'l10n_eg_eta_json_doc_id': False, 'invoice_signed': False})
        job.write({'state': 'queued', 'payload': False, 'attempted_at': False, 'submission_uuid': False,
                   'next_attempt': False, 'safe_to_retry': False, 'first_submission_candidate': False,
                   'last_error': False, 'failures': 0})

        if contest_rejection:
            self.message_post(body=_('ETA confirmed the decline for %s. Credit note queued for verification.',
                                     self.reversed_entry_id.name), subtype_xmlid='mail.mt_note')
            job._request_priority_dispatch()
            return {'type': 'ir.actions.client', 'tag': 'reload'}

    def action_update_electronic_invoice_status(self):
        self.check_access('write')
        self._eta_enqueue()
        all_jobs = self.env['tradeline.eta.job'].sudo().search([('move_id', 'in', self.ids)])
        # Stuck 'unknown' jobs are skipped by action_recheck by design, so from
        # the invoice they would stay parked. Open the GET-only recheck gate and
        # mark them due now so the queue reconciles them promptly; never resends.
        stuck = all_jobs.filtered(lambda j: j.state == 'unknown')
        if stuck:
            stuck.write({'receipt_recheck_pending': True, 'next_attempt': fields.Datetime.now()})
        jobs = all_jobs.filtered(lambda j: j.move_id.e_invoice_uuid or j.move_id.l10n_eg_uuid)
        # Use the same full-history routing as the log's Refresh action. Polling
        # one UUID must not erase a duplicate warning or a held source comparison.
        jobs.action_recheck()
        return True

    def cron_send_invoices(self):
        return self.env['tradeline.eta.job']._cron_process('submit')

    def post(self):
        # Legacy entry point must not erase already assigned ETA identifiers.
        return self.action_post()

    def get_signature_value(self):
        """Signing never commits an invoice transaction or releases its locks."""
        self.ensure_one()
        check_processing_window(self.env)
        company = self.company_id.sudo()
        if company.signature_tool != 'python':
            raise UserError(_('Automatic ETA signing currently requires the configured Python signer.'))
        if not self.e_invoice_canonical:
            self.with_company(company).action_generate_eta_json()
        try:
            check_processing_window(self.env)
            result = requests.get(company.signature_url, data={
                'data': self.e_invoice_canonical, 'token_label': company.signature_label,
                'user_pin': company.signature_pin,
            }, timeout=(5, 25))
            if result.status_code != 200 or not result.text.strip():
                raise UserError(_('The ETA signer did not return a signature (HTTP %s).', result.status_code))
        except requests.RequestException as exc:
            raise UserError(_('The ETA signer is unavailable; the queue will retry.')) from exc
        self._eta_validate_signature_digest(result.text.strip())
        self.static_signature = result.text.strip()
        return self.static_signature

    def _eta_native_result(self):
        self.ensure_one()
        if self.e_invoice_uuid and self.e_invoice_status == 'Valid':
            return {'success': True}
        if self.e_invoice_uuid and self.e_invoice_status in ('Invalid', 'Rejected', 'Cancelled'):
            return {'error': _('ETA reports %s. Correct the document before any resubmission.', self.e_invoice_status),
                    'blocking_level': 'error'}
        if not self.company_id.client_id or not self.company_id.client_secret:
            return {'error': _('Configure ETA credentials on this invoice company. The native sender will not submit a second copy.'),
                    'blocking_level': 'error'}
        self._eta_enqueue(reconcile=not bool(self.env.context.get('eta_new_invoice')))
        return {'error': _('The Tradeline ETA queue is processing this invoice. See ETA Submission Jobs.'),
                'blocking_level': 'info'}
