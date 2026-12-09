"""Recover proven pre-POST stops, never an unproven network outcome."""
import hashlib
import json
from datetime import timedelta

import requests

from odoo import SUPERUSER_ID, api, fields, models, _
from odoo.exceptions import AccessError, UserError
from odoo.tools import html2plaintext

from .attachment_content import attachment_bytes
from .client import EtaError, EtaPrePostAbort
from .historical_recovery import fiscal, fiscal_equal
from .processing_window import check_processing_window
from .staff_workflow import StatusClient

PROOF_NAME = 'ETA_prepost_abort_proof.json'
RECOVERY_PREFIX = 'ETA_prepost_recovered_'
LEGACY_ABORT = 'Posted accounting changed before ETA transmission; reconcile the retained request.'
RECOVERY_LIMIT = 3
_PREPOST_EVIDENCE = object()  # An RPC context cannot manufacture this capability.


class EtaPrePostRecovery(models.Model):
    _inherit = 'tradeline.eta.job'

    def _prepost_binding(self):
        self.ensure_one()
        return {'database': self.env.cr.dbname, 'company': self.company_id.id, 'job': self.id,
                'attempts': self.attempts, 'attempted_at': fields.Datetime.to_string(self.attempted_at),
                'payload_sha256': hashlib.sha256((self.payload or '').encode()).hexdigest()}

    def _prepost_original(self):
        self.ensure_one()
        move = self.move_id
        if (self.state != 'unknown' or not self.attempted_at or not self.attempts
                or not self.payload or not self.payload_hash or self.submission_uuid
                or self.duplicate_retry_at or self.duplicate_payload_hash
                or move.state != 'posted' or move.e_invoice_sent or move.e_invoice_uuid or move.l10n_eg_uuid
                or move.l10n_eg_eta_json_doc_id
                or hashlib.sha256(self.payload.encode()).hexdigest() != self.payload_hash):
            raise UserError(_('The retained attempt is not an eligible pre-send abort. Its receipt hold is preserved.'))
        try:
            documents = json.loads(self.payload)['documents']
            if len(documents) != 1:
                raise ValueError()
            original = documents[0]
            self._assert_eta_document_issuer(original)
            if not original.get('signatures'):
                raise ValueError()
        except (ValueError, TypeError, KeyError, IndexError):
            raise UserError(_('The original signed request cannot be verified. Nothing was requeued.'))
        return original

    def _prepost_recovery_count(self):
        return self.env['ir.attachment'].sudo().search_count([
            ('res_model', '=', self._name), ('res_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('public', '=', False), ('name', '=like', RECOVERY_PREFIX + '%')], limit=RECOVERY_LIMIT)

    def _prepost_proof(self):
        self.ensure_one()
        try:
            self._prepost_original()
        except UserError:
            return None
        binding = self._prepost_binding()
        records = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', self._name), ('res_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('public', '=', False), ('name', '=', PROOF_NAME)], order='id desc', limit=10)
        for record in records:
            try:
                data = json.loads(attachment_bytes(record))
                if (type(data.get('version')) is int and data['version'] == 1
                        and type(data.get('approved_by')) is int
                        and self.env['res.users'].sudo().browse(data['approved_by']).exists()
                        and data.get('phase') == 'before_document_post'
                        and data.get('origin') in ('worker_guard', 'approved_legacy_history')
                        and all(data.get(key) == value for key, value in binding.items())):
                    return dict(data, attachment_id=record.id)
            except (ValueError, TypeError):
                continue
        return None

    def _store_prepost_proof(self, values):
        data = dict(values, version=1, phase='before_document_post',
                    recorded_at=fields.Datetime.to_string(fields.Datetime.now()))
        return self.env['ir.attachment'].sudo().with_context(_eta_prepost_evidence=_PREPOST_EVIDENCE).create({
            'name': PROOF_NAME, 'res_model': self._name, 'res_id': self.id,
            'company_id': self.company_id.id, 'public': False, 'mimetype': 'application/json',
            'raw': json.dumps(data).encode()})

    def _record_prepost_abort(self, exc):
        self.ensure_one()
        if not isinstance(exc, EtaPrePostAbort) or getattr(exc, 'eta_submission_failure', None):
            raise AccessError(_('Only the isolated worker can record a pre-send stop.'))
        self._prepost_original()
        binding = self._prepost_binding()
        if any(exc.prepost_abort.get(key) != value for key, value in binding.items()):
            raise UserError(_('The pre-send stop does not match the retained attempt.'))
        self._store_prepost_proof(dict(exc.prepost_abort, origin='worker_guard', approved_by=self.env.uid))
        if self._prepost_recovery_count() >= RECOVERY_LIMIT:
            self._hold_unconfirmed_receipt()
            self.last_error = _('Repeated pre-send source conflicts need Finance/IT review. No document POST began.')
            return
        deadline = max(filter(None, (fields.Datetime.now() + timedelta(seconds=60), self.next_attempt,
            self.authority_retry_at, self.company_id.eta_authority_retry_at)))
        self.write({'receipt_reconciliation_required': True, 'receipt_recheck_pending': True,
                    'next_attempt': deadline, 'safe_to_retry': False,
                    'correction_priority_at': fields.Datetime.now(),
                    'last_error': _('Pre-send safety stop: no document POST began. '
                                    'Automatic receipt and source verification is queued before retrying.')})

    @api.model
    def _prepost_verification_candidate(self, kind):
        if kind == 'status':
            return self.browse()
        now = fields.Datetime.now()
        candidates = self.sudo().search(self._native_due_domain(kind, now) + [
            ('state', '=', 'unknown'), ('receipt_reconciliation_required', '=', True),
            ('receipt_recheck_pending', '=', True), ('correction_priority_at', '!=', False),
            '|', ('authority_retry_at', '=', False), ('authority_retry_at', '<=', now),
            '|', ('company_id.eta_authority_retry_at', '=', False),
                 ('company_id.eta_authority_retry_at', '<=', now),
        ], order='correction_priority_at,id', limit=20)
        return next((job for job in candidates if job._prepost_proof()), self.browse())

    def _legacy_prepost_note(self):
        self.ensure_one()
        self._prepost_original()
        if self.attempts != 1:
            raise UserError(_('Legacy recovery requires exactly one retained attempt; review earlier transmissions separately.'))
        Attachment = self.env['ir.attachment'].sudo()
        if Attachment.search_count([('res_model', '=', self._name), ('res_id', '=', self.id),
                ('name', '=like', 'ETA_uncertain_request_failure_%')], limit=1):
            raise UserError(_('A document-POST failure diagnostic exists. This is not a proven pre-send-only stop.'))
        authors = self.env['res.users'].sudo().browse([SUPERUSER_ID, self.env.ref('base.user_admin').id]).partner_id.ids
        domain = [('model', '=', 'account.move'), ('res_id', '=', self.move_id.id),
            ('subtype_id', '=', self.env.ref('tradeline_eta_reliability.mt_eta_history').id),
            ('author_id', 'in', authors), ('date', '>=', self.attempted_at),
            ('date', '<=', self.attempted_at + timedelta(seconds=120))]
        notes = self.env['mail.message'].sudo().search(domain + [('body', 'ilike', LEGACY_ABORT)],
                                                      order='id', limit=2)
        notes = notes.filtered(lambda note: 'Recorded message: ' + LEGACY_ABORT
                               in html2plaintext(note.body).splitlines())
        starts = self.env['mail.message'].sudo().search(domain + [('body', 'ilike', 'Attempt 1 started.')],
                                                       order='id', limit=2)
        if len(notes) != 1 or len(starts) != 1 or starts.id >= notes.id:
            raise UserError(_('No unambiguous worker-authored pre-send-abort history matches this exact attempt.'))
        return notes

    def action_recover_prepost_aborts(self):
        """Explicit, access-checked opt-in for selected old pre-send stops."""
        self.check_access('read')
        self.env['res.users']._eta_check_workspace_access()
        if not (self.env.is_superuser() or self.env.user.has_group('base.group_system')):
            raise AccessError(_('An administrator must approve legacy pre-send recovery.'))
        results = []
        for record in self:
            record.move_id._eta_staff_access()
            job = record.sudo().with_company(record.company_id)
            with self.env.cr.savepoint():
                try:
                    check_processing_window(job.env)
                    if not job._immediate_dispatch_enabled():
                        raise UserError(_('The reliable ETA queue is not enabled for this database. Nothing was requeued.'))
                    self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741180,%s)', [job.id])
                    if not self.env.cr.fetchone()[0]:
                        raise UserError(_('This invoice is already being processed.'))
                    self.env.cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE NOWAIT', [job.move_id.id])
                    job.invalidate_recordset()
                    original = job._prepost_original()
                    proof = job._prepost_proof()
                    if not proof:
                        note = job._legacy_prepost_note()
                        job._store_prepost_proof(dict(job._prepost_binding(),
                            origin='approved_legacy_history', approved_by=self.env.uid, history_message_id=note.id))
                    current = job._submission_source()
                    if not fiscal_equal(fiscal(original), fiscal(current)):
                        raise UserError(_('Current fiscal source differs from the retained request. Finance must reconcile it first.'))
                    deadline = max(filter(None, (fields.Datetime.now(), job.next_attempt,
                        job.authority_retry_at, job.company_id.eta_authority_retry_at)))
                    job.write({'receipt_reconciliation_required': True, 'receipt_recheck_pending': True,
                               'next_attempt': deadline, 'correction_priority_at': fields.Datetime.now(),
                               'last_error': _('Verified pre-send-abort recovery requested. '
                                               'Fresh complete ETA receipt checks must finish before any retry.')})
                    self.env.ref('tradeline_eta_reliability.cron_eta_queue').sudo()._trigger(at=deadline)
                    results.append({'invoice': job.move_id.name, 'queued_for_verification': True})
                except UserError as exc:
                    # No failed candidate may leave an opt-in proof behind.
                    raise UserError(_('%(invoice)s: %(reason)s', invoice=record.move_id.name, reason=str(exc))) from exc
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Pre-send recovery requested'), 'type': 'info', 'sticky': True,
                           'message': _('Selected invoices are queued for receipt verification, not immediate resubmission.'),
                           'results': results, 'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}

    def _check_corrected_receipt(self, client):
        proof = self._prepost_proof()
        if not proof:
            return super()._check_corrected_receipt(client)
        keep = {key: self[key] for key in ('next_attempt', 'receipt_recheck_pending', 'correction_priority_at')}
        try:
            result = super()._check_corrected_receipt(client)
        except (EtaError, requests.RequestException) as exc:
            if isinstance(client, StatusClient) or isinstance(exc, EtaError) and exc.status == 429:
                raise
            self._delay('Pre-send receipt verification could not be completed; automatic GET-only retry is scheduled.',
                        seconds=getattr(exc, 'retry_after', None), state='unknown')
            self.write({'receipt_reconciliation_required': True, 'receipt_recheck_pending': True,
                        'correction_priority_at': keep['correction_priority_at'] or fields.Datetime.now()})
            return
        if self.state != 'unknown':
            return result
        if isinstance(client, StatusClient):
            # A status click may observe, not opt in, cancel, or expedite recovery.
            self.write(keep)
            return result
        if self._prepost_recovery_count() >= RECOVERY_LIMIT:
            self._hold_unconfirmed_receipt()
            self.last_error = _('Pre-send recovery limit reached. Finance/IT must review the source conflict.')
            return result
        try:
            original = self._prepost_original()
            self._assert_eta_number_unique()
            history = self._history_snapshot()
            if not history:
                raise EtaError('Complete taxpayer-scoped authority history is not ready for pre-send recovery.')
            receipts = self._history_candidates(client, history)
            current = self._submission_source()
            if receipts or not fiscal_equal(fiscal(original), fiscal(current)):
                self._hold_unconfirmed_receipt()
                self.last_error = _('Pre-send recovery is held: an ETA receipt exists or current fiscal source differs. '
                                    'Reconcile the original evidence before considering a new submission.')
                return result
            financial = self._historical_financial_fingerprint()
            if self.historical_fingerprint and financial != self.historical_fingerprint:
                self._hold_unconfirmed_receipt()
                self.last_error = _('Posted accounting changed after enrollment. Finance must review it; nothing was resubmitted.')
                return result
            self._historical_archive(history, receipts,
                'Resolve a proven pre-document-POST abort after exact request/source matching and fresh complete ETA absence; '
                'retain original signed bytes and attempt marker in this archive.')
            self.env['ir.attachment'].sudo().with_context(_eta_prepost_evidence=_PREPOST_EVIDENCE).create({
                'name': RECOVERY_PREFIX + '%s_%s.json' % (self.attempts, self.payload_hash[:12]),
                'res_model': self._name, 'res_id': self.id, 'company_id': self.company_id.id,
                'public': False, 'mimetype': 'application/json',
                'raw': json.dumps(dict(self._prepost_binding(), proof_attachment=proof['attachment_id'],
                    recovered_at=fields.Datetime.to_string(fields.Datetime.now()))).encode()})
            self.write({'state': 'queued', 'safe_to_retry': True, 'historical_review': False,
                'historical_fingerprint': financial, 'historical_submission_verified': True,
                'historical_reviewed_at': fields.Datetime.now(), 'authority_receipt_hash': self._receipt_set_hash([]),
                'receipt_reconciliation_required': False, 'receipt_recheck_pending': False,
                'first_submission_candidate': False, 'last_error': False})
            # Standard approval archives the resolved old marker, retains the
            # attempt count, and regenerates/signs only in the ordinary worker.
            self.with_user(proof['approved_by']).sudo().action_approve_current_issue_date()
            deadline = max(filter(None, (fields.Datetime.now(), keep['next_attempt'],
                self.authority_retry_at, self.company_id.eta_authority_retry_at)))
            self.write({'next_attempt': deadline, 'correction_priority_at': fields.Datetime.now()})
            self.env.ref('tradeline_eta_reliability.cron_eta_queue').sudo()._trigger(at=deadline)
        except (EtaError, requests.RequestException) as exc:
            if isinstance(exc, EtaError) and exc.status == 429:
                raise
            self._delay('Pre-send receipt verification could not be completed; automatic GET-only retry is scheduled.',
                        seconds=getattr(exc, 'retry_after', None), state='unknown')
            self.write({'receipt_reconciliation_required': True, 'receipt_recheck_pending': True,
                        'correction_priority_at': keep['correction_priority_at'] or fields.Datetime.now()})
        return result

    def action_recover_approved_date_holds(self):
        """Recheck explicit date-only refusals with an existing date approval."""
        self.check_access('read')
        self.env['res.users']._eta_check_workspace_access()
        for record in self:
            record.move_id._eta_staff_access()
            job = record.sudo().with_company(record.company_id)
            check_processing_window(job.env)
            if not job._immediate_dispatch_enabled():
                raise UserError(_('The reliable ETA queue is not enabled for this database. Nothing was requeued.'))
            self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741180,%s)', [job.id])
            if not self.env.cr.fetchone()[0]:
                raise UserError(_('This invoice is already being processed.'))
            job.invalidate_recordset()
            move = job.move_id
            if (job.state not in ('blocked', 'queued', 'review') or job.issue_date_policy != 'current'
                    or not job.issue_date_approved_by or not job.issue_date_approved_at
                    or not job.safe_to_retry or not job._is_date_only_rejection(job.last_error)
                    or not (job.last_error or '').startswith('ETA rejected the submission (')
                    or move.e_invoice_issue != job.last_error
                    or move.e_invoice_sent or move.e_invoice_uuid or move.l10n_eg_uuid
                    or job.submission_uuid or job.receipt_reconciliation_required
                    or job.duplicate_retry_at or job.duplicate_payload_hash):
                raise UserError(_('Only an explicitly refused date-only request with prior date approval can use this recovery.'))
            job._effective_issue_date()  # Validate the existing approval; do not grant one here.
            deadline = max(filter(None, (fields.Datetime.now(), job.next_attempt,
                job.authority_retry_at, job.company_id.eta_authority_retry_at)))
            # Keep the refused request and its marker live until the ordinary
            # complete-history worker archives and resolves them.
            job.write({'historical_review': True, 'historical_submission_verified': False})
            job.action_recheck()
            job.write({'next_attempt': deadline, 'correction_priority_at': fields.Datetime.now()})
            job.with_context(eta_queue_cron=True)._request_priority_dispatch(immediate=False)
            self.env.ref('tradeline_eta_reliability.cron_eta_queue').sudo()._trigger(at=deadline)
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'title': _('Approved date recovery requested'), 'type': 'info',
                           'message': _('Receipt verification and approved-time signing are queued. Accounting dates remain unchanged.'),
                           'next': {'type': 'ir.actions.client', 'tag': 'soft_reload'}}}


class EtaPrePostEvidenceAttachment(models.Model):
    _inherit = 'ir.attachment'

    @staticmethod
    def _is_prepost_evidence_name(name):
        return name == PROOF_NAME or (name or '').startswith(RECOVERY_PREFIX)

    @api.model_create_multi
    def create(self, vals_list):
        if (self.env.context.get('_eta_prepost_evidence') is not _PREPOST_EVIDENCE
                and any(self._is_prepost_evidence_name(values.get('name')) for values in vals_list)):
            raise AccessError(_('Pre-send recovery evidence can only be created by the guarded worker.'))
        return super().create(vals_list)

    def write(self, vals):
        if (self.env.context.get('_eta_prepost_evidence') is not _PREPOST_EVIDENCE
                and (self._is_prepost_evidence_name(vals.get('name'))
                     or any(self._is_prepost_evidence_name(record.name) for record in self))):
            raise AccessError(_('Pre-send recovery evidence is immutable.'))
        return super().write(vals)

    def unlink(self):
        if any(self._is_prepost_evidence_name(record.name) for record in self):
            raise AccessError(_('Pre-send recovery evidence is immutable.'))
        return super().unlink()
