import json
import base64
import hashlib
from asn1crypto import cms
from contextlib import ExitStack, contextmanager
from datetime import timedelta
from functools import partial
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from odoo import SUPERUSER_ID, Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..models.correction_dispatch import dispatch_correction_after_commit
from ..models.immediate_dispatch import PRIORITY_REQUEST_NAME, dispatch_after_commit
from ..models.processing_window import EtaStopped
from ..models.account_move import AccountMove

MODULE = 'odoo.addons.tradeline_eta_reliability.models.immediate_dispatch'


@tagged('post_install', '-at_install')
class TestImmediateDispatch(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        company_partner = {'vat': '123456789'}
        for name, value in (('company_size', 'small'), ('company_device', 1)):
            if name in cls.env['res.partner']._fields:
                company_partner[name] = value
        cls.company.partner_id.with_context(no_vat_validation=True).write(company_partner)
        cls.env.ref('base.EGP').active = True
        cls.company.write({'client_id': 'immediate-qa', 'client_secret': 'qa-only-secret',
            'config_type': 'uat', 'config_version': '1.0', 'signature_tool': 'python'})
        cls.receivable = cls.env['account.account'].create({'name': 'Immediate QA receivable', 'code': 'IDSPAR',
            'account_type': 'asset_receivable', 'reconcile': True, 'company_ids': [Command.set(cls.company.ids)]})
        cls.income = cls.env['account.account'].create({'name': 'Immediate QA income', 'code': 'IDSPINC',
            'account_type': 'income', 'company_ids': [Command.set(cls.company.ids)]})
        cls.partner = cls.env['res.partner'].create({'name': 'Immediate QA buyer',
            'property_account_receivable_id': cls.receivable.id})
        cls.journal = cls.env['account.journal'].create({'name': 'Immediate QA sales', 'code': 'IDSP',
            'type': 'sale', 'company_id': cls.company.id, 'edi_format_ids': [Command.clear()]})

    def setUp(self):
        super().setUp()
        self.Job = self.env['tradeline.eta.job']
        self.cron = self.env.ref('tradeline_eta_reliability.cron_eta_queue')
        self.cron.write({'active': True, 'nextcall': fields.Datetime.now() + timedelta(minutes=10)})
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.enabled_database', self.env.cr.dbname)
        # Hosted stage and the reused local QA DB can contain old pending jobs.
        # Restrict ORM queue selection to this fixture journal without editing
        # those business records, even temporarily.
        search, count = self.Job.search, self.Job.search_count
        for name, original in (('search', search), ('search_count', count)):
            scoped = patch.object(type(self.Job), name, side_effect=lambda domain, *args, _original=original, **kwargs:
                _original(domain + [('move_id.journal_id', '=', self.journal.id)], *args, **kwargs))
            scoped.start(); self.addCleanup(scoped.stop)
        guard = patch('requests.sessions.Session.request', side_effect=AssertionError('Immediate QA attempted real HTTP'))
        guard.start(); self.addCleanup(guard.stop)
        callback = patch(MODULE + '.dispatch_after_commit')
        self.callback = callback.start(); self.addCleanup(callback.stop)

    def invoice(self, partner=None):
        move = self.env['account.move'].create({'move_type': 'out_invoice', 'journal_id': self.journal.id,
            'currency_id': self.env.ref('base.EGP').id, 'partner_id': (partner or self.partner).id,
            'invoice_date': fields.Date.today(), 'invoice_line_ids': [Command.create({
                'name': 'Immediate QA item', 'account_id': self.income.id, 'quantity': 1,
                'price_unit': 100, 'tax_ids': [Command.clear()]})]})
        move.action_post()
        return move

    def requests(self, job):
        return self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'tradeline.eta.job'), ('res_id', '=', job.id), ('name', '=', PRIORITY_REQUEST_NAME)])

    @contextmanager
    def dispatch_harness(self, processor=None, seconds=0):
        calls = []; clock = [0.0]
        def process(job_id, client):
            calls.append(job_id); clock[0] += seconds
            job = self.Job.browse(job_id)
            if processor:
                return processor(job, client)
            job.write({'state': 'accepted', 'next_attempt': fields.Datetime.now() + timedelta(minutes=5)})
            return True
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.env.cr, 'commit'))
            stack.enter_context(patch.object(self.env.cr, 'rollback'))
            stack.enter_context(patch(MODULE + '.time.monotonic', side_effect=lambda: clock[0]))
            client = stack.enter_context(patch(MODULE + '.EtaClient'))
            process_mock = stack.enter_context(patch.object(type(self.Job), '_process_id', side_effect=process))
            yield SimpleNamespace(calls=calls, client=client, process=process_mock)

    def test_new_posting_registers_dispatch_after_commit_and_one_native_wakeup(self):
        callbacks = []
        before = self.env['ir.cron.trigger'].search_count([('cron_id', '=', self.cron.id)])
        with patch.object(type(self.env.cr.postcommit), 'add', autospec=True,
                side_effect=lambda owner, callback: callbacks.append(callback)):
            move = self.invoice()
        self.assertFalse(self.callback.called)
        dispatch = [c for c in callbacks if isinstance(c, partial) and c.func is self.callback]
        self.assertEqual(len(dispatch), 1)
        notify = next(c for c in callbacks if getattr(c, '__name__', '') == '_notifydb'
            and getattr(getattr(c, '__self__', None), 'ids', []) == self.cron.ids)
        self.assertLess(callbacks.index(dispatch[0]), callbacks.index(notify))
        self.assertEqual(dispatch[0].args[2], tuple(move.eta_job_ids.ids))
        self.assertEqual(self.env['ir.cron.trigger'].search_count([('cron_id', '=', self.cron.id)]) - before, 1)
        dispatch[0]()
        self.callback.assert_called_once_with(self.env.registry, self.env.uid, tuple(move.eta_job_ids.ids))
        self.assertFalse(self.requests(move.eta_job_ids), 'Fresh jobs already have durable queue priority')

    def test_partner_correction_schedules_only_committed_source_for_guarded_review(self):
        move = self.invoice()
        other = self.invoice(self.env['res.partner'].create({'name': 'Another customer'}))
        checkpoint = fields.Datetime.now() - timedelta(minutes=2)
        (move | other).eta_job_ids.write({'state': 'invalid', 'historical_fingerprint': 'before',
            'historical_reviewed_at': checkpoint, 'historical_source_hash': 'before'})
        callbacks = []
        with patch.object(type(self.env.cr.postcommit), 'add', autospec=True,
                          side_effect=lambda _owner, callback: callbacks.append(callback)):
            move.partner_id.write({'street': 'Corrected billing street'})
        dispatch = [c for c in callbacks if isinstance(c, partial) and c.func is dispatch_correction_after_commit]
        self.assertEqual(len(dispatch), 1)
        source = dispatch[0].args[2]
        self.assertEqual(source[:2], ('res.partner', move.partner_id.ids))
        self.assertEqual(move.eta_job_ids.state, 'invalid')
        model, ids, stamp = source
        with patch.object(type(self.Job), '_historical_source', return_value={'receiver': {'id': 'corrected'}}):
            self.assertFalse(self.Job._requeue_changed_historical(source_edit=(model, ids, stamp - timedelta(seconds=1))))
            activated = self.Job._requeue_changed_historical(source_edit=source)
        self.assertEqual(activated, move.eta_job_ids)
        self.assertEqual(move.eta_job_ids.state, 'review')
        self.assertEqual(move.eta_job_ids.staff_state, 'queued')
        self.assertTrue(move.eta_job_ids.correction_priority_at)
        self.assertEqual(other.eta_job_ids.state, 'invalid')

    def test_corrected_receipt_review_can_continue_to_send_in_one_dispatch(self):
        job = self.invoice().eta_job_ids
        job.write({'state': 'unknown', 'historical_fingerprint': 'before',
                   'receipt_reconciliation_required': True, 'receipt_recheck_pending': True})

        def process(owned, _client):
            if owned.state == 'unknown':
                owned.state = 'review'
            elif owned.state == 'review':
                owned.state = 'queued'
            else:
                owned.write({'state': 'accepted', 'next_attempt': fields.Datetime.now() + timedelta(minutes=2)})
            return True

        with self.dispatch_harness(processor=process, seconds=6) as harness:
            self.assertEqual(job._dispatch_immediately(correction=True), 3)
        self.assertEqual(harness.calls, job.ids * 3)
        self.assertEqual(job.state, 'accepted')

    def test_approved_issue_time_reaches_real_json_canonical_and_signature(self):
        move = self.invoice()
        job = move.eta_job_ids
        job.action_approve_current_issue_date()
        frozen = fields.Datetime.now().replace(hour=22, minute=26, second=1, microsecond=0)
        expected = frozen.strftime('%Y-%m-%dT%H:%M:%SZ')
        before = move.read(['invoice_date', 'date', 'amount_total', 'amount_tax', 'line_ids'])
        shape = len(move._get_eta_invoice_lines())
        lines = ([], 0, 100, 100) + (({},) if shape == 5 else ())

        def signer(*args, **kwargs):
            self.assertIn('"DATETIMEISSUED""%s"' % expected, move.e_invoice_canonical)
            digest = hashlib.sha256(move.e_invoice_canonical.encode()).digest()
            signature = cms.ContentInfo({'content_type': 'signed_data', 'content': {
                'version': 'v3', 'digest_algorithms': [{'algorithm': 'sha256'}],
                'encap_content_info': {'content_type': 'data'}, 'signer_infos': [{
                    'version': 'v3', 'sid': {'subject_key_identifier': b'issue-time-qa'},
                    'digest_algorithm': {'algorithm': 'sha256'},
                    'signed_attrs': [{'type': 'message_digest', 'values': [digest]}],
                    'signature_algorithm': {'algorithm': 'rsassa_pkcs1v15'}, 'signature': b'qa-only'}]}})
            return SimpleNamespace(status_code=200, text=base64.b64encode(signature.dump()).decode())

        with patch.object(AccountMove, '_check_extra_fields', autospec=True,
                          side_effect=lambda _move, document: document), \
                patch.object(type(move), '_get_eta_invoice_lines', return_value=lines), \
                patch.object(type(move), '_get_eta_personal_details', return_value={'address': {}}), \
                patch.object(type(move), '_get_eta_tax_totals', return_value=[]), \
                patch.object(type(move), 'inv_type', '', create=True), \
                patch.object(type(move), 'reference_number', '', create=True), \
                patch('odoo.addons.tradeline_eta_reliability.models.account_move.requests.get',
                      side_effect=signer) as signing, \
                patch.object(fields.Datetime, 'now', return_value=frozen):
            job._prepare()
        document = json.loads(job.payload)['documents'][0]
        self.assertEqual(document['dateTimeIssued'], expected)
        self.assertTrue(move._eta_validate_signature_digest(document['signatures'][0]['value']))
        self.assertEqual(job.current_issue_datetime, frozen)
        self.assertEqual(move.read(list(before[0])), before)
        signing.assert_called_once()
        self.assertFalse(job.attempts or job.attempted_at)

    def test_cached_wrong_approved_time_cannot_reach_transport_or_change_retry_gates(self):
        move = self.invoice()
        job = move.eta_job_ids
        job.action_approve_current_issue_date()
        frozen = fields.Datetime.now().replace(hour=22, minute=26, second=1, microsecond=0)
        payload = json.dumps({'documents': [{'internalID': move.name,
            'dateTimeIssued': frozen.replace(minute=0, second=0).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'signatures': [{'value': 'retained-legacy-signature'}]}]})
        deadline = fields.Datetime.now() + timedelta(minutes=10)
        job.write({'current_issue_datetime': frozen, 'payload': payload,
                   'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
                   'authority_retry_at': deadline, 'next_attempt': deadline})
        keep = ['payload', 'payload_hash', 'attempts', 'attempted_at', 'next_attempt', 'authority_retry_at']
        before = job.read(keep)
        client = MagicMock()
        with self.assertRaisesRegex(UserError, 'approved ETA issue time'):
            job._preflight_submission(client)
        self.assertEqual(job.read(keep), before)
        client.request.assert_not_called()

    def test_issue_time_override_requires_approval_and_leaves_invoice_policy_unchanged(self):
        move = self.invoice()
        self.env.cr.execute('UPDATE account_move SET invoice_date=%s WHERE id=%s',
                            [fields.Date.today() - timedelta(days=45), move.id])
        move.invalidate_recordset(['invoice_date'])
        legacy = {'dateTimeIssued': '2026-12-08T00:00:00Z'}
        with patch.object(AccountMove, '_check_extra_fields', autospec=True,
                          side_effect=lambda _move, document: document):
            self.assertEqual(move._check_extra_fields(dict(legacy)), legacy)
            move.eta_job_ids.write({'issue_date_policy': 'current',
                                   'current_issue_datetime': fields.Datetime.now()})
            with self.assertRaisesRegex(UserError, 'Approve the current ETA issue date'):
                move._check_extra_fields(dict(legacy))

    def test_new_invoice_uses_recorded_issue_time_across_cairo_utc_midnight(self):
        move = self.invoice()
        created = fields.Datetime.to_datetime(str(move.invoice_date - timedelta(days=1)) + ' 22:15:03')
        self.env.cr.execute('UPDATE account_move SET create_date=%s WHERE id=%s', [created, move.id])
        move.invalidate_recordset(['create_date'])
        with patch.object(AccountMove, '_check_extra_fields', autospec=True,
                          side_effect=lambda _move, document: document):
            document = move._check_extra_fields({'dateTimeIssued': 'legacy-midnight'})
        self.assertEqual(document['dateTimeIssued'], created.strftime('%Y-%m-%dT%H:%M:%SZ'))
        self.assertEqual(move.eta_job_ids.issue_date_policy, 'invoice')
        self.assertFalse(move.eta_job_ids.issue_date_approved_at)

    def test_branch_origin_does_not_block_owned_preview_or_preparation(self):
        move = self.invoice()
        branch = new_test_user(self.env, login='eta-priority-branch', groups='account.group_account_invoice')
        move = move.with_user(branch).sudo()
        job = move.eta_job_ids
        with self.assertRaises(AccessError):
            move.action_generate_eta_json()
        with self.assertRaises(AccessError):
            move.action_sign_invoice()

        def serializer_reached(owned):
            self.assertEqual(owned.env.uid, SUPERUSER_ID)
            self.assertEqual(owned.company_id, self.company)
            raise UserError('serializer reached')

        with patch.object(type(move), '_get_eta_invoice_lines', autospec=True, side_effect=serializer_reached):
            with self.assertRaisesRegex(UserError, 'serializer reached'):
                job._historical_source()
            with self.assertRaisesRegex(UserError, 'serializer reached'):
                job._prepare()
        self.assertEqual(job.env.uid, branch.id)
        self.assertFalse(job.attempts)

    def test_correction_dispatch_respects_eta_retry_deadline(self):
        job = self.invoice().eta_job_ids
        deadline = fields.Datetime.now() + timedelta(minutes=5)
        job.write({'state': 'review', 'historical_fingerprint': 'before',
                   'next_attempt': deadline, 'authority_retry_at': deadline})
        with self.dispatch_harness() as harness:
            self.assertEqual(job._dispatch_immediately(correction=True), 0)
        self.assertFalse(harness.calls)
        self.assertEqual(job.next_attempt, deadline)

    def test_corrected_receipt_recheck_retains_priority_until_due(self):
        job = self.invoice().eta_job_ids
        now = fields.Datetime.now()
        job.write({'state': 'unknown', 'historical_fingerprint': 'before',
                   'receipt_reconciliation_required': True, 'receipt_recheck_pending': True,
                   'correction_priority_at': now - timedelta(hours=3),
                   'next_attempt': now + timedelta(minutes=5)})
        ordinary = self.invoice().eta_job_ids
        ordinary.write({'state': 'review', 'historical_fingerprint': 'unrelated'})
        self.assertNotEqual(self.Job._native_batch_candidate('all', 0), job)
        job.next_attempt = now
        self.assertEqual(self.Job._native_batch_candidate('all', 0), job)
        job._hold_unconfirmed_receipt()
        self.assertFalse(job.correction_priority_at)
        self.assertNotEqual(self.Job._native_batch_candidate('all', 0), job)

    def test_repeated_sync_reuses_one_job_and_one_private_priority_request(self):
        move = self.invoice(); job = move.eta_job_ids
        before = (move.invoice_date, move.amount_total, move.partner_id.vat)
        move.action_send_electronic_invoice(); move.action_send_electronic_invoice()
        self.assertEqual(move.eta_job_ids, job)
        self.assertEqual(len(self.requests(job)), 1)
        self.assertFalse(self.requests(job).public)
        self.assertEqual((job.state, job.attempts), ('queued', 0))
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.partner_id.vat))

    def test_dispatch_processes_same_job_once_then_respects_accepted_poll_deadline(self):
        job = self.invoice().eta_job_ids
        with self.dispatch_harness() as run:
            self.assertEqual(job._dispatch_immediately(), 1)
            self.assertEqual(job._dispatch_immediately(), 0)
        self.assertEqual(run.calls, job.ids)
        run.client.return_value.close.assert_called_once()

    def test_unknown_is_reconciled_then_submitted_only_by_normal_process_id(self):
        job = self.invoice().eta_job_ids
        job.write({'state': 'unknown', 'first_submission_candidate': True})
        transitions = []
        def process(row, client):
            transitions.append(row.state)
            row.write({'state': 'queued'} if row.state == 'unknown' else {
                'state': 'accepted', 'next_attempt': fields.Datetime.now() + timedelta(minutes=5)})
            return True
        with self.dispatch_harness(processor=process) as run:
            self.assertEqual(job._dispatch_immediately(), 2)
        self.assertEqual(transitions, ['unknown', 'queued'])
        self.assertEqual(run.calls, job.ids * 2)

    def test_genuine_uncertainty_and_retry_after_are_never_cleared_by_sync(self):
        move = self.invoice(); job = move.eta_job_ids
        deadline = fields.Datetime.now() + timedelta(minutes=20)
        job.write({'state': 'unknown', 'attempted_at': fields.Datetime.now(), 'attempts': 1,
            'payload': 'retained request', 'payload_hash': 'retained hash', 'duplicate_retry_at': deadline,
            'duplicate_payload_hash': 'retained hash', 'next_attempt': deadline, 'last_error': 'ETA cooldown'})
        before = job.read(['state', 'attempted_at', 'attempts', 'payload', 'payload_hash',
            'duplicate_retry_at', 'duplicate_payload_hash', 'next_attempt', 'last_error'])
        move.action_send_electronic_invoice()
        with self.dispatch_harness() as run:
            self.assertEqual(job._dispatch_immediately(), 0)
        self.assertFalse(run.calls)
        self.assertEqual(before, job.read(list(before[0].keys())))
        self.assertFalse(self.Job._priority_dispatch_candidate('all'))

    def test_busy_transport_keeps_priority_and_does_not_construct_a_client(self):
        job = self.invoice().eta_job_ids
        job._request_priority_dispatch()
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_advisory_lock(741181,1)')
            try:
                with self.dispatch_harness() as run:
                    self.assertEqual(job._dispatch_immediately(), 0)
                run.client.assert_not_called()
                self.assertEqual(len(self.requests(job)), 1)
            finally:
                other.execute('SELECT pg_advisory_unlock(741181,1)')

    def test_noop_job_lock_result_never_spins_or_claims_progress(self):
        job = self.invoice().eta_job_ids
        with self.dispatch_harness(processor=lambda job, client: False) as run:
            self.assertEqual(job._dispatch_immediately(), 0)
        self.assertEqual(run.calls, job.ids)

    def test_short_dispatch_yields_after_two_operations(self):
        jobs = self.Job.browse()
        for _i in range(4):jobs |= self.invoice().eta_job_ids
        with self.dispatch_harness() as run:
            self.assertEqual(jobs._dispatch_immediately(), 2)
        self.assertEqual(run.calls, jobs.ids[:2])
        self.assertEqual(len(jobs.filtered(lambda j: j.state == 'queued')), 2)

    def test_soft_budget_does_not_start_a_second_operation(self):
        jobs = self.invoice().eta_job_ids | self.invoice().eta_job_ids
        with self.dispatch_harness(seconds=9) as run:
            self.assertEqual(jobs._dispatch_immediately(), 1)
        self.assertEqual(run.calls, jobs.ids[:1])

    def test_rolled_back_posting_is_not_visible_to_dispatch(self):
        ids = []
        with self.assertRaisesRegex(UserError, 'rollback'):
            with self.env.cr.savepoint():
                ids = self.invoice().eta_job_ids.ids
                raise UserError('rollback')
        with self.dispatch_harness() as run:
            self.assertEqual(self.Job.browse(ids)._dispatch_immediately(), 0)
        self.assertFalse(run.calls); run.client.assert_not_called()

    def test_priority_request_rolls_back_with_the_click(self):
        job = self.invoice().eta_job_ids
        with self.assertRaisesRegex(UserError, 'rollback'):
            with self.env.cr.savepoint():
                job._request_priority_dispatch()
                self.assertTrue(self.requests(job))
                raise UserError('rollback')
        self.assertFalse(self.requests(job))

    def test_terminal_valid_document_cannot_be_resubmitted(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'existing-valid', 'e_invoice_status': 'Valid'})
        job.state = 'valid'
        move.action_send_electronic_invoice()
        with self.dispatch_harness() as run:
            self.assertEqual(job._dispatch_immediately(), 0)
        self.assertFalse(run.calls); self.assertFalse(self.requests(job))
        self.assertEqual(move.e_invoice_uuid, 'existing-valid')

    def test_disabled_cron_wrong_database_and_pause_never_dispatch(self):
        job = self.invoice().eta_job_ids
        self.cron.active = False
        with self.dispatch_harness() as run:self.assertEqual(job._dispatch_immediately(), 0)
        self.assertFalse(run.calls)
        self.cron.active = True
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.enabled_database', 'copied-stage')
        self.assertFalse(job._request_priority_dispatch())
        with self.dispatch_harness() as run:self.assertEqual(job._dispatch_immediately(), 0)
        self.assertFalse(run.calls)
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.enabled_database', self.env.cr.dbname)
        with patch(MODULE + '.check_processing_window', side_effect=EtaStopped('Owner pause')):
            self.assertFalse(job._request_priority_dispatch())
            with self.dispatch_harness() as run:self.assertEqual(job._dispatch_immediately(), 0)
        self.assertFalse(run.calls); self.assertFalse(self.requests(job))

    def test_manual_history_request_does_not_delay_a_fresh_invoice(self):
        old = self.invoice().eta_job_ids
        old.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'saved baseline'})
        old._request_priority_dispatch()
        fresh = self.invoice().eta_job_ids
        with self.dispatch_harness() as run:self.assertEqual(old._dispatch_immediately(), 0)
        self.assertFalse(run.calls)
        self.assertEqual(self.Job._native_batch_candidate('all', 0), fresh)

    def test_stale_status_backlog_does_not_starve_an_explicit_send_request(self):
        accepted = self.invoice().eta_job_ids
        accepted.write({'state': 'accepted', 'checked_at': fields.Datetime.now() - timedelta(hours=1)})
        target = self.invoice().eta_job_ids
        target.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'saved baseline'})
        target._request_priority_dispatch()
        self.assertEqual(self.Job._native_batch_candidate('all', 0), target)
        target.next_attempt = fields.Datetime.now() + timedelta(minutes=30)
        self.assertEqual(self.Job._native_batch_candidate('all', 0), accepted)

    def test_uncertain_outcome_still_precedes_a_manual_history_request(self):
        uncertain = self.invoice().eta_job_ids
        uncertain.write({'state': 'unknown', 'attempts': 1, 'attempted_at': fields.Datetime.now()})
        target = self.invoice().eta_job_ids
        target.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'saved baseline'})
        target._request_priority_dispatch()
        self.assertEqual(self.Job._native_batch_candidate('all', 0), uncertain)

    def test_manual_history_request_is_selected_outside_the_normal_review_page(self):
        jobs = self.Job.browse()
        for _i in range(24):jobs |= self.invoice().eta_job_ids
        jobs.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'saved baseline'})
        target = jobs[-1:]
        self.assertNotIn(target.id, [j.id for j in self.Job._due_jobs('all')])
        target._request_priority_dispatch()
        self.assertEqual(self.Job._native_batch_candidate('all', 0), target)

    def test_completed_requests_cannot_hide_a_pending_request_before_limit(self):
        done = self.invoice().eta_job_ids; done.state = 'valid'
        values = {'name': PRIORITY_REQUEST_NAME, 'res_model': self.Job._name, 'res_id': done.id,
            'company_id': done.company_id.id, 'public': False, 'raw': b'{}'}
        self.env['ir.attachment'].sudo().create([dict(values) for _i in range(101)])
        target = self.invoice().eta_job_ids
        target.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'baseline'})
        target._request_priority_dispatch()
        self.assertEqual(self.Job._priority_dispatch_candidate('all'), target)

    def test_receipt_hold_excludes_existing_and_new_priority_requests(self):
        held = self.invoice().eta_job_ids
        held.write({'state': 'unknown', 'attempts': 1, 'attempted_at': fields.Datetime.now()})
        self.assertTrue(held._request_priority_dispatch())
        self.assertEqual(self.Job._priority_dispatch_candidate('all'), held)
        held._hold_unconfirmed_receipt()
        self.assertFalse(held._request_priority_dispatch())
        self.assertFalse(self.Job._priority_dispatch_candidate('all'))
        overdue = self.invoice().eta_job_ids
        overdue.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'saved baseline'})
        self.assertTrue(overdue._request_priority_dispatch())
        self.assertEqual(self.Job._native_batch_candidate('all', 0), overdue)
        self.assertEqual(len(self.requests(held)), 1)

    def test_expired_malformed_copied_scope_and_public_requests_are_ignored(self):
        job = self.invoice().eta_job_ids; job.state = 'review'
        job._request_priority_dispatch(); a = self.requests(job)
        original = json.loads(a.raw)
        now = fields.Datetime.now()
        changes = ({'database': 'copied-stage'}, {'company': -1}, {'job': -1},
            {'requested_at': fields.Datetime.to_string(now + timedelta(minutes=1))},
            {'requested_at': fields.Datetime.to_string(now - timedelta(minutes=20)),
             'expires_at': fields.Datetime.to_string(now - timedelta(seconds=1))})
        for change in changes:
            a.raw = json.dumps(dict(original, **change)).encode()
            self.assertFalse(self.Job._priority_dispatch_candidate('all'), change)
        a.raw = b'not json'; self.assertFalse(self.Job._priority_dispatch_candidate('all'))
        a.write({'raw': json.dumps(original).encode(), 'public': True})
        self.assertFalse(self.Job._priority_dispatch_candidate('all'))

    def test_priority_retains_future_backoff_and_only_runs_when_due(self):
        job = self.invoice().eta_job_ids
        job.write({'state': 'review', 'next_attempt': fields.Datetime.now() + timedelta(minutes=50)})
        before = job.next_attempt
        job._request_priority_dispatch()
        self.assertEqual(job.next_attempt, before)
        self.assertFalse(self.Job._priority_dispatch_candidate('all'))
        job.next_attempt = fields.Datetime.now() - timedelta(seconds=1)
        self.assertEqual(self.Job._priority_dispatch_candidate('all'), job)

    def test_callback_exception_cannot_escape_after_invoice_commit(self):
        registry = MagicMock(); model = MagicMock()
        model.sudo.return_value = model; model.browse.return_value = model
        model.exists.return_value = model
        model._dispatch_immediately.side_effect = RuntimeError('private exception contents')
        with patch(MODULE + '.api.Environment', return_value={'tradeline.eta.job': model}), \
                patch(MODULE + '._logger.warning') as log:
            dispatch_after_commit(registry, 7, (22,))
        log.assert_called_once()
        self.assertNotIn('private exception contents', str(log.call_args))
        registry.cursor.assert_called_once()

    def test_dispatch_exception_releases_transport_and_closes_client(self):
        job = self.invoice().eta_job_ids
        def fail(row, client):raise RuntimeError('failure')
        with self.dispatch_harness(processor=fail) as run:
            with self.assertRaises(RuntimeError):job._dispatch_immediately()
        run.client.return_value.close.assert_called_once()
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_try_advisory_lock(741181,1)')
            self.assertTrue(other.fetchone()[0])
            other.execute('SELECT pg_advisory_unlock(741181,1)')

    def test_sync_requires_invoice_write_access_before_priority_elevation(self):
        move = self.invoice()
        readonly = new_test_user(self.env, login='eta-immediate-readonly', groups='account.group_account_readonly')
        with self.assertRaises(AccessError):move.with_user(readonly).action_send_electronic_invoice()
        self.assertFalse(self.requests(move.eta_job_ids))

    def test_invalid_correction_cannot_clear_uncertain_or_future_retry_marker(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'old-invalid', 'e_invoice_status': 'Invalid'})
        job.write({'state': 'unknown', 'attempted_at': fields.Datetime.now(), 'attempts': 1,
            'next_attempt': fields.Datetime.now() + timedelta(minutes=20), 'payload': 'retained request'})
        before = job.read(['state', 'attempted_at', 'attempts', 'payload', 'next_attempt'])
        with self.assertRaisesRegex(UserError, 'reconciliation or a retry deadline'):
            move.action_send_electronic_invoice()
        self.assertEqual(job.read(list(before[0].keys())), before)
        self.assertEqual(move.e_invoice_uuid, 'old-invalid')

    def test_linked_receipt_cannot_replace_a_historical_duplicate_review(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'existing-approval', 'e_invoice_status': 'Valid'})
        job.write({'state': 'review', 'historical_review': True, 'historical_fingerprint': 'baseline',
            'last_error': 'Multiple currently Valid ETA receipts need reconciliation'})
        before = job.read(['state', 'historical_review', 'historical_fingerprint', 'last_error'])
        move.action_send_electronic_invoice()
        self.assertEqual(before, job.read(list(before[0].keys())))
        self.assertEqual(len(self.requests(job)), 1)

    def test_queued_transport_retry_keeps_payload_attempt_and_eta_deadline(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'state': 'queued', 'attempted_at': fields.Datetime.now(), 'attempts': 1,
            'payload': 'retained throttled request', 'payload_hash': 'same hash',
            'next_attempt': fields.Datetime.now() + timedelta(minutes=2), 'last_error': 'ETA Retry-After'})
        before = job.read(['state', 'attempted_at', 'attempts', 'payload', 'payload_hash', 'next_attempt', 'last_error'])
        move.action_send_electronic_invoice()
        with self.dispatch_harness() as run:self.assertEqual(job._dispatch_immediately(), 0)
        self.assertFalse(run.calls)
        self.assertEqual(before, job.read(list(before[0].keys())))

    def test_manual_priority_survives_later_backoff_without_bypassing_it(self):
        job = self.invoice().eta_job_ids
        now = fields.Datetime.now()
        job.write({'state': 'review', 'historical_fingerprint': 'QA baseline', 'failures': 3})
        with patch(MODULE + '.fields.Datetime.now', return_value=now):
            self.assertTrue(job.with_context(eta_queue_cron=True)._request_priority_dispatch())
        # A later connection failure can move the safe retry beyond the
        # original ten-minute marker; one click must retain its bounded priority.
        job.next_attempt = now + timedelta(minutes=12)
        before = job.read(['state', 'attempts', 'attempted_at', 'payload', 'next_attempt', 'failures'])
        with patch(MODULE + '.fields.Datetime.now', return_value=now + timedelta(minutes=11)):
            self.assertFalse(self.Job._priority_dispatch_candidate('all'))
        with patch(MODULE + '.fields.Datetime.now', return_value=now + timedelta(minutes=13)):
            self.assertEqual(self.Job._priority_dispatch_candidate('all'), job)
        with patch(MODULE + '.fields.Datetime.now', return_value=now + timedelta(hours=2, seconds=1)):
            self.assertFalse(self.Job._priority_dispatch_candidate('all'))
        self.assertEqual(before, job.read(list(before[0].keys())))

    def test_manual_dispatch_precedes_cron_wakeup_and_carries_durable_intent(self):
        move = self.invoice(); callbacks = []
        with patch.object(type(self.env.cr.postcommit), 'add', autospec=True,
                side_effect=lambda owner, callback: callbacks.append(callback)):
            move.action_send_electronic_invoice()
        callback = next(c for c in callbacks if isinstance(c, partial) and c.func is self.callback)
        notify = next(c for c in callbacks if getattr(c, '__name__', '') == '_notifydb'
            and getattr(getattr(c, '__self__', None), 'ids', []) == self.cron.ids)
        self.assertLess(callbacks.index(callback), callbacks.index(notify))
        self.assertEqual(callback.args[3], tuple(self.requests(move.eta_job_ids).ids))

    def test_savepoint_rollback_of_click_cannot_dispatch_an_existing_invoice(self):
        job = self.invoice().eta_job_ids; requests = []
        with self.assertRaisesRegex(UserError, 'undo click'):
            with self.env.cr.savepoint():
                job._request_priority_dispatch(); requests = self.requests(job).ids
                raise UserError('undo click')
        self.assertTrue(job.exists())
        self.assertFalse(self.env['ir.attachment'].sudo().browse(requests).exists())
        registry = MagicMock()
        with patch(MODULE + '.api.Environment', return_value=self.env), \
                patch.object(type(self.Job), '_dispatch_immediately') as dispatch:
            dispatch_after_commit(registry, self.env.uid, tuple(job.ids), tuple(requests))
        dispatch.assert_not_called()

    def test_immediate_dispatch_releases_selected_relation_locks_before_owned_worker(self):
        job = self.invoice().eta_job_ids
        observations = []
        def process(row, client):
            observations.append(self.env.cr.rollback.call_count)
            row.write({'state': 'accepted', 'next_attempt': fields.Datetime.now() + timedelta(minutes=5)})
            return True
        with self.dispatch_harness(processor=process):
            self.assertEqual(job._dispatch_immediately(), 1)
        # One rollback refreshes selection, the other releases its relation
        # locks before entering _process_id on a different connection.
        self.assertEqual(observations, [2])
