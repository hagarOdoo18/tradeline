import itertools
import logging

from odoo import models, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

# ETA statuses that mean the authority already holds/accepted the document.
# Such documents are never cleared or resent, to avoid a duplicate submission.
_ACCEPTED_STATUSES = ('valid', 'submitted')
_REJECTED_STATUSES = ('invalid', 'rejected', 'cancelled')


class AccountMove(models.Model):
    _inherit = 'account.move'

    # ------------------------------------------------------------------
    # DR315 fix: clamp a credit note's unit price to the original invoice
    # ------------------------------------------------------------------
    def _check_extra_fields(self, invoice_params):
        # Run the full tradeline_eta_reliability chain first (posted-document
        # reconcile, credit reference, approved issue time), then align the
        # credit note's unit prices as the very last step so nothing overwrites
        # it. Never let a bug here break ETA JSON generation.
        invoice_params = super()._check_extra_fields(invoice_params)
        try:
            self._eta_clamp_credit_unit_prices(invoice_params)
        except Exception:  # pragma: no cover - defensive, must not block signing
            _logger.exception('ETA credit unit-price clamp skipped for %s', self.display_name)
        return invoice_params

    def _eta_clamp_credit_unit_prices(self, invoice_params):
        """Ensure no credit-note line unit price exceeds the original invoice's.

        ETA DR315 compares each credit line's effective unit price
        (salesTotal / quantity) against the unit price (amountEGP) transmitted
        in the referenced original invoice. The original's amountEGP is rounded,
        so a credit carrying the same real unit price still computes a hair
        higher and is rejected. For a referenced reversal we rebuild each line
        that exceeds the original's transmitted unit price from that exact unit
        price, and recompute line and document totals so the document stays
        internally consistent. Lines already at or below the original are left
        untouched.
        """
        self.ensure_one()
        if self.move_type != 'out_refund':
            return
        original = self.reversed_entry_id
        if not original:
            return
        source = (original._eta_saved_document() or {}).get('invoiceLines') or []
        if not source:
            return
        # Lowest transmitted unit price per item code in the original invoice.
        orig_unit = {}
        for s in source:
            code = s.get('itemCode')
            price = (s.get('unitValue') or {}).get('amountEGP')
            if code and price is not None:
                orig_unit[code] = min(orig_unit[code], price) if code in orig_unit else price

        lines = invoice_params.get('invoiceLines') or []
        changed = False
        for line in lines:
            code = line.get('itemCode')
            qty = line.get('quantity') or 0.0
            if code not in orig_unit or not qty:
                continue
            unit_cap = orig_unit[code]
            sales = line.get('salesTotal') or 0.0
            # Only clamp when the credit's effective unit price is higher.
            if sales / qty <= unit_cap + 1e-9:
                continue

            taxes = line.get('taxableItems') or []
            # Recover each tax's add/deduct sign from the current consistent line
            # (total == net + sum(signed taxes)), so we reproduce it exactly.
            net_old = line.get('netTotal') or 0.0
            total_old = line.get('total')
            signs = [1] * len(taxes)
            if total_old is not None and taxes:
                for combo in itertools.product((1, -1), repeat=len(taxes)):
                    guess = net_old + sum(c * (t.get('amount') or 0.0) for c, t in zip(combo, taxes))
                    if abs(guess - total_old) < 0.01:
                        signs = list(combo)
                        break

            disc_rate = (line.get('discount') or {}).get('rate') or 0.0
            sales_new = round(unit_cap * qty, 5)
            disc_new = round(sales_new * disc_rate / 100.0, 5)
            net_new = round(sales_new - disc_new, 5)

            line.setdefault('unitValue', {})['amountEGP'] = unit_cap
            line['salesTotal'] = sales_new
            line['netTotal'] = net_new
            if isinstance(line.get('discount'), dict):
                line['discount']['amount'] = disc_new
            for t in taxes:
                t['amount'] = round(net_new * (t.get('rate') or 0.0) / 100.0, 5)
            line['total'] = round(
                net_new + sum(s * (t.get('amount') or 0.0) for s, t in zip(signs, taxes)), 5)
            changed = True

        if not changed:
            return

        # Recompute document totals from the adjusted lines so every ETA
        # consistency validator (sum of lines == document totals) still passes.
        tax_by_type = {}
        for line in lines:
            for t in (line.get('taxableItems') or []):
                tax_by_type[t['taxType']] = round(
                    tax_by_type.get(t['taxType'], 0.0) + (t.get('amount') or 0.0), 5)
        invoice_params['totalSalesAmount'] = round(sum((l.get('salesTotal') or 0.0) for l in lines), 5)
        invoice_params['totalDiscountAmount'] = round(
            sum(((l.get('discount') or {}).get('amount') or 0.0) for l in lines), 5)
        invoice_params['netAmount'] = round(sum((l.get('netTotal') or 0.0) for l in lines), 5)
        invoice_params['taxTotals'] = [{'taxType': k, 'amount': v} for k, v in tax_by_type.items()]
        invoice_params['totalAmount'] = round(sum((l.get('total') or 0.0) for l in lines), 5)

    # ------------------------------------------------------------------
    # Regenerate & resend a rejected / unsent ETA document
    # ------------------------------------------------------------------
    def action_eta_force_regenerate(self):
        """Clear a rejected/unsent ETA document's cached JSON and re-queue it.

        The only cache that keeps an old wire document alive on resend is the
        job payload (``_submit`` reuses ``self.payload`` when set) together with
        the move's ``e_invoice_json``/``e_invoice_canonical``/signature. Clearing
        them forces ``action_generate_eta_json`` to rebuild from the current code
        before the queue resubmits.

        Safety: a document that ETA has already accepted (Valid/Submitted) is
        left completely untouched, so this can never produce a duplicate.
        """
        self.check_access('write')
        Job = self.env['tradeline.eta.job'].sudo()
        Attachment = self.env['ir.attachment'].sudo()
        touched = 0
        for move in self:
            if move.state != 'posted' or move.move_type not in ('out_invoice', 'out_refund'):
                raise UserError(_('Only posted customer invoices and credit notes can be regenerated for ETA.'))
            status = (move.e_invoice_status or '').lower()
            if move.e_invoice_uuid and status in _ACCEPTED_STATUSES:
                raise UserError(_(
                    'Invoice %s already has an accepted ETA receipt (%s); it will not be regenerated or resent.',
                    move.name, move.e_invoice_status or ''))

            move.sudo()._eta_enqueue()
            job = Job.search([('move_id', '=', move.id)], limit=1)
            if not job:
                continue

            if move.e_invoice_json:
                Attachment.create({
                    'name': 'ETA_regenerated_%s.json' % (move.e_invoice_uuid or move.name),
                    'res_model': 'account.move', 'res_id': move.id,
                    'company_id': move.company_id.id, 'mimetype': 'application/json',
                    'raw': (move.e_invoice_json if isinstance(move.e_invoice_json, bytes)
                            else str(move.e_invoice_json).encode('utf-8')),
                })

            move_vals = {
                'e_invoice_json': False, 'e_invoice_canonical': False,
                'static_signature': False, 'invoice_signed': False,
            }
            if move.e_invoice_uuid and status in _REJECTED_STATUSES:
                move_vals.update({
                    'e_invoice_uuid': False, 'e_invoice_long_id': False, 'e_invoice_date': False,
                    'e_invoice_sent': False, 'e_invoice_status': 'Draft',
                    'l10n_eg_eta_json_doc_id': False, 'eta_submission_pending': True,
                })
            move.sudo().write(move_vals)

            job.write({
                'state': 'queued', 'payload': False, 'payload_hash': False,
                'attempted_at': False, 'submission_uuid': False, 'next_attempt': False,
                'safe_to_retry': False, 'failures': 0, 'last_error': False,
                'receipt_reconciliation_required': False, 'receipt_recheck_pending': False,
            })
            job._request_priority_dispatch()
            touched += 1

        return {'type': 'ir.actions.client', 'tag': 'display_notification', 'params': {
            'title': _('ETA document regenerated'),
            'message': _('%s document(s) cleared and re-queued. They will be rebuilt with the current '
                         'values and resubmitted. Status updates automatically.', touched),
            'type': 'success',
            'next': {'type': 'ir.actions.client', 'tag': 'reload'},
        }}
