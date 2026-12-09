"""Honor an already-approved issue time before canonicalization and signing."""
import json

from odoo import fields, models, _
from odoo.exceptions import UserError


class EtaApprovedIssueMove(models.Model):
    _inherit = 'account.move'

    def _check_extra_fields(self, invoice_params):
        invoice_params = super()._check_extra_fields(invoice_params)
        self.ensure_one()
        job = self.eta_job_ids.sudo()
        if job and job.issue_date_policy == 'current':
            # This hook precedes Ahmed's canonical JSON and signer. Do not patch
            # a signed payload, accounting date, or an unapproved date policy.
            invoice_params['dateTimeIssued'] = self._eta_issue_timestamp()
        elif (job and job.issue_date_policy == 'invoice' and not (job.attempts or job.attempted_at)
                and self.invoice_date and self.create_date):
            # New invoices retain their recorded creation time on the original
            # Cairo invoice day, including the hours before UTC midnight.
            created_day = fields.Datetime.context_timestamp(
                self.with_context(tz='Africa/Cairo'), self.create_date).date()
            if created_day == self.invoice_date:
                invoice_params['dateTimeIssued'] = self._eta_issue_timestamp()
        return invoice_params


class EtaApprovedIssueJob(models.Model):
    _inherit = 'tradeline.eta.job'

    def _assert_approved_issue_timestamp(self):
        self.ensure_one()
        if self.issue_date_policy != 'current':
            return
        expected = self.move_id._eta_issue_timestamp()
        try:
            issued = json.loads(self.payload)['documents'][0]['dateTimeIssued']
        except (ValueError, TypeError, KeyError, IndexError):
            issued = None
        if issued != expected:
            raise UserError(_('The signed request does not use the approved ETA issue time. '
                              'Reconcile and regenerate it through the ETA queue; nothing was submitted.'))

    def _prepare(self):
        result = super()._prepare()
        self._assert_approved_issue_timestamp()
        return result

    def _preflight_submission(self, client):
        # A cached legacy signature may carry midnight despite a frozen current
        # time. Never silently rewrite it or arm a new durable attempt.
        self._assert_approved_issue_timestamp()
        return super()._preflight_submission(client)
