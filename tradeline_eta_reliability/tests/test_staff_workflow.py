import json
import hashlib
from contextlib import ExitStack, contextmanager, nullcontext
from datetime import timedelta
from unittest.mock import MagicMock, patch

from lxml import etree
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user

from ..models.client import EtaError
from ..models.eta_job import STAFF_SEND, STAFF_STATUS
from ..models.staff_workflow import REQUEST_NAME, StatusClient

MODULE = 'odoo.addons.tradeline_eta_reliability.models.staff_workflow'


@tagged('post_install', '-at_install')
class TestEtaStaffWorkflow(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        values = {'vat': '123456789'}
        for name, value in [('company_size', 'small'), ('company_device', 1)]:
            if name in cls.company.partner_id._fields:
                values[name] = value
        cls.company.partner_id.with_context(no_vat_validation=True).write(values)
        cls.company.write({'client_id': 'staff-qa', 'client_secret': 'qa-only-secret', 'config_type': 'uat',
                           'config_version': '1.0', 'signature_tool': 'python'})
        cls.env.ref('base.EGP').active = True
        cls.receivable = cls.env['account.account'].create({'name': 'Staff QA receivable', 'code': 'STFAR',
            'account_type': 'asset_receivable', 'reconcile': True, 'company_ids': [Command.set(cls.company.ids)]})
        cls.income = cls.env['account.account'].create({'name': 'Staff QA income', 'code': 'STFINC',
            'account_type': 'income', 'company_ids': [Command.set(cls.company.ids)]})
        cls.partner = cls.env['res.partner'].create({'name': 'Staff QA buyer',
            'property_account_receivable_id': cls.receivable.id})
        cls.journal = cls.env['account.journal'].create({'name': 'Staff QA sales', 'code': 'STF',
            'type': 'sale', 'company_id': cls.company.id, 'edi_format_ids': [Command.clear()]})
        cls.clerk = new_test_user(cls.env, login='eta_staff_workflow_clerk', groups='account.group_account_invoice,tradeline_eta_reliability.group_eta_workspace',
            company_id=cls.company.id, company_ids=[Command.set(cls.company.ids)])

    def setUp(self):
        super().setUp()
        self.Job = self.env['tradeline.eta.job']
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.enabled_database', self.env.cr.dbname)
        guard = patch('requests.sessions.Session.request', side_effect=AssertionError('Staff test attempted real HTTP'))
        guard.start(); self.addCleanup(guard.stop)

    def invoice(self, amount=100, product=None):
        move = self.env['account.move'].with_context(eta_queue_cron=True).create({
            'move_type': 'out_invoice', 'journal_id': self.journal.id, 'partner_id': self.partner.id,
            'currency_id': self.env.ref('base.EGP').id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [Command.create({'name': 'Staff QA item', 'account_id': self.income.id,
                'quantity': 1, 'price_unit': amount, 'product_id': product.id if product else False,
                'tax_ids': [Command.clear()]})]})
        move.action_post()
        return move

    @contextmanager
    def owned_worker(self, client=None):
        """Exercise the real worker on rollback-only fixtures, with fake transport."""
        client = client or MagicMock(company=self.company)
        client.staff_error = False
        self.env.flush_all()
        with ExitStack() as stack:
            stack.enter_context(patch.object(self.env.registry, 'cursor', side_effect=lambda: nullcontext(self.env.cr)))
            stack.enter_context(patch.object(self.env.cr, 'commit', side_effect=self.env.flush_all))
            stack.enter_context(patch.object(self.env.cr, 'rollback', side_effect=self.env.flush_all))
            stack.enter_context(patch(MODULE + '.EtaClient', return_value=client))
            yield client

    def accept(self, job, client):
        def prepare(row):
            row.write({'payload': json.dumps({'documents': [{'internalID': row.move_id.name,
                'dateTimeIssued': row.move_id._eta_issue_timestamp(), 'invoiceLines': [{'quantity': 1}],
                'signatures': [{'value': 'qa-only'}]}]}), 'payload_hash': 'qa'})
        def request(method, path, **kwargs):
            self.assertEqual(method, 'POST')
            self.assertEqual(path, '/api/v1.0/documentsubmissions')
            self.assertEqual(job.state, 'unknown', 'The uncertainty marker must precede POST')
            self.assertEqual(job.attempts, 1)
            return {'acceptedDocuments': [{'internalId': job.move_id.name, 'uuid': 'staff-qa-receipt'}],
                    'submissionUUID': 'staff-qa-submission'}
        client.request.side_effect = request
        return (patch.object(type(job), '_prepare', autospec=True, side_effect=prepare),
                patch.object(type(job), '_preflight_submission', return_value=True))

    def test_intake_rejection_groups_with_eta_rejections_without_changing_transport(self):
        move = self.invoice()
        job = move.eta_job_ids
        reason = 'ETA rejected the submission (1). {"code":"1","details":[{"code":"CF305"}]}'
        job.write({'state': 'blocked', 'safe_to_retry': True, 'attempts': 1,
                   'attempted_at': fields.Datetime.now(), 'last_error': reason,
                   'payload': 'retained-request', 'payload_hash': 'retained-hash'})
        move.write({'e_invoice_status': 'Error', 'e_invoice_issue': reason})
        self.assertEqual(job.staff_state, 'invalid')
        self.assertEqual(move.eta_staff_state, 'invalid')
        keep = ['state', 'payload', 'payload_hash', 'attempts', 'attempted_at',
                'safe_to_retry', 'next_attempt', 'write_date']
        self.env.flush_all()
        before = job.read(keep)
        self.env.cr.execute("UPDATE tradeline_eta_job SET staff_state='blocked' WHERE id=%s", [job.id])
        job.invalidate_recordset(['staff_state'])
        self.assertEqual(job.staff_state, 'blocked')
        self.assertGreaterEqual(self.Job._refresh_blocked_staff_rejection_labels(), 1)
        self.assertEqual(job.staff_state, 'invalid')
        self.assertEqual(before, job.read(keep))
        self.assertIn(job.id, self.Job.search([('staff_state', '=', 'invalid')]).ids)
        self.assertEqual(move.e_invoice_status, 'Error')
        with self.assertRaises(AccessError):
            self.Job.with_user(self.clerk)._refresh_blocked_staff_rejection_labels()

    def test_attempt_or_error_alone_never_claims_an_eta_rejection(self):
        move = self.invoice()
        job = move.eta_job_ids
        reason = 'ETA rejected the submission (1). {"code":"1"}'
        job.write({'state': 'blocked', 'safe_to_retry': True, 'attempts': 1,
                   'attempted_at': fields.Datetime.now(), 'last_error': reason})
        move.write({'e_invoice_status': 'Error', 'e_invoice_issue': reason})
        self.assertEqual(job.staff_state, 'invalid')
        for values in ({'last_error': 'Receiver Id is required'}, {'safe_to_retry': False},
                       {'attempts': 0}, {'attempted_at': False}):
            old = {name: job[name] for name in values}
            job.write(values)
            self.assertEqual(job.staff_state, 'blocked')
            job.write(old)
        move.e_invoice_issue = 'Different or stale rejection'
        self.assertEqual(job.staff_state, 'blocked')
        move.e_invoice_issue = reason
        job.state = 'unknown'
        self.assertEqual(job.staff_state, 'blocked')

    def test_current_invalid_receipt_does_not_disappear_into_generic_blocked_group(self):
        move = self.invoice()
        job = move.eta_job_ids
        job.write({'state': 'blocked', 'last_error': 'Reconcile duplicate receipt before retrying.'})
        move.write({'e_invoice_status': 'Invalid', 'e_invoice_uuid': 'current-invalid-receipt'})
        self.assertEqual(job.staff_state, 'invalid')
        self.assertEqual(job.state, 'blocked')
        move.l10n_eg_uuid = 'conflicting-other-receipt'
        self.assertEqual(job.staff_state, 'blocked')
        move.l10n_eg_uuid = False
        move.e_invoice_status = 'Valid'
        self.assertEqual(job.staff_state, 'blocked')

    def test_normal_invoice_user_requests_direct_operation_without_queue_wakeup_or_http(self):
        move = self.invoice().with_user(self.clerk)
        with patch.object(type(self.Job), '_request_priority_dispatch', side_effect=AssertionError('Queued manual send')), \
                patch.object(type(self.Job), '_schedule_immediate_dispatch', side_effect=AssertionError('Postcommit queue dispatch')):
            action = move.action_eta_send_now()
        self.assertEqual(action['tag'], 'tradeline_eta_staff_operation')
        attachment = self.env['ir.attachment'].browse(action['params']['request_id'])
        data = json.loads(attachment.raw)
        self.assertEqual((data['uid'], data['mode'], data['invoice']), (self.clerk.id, 'send', move.id))
        self.assertEqual(attachment.name, REQUEST_NAME); self.assertFalse(attachment.public)
        self.assertEqual(move.eta_job_ids.attempts, 0)

    def test_direct_send_posts_while_backlog_global_lock_is_owned_and_cron_disabled(self):
        move = self.invoice(); job = move.eta_job_ids
        self.env.ref('tradeline_eta_reliability.cron_eta_queue').active = False
        unrelated = self.invoice().eta_job_ids
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_advisory_lock(741181,1)')
            try:
                client = MagicMock(company=self.company)
                prepare, preflight = self.accept(job, client)
                with self.owned_worker(client), prepare, preflight:
                    done, message = job._staff_dispatch('send')
                self.assertTrue(done); self.assertFalse(message)
            finally:
                other.execute('SELECT pg_advisory_unlock(741181,1)')
        self.assertEqual(job.state, 'accepted'); self.assertEqual(job.attempts, 1)
        self.assertEqual(unrelated.state, 'queued'); self.assertFalse(unrelated.attempts)
        self.assertEqual(move.amount_total, 100)

    def test_same_invoice_worker_lock_prevents_a_second_manual_post(self):
        job = self.invoice().eta_job_ids
        self.env.ref('tradeline_eta_reliability.cron_eta_queue').active = True
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_advisory_lock(741180,%s)', [job.id])
            try:
                with self.owned_worker() as client:
                    done, message = job._staff_dispatch('send')
                self.assertTrue(done)
                self.assertIn('priority in the automatic ETA queue', message)
                client.request.assert_not_called()
                self.assertEqual(self.Job._priority_dispatch_candidate('all'), job)
            finally:
                other.execute('SELECT pg_advisory_unlock(741180,%s)', [job.id])

    def test_retry_permission_is_revoked_before_a_new_post_loses_its_response(self):
        import requests
        job = self.invoice().eta_job_ids
        job.write({'attempts': 1, 'safe_to_retry': True})
        client = MagicMock(company=self.company)
        prepare, preflight = self.accept(job, client)
        def lost_response(method, path, **kwargs):
            self.assertEqual(method, 'POST')
            self.assertEqual(job.state, 'unknown')
            self.assertFalse(job.safe_to_retry)
            self.assertEqual(job.attempts, 2)
            raise requests.ReadTimeout('QA lost response')
        client.request.side_effect = lost_response
        with self.owned_worker(client), prepare, preflight:
            job._staff_dispatch('send')
        self.assertEqual(job.state, 'unknown')
        self.assertFalse(job.safe_to_retry)
        self.assertTrue(job.attempted_at)
        self.assertTrue(job.payload)
        self.assertEqual(job.attempts, 2)
        self.assertEqual(client.request.call_count, 1)

    def test_invoice_user_executes_saved_intent_and_replay_cannot_submit_again(self):
        self.clerk.partner_id.email = False
        move = self.invoice().with_user(self.clerk); job = move.eta_job_ids.sudo()
        action = move.action_eta_send_now()
        client = MagicMock(company=self.company)
        prepare, preflight = self.accept(job, client)
        with self.owned_worker(client), prepare, preflight:
            result = move.action_eta_execute_staff_request(action['params']['request_id'])
            replay = move.action_eta_execute_staff_request(action['params']['request_id'])
        self.assertIn('Received by ETA', result['title'])
        self.assertIn('already started', replay['title'])
        self.assertEqual(client.request.call_count, 1); self.assertEqual(job.attempts, 1)
        audit = json.loads(self.env['ir.attachment'].browse(action['params']['request_id']).raw)
        self.assertEqual(audit['state'], 'finished'); self.assertEqual(audit['uid'], self.clerk.id)

    def test_clerk_sync_resends_a_corrected_terminal_rejection_once(self):
        self._assert_corrected_terminal_rejection('customer')

    def test_clerk_sync_resends_corrected_product_details_without_a_queue_wait(self):
        self._assert_corrected_terminal_rejection('product')

    def test_clerk_sync_resends_corrected_tax_details_without_a_queue_wait(self):
        self._assert_corrected_terminal_rejection('tax')

    def _assert_corrected_terminal_rejection(self, correction):
        move = self.invoice().with_user(self.clerk); job = move.eta_job_ids.sudo()
        original = {'internalID': move.name, 'issuer': {'id': self.company.vat},
            'receiver': {'id': 'old-id'}, 'totalAmount': 100,
            'dateTimeIssued': move._eta_issue_timestamp(),
            'invoiceLines': [{'quantity': 1}], 'signatures': [{'value': 'old-signature'}]}
        payload = json.dumps({'documents': [original]})
        job.write({'state': 'accepted', 'payload': payload,
            'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
            'attempts': 1, 'attempted_at': fields.Datetime.now(), 'submission_uuid': 'old-submission'})
        move.sudo().write({'e_invoice_uuid': 'rejected-receipt', 'e_invoice_status': 'Submitted'})
        rejected = {'uuid': 'rejected-receipt', 'internalId': move.name, 'status': 'Invalid',
            'document': original, 'validationResults': {'errorCode': 'NI310'}}
        job._apply_remote(rejected)
        job.next_attempt = fields.Datetime.now() + timedelta(minutes=10)
        self.assertFalse(job.safe_to_retry)
        self.assertTrue(job.attempted_at)
        corrected = dict(original, receiver={'id': 'corrected-id'}, signatures=[{'value': 'new-signature'}])
        if correction == 'product':
            corrected = dict(original, invoiceLines=[{'quantity': 1, 'itemCode': 'corrected-code'}])
        elif correction == 'tax':
            corrected = dict(original, taxTotals=[{'taxType': 'T1', 'amount': 0}])
        client = MagicMock(company=self.company)
        def prepare(row):
            body = json.dumps({'documents': [corrected]})
            row.write({'payload': body, 'payload_hash': hashlib.sha256(body.encode()).hexdigest()})
        def request(method, path, **kwargs):
            if method == 'POST':
                self.assertEqual(path, '/api/v1.0/documentsubmissions')
                self.assertEqual(job.state, 'unknown')
                self.assertEqual(job.attempts, 2)
                self.assertEqual(json.loads(kwargs['data'])['documents'][0], corrected)
                return {'acceptedDocuments': [{'internalId': move.name, 'uuid': 'corrected-receipt'}],
                        'submissionUUID': 'new-submission'}
            self.assertEqual(method, 'GET')
            if path.endswith('/rejected-receipt/raw'):
                return rejected
            self.assertEqual(path, '/api/v1.0/documents/corrected-receipt/raw')
            return {'uuid': 'corrected-receipt', 'internalId': move.name, 'status': 'Valid', 'document': corrected}
        client.request.side_effect = request
        with self.owned_worker(client), \
                patch('odoo.addons.tradeline_eta_reliability.models.account_move.EtaClient', return_value=client), \
                patch.object(type(move), '_eta_correction_document', return_value=corrected), \
                patch.object(type(job), '_prepare', autospec=True, side_effect=prepare), \
                patch.object(type(job), '_preflight_submission', return_value=True):
            action = move.action_eta_send_now()
            result = move.action_eta_execute_staff_request(action['params']['request_id'])
            self.assertEqual(job.state, 'accepted', result)
            self.assertEqual(move.e_invoice_uuid, 'corrected-receipt')
            action = move.action_eta_send_now()
            move.action_eta_execute_staff_request(action['params']['request_id'])
        self.assertEqual(job.state, 'valid')
        self.assertEqual(job.attempts, 2)
        self.assertEqual(sum(call.args[0] == 'POST' for call in client.request.call_args_list), 1)
        archived = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', 'account.move'), ('res_id', '=', move.id),
            ('name', '=', 'ETA_rejected_rejected-receipt.json')])
        self.assertEqual(json.loads(archived.raw), rejected)
        self.assertEqual(move.amount_total, 100)

    def _assert_corrected_local_history_hold_sends(self, correction):
        product = self.env['product.product'].create({'name': 'Staff correction QA product'})
        metadata = {'e_invoicing_code': 'EG-staff-correction', 'code_type': 'egs', 'ar_description': False}
        product.write({k:v for k,v in metadata.items() if k in product._fields})
        unit = self.env['eta.uom'].search([('code','=','D41')], limit=1)
        product.uom_id.eta_uom_id = unit or self.env['eta.uom'].create({'name':'Each','code':'D41'})
        partner = self.partner
        partner.write({'company_type':'person','country_id':self.env.ref('base.eg').id})
        move = self.invoice(amount=25000, product=product).with_user(self.clerk)
        job = move.eta_job_ids.sudo()
        job.write({'state':'blocked', 'historical_fingerprint':job._historical_financial_fingerprint(),
            'last_error':'Previous source validation failed.',
            'next_attempt':fields.Datetime.now()+timedelta(minutes=10)})
        before = (move.invoice_date, move.amount_total)
        client = MagicMock(company=self.company)
        client.request.return_value = {'acceptedDocuments':[{'internalId':move.name,'uuid':'fixed-local-hold'}]}
        def source(row):
            invoice = row.move_id
            receiver = invoice._get_eta_personal_details(invoice.partner_id, invoice.amount_total)
            lines, discount, sales, total = invoice._get_eta_invoice_lines()
            return {'internalID':invoice.name, 'documentType':'I', 'dateTimeIssued':invoice._eta_issue_timestamp(),
                'issuer':{'id':self.company.vat,'address':{'country':'EG'}}, 'receiver':receiver,
                'invoiceLines':lines, 'netAmount':invoice.amount_untaxed, 'totalAmount':invoice.amount_total}
        def prepare(row):
            document = source(row); document['signatures'] = [{'value':'qa-only'}]
            body = json.dumps({'documents':[document]})
            row.write({'payload':body,'payload_hash':hashlib.sha256(body.encode()).hexdigest()})
        with ExitStack() as stack:
            for key,value in {'mobile_type':'local','floor':False,'room':False,'landmark':False,'additional_info':False}.items():
                if key in partner._fields:
                    partner.write({key:value})
                else:
                    stack.enter_context(patch.object(type(partner), key, value, create=True))
            for key,value in metadata.items():
                if key not in product._fields:
                    stack.enter_context(patch.object(type(product),key,value,create=True))
            if correction == 'product':
                partner.with_context(no_vat_validation=True).write({'vat':'29001011234567'})
                if 'e_invoicing_code' in product._fields:product.e_invoicing_code = False
                else:stack.enter_context(patch.object(type(product),'e_invoicing_code',False,create=True))
            stack.enter_context(self.owned_worker(client))
            stack.enter_context(patch.object(type(job),'_historical_source',autospec=True,side_effect=source))
            stack.enter_context(patch.object(type(job),'_submission_source',autospec=True,side_effect=source))
            stack.enter_context(patch.object(type(job),'_history_snapshot',return_value={
                'from':fields.Datetime.now()-timedelta(days=400),'to':fields.Datetime.now(),'receipts':{}}))
            stack.enter_context(patch.object(type(job),'_history_candidates',return_value=[]))
            stack.enter_context(patch.object(type(job),'_prepare',autospec=True,side_effect=prepare))
            stack.enter_context(patch.object(type(job),'_preflight_submission',return_value=True))
            first = move.action_eta_send_now()
            move.action_eta_execute_staff_request(first['params']['request_id'])
            self.assertEqual(job.state,'blocked')
            client.request.assert_not_called()
            if correction == 'national_id':
                self.assertIn('National ID',job.last_error)
                partner.with_context(no_vat_validation=True).write({'vat':'29001011234567'})
            elif 'e_invoicing_code' in product._fields:
                product.e_invoicing_code = metadata['e_invoicing_code']
            else:
                stack.enter_context(patch.object(type(product),'e_invoicing_code',metadata['e_invoicing_code'],create=True))
            request = move.action_eta_send_now()
            result = move.action_eta_execute_staff_request(request['params']['request_id'])
            self.assertEqual(job.state,'accepted',result)
            self.assertIn('Received by ETA',result['title'])
            self.assertEqual(client.request.call_count,1)
            self.assertEqual(client.request.call_args.args[0],'POST')
            self.assertEqual(before,(move.invoice_date,move.amount_total))

    def test_staff_adds_missing_national_id_and_same_click_sends_without_cron(self):
        self._assert_corrected_local_history_hold_sends('national_id')

    def test_staff_adds_missing_product_code_and_same_click_sends_without_cron(self):
        self._assert_corrected_local_history_hold_sends('product')

    def test_company_eta_cooldown_applies_to_other_invoice_and_transport(self):
        job = self.invoice().eta_job_ids
        deadline = fields.Datetime.now() + timedelta(minutes=3)
        self.company.eta_authority_retry_at = deadline
        self.assertFalse(job._staff_prepare_send())
        from ..models.client import EtaClient
        client = EtaClient(self.company)
        try:
            with self.assertRaises(EtaError) as caught:
                client.request('POST', '/api/v1.0/documentsubmissions')
            self.assertEqual(caught.exception.status, 429)
        finally:client.close()

    def test_sync_reconciles_invalid_receipt_in_review_before_corrected_send(self):
        self._assert_history_reconciles_before_corrected_send('review')

    def test_sync_rechecks_held_invalid_history_before_single_receipt_correction(self):
        self._assert_history_reconciles_before_corrected_send('invalid')

    def test_code_approved_at_eta_can_recheck_even_without_an_invoice_body_change(self):
        self._assert_history_reconciles_before_corrected_send('invalid', catalogue_only=True)

    def _assert_history_reconciles_before_corrected_send(self, state, catalogue_only=False):
        move = self.invoice().with_user(self.clerk); job = move.eta_job_ids.sudo()
        move.sudo().write({'e_invoice_uuid': 'old-invalid', 'e_invoice_status': 'Invalid'})
        job.write({'state': state, 'historical_review': state == 'review',
            'historical_fingerprint':False if catalogue_only else job._historical_financial_fingerprint(),
            'last_error':'{"errorCode":"CV302"}' if catalogue_only else False, 'attempts': 1,
            'attempted_at': fields.Datetime.now(), 'payload': 'old-signed-request',
            'next_attempt': fields.Datetime.now() + timedelta(minutes=4)})
        client = MagicMock(company=self.company)
        def reconcile(row, transport):
            self.assertEqual(row.state, 'review')
            self.assertEqual(row.payload, 'old-signed-request')
            self.assertEqual(row.move_id.e_invoice_uuid, 'old-invalid')
            row.move_id.write({'e_invoice_uuid': False, 'e_invoice_sent': False, 'e_invoice_status': 'Draft'})
            row.write({'state': 'queued', 'historical_review': False, 'attempted_at': False,
                'historical_submission_verified':True, 'historical_reviewed_at':fields.Datetime.now(),
                'payload': False, 'payload_hash': False, 'submission_uuid': False})
        def prepare(row):
            row.payload = json.dumps({'documents': [{'internalID': row.move_id.name,
                'dateTimeIssued': row.move_id._eta_issue_timestamp(), 'invoiceLines': [{'quantity': 1}],
                'signatures': [{'value': 'qa-only'}]}]})
        client.request.return_value = {'acceptedDocuments': [{'internalId': move.name, 'uuid': 'new-receipt'}],
            'submissionUUID': 'new-submission'}
        with self.owned_worker(client), \
                patch.object(type(move), '_eta_queue_corrected_document', side_effect=AssertionError('Premature correction')), \
                patch.object(type(job), '_refresh', autospec=True, side_effect=reconcile) as review, \
                patch.object(type(job), '_prepare', autospec=True, side_effect=prepare), \
                patch.object(type(job), '_preflight_submission', return_value=True):
            request = move.action_eta_send_now()
            move.action_eta_execute_staff_request(request['params']['request_id'])
        review.assert_called_once()
        self.assertEqual(job.state, 'accepted')
        self.assertEqual(job.attempts, 2)
        self.assertEqual(client.request.call_count, 1)
        self.assertEqual(client.request.call_args.args[0], 'POST')

    def test_sync_review_failure_keeps_old_receipt_and_never_posts(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'old-invalid', 'e_invoice_status': 'Invalid'})
        job.write({'state': 'review', 'historical_review': True, 'attempts': 1,
            'attempted_at': fields.Datetime.now(), 'payload': 'retained-signed-request'})
        with self.owned_worker() as client, \
                patch.object(type(job), '_refresh', side_effect=EtaError('History temporarily unavailable')):
            job._staff_dispatch('send')
        self.assertEqual(job.state, 'review')
        self.assertTrue(job.historical_review)
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.payload, 'retained-signed-request')
        self.assertEqual(move.e_invoice_uuid, 'old-invalid')
        self.assertIn('History temporarily unavailable', job.last_error)
        client.request.assert_not_called()

    def test_unknown_attempt_with_older_invalid_receipt_cannot_enter_correction(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'older-invalid', 'e_invoice_status': 'Invalid'})
        job.write({'state': 'unknown', 'attempts': 2, 'attempted_at': fields.Datetime.now(),
            'payload': 'newer-uncertain-request', 'historical_review': True})
        with patch.object(type(move), '_eta_queue_corrected_document', side_effect=AssertionError('Unknown resubmission')):
            self.assertTrue(job._staff_prepare_send())
        self.assertEqual(job.state, 'unknown')
        self.assertEqual(job.payload, 'newer-uncertain-request')
        self.assertEqual(job.attempts, 2)

    def test_direct_valid_duplicate_warning_enters_full_history_review(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'valid-old', 'e_invoice_status': 'Valid'})
        job.write({'state': 'valid', 'last_error': 'Multiple currently Valid ETA receipts use this invoice number.'})
        self.assertTrue(job._staff_prepare_send())
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertEqual(move.e_invoice_uuid, 'valid-old')

    def test_company_manual_lane_is_bounded_without_taking_backlog_lock(self):
        job = self.invoice().eta_job_ids
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_advisory_lock(741182,%s)', [self.company.id])
            try:
                done, message = job._staff_dispatch('send')
                self.assertFalse(done); self.assertIn('manual ETA operation', message)
            finally:
                other.execute('SELECT pg_advisory_unlock(741182,%s)', [self.company.id])

    def test_busy_manual_lane_queues_guarded_catalogue_recheck(self):
        move = self.invoice()
        job = move.eta_job_ids
        self.env.ref('tradeline_eta_reliability.cron_eta_queue').active = True
        deadline = fields.Datetime.now() + timedelta(seconds=30)
        move.write({'e_invoice_uuid': 'original-rejection', 'e_invoice_status': 'Invalid',
                    'e_invoice_sent': True, 'e_invoice_date': fields.Datetime.now()})
        job.write({'state': 'invalid', 'attempts': 1, 'last_error': '{"errorCode":"CV302"}',
                   'payload': 'retained-signed-request', 'next_attempt': deadline,
                   'authority_retry_at': deadline})
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_advisory_lock(741182,%s)', [self.company.id])
            try:
                with patch.object(self.env.cr, 'commit') as commit:
                    done, message = job._staff_dispatch('send')
                commit.assert_called_once_with()
            finally:
                other.execute('SELECT pg_advisory_unlock(741182,%s)', [self.company.id])
        self.assertTrue(done)
        self.assertIn('priority in the automatic queue', message)
        self.assertEqual((job.state, job.staff_state), ('review', 'invalid'))
        self.assertEqual((job.attempts, job.payload), (1, 'retained-signed-request'))
        self.assertEqual((job.authority_retry_at, job.next_attempt), (deadline, deadline))
        self.assertEqual(move.e_invoice_uuid, 'original-rejection')
        job.next_attempt = False
        self.assertEqual(self.Job._priority_dispatch_candidate('all'), job)

    def test_invoice_toolbar_uses_same_guarded_catalogue_send(self):
        move = self.invoice()
        move.write({'e_invoice_uuid': 'original-rejection', 'e_invoice_status': 'Invalid'})
        move.eta_job_ids.write({'state': 'invalid', 'last_error': '{"errorCode":"CV302"}'})
        with patch.object(type(move), 'action_eta_send_now', return_value={'tag': 'same-flow'}) as send:
            self.assertEqual(move.action_send_electronic_invoice(), {'tag': 'same-flow'})
        send.assert_called_once()

    def test_client_initialization_failure_releases_the_manual_company_lock(self):
        job = self.invoice().eta_job_ids
        with patch(MODULE + '.EtaClient', side_effect=EtaError('Select an ETA environment.')), \
                patch.object(self.env.cr, 'rollback'), patch.object(self.env.cr, 'commit'):
            with self.assertRaises(EtaError):job._staff_dispatch('send')
        with self.env.registry.cursor() as other:
            other.execute('SELECT pg_try_advisory_lock(741182,%s)', [self.company.id])
            self.assertTrue(other.fetchone()[0])
            other.execute('SELECT pg_advisory_unlock(741182,%s)', [self.company.id])

    def test_explicit_retry_can_bring_forward_local_backoff_but_preserves_authority_waits(self):
        job = self.invoice().eta_job_ids
        future = fields.Datetime.now() + timedelta(minutes=5)
        job.write({'next_attempt': future, 'last_error': 'The signing service is unavailable'})
        self.assertTrue(job._staff_prepare_send()); self.assertFalse(job.next_attempt)
        for values in ({'authority_retry_at': future}, {'authority_retry_at': False, 'duplicate_retry_at': future},
                       {'duplicate_retry_at': False, 'last_error': 'ETA returned HTTP 429.'}):
            job.write(dict(values, next_attempt=future))
            self.assertFalse(job._staff_prepare_send()); self.assertEqual(job.next_attempt, future)

    def test_unknown_attempt_is_checked_without_another_post_or_loss_of_signed_request(self):
        job = self.invoice().eta_job_ids
        payload = json.dumps({'documents': [{'internalID': job.move_id.name, 'signatures': [{'value': 'saved'}]}]})
        job.write({'state': 'unknown', 'attempts': 1, 'attempted_at': fields.Datetime.now(), 'payload': payload,
                   'next_attempt': fields.Datetime.now() + timedelta(minutes=20)})
        client = MagicMock(company=self.company)
        client.request.return_value = {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}}
        with self.owned_worker(client):
            job._staff_dispatch('send')
        self.assertEqual(job.state, 'unknown'); self.assertEqual(job.payload, payload); self.assertEqual(job.attempts, 1)
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def _assert_observed_422_dispatch(self, automatic=False, check_missing_vat=False):
        move = self.invoice().with_user(self.clerk); job = move.eta_job_ids.sudo()
        document = {'internalID': move.name, 'issuer': {'id': self.company.vat},
            'dateTimeIssued': move._eta_issue_timestamp(), 'invoiceLines': [{'quantity': 1}],
            'signatures': [{'value': 'retained-qa-signature'}]}
        payload = json.dumps({'documents': [document]})
        job.write({'state': 'unknown', 'attempts': 2,
            'attempted_at': fields.Datetime.now() - timedelta(minutes=20),
            'payload': payload, 'payload_hash': hashlib.sha256(payload.encode()).hexdigest()})
        error = EtaError('Unclassified HTTP 422', 422)
        error.eta_submission_failure = {'job': job.id, 'attempts': job.attempts,
            'attempted_at': fields.Datetime.to_string(job.attempted_at), 'payload_sha256': job.payload_hash}
        self.assertTrue(job._preserve_uncertain_request_failure(error))
        record = self.env['ir.attachment'].sudo().search([('res_model', '=', job._name),
            ('res_id', '=', job.id), ('name', '=like', 'ETA_uncertain_request_failure_%')])
        data = json.loads(record.raw)
        data['observed_at'] = fields.Datetime.to_string(job.attempted_at + timedelta(seconds=1))
        record.raw = json.dumps(data).encode()
        proof = {'from': fields.Datetime.now() - timedelta(days=400),
                 'to': fields.Datetime.now() - timedelta(minutes=1), 'receipts': {}}
        client = MagicMock(company=self.company); calls = []
        def request(method, path, **kwargs):
            calls.append(method)
            if method == 'GET':
                return {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}}
            self.assertEqual(calls, ['GET', 'GET', 'POST'])
            self.assertEqual(kwargs['data'], payload.encode())
            self.assertEqual(job.state, 'unknown'); self.assertTrue(job.attempted_at)
            self.assertEqual(job.attempts, 3)
            return {'acceptedDocuments': [{'internalId': move.name, 'uuid': 'recovered-http422'}],
                    'submissionUUID': 'recovered-submission'}
        client.request.side_effect = request
        before = (move.invoice_date, move.amount_total, move.amount_tax)
        with self.owned_worker(client), \
                patch.object(type(job), '_history_snapshot', return_value=proof), \
                patch.object(type(job), '_submission_source', return_value=document), \
                (nullcontext() if check_missing_vat else patch.object(type(job), '_assert_positive_vat_submission')), \
                patch('odoo.addons.tradeline_eta_reliability.models.historical_recovery.time.sleep'):
            if automatic:
                self.assertTrue(self.Job._process_id(job.id, client))
                self.assertEqual(job.state, 'queued')
                self.assertTrue(self.Job._process_id(job.id, client))
                self.assertFalse(self.Job._process_id(job.id, client))
            else:
                action = move.action_eta_send_now()
                move.action_eta_execute_staff_request(action['params']['request_id'])
                # Replaying the same intent cannot POST again.
                move.action_eta_execute_staff_request(action['params']['request_id'])
        if check_missing_vat:
            self.assertEqual(job.state, 'blocked'); self.assertEqual(job.attempts, 2)
            self.assertIn('VAT is missing', job.last_error)
            self.assertFalse(job.move_id.e_invoice_uuid)
            self.assertEqual(calls, ['GET', 'GET'])
        else:
            self.assertEqual(job.state, 'accepted'); self.assertEqual(job.attempts, 3)
            self.assertEqual(job.move_id.e_invoice_uuid, 'recovered-http422')
            self.assertEqual(calls, ['GET', 'GET', 'POST'])
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax))

    def test_send_now_recovers_observed_422_with_two_receipt_checks_before_one_post(self):
        self._assert_observed_422_dispatch()

    def test_worker_automatically_recovers_new_422_then_posts_once_without_staff_click(self):
        self._assert_observed_422_dispatch(automatic=True)

    def test_automatic_422_recovery_cannot_bypass_the_final_vat_gate(self):
        self._assert_observed_422_dispatch(automatic=True, check_missing_vat=True)

    def test_status_check_never_prepares_or_posts_and_failed_check_preserves_schedule(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'known', 'e_invoice_status': 'Submitted'})
        future = fields.Datetime.now() + timedelta(minutes=5)
        job.write({'state': 'accepted', 'next_attempt': future})
        client = MagicMock(company=self.company)
        client.request.side_effect = EtaError('ETA returned HTTP 503.', status=503)
        with self.owned_worker(client), patch.object(type(job), '_submit', side_effect=AssertionError('Status submitted')):
            self.assertFalse(self.Job._process_id(job.id, client, staff_operation=STAFF_STATUS))
        self.assertEqual(job.state, 'accepted'); self.assertEqual(job.next_attempt, future)
        self.assertIn('503', client.staff_error)

    def test_status_of_an_explicit_intake_refusal_returns_the_recorded_decline(self):
        move = self.invoice(); job = move.eta_job_ids
        reason = 'ETA rejected the submission (1). {"code":"1","details":[{"code":"CF320"}]}'
        move.write({'e_invoice_status': 'Error', 'e_invoice_issue': reason})
        job.write({'state': 'blocked', 'safe_to_retry': True, 'attempts': 1,
            'attempted_at': fields.Datetime.now(), 'last_error': reason})
        before = job.read(['state', 'attempts', 'attempted_at', 'last_error', 'next_attempt'])
        with self.owned_worker() as client:
            self.assertTrue(self.Job._process_id(job.id, client, staff_operation=STAFF_STATUS))
        self.assertEqual(before, job.read(['state', 'attempts', 'attempted_at', 'last_error', 'next_attempt']))
        self.assertEqual(job.staff_state, 'invalid')
        self.assertIn('CF320', job.staff_summary)
        client.request.assert_not_called()

    def test_successful_empty_status_search_reports_its_time_without_claiming_delivery(self):
        job = self.invoice().eta_job_ids
        payload = json.dumps({'documents': [{'internalID': job.move_id.name, 'signatures': [{'value':'saved'}]}]})
        job.write({'state':'unknown', 'attempts':1, 'attempted_at':fields.Datetime.now(),
            'payload':payload, 'failures':7})
        client = MagicMock(company=self.company)
        client.request.return_value = {'result': [], 'metadata': {'continuationToken':'EndofResultSet'}}
        with self.owned_worker(client):
            self.assertTrue(self.Job._process_id(job.id, client, staff_operation=STAFF_STATUS))
        self.assertEqual(job.state, 'unknown'); self.assertEqual(job.payload, payload)
        self.assertEqual(job.attempts, 1); self.assertTrue(job.checked_at)
        self.assertEqual(job.failures, 0)
        self.assertIn('no matching receipt', job.staff_summary)
        self.assertIn('Cairo', job.staff_summary)
        self.assertFalse(job.move_id.e_invoice_uuid)
        self.assertTrue(all(c.args[0]=='GET' for c in client.request.call_args_list))

    def test_delivery_and_authority_processing_show_actual_attempt_age_and_check_times(self):
        move = self.invoice(); job = move.eta_job_ids
        attempted = fields.Datetime.now() - timedelta(minutes=12)
        job.write({'state':'unknown', 'attempts':1, 'attempted_at':attempted,
            'checked_at':fields.Datetime.now(), 'next_attempt':fields.Datetime.now()+timedelta(minutes=2)})
        self.assertEqual(job.waiting_minutes, 12)
        self.assertIn('12 minute(s)', job.staff_summary)
        self.assertIn('Last check:', job.staff_summary)
        self.assertIn('Next check:', job.staff_summary)
        self.assertIn('Accounting or IT', job.required_action)
        self.assertNotIn('processing validation', job.staff_summary)
        move.write({'e_invoice_uuid':'authority-ack', 'e_invoice_sent':True, 'e_invoice_status':'Submitted'})
        job.state = 'accepted'
        self.assertIn('processing validation', job.staff_summary)
        self.assertIn('12 minute(s)', job.staff_summary)
        self.assertIn('has not provided a completion time', job.staff_summary)

    def test_status_only_client_rejects_document_post_and_cancel(self):
        client = StatusClient(self.company)
        try:
            for method in ('POST', 'PUT', 'DELETE'):
                with self.assertRaisesRegex(UserError, 'cannot submit or cancel'):
                    client.request(method, '/api/v1.0/documentsubmissions')
        finally: client.close()

    def test_status_does_not_queue_unsent_or_clear_duplicate_review(self):
        job = self.invoice().eta_job_ids
        with self.assertRaisesRegex(UserError, 'No ETA receipt'):
            job._staff_check_status(MagicMock())
        self.assertEqual(job.state, 'queued')
        job.write({'state': 'review', 'last_error': 'Multiple currently Valid ETA receipts use this invoice number.'})
        before = job.read(['state', 'last_error', 'attempts', 'payload'])
        with self.assertRaisesRegex(UserError, 'complete receipt reconciliation'):
            job._staff_check_status(MagicMock())
        self.assertEqual(before, job.read(list(before[0])))

    def test_selected_history_status_checks_now_and_reports_receipts_without_arming_a_send(self):
        job = self.invoice().eta_job_ids
        future = fields.Datetime.now() + timedelta(minutes=10)
        job.write({'state':'review', 'historical_review':True, 'next_attempt':future})
        before = job.read(['state','historical_review','next_attempt','payload','attempts'])
        client = MagicMock(company=self.company)
        def lookup(transport, proof):
            transport.request('GET', '/api/v1.0/documents/search')
            return [{'status':'Valid'}, {'status':'Invalid'}, {'status':'Invalid'}]
        with self.owned_worker(client), \
                patch(MODULE + '.StatusClient', return_value=client), \
                patch.object(type(job), '_history_snapshot', return_value={'receipts':{}}), \
                patch.object(type(job), '_history_candidates', side_effect=lookup):
            done, result = job._staff_dispatch('status')
        self.assertTrue(done)
        self.assertIn('Approved: 1', result); self.assertIn('rejected: 2', result)
        self.assertTrue(job.checked_at)
        self.assertEqual(before, job.read(list(before[0])))
        self.assertEqual(client.request.call_count, 1)
        self.assertEqual(client.request.call_args.args[0], 'GET')

    def test_local_history_data_hold_can_check_old_receipts_without_preparing_or_sending(self):
        job = self.invoice().eta_job_ids
        reason = 'National ID is required for domestic individual invoices of EGP 25,000 or more.'
        job.write({'state':'blocked', 'historical_review':False,
            'historical_fingerprint':job._historical_financial_fingerprint(), 'last_error':reason})
        before = job.read(['state','last_error','attempts','payload','historical_review'])
        client = MagicMock(company=self.company)
        with self.owned_worker(client), patch(MODULE + '.StatusClient', return_value=client), \
                patch.object(type(job), '_history_snapshot', return_value={'receipts':{}}), \
                patch.object(type(job), '_history_candidates', return_value=[{'status':'Valid'}]) as lookup, \
                patch.object(type(job), '_prepare', side_effect=AssertionError('Status prepared a document')):
            done, result = job._staff_dispatch('status')
        self.assertTrue(done); self.assertIn('Approved: 1', result)
        lookup.assert_called_once()
        self.assertEqual(before, job.read(list(before[0])))
        self.assertTrue(job.checked_at)
        self.assertFalse(job.move_id.e_invoice_uuid)
        client.request.assert_not_called()

    def test_missing_rolled_back_cross_user_expired_and_public_intents_cannot_execute(self):
        move = self.invoice()
        with self.assertRaisesRegex(UserError, 'undo click'):
            with self.env.cr.savepoint():
                rolled_back = move.action_eta_send_now()['params']['request_id']
                raise UserError('undo click')
        with self.owned_worker(), self.assertRaises(AccessError):
            move.action_eta_execute_staff_request(rolled_back)
        action = move.with_user(self.clerk).action_eta_send_now()
        request = self.env['ir.attachment'].browse(action['params']['request_id'])
        original = json.loads(request.raw)
        for change in ({'uid': -1}, {'company': -1}, {'database': 'copied-stage'}, {'invoice': -1},
                       {'expires_at': fields.Datetime.to_string(fields.Datetime.now() - timedelta(seconds=1))}):
            request.raw = json.dumps(dict(original, **change)).encode()
            with self.owned_worker(), self.assertRaises(AccessError):
                move.with_user(self.clerk).action_eta_execute_staff_request(request.id)
        request.write({'raw': json.dumps(original).encode(), 'public': True})
        with self.owned_worker(), self.assertRaises(AccessError):
            move.with_user(self.clerk).action_eta_execute_staff_request(request.id)

    def test_completed_intent_cannot_be_replayed_and_copied_database_cannot_send(self):
        move = self.invoice().with_user(self.clerk)
        request = self.env['ir.attachment'].browse(move.action_eta_send_now()['params']['request_id'])
        data = json.loads(request.raw); data['state'] = 'finished'; request.raw = json.dumps(data).encode()
        with self.owned_worker(), patch.object(type(self.Job), '_staff_dispatch') as dispatch:
            result = move.action_eta_execute_staff_request(request.id)
        dispatch.assert_not_called(); self.assertIn('already started', result['title'])
        request = self.env['ir.attachment'].browse(move.action_eta_send_now()['params']['request_id'])
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.enabled_database', 'production-other')
        with self.owned_worker(), self.assertRaisesRegex(UserError, 'not enabled'):
            move.action_eta_execute_staff_request(request.id)

    def test_readonly_user_cannot_send_and_invoice_record_rules_precede_elevation(self):
        move = self.invoice()
        readonly = new_test_user(self.env, login='eta_staff_viewer', groups='account.group_account_readonly')
        with self.assertRaises(AccessError):move.with_user(readonly).action_eta_send_now()
        rule = self.env['ir.rule'].create({'name': 'Staff QA restrict invoice',
            'model_id': self.env['ir.model']._get_id('account.move'), 'domain_force': "[('id', '!=', %s)]" % move.id})
        self.assertFalse(self.Job.with_user(self.clerk).search([('move_id', '=', move.id)]),
                         'ETA status must inherit invoice record rules, including branch restrictions')
        with self.assertRaises(AccessError):move.eta_job_ids.with_user(self.clerk).read(['staff_summary'])
        with self.assertRaises(AccessError):move.with_user(self.clerk).action_eta_send_now()
        rule.unlink()

    def test_sales_or_pos_invoice_readers_do_not_need_private_eta_job_access(self):
        move = self.invoice()
        viewer = new_test_user(self.env, login='eta_invoice_only_viewer', groups='base.group_user')
        group = self.env['res.groups'].create({'name': 'QA invoice-only reader', 'users': [Command.link(viewer.id)]})
        self.env['ir.model.access'].create({'name': 'QA invoice read without private job access',
            'model_id': self.env['ir.model']._get_id('account.move'), 'group_id': group.id,
            'perm_read': True, 'perm_write': False, 'perm_create': False, 'perm_unlink': False})
        self.assertFalse(self.Job.with_user(viewer).has_access('read'))
        result = move.with_user(viewer).read(['eta_staff_state', 'eta_staff_reason'])[0]
        self.assertEqual(result['eta_staff_state'], 'queued')
        self.assertTrue(result['eta_staff_reason'])
        with self.assertRaises(AccessError):move.with_user(viewer).action_eta_send_now()

    def test_id_review_with_zero_failures_is_visible_in_attention_search(self):
        job = self.invoice().eta_job_ids
        job.write({'state': 'review', 'failures': 0, 'last_error': 'National ID is required for this invoice.'})
        self.assertTrue(job.needs_attention)
        self.assertIn(job, self.Job.search([('id', '=', job.id), ('needs_attention', '=', True)]))
        self.assertIn('Customer identification', job.staff_summary)

    def test_earlier_approved_invoice_without_a_job_keeps_approval_and_status_does_not_queue_send(self):
        move = self.invoice()
        move.eta_job_ids.unlink()
        move.write({'e_invoice_uuid': 'earlier-approval', 'e_invoice_status': 'Valid', 'e_invoice_sent': True})
        self.assertEqual(move.eta_staff_state, 'valid')
        self.assertIn('earlier ETA receipt', move.eta_staff_reason)
        action = move.with_user(self.clerk).action_eta_check_status_now()
        self.assertEqual(action['params']['mode'], 'status')
        self.assertEqual(move.eta_job_ids.state, 'valid')
        self.assertFalse(move.eta_job_ids.attempts)

    def test_earlier_native_only_approval_is_not_downgraded_by_status_enrollment(self):
        move = self.invoice()
        move.eta_job_ids.unlink()
        move.write({'e_invoice_status': 'Valid', 'l10n_eg_uuid': 'earlier-native-approval'})
        self.assertEqual(move.eta_staff_state, 'valid')
        move.with_user(self.clerk).action_eta_check_status_now()
        self.assertEqual(move.eta_job_ids.state, 'valid')
        self.assertFalse(move.e_invoice_uuid)

    def test_staff_views_support_invoice_search_badges_and_branch_grouping(self):
        move = self.invoice(); model = self.Job.with_user(self.clerk)
        rows = model.read_group([('id', '=', move.eta_job_ids.id)], ['journal_id'], ['journal_id'])
        self.assertEqual(rows[0]['journal_id'][0], self.journal.id)
        search = etree.fromstring(model.get_view(view_id=self.env.ref('tradeline_eta_reliability.eta_job_search').id,
            view_type='search')['arch'])
        self.assertTrue(search.xpath("//field[@name='invoice_number']"))
        form = etree.fromstring(move.with_user(self.clerk).get_view(view_type='form')['arch'])
        self.assertTrue(form.xpath("//button[@name='action_eta_send_now']"))
        self.assertTrue(form.xpath("//field[@name='eta_staff_state'][@invisible='1']"))
        self.assertTrue(form.xpath("//header/button[@name='action_eta_send_now'][@string='Sync']"))
        self.assertFalse(form.xpath("//header/button[@name='action_eta_check_status_now']"))
        self.assertFalse(form.xpath("//header/button[@name='action_eta_correct_vat']"))
        self.assertTrue(form.xpath("//page//button[@name='action_eta_check_status_now'][@string='Update Status']"))
        self.assertTrue(form.xpath("//div[@role='status'][.//field[@name='eta_staff_state']]"))
        self.assertTrue(form.xpath("//field[@name='eta_staff_reason']"))
        self.assertTrue(form.xpath("//field[@name='eta_staff_next_step']"))
        self.assertTrue(form.xpath("//button[@name='action_eta_status_details']"))
        self.assertFalse(form.xpath("//button[@name='action_eta_review_saved_vat']"))

    def test_familiar_customer_invoice_list_has_status_and_direct_row_operations(self):
        ordinary = new_test_user(self.env, login='eta_old_list_invoice_clerk',
            groups='account.group_account_invoice,tradeline_eta_reliability.group_eta_workspace', company_id=self.company.id,
            company_ids=[Command.set(self.company.ids)])
        self.assertFalse(ordinary.has_group('account.group_account_manager'))
        self.assertFalse(ordinary.has_group('base.group_system'))
        view_id = self.env.ref('account.view_out_invoice_tree').id
        view = etree.fromstring(self.env['account.move'].with_user(ordinary).get_view(
            view_id=view_id, view_type='list')['arch'])
        status = view.xpath("//list/field[@name='eta_staff_state']")
        self.assertEqual(len(status), 1)
        self.assertFalse(status[0].get('optional'), 'Status must be visible without changing optional columns.')
        self.assertEqual(status[0].getprevious().get('name'), 'name')
        self.assertEqual(len(view.xpath("//list/button[@name='action_eta_send_now'][@string='Sync']")), 1)
        self.assertFalse(view.xpath("//list/button[@name='action_eta_check_status_now']"))
        self.assertTrue(view.xpath("//field[@name='eta_staff_reason'][@optional='hide']"))
        viewer = new_test_user(self.env, login='eta_old_list_readonly', groups='account.group_account_readonly')
        readonly = etree.fromstring(self.env['account.move'].with_user(viewer).get_view(
            view_id=view_id, view_type='list')['arch'])
        self.assertFalse(readonly.xpath("//field[@name='eta_staff_state']"))
        self.assertFalse(readonly.xpath("//button[@name='action_eta_send_now']"))

    def test_native_eta_notices_hide_without_changing_document_history(self):
        move = self.invoice()
        native = self.env['account.edi.document'].create({'move_id': move.id,
            'edi_format_id': self.env.ref('l10n_eg_edi_eta.edi_eg_eta').id,
            'state': 'to_send', 'error': 'Queue owns this invoice', 'blocking_level': 'info'})
        before = native.read(['state', 'error', 'blocking_level', 'attachment_id'])
        self.assertTrue(move.eta_native_edi_only)
        self.assertTrue(move.eta_native_pending_only)
        self.assertTrue(move.eta_native_error_only)
        self.assertEqual(move.edi_state, 'to_send', 'The display change must not invent native delivery.')
        self.assertEqual(before, native.read(['state', 'error', 'blocking_level', 'attachment_id']))
        form = etree.fromstring(move.with_user(self.clerk).get_view(view_type='form')['arch'])
        process = form.xpath("//button[@name='button_process_edi_web_services']/..")[0]
        self.assertIn('eta_native_pending_only', process.get('invisible'))
        for alert in form.xpath("//div[@role='alert'][.//field[@name='edi_error_message']]"):
            self.assertIn('eta_native_error_only', alert.get('invisible'))

    def test_cached_native_process_and_retry_use_the_same_durable_staff_send(self):
        move = self.invoice()
        native = self.env['account.edi.document'].create({'move_id': move.id,
            'edi_format_id': self.env.ref('l10n_eg_edi_eta.edi_eg_eta').id,
            'state': 'to_send', 'error': 'Keep original native message', 'blocking_level': 'info'})
        original_error = native.error
        for name in ('button_process_edi_web_services', 'action_retry_edi_documents_error'):
            result = getattr(move.with_user(self.clerk), name)()
            self.assertEqual(result['tag'], 'tradeline_eta_staff_operation')
            self.assertEqual(result['params']['mode'], 'send')
        self.assertEqual(move.eta_job_ids.state, 'queued')
        self.assertFalse(move.eta_job_ids.attempts)
        self.assertEqual(native.error, original_error)

    def test_cached_native_button_checks_an_accepted_invoice_instead_of_resending(self):
        move = self.invoice()
        self.env['account.edi.document'].create({'move_id': move.id,
            'edi_format_id': self.env.ref('l10n_eg_edi_eta.edi_eg_eta').id, 'state': 'to_send'})
        move.eta_job_ids._apply_remote({'uuid': 'already-received', 'internalId': move.name,
                                      'status': 'Submitted'})
        result = move.with_user(self.clerk).button_process_edi_web_services()
        self.assertEqual(result['params']['mode'], 'status')
        self.assertEqual(move.eta_job_ids.state, 'accepted')
        self.assertFalse(move.eta_job_ids.attempts)

    def test_other_edi_notices_and_processing_are_preserved(self):
        move = self.invoice()
        eta = self.env.ref('l10n_eg_edi_eta.edi_eg_eta')
        other = self.env['account.edi.format'].create({'name': 'Other EDI QA', 'code': 'other_controls_qa'})
        self.env['account.edi.document'].create([
            {'move_id': move.id, 'edi_format_id': eta.id, 'state': 'to_send',
             'error': 'ETA note', 'blocking_level': 'info'},
            {'move_id': move.id, 'edi_format_id': other.id, 'state': 'to_send',
             'error': 'Other EDI note', 'blocking_level': 'info'}])
        with patch.object(type(eta), '_needs_web_services', return_value=True):
            move.invalidate_recordset(['eta_native_edi_only', 'eta_native_pending_only', 'eta_native_error_only'])
            self.assertFalse(move.eta_native_edi_only)
            self.assertFalse(move.eta_native_pending_only)
            self.assertFalse(move.eta_native_error_only)
        parent = 'odoo.addons.account_edi.models.account_move.AccountMove.button_process_edi_web_services'
        with patch(parent, return_value='other-edi-result') as process:
            self.assertEqual(move.button_process_edi_web_services(), 'other-edi-result')
            process.assert_called_once()

    def test_cached_native_cancellation_cannot_become_a_new_submission(self):
        move = self.invoice()
        self.env['account.edi.document'].create({'move_id': move.id,
            'edi_format_id': self.env.ref('l10n_eg_edi_eta.edi_eg_eta').id, 'state': 'to_cancel'})
        with self.assertRaisesRegex(UserError, 'cancellation request'):
            move.with_user(self.clerk).button_process_edi_web_services()
        self.assertFalse(move.eta_job_ids.attempts)

    def test_separate_accounting_root_keeps_invoicing_hidden_even_if_reenabled(self):
        accounting = self.env.ref('accountant.menu_accounting', raise_if_not_found=False)
        if not accounting:
            accounting = self.env['ir.ui.menu'].create({'name': 'QA existing Accounting'})
            self.env['ir.model.data'].create({'module': 'accountant', 'name': 'menu_accounting',
                'model': 'ir.ui.menu', 'res_id': accounting.id})
        menu = self.env['ir.ui.menu']; menu._eta_place_staff_menu()
        invoicing = self.env.ref('account.menu_finance')
        self.assertFalse(invoicing.active)
        self.assertEqual(self.env.ref('tradeline_eta_reliability.menu_account_eta_jobs').parent_id, accounting)
        invoicing.active = True
        for debug in (False, True):
            self.assertNotIn(invoicing.id, menu.with_user(self.clerk)._visible_menu_ids(debug=debug))

