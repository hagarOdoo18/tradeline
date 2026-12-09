import hashlib
import json
from datetime import timedelta
from unittest.mock import MagicMock, patch

import requests

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from ..models.client import EtaPrePostAbort
from ..models.historical_recovery import EtaHistoricalRecovery
from ..models.prepost_recovery import LEGACY_ABORT, PROOF_NAME, RECOVERY_PREFIX
from ..models.staff_workflow import StatusClient


@tagged('post_install', '-at_install')
class TestEtaPrePostRecovery(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        values = {'vat': '123456789'}
        for field, value in (('company_size', 'small'), ('company_device', 1)):
            if field in cls.company.partner_id._fields:
                values[field] = value
        cls.company.partner_id.with_context(no_vat_validation=True).write(values)
        cls.company.write({'client_id': 'prepost-qa', 'client_secret': 'qa-only',
                           'config_type': 'uat', 'config_version': '1.0', 'signature_tool': 'python'})
        cls.env.ref('base.EGP').active = True
        cls.receivable = cls.env['account.account'].create({'name': 'Prepost receivable', 'code': 'PPSTAR',
            'account_type': 'asset_receivable', 'reconcile': True, 'company_ids': [Command.set(cls.company.ids)]})
        cls.income = cls.env['account.account'].create({'name': 'Prepost income', 'code': 'PPSTINC',
            'account_type': 'income', 'company_ids': [Command.set(cls.company.ids)]})
        cls.partner = cls.env['res.partner'].create({'name': 'Prepost buyer',
            'property_account_receivable_id': cls.receivable.id})
        cls.journal = cls.env['account.journal'].create({'name': 'Prepost sales', 'code': 'PPST',
            'type': 'sale', 'company_id': cls.company.id, 'edi_format_ids': [Command.clear()]})

    def setUp(self):
        super().setUp()
        self.Job = self.env['tradeline.eta.job']
        # Reused QA databases contain unrelated live-copy backlog. Keep queue
        # candidate tests scoped to this class's synthetic invoice journal.
        for name in ('search', 'search_count'):
            original = getattr(self.Job, name)
            scoped = patch.object(type(self.Job), name,
                side_effect=lambda domain, *args, _original=original, **kwargs:
                    _original(domain + [('move_id.journal_id', '=', self.journal.id)], *args, **kwargs))
            scoped.start()
            self.addCleanup(scoped.stop)
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.enabled_database', self.env.cr.dbname)
        self.env.ref('tradeline_eta_reliability.cron_eta_queue').active = True
        guard = patch('requests.sessions.Session.request', side_effect=AssertionError('Prepost QA attempted real HTTP'))
        guard.start()
        self.addCleanup(guard.stop)

    def invoice(self):
        move = self.env['account.move'].with_context(eta_queue_cron=True).create({
            'move_type': 'out_invoice', 'journal_id': self.journal.id, 'partner_id': self.partner.id,
            'currency_id': self.env.ref('base.EGP').id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [Command.create({'name': 'Prepost item', 'account_id': self.income.id,
                'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})]})
        move.action_post()
        return move

    def unknown(self):
        move = self.invoice()
        document = {'internalID': move.name, 'documentType': 'I',
            'dateTimeIssued': str(move.invoice_date) + 'T00:00:00Z',
            'issuer': {'id': self.company.vat}, 'receiver': {'type': 'P', 'id': ''},
            'netAmount': 100, 'totalAmount': 100, 'signatures': [{'value': 'retained-qa'}]}
        payload = json.dumps({'documents': [document]})
        job = move.eta_job_ids
        job.write({'state': 'unknown', 'attempts': 1,
            'attempted_at': fields.Datetime.now() - timedelta(minutes=10),
            'payload': payload, 'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
            'receipt_reconciliation_required': True, 'receipt_recheck_pending': True})
        return job, document

    def proof(self, job):
        job._store_prepost_proof(dict(job._prepost_binding(), origin='worker_guard',
                                     approved_by=self.env.uid, reason='source_changed'))

    def legacy_notes(self, job):
        job._eta_history_note('Submission attempt started', ['Attempt 1 started.'])
        job._eta_history_note('Receipt reconciliation', ['Recorded message: ' + LEGACY_ABORT])
        notes = self.env['mail.message'].sudo().search([
            ('model', '=', 'account.move'), ('res_id', '=', job.move_id.id)],
            order='id desc', limit=2)
        self.env.cr.execute('UPDATE mail_message SET date=%s WHERE id IN %s',
                            [job.attempted_at + timedelta(seconds=1), tuple(notes.ids)])
        notes.invalidate_recordset(['date'])

    def search_client(self):
        client = MagicMock()
        client.request.return_value = {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}}
        return client

    def history(self):
        return {'from': fields.Datetime.now() - timedelta(days=400),
                'to': fields.Datetime.now(), 'receipts': {}}

    def test_bookkeeping_timestamps_do_not_change_the_fiscal_fingerprint(self):
        move = self.invoice()
        job = move.eta_job_ids
        before = job._transmission_fingerprint()
        for table, ids in (('account_move', move.ids), ('account_move_line', move.line_ids.ids),
                           ('res_partner', (move.partner_id | self.company.partner_id).ids)):
            self.env.cr.execute('UPDATE %s SET write_date=write_date+interval \'1 second\' WHERE id IN %%s'
                                % table, [tuple(ids)])
        self.assertEqual(job._transmission_fingerprint(), before)
        self.env.cr.execute('UPDATE account_move SET amount_residual=amount_residual-1 WHERE id=%s', [move.id])
        self.assertEqual(job._transmission_fingerprint(), before, 'Settlement is not a changed tax document.')

    def test_real_source_ledger_and_sender_changes_still_change_the_fingerprint(self):
        move = self.invoice()
        job = move.eta_job_ids
        before = job._transmission_fingerprint()
        self.env.cr.execute('UPDATE res_partner SET name=%s WHERE id=%s', ['Corrected buyer', move.partner_id.id])
        self.assertNotEqual(job._transmission_fingerprint(), before)
        before = job._transmission_fingerprint()
        self.env.cr.execute('UPDATE account_move_line SET price_unit=price_unit+1 WHERE id=%s',
                            [move.invoice_line_ids.id])
        self.assertNotEqual(job._transmission_fingerprint(), before)
        before = job._transmission_fingerprint()
        self.company.client_secret = 'rotated-qa-secret'
        self.assertNotEqual(job._transmission_fingerprint(), before)

    def test_worker_prepost_abort_records_bound_evidence_without_clearing_the_marker(self):
        job, _document = self.unknown()
        original = job.read(['payload', 'payload_hash', 'attempts', 'attempted_at'])
        exc = EtaPrePostAbort(job._prepost_binding(), 'before', 'source_changed', 'after')
        job._record_prepost_abort(exc)
        self.assertEqual(job.read(list(original[0])), original)
        self.assertTrue(job.receipt_recheck_pending)
        self.assertFalse(job.safe_to_retry)
        self.assertTrue(job._prepost_proof())
        self.assertGreater(job.next_attempt, fields.Datetime.now())

    def test_exception_tagged_inside_post_region_cannot_become_prepost_evidence(self):
        job, _document = self.unknown()
        error = EtaPrePostAbort(job._prepost_binding(), 'before', 'source_changed')
        error.eta_submission_failure = {'job': job.id}
        with self.assertRaises(AccessError):
            job._record_prepost_abort(error)
        self.assertFalse(job._prepost_proof())

    def test_abort_is_raised_before_document_post_and_keeps_the_durable_attempt(self):
        job, _document = self.unknown()
        job.write({'state': 'queued', 'attempts': 0, 'attempted_at': False,
                   'receipt_reconciliation_required': False})
        client = MagicMock()
        with patch.object(self.env.cr, 'commit'), \
                patch.object(type(job), '_preflight_submission', return_value=True), \
                patch.object(type(job), '_transmission_fingerprint', side_effect=['before', 'after']):
            try:
                job._submit(client)
            except EtaPrePostAbort as error:
                binding = error.prepost_abort
            else:
                self.fail('A changed source must stop before POST.')
        self.assertEqual(job.state, 'unknown')
        self.assertEqual(job.attempts, 1)
        self.assertTrue(job.attempted_at)
        self.assertEqual(binding['payload_sha256'], job.payload_hash)
        client.request.assert_not_called()

    def test_missing_receipt_without_prepost_evidence_never_authorizes_a_retry(self):
        job, _document = self.unknown()
        client = self.search_client()
        job._check_corrected_receipt(client)
        self.assertEqual(job.state, 'unknown')
        self.assertFalse(job.safe_to_retry)
        self.assertEqual(job.attempts, 1)
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def test_copy_changed_attempt_and_public_proofs_are_ignored(self):
        job, _document = self.unknown()
        self.proof(job)
        self.assertTrue(job._prepost_proof())
        job.attempts = 2
        self.assertFalse(job._prepost_proof())
        job.attempts = 1
        proof = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', job._name), ('res_id', '=', job.id), ('name', '=', PROOF_NAME)])
        self.env.cr.execute('UPDATE ir_attachment SET public=TRUE WHERE id IN %s', [tuple(proof.ids)])
        proof.invalidate_recordset(['public'])
        self.assertFalse(job._prepost_proof())

    def test_rpc_cannot_forge_mutate_copy_or_delete_prepost_evidence(self):
        job, _document = self.unknown()
        values = {'name': PROOF_NAME, 'res_model': job._name, 'res_id': job.id,
                  'company_id': job.company_id.id, 'raw': b'{}'}
        with self.assertRaises(AccessError):
            self.env['ir.attachment'].with_context(_eta_prepost_evidence=True).create(values)
        self.proof(job)
        proof = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', job._name), ('res_id', '=', job.id), ('name', '=', PROOF_NAME)])
        for operation in (lambda: proof.write({'raw': b'{}'}), lambda: proof.copy(), lambda: proof.unlink()):
            with self.assertRaises(AccessError):
                operation()

    def test_exact_source_and_fresh_complete_absence_archive_then_queue_once(self):
        job, document = self.unknown()
        self.proof(job)
        payload = job.payload
        keep = job.read(['attempts', 'payload_hash', 'attempted_at'])[0]
        deadline = fields.Datetime.now() + timedelta(minutes=5)
        job.next_attempt = deadline
        client = self.search_client()
        with patch.object(type(job), '_history_snapshot', return_value=self.history()), \
                patch.object(type(job), '_history_candidates', return_value=[]) as fresh, \
                patch.object(type(job), '_submission_source', return_value=document):
            job._check_corrected_receipt(client)
        fresh.assert_called_once()
        self.assertEqual(job.state, 'queued')
        self.assertEqual(job.attempts, keep['attempts'])
        self.assertEqual(job.next_attempt, deadline)
        self.assertEqual(job.issue_date_policy, 'current')
        self.assertFalse(job.payload or job.attempted_at)
        archives = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'account.move'), ('res_id', '=', job.move_id.id),
            ('name', '=', 'ETA_historical_recovery_%s.json' % job.id)])
        self.assertEqual(json.loads(archives[-1].raw)['prior_job_payload'], payload)
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def test_conflicting_receipts_and_changed_fiscal_source_stay_held(self):
        for conflict in ('receipt', 'source'):
            job, document = self.unknown()
            self.proof(job)
            current = dict(document, totalAmount=101) if conflict == 'source' else document
            receipts = [{'status': 'Valid', 'uuid': 'other'}] if conflict == 'receipt' else []
            with patch.object(type(job), '_history_snapshot', return_value=self.history()), \
                    patch.object(type(job), '_history_candidates', return_value=receipts), \
                    patch.object(type(job), '_submission_source', return_value=current):
                job._check_corrected_receipt(self.search_client())
            self.assertEqual(job.state, 'unknown')
            self.assertFalse(job.safe_to_retry)
            self.assertEqual(job.attempts, 1)
            self.assertTrue(job.payload)

    def test_get_failure_keeps_automatic_verification_but_never_submits(self):
        job, _document = self.unknown()
        self.proof(job)
        client = MagicMock()
        client.request.side_effect = requests.ReadTimeout('qa')
        job._check_corrected_receipt(client)
        self.assertEqual(job.state, 'unknown')
        self.assertTrue(job.receipt_recheck_pending)
        self.assertFalse(job.safe_to_retry)
        self.assertEqual(job.attempts, 1)
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def test_late_matching_valid_receipt_is_restored_without_recovery_or_post(self):
        job, document = self.unknown()
        self.proof(job)
        client = MagicMock()
        client.request.side_effect = [
            {'result': [{'uuid': 'late-prepost-qa', 'internalId': job.move_id.name}],
             'metadata': {'continuationToken': 'EndofResultSet'}},
            {'uuid': 'late-prepost-qa', 'internalId': job.move_id.name,
             'status': 'Valid', 'document': document}]
        with patch.object(type(job), '_historical_source', return_value=document):
            job._check_corrected_receipt(client)
        self.assertEqual(job.state, 'valid')
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.move_id.e_invoice_uuid, 'late-prepost-qa')
        self.assertEqual(job._prepost_recovery_count(), 0)
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def test_incomplete_authority_history_keeps_get_only_recovery_pending(self):
        job, _document = self.unknown()
        self.proof(job)
        with patch.object(type(job), '_history_snapshot', return_value=None):
            job._check_corrected_receipt(self.search_client())
        self.assertEqual(job.state, 'unknown')
        self.assertTrue(job.receipt_recheck_pending)
        self.assertFalse(job.safe_to_retry)
        self.assertTrue(job.payload)

    def test_status_check_cannot_arm_or_cancel_the_existing_recovery(self):
        job, _document = self.unknown()
        self.proof(job)
        deadline = fields.Datetime.now() + timedelta(minutes=5)
        job.next_attempt = deadline
        client = MagicMock(spec=StatusClient)
        with patch.object(EtaHistoricalRecovery, '_check_corrected_receipt', return_value=None), \
                patch.object(type(job), '_history_candidates', side_effect=AssertionError('Status armed recovery')):
            job._check_corrected_receipt(client)
        self.assertEqual(job.state, 'unknown')
        self.assertEqual(job.next_attempt, deadline)
        self.assertTrue(job.receipt_recheck_pending)
        self.assertFalse(job.safe_to_retry)

    def test_proven_prepost_verification_keeps_priority_without_ignoring_deadlines(self):
        ordinary, _document = self.unknown()
        requested, _document = self.unknown()
        self.proof(requested)
        requested.correction_priority_at = fields.Datetime.now()
        self.assertEqual(self.Job._native_batch_candidate('all', 0), requested)
        requested.next_attempt = fields.Datetime.now() + timedelta(minutes=5)
        self.assertNotEqual(self.Job._native_batch_candidate('all', 0), requested)
        self.assertFalse(self.Job._prepost_verification_candidate('status'))

    def test_legacy_opt_in_requires_specific_worker_history_and_unchanged_source(self):
        job, document = self.unknown()
        with patch.object(type(job), '_submission_source', return_value=document):
            with self.assertRaises(UserError):
                job.action_recover_prepost_aborts()
        self.legacy_notes(job)
        with patch.object(type(job), '_submission_source', return_value=dict(document, totalAmount=101)):
            with self.assertRaises(UserError):
                job.action_recover_prepost_aborts()
        self.assertFalse(job._prepost_proof(), 'A failed opt-in must roll back its proof.')
        with patch.object(type(job), '_submission_source', return_value=document):
            job.action_recover_prepost_aborts()
        self.assertTrue(job._prepost_proof())
        self.assertEqual(job.state, 'unknown')
        self.assertEqual(job.attempts, 1)
        self.assertFalse(job.safe_to_retry)

    def test_legacy_multiple_attempts_or_post_failure_cannot_opt_in(self):
        job, document = self.unknown()
        self.legacy_notes(job)
        job.attempts = 2
        with patch.object(type(job), '_submission_source', return_value=document):
            with self.assertRaises(UserError):
                job.action_recover_prepost_aborts()
        job.attempts = 1
        self.env['ir.attachment'].sudo().create({
            'name': 'ETA_uncertain_request_failure_qa.json', 'res_model': job._name, 'res_id': job.id,
            'company_id': job.company_id.id, 'public': False, 'raw': b'{}'})
        with self.assertRaises(UserError):
            job._legacy_prepost_note()

    def test_approved_date_recovery_preserves_request_and_deadline_until_history_review(self):
        move = self.invoice()
        job = move.eta_job_ids
        job.action_approve_current_issue_date()
        reason = 'ETA rejected the submission (1). {"code":"CF313","message":"Issue date refused"}'
        payload = json.dumps({'documents': [{'internalID': move.name, 'dateTimeIssued': '2026-12-08T00:00:00Z'}]})
        deadline = fields.Datetime.now() + timedelta(minutes=10)
        job.write({'state': 'blocked', 'safe_to_retry': True, 'attempts': 1,
                   'attempted_at': fields.Datetime.now(), 'payload': payload,
                   'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
                   'last_error': reason, 'next_attempt': deadline, 'authority_retry_at': deadline})
        move.write({'e_invoice_status': 'Error', 'e_invoice_issue': reason})
        before = job.read(['payload', 'payload_hash', 'attempts', 'attempted_at', 'authority_retry_at'])
        job.action_recover_approved_date_holds()
        self.assertEqual(job.state, 'review')
        self.assertEqual(job.staff_state, 'queued')
        self.assertEqual(job.read(list(before[0])), before)
        self.assertEqual(job.next_attempt, deadline)
        self.assertTrue(job.correction_priority_at)
        self.assertNotIn('The invoice is outside the ETA submission date window', job.staff_summary)

    def test_first_acknowledgement_polls_promptly_without_claiming_validation(self):
        move = self.invoice()
        job = move.eta_job_ids
        now = fields.Datetime.now()
        receipt = {'uuid': 'prepost-ack-qa', 'internalId': move.name, 'status': 'Submitted'}
        job._apply_remote(receipt)
        self.assertEqual(job.state, 'accepted')
        self.assertNotEqual(move.e_invoice_status, 'Valid')
        self.assertGreaterEqual(job.next_attempt, now + timedelta(seconds=60))
        self.assertLessEqual(job.next_attempt, fields.Datetime.now() + timedelta(seconds=61))
        job._apply_remote(receipt)
        self.assertGreaterEqual(job.next_attempt, now + timedelta(seconds=120))

    def test_approved_date_action_refuses_unapproved_mixed_and_uncertain_requests(self):
        for mode in ('unapproved', 'mixed', 'uncertain'):
            move = self.invoice()
            job = move.eta_job_ids
            if mode != 'unapproved':
                job.action_approve_current_issue_date()
            reason = ('ETA rejected the submission (1). {"details":[{"code":"CF313"},{"code":"NI303"}]}'
                      if mode == 'mixed' else 'ETA rejected the submission (1). {"code":"CF313"}')
            job.write({'state': 'unknown' if mode == 'uncertain' else 'blocked',
                       'safe_to_retry': True, 'last_error': reason})
            move.write({'e_invoice_status': 'Error', 'e_invoice_issue': reason})
            with self.assertRaises(UserError):
                job.action_recover_approved_date_holds()
