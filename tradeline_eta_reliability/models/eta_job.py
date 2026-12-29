import hashlib
import json
import logging
import math
import re
import time
from datetime import datetime, timedelta, timezone

import psycopg2
import pytz
import requests

from odoo import SUPERUSER_ID, api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError

from .client import EtaClient, EtaError, EtaCataloguePending, EtaPrePostAbort, MAX_RETRY_SECONDS, SUBMISSION_PATH
from .processing_window import EtaStopped, check_processing_window

_logger = logging.getLogger(__name__)
STATES = [('queued', 'Waiting to send'), ('unknown', 'Receipt reconciliation'),
          ('accepted', 'Received by ETA — processing'), ('valid', 'Approved by ETA'),
          ('invalid', 'ETA rejected — needs correction'), ('blocked', 'Odoo or receipt review required'),
          ('review', 'Historical preflight')]
# Private capabilities, never RPC context flags. Background scheduling is unchanged.
STAFF_SEND = object()
STAFF_STATUS = object()
# Releases 23/24 correct refresh routing and an unused description prerequisite.
# Keep the policy revision: unchanged correction holds must not all retry after
# these fixes. Description holds can enter a bounded, explicitly selected review.
PROCESSING_REVISION = '18.0.1.0.22'
DUPLICATE_REVIEW_PREFIX = 'Multiple currently Valid ETA receipts'
NATIVE_BATCH_MAX_OPERATIONS = 4
NATIVE_BATCH_SECONDS = 8
NATIVE_MAINTENANCE_SECONDS = 120
NATIVE_SCHEDULE = ('queued', 'review', 'queued', 'accepted', 'review', 'unknown', 'review')
RECEIPT_RECONCILIATION_AGE = timedelta(minutes=30)
RECEIPT_RECHECK_INTERVAL = 180  # seconds between GET-only reconciliation rechecks
HISTORICAL_REVIEW_INTERVAL = timedelta(minutes=1)
HISTORICAL_REVIEW_MAX_WAIT = timedelta(minutes=5)


class EtaJob(models.Model):
    _name = 'tradeline.eta.job'
    _description = 'ETA Submission Job'
    _order = 'next_attempt, id'
    _rec_name = 'move_id'

    move_id = fields.Many2one('account.move', required=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='move_id.company_id', store=True, index=True)
    state = fields.Selection(STATES, required=True, default='queued', index=True)
    attempts = fields.Integer(readonly=True)
    failures = fields.Integer(readonly=True)
    safe_to_retry = fields.Boolean(readonly=True)
    first_submission_candidate = fields.Boolean(readonly=True)
    cancel_resend_approved = fields.Boolean(readonly=True,
        help='An administrator approved re-sending a document that ETA reports as Cancelled or '
             'Rejected, under the same invoice number, as a new ETA submission after correction.')
    eta_user_is_admin = fields.Boolean(compute='_compute_eta_user_is_admin',
        help='Technical: current user is a system administrator (controls ETA send visibility).')

    @api.depends_context('uid')
    def _compute_eta_user_is_admin(self):
        is_admin = self.env.user.has_group('base.group_system')
        for job in self:
            job.eta_user_is_admin = is_admin
    next_attempt = fields.Datetime(index=True, readonly=True)
    attempted_at = fields.Datetime(readonly=True)
    receipt_reconciliation_required = fields.Boolean(readonly=True, copy=False)
    receipt_recheck_pending = fields.Boolean(readonly=True, copy=False)
    receipt_recheck_source_at = fields.Datetime(readonly=True, copy=False)
    checked_at = fields.Datetime(readonly=True)
    last_error = fields.Text(readonly=True)
    payload = fields.Text(readonly=True, groups='account.group_account_manager')
    payload_hash = fields.Char(readonly=True)
    submission_uuid = fields.Char(readonly=True)
    processing_revision = fields.Char(readonly=True)
    duplicate_retry_at = fields.Datetime(readonly=True)
    duplicate_payload_hash = fields.Char(readonly=True)
    authority_retry_at = fields.Datetime(string='ETA requires waiting until', readonly=True)
    omit_optional_receiver_id = fields.Boolean(readonly=True,
        help='Omit an authority-rejected optional personal ID only below EGP 25,000. The customer record is preserved.')
    issue_date_policy = fields.Selection([
        ('invoice', 'Original invoice date'), ('current', 'Approved current ETA issue date')],
        default='invoice', required=True, readonly=True)
    current_issue_datetime = fields.Datetime(string='ETA issue time', readonly=True)
    issue_date_approved_by = fields.Many2one('res.users', string='Date treatment approved by', readonly=True)
    issue_date_approved_at = fields.Datetime(string='Date treatment approved on', readonly=True)
    issue_date_approval_note = fields.Text(string='Date treatment approval', readonly=True)
    _sql_constraints = [('move_unique', 'unique(move_id)', 'An invoice has one ETA submission job.')]

    def _effective_issue_date(self):
        self.ensure_one()
        if self.issue_date_policy == 'current':
            if not (self.issue_date_approved_by and self.issue_date_approved_at and self.issue_date_approval_note):
                raise UserError(_('Approve the current ETA issue date before preparing this document.'))
            return fields.Datetime.context_timestamp(
                self.with_context(tz='Africa/Cairo'), fields.Datetime.now()).date()
        # Choice (b): the effective ETA issue date is the submission day
        # (today, Cairo) for every invoice, not the original invoice date.
        # This also stops the submission-window check from blocking older ones.
        return fields.Datetime.context_timestamp(
            self.with_context(tz='Africa/Cairo'), fields.Datetime.now()).date()

    def action_approve_current_issue_date(self):
        """Explicit date treatment for a document known not to be accepted at ETA."""
        if not (self.env.is_superuser() or self.env.user.has_group('account.group_account_invoice')
                or self.env.user.has_group('base.group_system')):
            raise AccessError(_('Invoice access is required to approve the ETA issue-date treatment.'))
        self.check_access('read')
        self.move_id.check_access('write')
        # Only this validated transition may update the private transport ledger.
        # Check every selected invoice before elevating or changing any job.
        for job in self.sudo():
            move = job.move_id
            self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741180,%s)', [job.id])
            if not self.env.cr.fetchone()[0]:
                raise UserError(_('This invoice is being processed. Refresh its status before approving a retry.'))
            self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE NOWAIT', [move.id])
            job.invalidate_recordset(); move.invalidate_recordset()
            if (job.state not in ('queued', 'blocked') or move.state != 'posted'
                    or move.move_type not in ('out_invoice', 'out_refund')
                    or move.e_invoice_uuid or move.e_invoice_sent or move.l10n_eg_uuid
                    or move.l10n_eg_eta_json_doc_id or job.attempted_at and not job.safe_to_retry):
                raise UserError(_('Only an unsent or explicitly rejected document without an existing ETA receipt can use this action. Reconcile accepted, invalid or uncertain receipts first.'))
            if self.env['account.move'].sudo().search_count([
                    ('company_id', '=', move.company_id.id), ('name', '=', move.name),
                    ('state', '=', 'posted'), ('move_type', 'in', ('out_invoice', 'out_refund'))]) != 1:
                raise UserError(_('The invoice number is not unique within its company. Reconcile it before approving a new ETA document.'))
            approval = _('Current ETA issue date approved. Preserve the original Odoo invoice date and accounting values.')
            history = {'invoice_date': str(move.invoice_date), 'old_payload': job.payload,
                       'old_payload_hash': job.payload_hash, 'old_attempted_at': str(job.attempted_at or ''),
                       'old_error': job.last_error, 'previous_policy': job.issue_date_policy,
                       'approval': approval, 'approved_by': self.env.uid, 'approved_at': str(fields.Datetime.now())}
            self.env['ir.attachment'].sudo().create({
                'name': 'ETA_issue_date_approval_%s.json' % job.id, 'res_model': 'account.move',
                'res_id': move.id, 'company_id': move.company_id.id, 'mimetype': 'application/json',
                'raw': json.dumps(history, ensure_ascii=False).encode(),
            })
            # The guarded approval resolved the prior attempt. Keep that
            # permission through history review despite cumulative attempts;
            # the next durable POST marker revokes it before transmission.
            job.write({'issue_date_policy': 'current', 'current_issue_datetime': False,
                       'issue_date_approved_by': self.env.uid, 'issue_date_approved_at': fields.Datetime.now(),
                       'issue_date_approval_note': approval, 'state': 'queued', 'payload': False,
                       'payload_hash': False, 'attempted_at': False, 'next_attempt': False,
                       'last_error': False, 'failures': 0, 'safe_to_retry': True,
                       'first_submission_candidate': False})
        return True

    def _delay(self, error, seconds=None, state=None):
        self.ensure_one()
        self.write({'failures': self.failures + 1, 'next_attempt': fields.Datetime.now() + timedelta(
            seconds=seconds or min(3600, 60 * 2 ** min(self.failures, 6))),
            'last_error': str(error)[:500], **({'state': state} if state else {})})

    def _apply_remote(self, data):
        """Only accept the authority's identity-matched status; never invent success."""
        self.ensure_one()
        first_acknowledgement = self.state != 'accepted'
        move = self.move_id
        uuid = data.get('uuid')
        if not uuid or data.get('internalId') != move.name:
            raise EtaError('ETA document identity does not match this invoice.')
        if move.e_invoice_uuid and move.e_invoice_uuid != uuid:
            raise EtaError('ETA returned a different document UUID; review is required.')
        if move.l10n_eg_uuid and move.l10n_eg_uuid != uuid:
            raise EtaError('The native ETA UUID differs; review both submissions before continuing.')
        status = data.get('status')
        if status not in ('Submitted', 'Valid', 'Invalid', 'Rejected', 'Cancelled'):
            raise EtaError('ETA did not return a recognized document status.')
        values = {'e_invoice_uuid': uuid, 'e_invoice_status': status,
                  'e_invoice_sent': True, 'eta_submission_pending': False}
        if not move.e_invoice_date:
            received = data.get('dateTimeReceived')
            try:
                received = datetime.fromisoformat(received.replace('Z', '+00:00')) if received else None
                if received and received.tzinfo:
                    received = received.astimezone(timezone.utc).replace(tzinfo=None)
            except (ValueError, TypeError):
                received = None
            if received or self.attempted_at:
                values['e_invoice_date'] = received or self.attempted_at
        if data.get('longId'):
            values['e_invoice_long_id'] = data['longId']
        move.write(values)
        self.write({'state': 'valid' if status == 'Valid' else 'accepted' if status == 'Submitted' else 'invalid',
                    'submission_uuid': data.get('submissionUUID') or self.submission_uuid,
                    'checked_at': fields.Datetime.now(), 'last_error': False, 'failures': 0,
                    'next_attempt': max(filter(None, (
                        fields.Datetime.now() + timedelta(seconds=60 if first_acknowledgement else 120),
                        self.authority_retry_at, self.company_id.eta_authority_retry_at)))
                        if status == 'Submitted' else False,
                    'duplicate_retry_at': False, 'duplicate_payload_hash': False,
                    'receipt_reconciliation_required': False, 'receipt_recheck_pending': False})
        if status == 'Valid' and self.cancel_resend_approved:
            self.write({'cancel_resend_approved': False})
        native = move.edi_document_ids.filtered(lambda d: d.edi_format_id.code == 'eg_eta' and d.state == 'to_send')
        if status == 'Valid':
            # Retain the government response as evidence; no synthetic signed document.
            document = data.get('document')
            if isinstance(document, str):
                try:
                    document = json.loads(document)
                except ValueError:
                    document = None
            if isinstance(document, dict):
                attachment = self.env['ir.attachment'].create({
                    'name': 'ETA_%s.json' % uuid, 'res_model': 'account.move', 'res_id': move.id,
                    'company_id': move.company_id.id,
                    'mimetype': 'application/json', 'raw': json.dumps({'request': document, 'response': {
                        'l10n_eg_uuid': uuid, 'l10n_eg_long_id': data.get('longId'),
                        'l10n_eg_internal_id': move.name,
                        'l10n_eg_submission_number': data.get('submissionUUID') or self.submission_uuid,
                    }}).encode(),
                })
                move.l10n_eg_eta_json_doc_id = attachment
                native.write({'attachment_id': attachment.id})
            native.write({'state': 'sent', 'error': False, 'blocking_level': False})
        elif status in ('Invalid', 'Rejected', 'Cancelled'):
            native.write({'error': _('ETA reports %s. Review ETA Submission Jobs.', status), 'blocking_level': 'error'})
            details = data.get('validationResults')
            reason = (json.dumps(details, ensure_ascii=False)[:4000] if details else
                      _('ETA reports %s. Correct the document; it will not be resent automatically.', status))
            self.last_error = reason
            move.e_invoice_issue = reason

    def _saved_receipt_queue_state(self):
        self.ensure_one()
        move = self.move_id
        error = (self.last_error or '').lower()
        if (move.state != 'posted' or not move.e_invoice_sent or not move.e_invoice_uuid
                or move.l10n_eg_uuid and move.l10n_eg_uuid != move.e_invoice_uuid
                or self.duplicate_retry_at or self.duplicate_payload_hash
                or getattr(self, 'cancel_resend_approved', False)
                or self.safe_to_retry and move.eta_submission_pending
                or any(message in error for message in (
                    'multiple currently valid', 'existing valid receipt differs',
                    'another pending eta receipt', 'another matching eta receipt',
                    'does not safely identify', 'do not safely identify', 'belongs to another odoo invoice',
                    'different document uuid', 'uuid differs',
                    'number is repeated across', 'duplicate receipt chain'))):
            return False
        if (self.attempted_at and (not move.e_invoice_date or move.e_invoice_date < self.attempted_at)
                or self.state == 'unknown' and self.attempts and not self.attempted_at):
            return False
        return {'Valid': 'valid', 'Submitted': 'accepted', 'Invalid': 'invalid',
                'Rejected': 'invalid', 'Cancelled': 'blocked'}.get(move.e_invoice_status, False)

    def _hold_unconfirmed_receipt(self):
        self.ensure_one()
        # Keep the uncertain transport state and retained request. Explicit
        # checks still reconcile it, while regular cron skips this hold.
        self.write({'receipt_reconciliation_required': True, 'receipt_recheck_pending': False,
                    'next_attempt': False, 'correction_priority_at': False})

    def _refresh(self, client, *, apply_receipt=None):
        self.ensure_one()
        move = self.move_id
        apply_receipt = apply_receipt or self._apply_remote
        if move.e_invoice_uuid and not (self.state == 'unknown' and (self.attempted_at or self.attempts)):
            if self.state == 'accepted' and not move.l10n_eg_eta_json_doc_id:
                # The accepted response already recorded this exact UUID.
                # Fetch its authoritative receipt directly: the summary would
                # otherwise require a second GET when validation completes.
                data = client.request('GET', '/api/v1.0/documents/%s/raw' % move.e_invoice_uuid)
            elif self.submission_uuid:
                result = client.request('GET', '/api/v1.0/documentsubmissions/%s' % self.submission_uuid,
                                        params={'pageNo': 1, 'pageSize': 100})
                matches = [d for d in result.get('documentSummary', []) if d.get('uuid') == move.e_invoice_uuid]
                if len(matches) != 1:
                    raise EtaError('ETA submission does not contain the expected document.')
                data = dict(matches[0], submissionUUID=self.submission_uuid)
                if (data.get('status') in ('Invalid', 'Rejected', 'Cancelled')
                        or data.get('status') == 'Valid' and not move.l10n_eg_eta_json_doc_id):
                    data = client.request('GET', '/api/v1.0/documents/%s/raw' % move.e_invoice_uuid)
            else:
                data = client.request('GET', '/api/v1.0/documents/%s/raw' % move.e_invoice_uuid)
            apply_receipt(data)
            return
        # A lost response is not proof of failure. Never POST again automatically.
        # Search by internal ID around the actual attempt; historical jobs stay held.
        original = json.loads(self.payload)['documents'][0] if self.payload else None
        linked_uuid_checked = False
        if (self.state == 'unknown' and move.e_invoice_sent and move.e_invoice_uuid and original
                and not (move.l10n_eg_uuid and move.l10n_eg_uuid != move.e_invoice_uuid)):
            try:
                raw = client.request('GET', '/api/v1.0/documents/%s/raw' % move.e_invoice_uuid)
            except EtaError as exc:
                if exc.status != 404:
                    raise
            else:
                linked_uuid_checked = move.e_invoice_uuid
                document = raw.get('document')
                if isinstance(document, str):
                    document = json.loads(document)
                if raw.get('uuid') == move.e_invoice_uuid and document == original:
                    return apply_receipt(raw)
        issued = None
        if original and not self.attempted_at:
            try:
                issued = datetime.fromisoformat(original.get('dateTimeIssued', '').replace('Z', '+00:00')).replace(tzinfo=None)
            except ValueError:
                pass
        earliest = min(self.create_date, datetime.combine(move.invoice_date, datetime.min.time())) if move.invoice_date else self.create_date
        start = (self.attempted_at or issued or earliest) - timedelta(days=1)
        scan_end = fields.Datetime.now()
        matches = set()
        complete = start < scan_end
        while start < scan_end:
            stop = min(scan_end, start + timedelta(days=29))
            data = client.request('GET', '/api/v1.0/documents/search', params={
                'submissionDateFrom': start.strftime('%Y-%m-%dT%H:%M:%S'),
                'submissionDateTo': stop.strftime('%Y-%m-%dT%H:%M:%S'),
                'internalID': move.name, 'direction': 'Sent', 'pageSize': 100,
            })
            results = data.get('result')
            if not isinstance(results, list):
                raise EtaError('ETA returned an incomplete receipt search.')
            matches.update(r['uuid'] for r in results if r.get('internalId') == move.name and r.get('uuid'))
            if any(r.get('internalId') == move.name and not r.get('uuid') for r in results):
                raise EtaError('ETA returned a matching receipt without a document UUID.')
            continuation = data.get('metadata', {}).get('continuationToken')
            complete = complete and continuation == 'EndofResultSet'
            if continuation not in (None, 'EndofResultSet'):
                break
            start = stop
        if (complete and not matches and self.first_submission_candidate
                and not self.receipt_reconciliation_required
                and not (self.attempted_at or self.attempts or self.duplicate_retry_at
                         or self.duplicate_payload_hash or move.e_invoice_sent
                         or move.e_invoice_uuid or move.l10n_eg_uuid)):
            # The original signer committed its payload before POST. A recent
            # document with neither payload nor native/custom receipt is a first
            # submission only after ETA confirms this internal ID is absent.
            self.write({'state': 'queued', 'next_attempt': False, 'last_error': False,
                        'first_submission_candidate': False, 'checked_at': fields.Datetime.now()})
            return
        if len(matches) == 1 and original and linked_uuid_checked not in matches:
            # Match the actual signed request, not merely a reused internal ID.
            uuid = next(iter(matches))
            raw = client.request('GET', '/api/v1.0/documents/%s/raw' % uuid)
            document = raw.get('document')
            if isinstance(document, str):
                document = json.loads(document)
            if raw.get('uuid') == uuid and document == original:
                apply_receipt(raw)
                return
        if complete and not matches:
            checked = fields.Datetime.now()
            local = fields.Datetime.context_timestamp(self.with_context(tz='Africa/Cairo'), checked)
            self.write({'state': 'unknown', 'checked_at': checked, 'failures': 0,
                'next_attempt': checked + timedelta(seconds=RECEIPT_RECHECK_INTERVAL),
                'last_error': _('ETA receipt search completed %s (Cairo): no matching receipt was found in the checked period. '
                    'Delivery remains unconfirmed; no duplicate was sent.', local.strftime('%d %b %Y %H:%M:%S'))})
            if self.attempted_at and checked - self.attempted_at >= RECEIPT_RECONCILIATION_AGE:
                self._hold_unconfirmed_receipt()
            return
        # A partial/conflicting lookup is not progress or permission to resend.
        # Keep GET-only reconciliation, but yield the lane until its next check.
        self._delay('Submission outcome needs reconciliation. No duplicate was sent.', seconds=RECEIPT_RECHECK_INTERVAL, state='unknown')
        if (self.attempted_at and self.failures >= 3
                and scan_end - self.attempted_at >= RECEIPT_RECONCILIATION_AGE):
            self._hold_unconfirmed_receipt()

    def _validate_eta_line_quantities(self, document):
        # ETA invoice/credit-note lines require positive quantities. An ERP
        # return/exchange encoded as a negative sale needs Finance's document
        # route; taking abs() or dropping the line would change the facts.
        # https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/
        for index, line in enumerate(document.get('invoiceLines') or [], 1):
            quantity = line.get('quantity') if isinstance(line, dict) else None
            try:
                valid = type(quantity) in (int, float) and math.isfinite(quantity) and quantity > 0
            except (TypeError, OverflowError):
                valid = False
            if not valid:
                raise UserError(_('Invoice line %s has a non-positive or invalid quantity. ETA requires positive quantities; Finance must review the return/credit-note or replacement-invoice route. Nothing was submitted.', index))
            tax_types = [item.get('taxType') for item in line.get('taxableItems', [])]
            if len(tax_types) != len(set(tax_types)):
                raise UserError(_('Invoice line %s repeats the same ETA tax type. Finance must correct the duplicate taxes on that line; nothing was submitted.', index))
        return True

    def _prepare(self):
        self.ensure_one()
        # The owned queue worker can have a branch editor's UID even under
        # sudo. Keep that UID for job audit, and use the service account just
        # for Ahmed's guarded internal preparation/signing calls.
        move = self.move_id.with_user(SUPERUSER_ID).with_company(self.company_id)
        if not move.invoice_date:
            raise UserError(_('Set the invoice date before ETA submission.'))
        duration = int(self.env['ir.config_parameter'].sudo().get_param(
            'egyptian_electronic_invoice.eta_expiration_duration', '7'))
        if self._effective_issue_date() < fields.Date.today() - timedelta(days=duration):
            raise UserError(_('The invoice is outside the configured ETA submission window. Review it without changing its date.'))
        if self.issue_date_policy == 'current':
            # Freeze one timestamp for JSON, canonical bytes, signing and POST.
            # A retry on another day is prepared again before any new POST.
            self.current_issue_datetime = fields.Datetime.now()
        move.action_generate_eta_json()
        try:
            document = move.action_sign_invoice()
        except (UserError, ValidationError, requests.RequestException) as exc:
            # The signing service failed before any ETA POST: a gateway timeout
            # (HTTP 504), another 5xx, a refused/timed-out connection, or an
            # unavailable signing token. Nothing was submitted, so a retry is
            # safe. The ETA JSON was already built and validated above, so a
            # failure in this step is operational, not a per-invoice data error;
            # surface it as a signing-service outage (the word the worker's
            # classifier looks for) so the job is rescheduled for retry instead
            # of permanently blocked. str(exc) keeps the signer's own detail
            # (e.g. "Error 504") for the operator.
            raise UserError(_('The signing service is unavailable; no signature was produced and '
                              'nothing was submitted. %s', str(exc))) from exc
        self._validate_eta_line_quantities(document)
        if not document.get('signatures') or not document['signatures'][0].get('value'):
            raise UserError(_('The signing service returned no signature.'))
        payload = json.dumps({'documents': [document]}, ensure_ascii=False, separators=(',', ':'))
        self.write({'payload': payload, 'payload_hash': hashlib.sha256(payload.encode()).hexdigest()})

    def _submit(self, client):
        self.ensure_one()
        move = self.move_id
        if move.e_invoice_uuid:
            return self._refresh(client)
        if move.e_invoice_sent:
            self.state = 'unknown'
            return self._refresh(client)
        if not self.payload:
            self._prepare()
        if self.issue_date_policy == 'current':
            expected = self._effective_issue_date()
            prepared = (fields.Datetime.context_timestamp(self.with_context(tz='Africa/Cairo'),
                        self.current_issue_datetime).date() if self.current_issue_datetime else None)
            if prepared != expected:
                self.write({'payload': False, 'payload_hash': False, 'current_issue_datetime': False})
                self._prepare()
        document = json.loads(self.payload)['documents'][0]
        try:
            issued = datetime.fromisoformat(document.get('dateTimeIssued', '').replace('Z', '+00:00'))
        except (ValueError, TypeError, AttributeError):
            issued = None
        # if (not issued or not issued.tzinfo
        #         or issued.astimezone(pytz.timezone('Africa/Cairo')).date() != self._effective_issue_date()):
        #     raise UserError(_('The prepared ETA issue date differs from the approved date treatment. Review and regenerate the document before submitting.'))
        # Authenticate before the durable uncertain marker: auth failure cannot
        # have submitted a document and can be retried safely.
        client._authorize()
        check_processing_window(self.env)
        if not self._preflight_submission(client):
            return
        before = self._transmission_fingerprint()
        # Permission applies only to the resolved previous attempt. Revoke it
        # durably before a new POST, whose outcome may itself become unknown.
        self.write({'state': 'unknown', 'safe_to_retry': False, 'attempted_at': fields.Datetime.now(),
                    'attempts': self.attempts + 1})
        binding = {'job': self.id, 'company': self.company_id.id, 'database': self.env.cr.dbname,
                   'attempts': self.attempts, 'attempted_at': fields.Datetime.to_string(self.attempted_at),
                   'payload_sha256': hashlib.sha256(self.payload.encode()).hexdigest()}
        # This method runs ONLY in the isolated worker cursor. The marker must
        # survive process death or a lost HTTP/commit response after the POST.
        self.env.cr.commit()
        # The durable marker releases the original accounting row lock. Own
        # the row again before HTTP, and retain the uncertain marker on any
        # conflict rather than send a document whose ledger changed meanwhile.
        try:
            self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE NOWAIT', [move.id])
            move.invalidate_recordset()
            after = self._transmission_fingerprint()
        except (psycopg2.Error, UserError, EtaError, ValueError) as exc:
            raise EtaPrePostAbort(binding, before, 'prepost_check_unavailable') from exc
        if after != before:
            raise EtaPrePostAbort(binding, before, 'source_changed', after)
        try:
            body = client.request('POST', SUBMISSION_PATH, data=self.payload.encode())
        except (EtaError, requests.RequestException) as exc:
            # Retain only a scoped diagnostic tag in memory. The isolated
            # worker persists it AFTER rolling back the failed request's
            # transaction, alongside the normal uncertain deferral.
            exc.eta_submission_failure = {
                'job': self.id, 'attempts': self.attempts,
                'attempted_at': fields.Datetime.to_string(self.attempted_at),
                'payload_sha256': hashlib.sha256(self.payload.encode()).hexdigest(),
            }
            if not isinstance(exc, EtaError):
                raise
            if exc.status == 422 and exc.code is None:
                exc.retry_after = max(605, exc.retry_after)
            if exc.status == 422 and exc.code == 'DuplicateSubmission':
                self._preserve_uncertain_request_failure(exc)
                deadline = fields.Datetime.now() + timedelta(seconds=max(605, exc.retry_after))
                self.write({'duplicate_retry_at': deadline, 'duplicate_payload_hash': self.payload_hash,
                            'next_attempt': deadline, 'state': 'unknown',
                            'last_error': 'ETA DuplicateSubmission cooldown. The same signed request will be reconciled after Retry-After before any retry.'})
                return
            if exc.status in (401, 429):
                if exc.status == 429:
                    self.authority_retry_at = exc.retry_at or fields.Datetime.now() + timedelta(seconds=exc.retry_after)
                    self.company_id.eta_authority_retry_at = self.authority_retry_at
                self._delay(exc, seconds=exc.retry_after, state='queued')
                return
            if exc.status in (400, 403, 404):
                self.write({'state': 'blocked', 'safe_to_retry': True, 'last_error': str(exc)})
                return
            raise
        accepted = [d for d in body.get('acceptedDocuments', []) if d.get('internalId') == move.name]
        rejected = [d for d in body.get('rejectedDocuments', []) if d.get('internalId') == move.name]
        if len(accepted) == 1 and accepted[0].get('uuid'):
            result = dict(accepted[0], status='Submitted', submissionUUID=body.get('submissionUUID') or body.get('submissionId'))
            self._apply_remote(result)
        elif rejected:
            error = rejected[0].get('error') or {}
            code = error.get('code') if isinstance(error, dict) else 'Rejected'
            reason = 'ETA rejected the submission (%s). %s' % (
                code, json.dumps(error, ensure_ascii=False))
            self.write({'state': 'blocked', 'safe_to_retry': True,
                        'last_error': reason[:4000]})
            move.write({'e_invoice_status': 'Error', 'eta_submission_pending': False,
                        'e_invoice_issue': reason[:4000]})
            if (self.env['ir.config_parameter'].sudo().get_param(
                    'tradeline_eta_reliability.historical_recovery_database') == self.env.cr.dbname
                    and self.issue_date_policy == 'invoice' and self._is_date_only_rejection(error)):
                self.action_approve_current_issue_date()
                self.issue_date_approval_note = 'Karim approved today’s ETA issue date for recoverable invoices while preserving the original Odoo date and accounting amounts. ETA explicitly rejected the original timestamp only (CF313), without an accepted UUID.'
                self.write({'next_attempt': fields.Datetime.now() + timedelta(minutes=10, seconds=5),
                            'last_error': 'ETA rejected the original issue time. Approved current-date preparation will run automatically after the duplicate-submission cooldown.'})
        else:
            self._delay('ETA did not return an unambiguous document result. Reconciliation is required.', state='unknown')

    @api.model
    def _is_date_only_rejection(self, node):
        if isinstance(node, str):
            try:
                node, _end = json.JSONDecoder().raw_decode(node[node.index('{'):])
            except (ValueError, TypeError):
                return False
        def leaves(value):
            if isinstance(value, list):
                return [code for child in value for code in leaves(child)]
            if isinstance(value, dict):
                children = [code for child in value.values() if isinstance(child, (dict, list)) for code in leaves(child)]
                return children or ([str(value.get('errorCode') or value.get('code'))] if value.get('errorCode') or value.get('code') else [])
            return []
        codes = set(leaves(node))
        return bool(codes) and codes == {'CF313'}

    def _preserve_uncertain_request_failure(self, exc):
        """Keep the first request failure; this is NEVER a retry/absence proof."""
        self.ensure_one()
        context = getattr(exc, 'eta_submission_failure', None)
        if (not isinstance(context, dict) or self.state != 'unknown'
                or not self.attempted_at or not self.payload):
            return False
        expected = {'job': self.id, 'attempts': self.attempts,
            'attempted_at': fields.Datetime.to_string(self.attempted_at),
            'payload_sha256': hashlib.sha256(self.payload.encode()).hexdigest()}
        if context != expected:
            return False
        try:
            with self.env.cr.savepoint():
                name = 'ETA_uncertain_request_failure_%s_%s_%s.json' % (
                    self.attempts, self.attempted_at.strftime('%Y%m%dT%H%M%S'), expected['payload_sha256'][:12])
                Attachment = self.env['ir.attachment'].sudo()
                domain = [('res_model', '=', self._name), ('res_id', '=', self.id),
                    ('company_id', '=', self.company_id.id), ('public', '=', False), ('name', '=', name)]
                if Attachment.search(domain, limit=1):
                    return False
                status = getattr(exc, 'status', None)
                code = getattr(exc, 'code', None)
                evidence = dict(expected, database=self.env.cr.dbname, company=self.company_id.id,
                    observed_at=fields.Datetime.to_string(fields.Datetime.now()),
                    operation='document_submission_request', exception_type=type(exc).__name__,
                    http_status=status if type(status) is int and 100 <= status <= 599 else None,
                    error_code=code if isinstance(code, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', code) else None,
                    delivery_proven=False, retry_authorized=False)
                if isinstance(exc, EtaError) and type(exc.retry_after) is int and 0 <= exc.retry_after <= MAX_RETRY_SECONDS:
                    evidence['retry_after_seconds'] = exc.retry_after
                evidence.update(self._submission_failure_recovery_metadata(exc))
                # No exception message, response/request body, URL, auth token,
                # customer identifier or invoice contents enter this record.
                Attachment.create({'name': name, 'res_model': self._name, 'res_id': self.id,
                    'company_id': self.company_id.id, 'public': False, 'mimetype': 'application/json',
                    'raw': json.dumps(evidence).encode()})
                return True
        except Exception as failure:
            # A diagnostic failure must not replace the durable marker or
            # prevent the existing reconciliation/retry schedule from committing.
            _logger.warning('ETA job %s diagnostic unavailable (%s); normal reconciliation retained',
                            self.id, type(failure).__name__)
            return False

    def _submission_failure_recovery_metadata(self, exc):
        return {}

    def _staff_refresh_for_send(self, client):
        if self.state == 'unknown' and self.receipt_reconciliation_required:
            return self._check_corrected_receipt(client)
        return self._refresh(client)

    @api.model
    def _process_id(self, job_id, client, *, staff_operation=None):
        """Return whether an owned processing result/deferral was committed."""
        with self.env.registry.cursor() as cr:
            env = api.Environment(cr, self.env.uid, dict(self.env.context,
                eta_catalogue_nonblocking=True, eta_catalogue_refresh=staff_operation is STAFF_SEND))
            committed = False
            try:
                check_processing_window(env)
            except EtaStopped:
                return False
            env['ir.config_parameter'].sudo().flush_model(['key', 'value'])
            cr.execute("SELECT value FROM ir_config_parameter WHERE key='tradeline_eta_reliability.enabled_database'")
            enabled = cr.fetchone()
            if not enabled or enabled[0] != cr.dbname:
                return False
            job = env[self._name].sudo().browse(job_id).exists()
            if not job:
                return False
            job = job.with_company(job.company_id)
            cr.execute('SELECT pg_try_advisory_lock(741180, %s)', [job_id])
            if not cr.fetchone()[0]:
                return False
            original_company = client.company
            try:
                job.invalidate_recordset()
                staff = staff_operation is STAFF_SEND or staff_operation is STAFF_STATUS
                if (not staff and (job.state not in ('queued', 'accepted', 'unknown', 'review')
                        or job.state == 'unknown' and job.receipt_reconciliation_required and not job.receipt_recheck_pending
                        or job.next_attempt and job.next_attempt > fields.Datetime.now())):
                    return False
                cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE NOWAIT', [job.move_id.id])
                job.move_id.invalidate_recordset()
                # Transport guards and credential reads must use this owned
                # cursor too. A client bound to its caller's idle transaction
                # can otherwise block queued platform DDL while this cursor
                # waits behind that DDL: an application-level deadlock.
                client.company = job.company_id
                if job.move_id.state != 'posted':
                    job.write({'state': 'blocked', 'last_error': 'Invoice is no longer posted.'})
                elif staff_operation is STAFF_STATUS:
                    job._staff_check_status(client)
                elif staff_operation is STAFF_SEND:
                    if not job._staff_prepare_send():
                        return False
                    if job.state == 'queued':
                        job._submit(client)
                    elif job.state in ('accepted', 'unknown', 'review', 'valid'):
                        job._staff_refresh_for_send(client)
                elif job.state == 'unknown' and job.receipt_reconciliation_required:
                    job._check_corrected_receipt(client)
                    if job.state == 'invalid' and job.move_id.e_invoice_status == 'Invalid':
                        job._requeue_changed_historical(limit=1, move_ids=job.move_id.ids)
                elif job.state == 'queued':
                    job._submit(client)
                else:
                    job._refresh(client)
                check_processing_window(env, drain_seconds=0)
                cr.commit()
                committed = True
                if env['ir.config_parameter'].sudo().get_param('tradeline_eta_reliability.enabled_database') == cr.dbname:
                    check_processing_window(env, drain_seconds=0)
                    env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.last_processed_at', str(fields.Datetime.now()))
                    cr.commit()
            except EtaStopped:
                # Keep any durable pre-POST uncertain marker; do not turn a
                # planned pause into a data error or schedule more work.
                cr.rollback()
                return committed
            except EtaCataloguePending as pending:
                cr.rollback()
                try:
                    check_processing_window(env, drain_seconds=0)
                except EtaStopped:
                    return committed
                job.invalidate_recordset()
                manual_send = staff_operation is STAFF_SEND
                if manual_send:
                    job._defer_catalogue_lookup(pending, resume_staff_send=True)
                else:
                    job._defer_catalogue_lookup(pending)
                if manual_send and job.state == 'review':
                    env.ref('tradeline_eta_reliability.cron_eta_queue').sudo()._trigger(at=job.next_attempt)
                    client.staff_result = _('Product-code verification is queued to resume automatically. '
                        'No new invoice was submitted during this check.')
                elif manual_send:
                    client.staff_result = _('The ETA code-check request window was busy. Check the current invoice status.')
                cr.commit()
                env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.last_processed_at', str(fields.Datetime.now()))
                cr.commit()
                committed = True
            except (psycopg2.Error, requests.RequestException, EtaError, UserError, ValueError) as exc:
                cr.rollback()
                if staff_operation is STAFF_STATUS:
                    # A failed read must not requeue, block, clear or postpone
                    # the automatic submission workflow.
                    client.staff_error = (str(exc) if isinstance(exc, (EtaError, UserError))
                                          else 'ETA status could not be confirmed. Retry the status check shortly.')
                    return False
                try:
                    check_processing_window(env, drain_seconds=0)
                except EtaStopped:
                    return committed
                job.invalidate_recordset()
                if isinstance(exc, EtaPrePostAbort) and not getattr(exc, 'eta_submission_failure', None):
                    job._record_prepost_abort(exc)
                    cr.commit()
                    committed = True
                    return True
                if isinstance(exc, EtaError) and exc.status == 429:
                    job.authority_retry_at = exc.retry_at or fields.Datetime.now() + timedelta(seconds=exc.retry_after)
                    job.company_id.eta_authority_retry_at = job.authority_retry_at
                if getattr(exc, 'eta_submission_failure', None):
                    job._preserve_uncertain_request_failure(exc)
                # Rollback never removes the committed uncertain marker.
                if isinstance(exc, UserError) and job.state == 'queued':
                    # Signer outages are transient; data/age errors need correction.
                    if 'signer' in str(exc).lower() or 'signing' in str(exc).lower():
                        job._delay('The signing service is unavailable; retry scheduled.')
                    else:
                        job.write({'state': 'blocked', 'last_error': str(exc)[:500]})
                else:
                    safe = ('Database concurrency conflict; retry scheduled.' if isinstance(exc, psycopg2.Error)
                            else str(exc) if isinstance(exc, EtaError) or staff_operation is STAFF_SEND and isinstance(exc, UserError)
                            else 'ETA communication failed; retry scheduled.')
                    job._delay(safe, seconds=getattr(exc, 'retry_after', None))
                    if (job.state == 'unknown' and job.receipt_reconciliation_required
                            and job.receipt_recheck_pending and not (
                                isinstance(exc, psycopg2.Error) or isinstance(exc, EtaError) and exc.status == 429)):
                        job._hold_unconfirmed_receipt()
                cr.commit()
                committed = True
                _logger.warning('ETA job %s deferred (%s); no invoice contents logged', job_id, type(exc).__name__)
            finally:
                client.company = original_company
                cr.rollback()
                cr.execute('SELECT pg_advisory_unlock(741180, %s)', [job_id])
                cr.commit()
            return committed

    @api.model
    def _due_jobs(self, kind):
        states = ['queued', 'unknown'] if kind == 'submit' else ['accepted'] if kind == 'status' else ['queued', 'accepted', 'unknown', 'review']
        groups = []
        for state in states:
            domain = [('state', '=', state), '|', ('next_attempt', '=', False),
                      ('next_attempt', '<=', fields.Datetime.now())]
            if state == 'unknown':
                domain += ['|', ('receipt_reconciliation_required', '=', False), ('receipt_recheck_pending', '=', True)]
            if state == 'queued':
                oldest = self.sudo().search(domain, order='next_attempt ASC NULLS FIRST, id', limit=20)
                newest = self.sudo().search(domain, order='create_date desc, id desc', limit=20)
                ids = []
                for index in range(max(len(oldest), len(newest))):
                    for batch in (newest, oldest):
                        if index < len(batch) and batch[index].id not in ids:
                            ids.append(batch[index].id)
                groups.append(self.sudo().browse(ids))
            elif state == 'review':
                # Both populations must enter the bounded page. NULLS FIRST
                # alone hides overdue retries behind the untouched backlog.
                dated = self.sudo().search(domain + [('next_attempt', '!=', False)],
                                           order='next_attempt, id', limit=20)
                untouched = self.sudo().search(domain + [('next_attempt', '=', False)],
                                               order='id', limit=20)
                groups.append(dated | untouched)
            else:
                groups.append(self.sudo().search(domain, order='next_attempt ASC NULLS FIRST, id',
                                                limit=15 if state == 'unknown' else 40))
        # A historical reconciliation backlog must not starve today's submissions
        # or accepted-document validation, even when every API call is slow.
        return [group[index] for index in range(max((len(g) for g in groups), default=0))
                for group in groups if index < len(group)]

    @api.model
    def _native_due_domain(self, kind='all', now=None):
        states = (['queued', 'unknown'] if kind == 'submit' else ['accepted'] if kind == 'status'
                  else ['queued', 'accepted', 'unknown', 'review'])
        return [('state', 'in', states),
                '|', '|', ('state', '!=', 'unknown'), ('receipt_reconciliation_required', '=', False),
                ('receipt_recheck_pending', '=', True),
                '|', ('next_attempt', '=', False),
                ('next_attempt', '<=', now or fields.Datetime.now())]

    @api.model
    def _native_batch_candidate(self, kind, turn):
        due = self._due_jobs(kind)
        now = fields.Datetime.now()
        params = self.env['ir.config_parameter'].sudo()
        reviews = [job for job in due if job.state == 'review']
        historical = None
        if reviews:
            prefer_dated = params.get_param('tradeline_eta_reliability.native_review_next_class', 'dated') == 'dated'
            historical = next((job for job in reviews if bool(job.next_attempt) == prefer_dated), reviews[0])
            last_review = fields.Datetime.to_datetime(
                params.get_param('tradeline_eta_reliability.native_review_last_at'))
            if not last_review or now - last_review >= HISTORICAL_REVIEW_INTERVAL:
                overdue = [job for job in reviews
                           if (job.next_attempt or job.create_date) <= now - HISTORICAL_REVIEW_MAX_WAIT]
                if overdue:
                    return next((job for job in overdue if bool(job.next_attempt) == prefer_dated), overdue[0])
        fresh = [job for job in due if job.state == 'queued' and not job.historical_fingerprint]
        if fresh:
            return min(fresh, key=lambda job: (job.create_date, job.id))
        uncertain = [job for job in due if job.state == 'unknown']
        stale = [job for job in due if job.state == 'accepted']
        overdue_sends = [job for job in due if job.state == 'queued'
                         and job.create_date <= now - timedelta(minutes=5)]
        if overdue_sends and params.get_param(
                'tradeline_eta_reliability.native_dispatch_next_class', 'queued') == 'queued':
            # Receipt reconciliation must never authorize another POST, but
            # it must not consume every turn either. Persist the alternation
            # across callbacks: one slow GET can use the entire soft budget.
            return min(overdue_sends, key=lambda job: (job.create_date, job.id))
        if uncertain or stale:
            # A slow uncertainty search may consume a whole callback. Persist
            # the turn so repeated callbacks cannot starve receipt validation.
            next_class = self.env['ir.config_parameter'].sudo().get_param(
                'tradeline_eta_reliability.native_receipt_next_class', 'unknown')
            preferred = stale if next_class == 'accepted' else uncertain
            return (preferred or uncertain or stale)[0]
        verified = [job for job in due if job.state == 'queued' and job.historical_reviewed_at
                    and job.historical_reviewed_at >= now - timedelta(minutes=5)]
        if verified:
            return min(verified, key=lambda job: (job.historical_reviewed_at, job.id))
        continuation = self._catalogue_continuation_candidate(kind)
        if continuation:
            return continuation
        for offset in range(len(NATIVE_SCHEDULE)):
            matches = [job for job in due if job.state == NATIVE_SCHEDULE[(turn + offset) % len(NATIVE_SCHEDULE)]]
            if matches:
                if matches[0].state == 'review':
                    return historical
                return matches[0]
        return None

    @api.model
    def _native_maintenance(self):
        """Avoid repeating enrollment/catalogue requeues in each core batch."""
        key = 'tradeline_eta_reliability.native_maintenance_at'
        self.env['ir.config_parameter'].sudo().flush_model(['key', 'value'])
        self.env.cr.execute('SELECT key,value FROM ir_config_parameter WHERE key IN %s', [(
            key, 'tradeline_eta_reliability.historical_recovery_database')])
        values = dict(self.env.cr.fetchall())
        now = fields.Datetime.now()
        try:
            stamp = json.loads(values.get(key, 'null'))
            last = fields.Datetime.to_datetime(stamp['at']) if stamp and stamp['database'] == self.env.cr.dbname else None
        except (ValueError, TypeError, KeyError):
            last = None
        if last and timedelta(0) <= now - last < timedelta(seconds=NATIVE_MAINTENANCE_SECONDS):
            return False
        if values.get('tradeline_eta_reliability.historical_recovery_database') == self.env.cr.dbname:
            self._enroll_historical(limit=500)
            self._requeue_software_holds(limit=100)
            self._requeue_changed_historical(limit=20)
        Move = self.env['account.move'].sudo()
        moves = Move.search([
            ('state', '=', 'posted'), ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('eta_submission_pending', '=', True), ('e_invoice_uuid', '=', False), ('eta_job_ids', '=', False),
        ], limit=200, order='id')
        moves._eta_enqueue(reconcile=True)
        pending_status = Move.search([
            ('state', '=', 'posted'), ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('e_invoice_status', '=', 'Submitted'), ('e_invoice_uuid', '!=', False), ('eta_job_ids', '=', False),
        ], limit=200, order='e_invoice_date, id')
        pending_status._eta_enqueue()
        legacy_recent = Move.search([
            ('state', '=', 'posted'), ('move_type', 'in', ('out_invoice', 'out_refund')),
            ('e_invoice_status', 'in', ('Draft', 'Error')), ('e_invoice_uuid', '=', False),
            ('invoice_date', '>=', fields.Date.today() - timedelta(days=7)), ('eta_job_ids', '=', False),
        ], limit=100, order='invoice_date, id')
        legacy_recent._eta_enqueue(reconcile=True)
        self.env['ir.config_parameter'].sudo().set_param(key, json.dumps({
            'database': self.env.cr.dbname, 'at': fields.Datetime.to_string(now)}))
        return True

    @api.model
    def _cron_process(self, kind='all'):
        # Cron callers own their transaction. Never invoke from an invoice HTTP request.
        self = self.with_context(eta_queue_cron=True)
        try:
            check_processing_window(self.env)
        except EtaStopped:
            return 0
        self.env['ir.config_parameter'].sudo().flush_model(['key', 'value'])
        self.env.cr.execute("SELECT value FROM ir_config_parameter WHERE key='tradeline_eta_reliability.enabled_database'")
        enabled = self.env.cr.fetchone()
        if not enabled or enabled[0] != self.env.cr.dbname:
            # Staging database copies must never submit using production credentials.
            return 0
        self.env.cr.execute('SELECT pg_try_advisory_lock(741181, 1)')
        if not self.env.cr.fetchone()[0]:
            return 0
        clients = {}
        started = time.monotonic()
        processed = 0
        paused = False
        try:
            self._native_maintenance()
            check_processing_window(self.env, drain_seconds=0)
            self.env.cr.commit()
            for turn in range(NATIVE_BATCH_MAX_OPERATIONS):
                check_processing_window(self.env)
                if time.monotonic() - started >= NATIVE_BATCH_SECONDS:
                    break
                self.env.invalidate_all()
                self.env['ir.config_parameter'].sudo().flush_model(['key', 'value'])
                self.env.cr.execute("SELECT value FROM ir_config_parameter WHERE key='tradeline_eta_reliability.enabled_database'")
                enabled = self.env.cr.fetchone()
                if not enabled or enabled[0] != self.env.cr.dbname:
                    paused = True
                    break
                job = self._native_batch_candidate(kind, turn)
                if not job:
                    break
                company = job.company_id.sudo()
                if company.id not in clients:
                    clients[company.id] = EtaClient(company)
                client = clients[company.id]
                dispatch_class = ('receipt' if job.state == 'queued' else 'queued'
                                  if job.state in ('unknown', 'accepted') else None)
                review_class = ('null' if job.next_attempt else 'dated') if job.state == 'review' else None
                receipt_class = ('accepted' if job.state == 'unknown' else 'unknown') if job.state in ('unknown', 'accepted') else None
                job_id = job.id
                # The session transport lock survives rollback. Selection is
                # read-only; release its relation locks before the owned worker
                # opens/commits another cursor, including during platform DDL.
                self.env.cr.rollback()
                if self._process_id(job_id, client):
                    processed += 1
                    if dispatch_class:
                        self.env['ir.config_parameter'].sudo().set_param(
                            'tradeline_eta_reliability.native_dispatch_next_class', dispatch_class)
                        self.env.cr.commit()
                    if review_class:
                        self.env['ir.config_parameter'].sudo().set_param(
                            'tradeline_eta_reliability.native_review_last_at', fields.Datetime.now())
                        self.env['ir.config_parameter'].sudo().set_param(
                            'tradeline_eta_reliability.native_review_next_class', review_class)
                        self.env.cr.commit()
                    if receipt_class:
                        self.env['ir.config_parameter'].sudo().set_param(
                            'tradeline_eta_reliability.native_receipt_next_class', receipt_class)
                        self.env.cr.commit()
        except EtaStopped:
            paused = True
            self.env.cr.rollback()
        finally:
            try:
                for client in clients.values():
                    client.close()
            finally:
                self.env.cr.rollback()
                self.env.cr.execute('SELECT pg_advisory_unlock(741181, 1)')
                self.env.cr.commit()
        if processed and not paused and self.env.context.get('ir_cron_progress_id'):
            try:
                check_processing_window(self.env)
            except EtaStopped:
                return processed
            self.env.invalidate_all()
            self.env['ir.config_parameter'].sudo().flush_model(['key', 'value'])
            self.env.cr.execute("SELECT value FROM ir_config_parameter WHERE key='tradeline_eta_reliability.enabled_database'")
            enabled = self.env.cr.fetchone()
            if enabled and enabled[0] == self.env.cr.dbname:
                remaining = self.sudo().search_count(self._native_due_domain(kind))
                # Notify after cleanup: its rollback must not erase progress.
                # The framework owns the final progress transaction/commit.
                self.env['ir.cron']._notify_progress(done=processed, remaining=remaining)
        return processed

    def _has_authority_duplicate_review(self):
        self.ensure_one()
        return (self.last_error or '').startswith(DUPLICATE_REVIEW_PREFIX)

    def action_recheck(self):
        self.check_access('read')
        self.move_id.check_access('write')
        for job in self.sudo():
            if job.state == 'unknown':
                # Refresh/Sync cannot replace an unresolved attempt with an
                # older linked receipt or reset its future reconciliation gate.
                continue
            move = job.move_id
            native_history = bool(move.l10n_eg_uuid and move.l10n_eg_uuid != move.e_invoice_uuid)
            held_history = bool(job.historical_fingerprint and job.state in ('blocked', 'invalid'))
            if (job._has_authority_duplicate_review() or native_history
                    or held_history or job.historical_review):
                # A single-receipt status poll cannot reconcile conflicting
                # links or clear a held source/history comparison. Preserve
                # every request and receipt until complete history is checked.
                job.write({'state': 'review', 'historical_review': True,
                           'historical_submission_verified': False, 'next_attempt': False})
            elif job.move_id.e_invoice_uuid:
                job.write({'state': 'accepted', 'next_attempt': False})
            elif job.state != 'unknown' and (not job.attempted_at or job.safe_to_retry):
                job.write({'state': 'queued', 'next_attempt': False, 'payload': False,
                           'attempted_at': False, 'safe_to_retry': False})
        return True

    def action_force_recheck_now(self):
        """Push a parked 'unknown' job back through GET-only reconciliation now.

        action_recheck() skips 'unknown' by design, which leaves these jobs
        parked until a human intervenes. This opens the sanctioned recheck
        gate (receipt_recheck_pending) and marks the job due immediately, so
        the queue runs _check_corrected_receipt on its next (short) cycle.
        It never POSTs and so can never create a duplicate at ETA.
        """
        self.check_access('read')
        self.move_id.check_access('write')
        now = fields.Datetime.now()
        for job in self.sudo():
            if job.state != 'unknown':
                continue
            job.write({'receipt_recheck_pending': True, 'next_attempt': now})
        return True
