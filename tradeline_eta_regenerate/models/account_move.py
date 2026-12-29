from odoo import models, _
from odoo.exceptions import UserError

# ETA statuses that mean the authority already holds/accepted the document.
# Such documents are never cleared or resent, to avoid a duplicate submission.
_ACCEPTED_STATUSES = ('valid', 'submitted')
_REJECTED_STATUSES = ('invalid', 'rejected', 'cancelled')


class AccountMove(models.Model):
    _inherit = 'account.move'

    def action_eta_force_regenerate(self):
        """Clear a rejected/unsent ETA document's cached JSON and re-queue it.

        The only cache that keeps an old wire document alive on resend is the
        job payload (``_submit`` reuses ``self.payload`` when set) together with
        the move's ``e_invoice_json``/``e_invoice_canonical``/signature. Clearing
        them forces ``action_generate_eta_json`` to rebuild from the current code
        (so e.g. a corrected amountEGP precision takes effect) before the queue
        resubmits.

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

            # Ensure a durable job exists for this move.
            move.sudo()._eta_enqueue()
            job = Job.search([('move_id', '=', move.id)], limit=1)
            if not job:
                continue

            # Keep the superseded wire document for the audit trail.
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
            # A rejected/invalid government document is discarded before a fresh,
            # corrected one is prepared (mirrors the corrected-document flow).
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
