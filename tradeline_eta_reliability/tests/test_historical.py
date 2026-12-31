import hashlib
import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch

from odoo import Command, api, fields
from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged

from ..models.client import EtaClient, EtaError
from ..models.historical_recovery import (fiscal, fiscal_equal, leaf_codes, match_document,
    approved_presentation_pair, verified_egp_line_allocation, confirmed_receiver_pair)
from ..models.catalogue_recovery import approval_identity, approved_usage


@tagged('post_install', '-at_install')
class TestHistoricalRecovery(TransactionCase):
    def test_reviewed_return_requires_one_rejected_receipt_and_the_matching_credit(self):
        from types import SimpleNamespace as Record
        from ..models.historical_recovery import EtaHistoricalRecovery
        ref = 'AJ46G7T3E4JR8RG45XXGCD9M10'
        company = Record(name='Tradeline')
        move = Record(id=1357717, name='WH/2026/2899', state='posted', move_type='out_invoice',
                      company_id=company, currency_id=Record(name='EGP'), amount_total=7037.719,
                      amount_untaxed=6228.07, partner_id=object(), e_invoice_uuid=ref,
                      e_invoice_status='Rejected', l10n_eg_uuid=False, e_invoice_sent=True)
        credit = Record(name='RI/WH/2026/0326', state='posted', move_type='out_refund',
                        reversed_entry_id=move, company_id=company, partner_id=move.partner_id,
                        currency_id=move.currency_id, amount_total=move.amount_total,
                        amount_untaxed=move.amount_untaxed, e_invoice_credit_src=ref,
                        e_invoice_uuid='3G20SNCPW9M3EJHQJX83HYAM10', e_invoice_status='Invalid')
        model = MagicMock()
        model.browse.return_value.exists.return_value = credit
        job = Record(id=76447, attempts=1, move_id=move, company_id=company, duplicate_retry_at=False,
                     duplicate_payload_hash=False, receipt_reconciliation_required=False,
                     payload='mismatched', payload_hash='missing', env={'account.move': model})
        doc = dict(internalID=move.name, documentType='I', totalAmount=move.amount_total)
        receipt = dict(status='Rejected', uuid=ref, internalId=move.name, document=doc)
        check = EtaHistoricalRecovery._matches_reviewed_return
        self.assertFalse(check(job, [receipt], doc))
        move.e_invoice_uuid = move.e_invoice_sent = False
        job.state, job.attempted_at, job.submission_uuid = 'queued', False, False
        job.historical_submission_verified, job.issue_date_policy = True, 'current'
        job.authority_receipt_hash = 'proof'
        job._receipt_set_hash = lambda rows: 'proof'
        self.assertTrue(check(job, [receipt], doc, prepared=True))
        for rows in ([], [receipt, receipt], [dict(receipt, uuid='other')],
                     [dict(receipt, status='Valid')], [dict(receipt, status='Submitted')],
                     [dict(receipt, status='Cancelled')], [dict(receipt, status='Invalid')]):
            self.assertFalse(check(job, rows, doc, prepared=True))
        for obj, field, value in ((job, 'attempts', 2), (job, 'state', 'unknown'),
                                  (job, 'authority_receipt_hash', 'other'), (job, 'duplicate_retry_at', True),
                                  (credit, 'e_invoice_status', 'Valid'), (credit, 'partner_id', object()),
                                  (credit, 'amount_total', 7000), (move, 'e_invoice_uuid', 'new')):
            old = getattr(obj, field)
            setattr(obj, field, value)
            self.assertFalse(check(job, [receipt], doc, prepared=True))
            setattr(obj, field, old)
        self.assertFalse(check(job, [receipt], dict(doc, totalAmount=1), prepared=True))

    def setUp(self):
        super().setUp()
        # Isolate authority-history proofs from the separately tested VAT gate.
        vat = patch.object(type(self.env['tradeline.eta.job']), '_assert_positive_vat_submission', return_value=True)
        vat.start(); self.addCleanup(vat.stop)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        company_partner = {'vat': '123456789'}
        for name, value in [('company_size', 'small'), ('company_device', 1)]:
            if name in cls.env['res.partner']._fields:
                company_partner[name] = value
        cls.company.partner_id.with_context(no_vat_validation=True).write(company_partner)
        cls.env.ref('base.EGP').active = True
        cls.company.write({'client_id': 'test-client', 'client_secret': 'test-secret', 'config_type': 'uat'})
        cls.receivable = cls.env['account.account'].create({'name': 'History test receivable', 'code': 'HTRCV',
            'account_type': 'asset_receivable', 'reconcile': True, 'company_ids': [Command.set(cls.company.ids)]})
        cls.income = cls.env['account.account'].create({'name': 'History test income', 'code': 'HTINC',
            'account_type': 'income', 'company_ids': [Command.set(cls.company.ids)]})
        cls.partner = cls.env['res.partner'].create({'name': 'History test buyer', 'property_account_receivable_id': cls.receivable.id})
        cls.journal = cls.env['account.journal'].create({'name': 'History test', 'code': 'HIST', 'type': 'sale',
            'company_id': cls.company.id, 'edi_format_ids': [Command.clear()]})

    def invoice(self, age=0):
        move = self.env['account.move'].create({'move_type': 'out_invoice', 'journal_id': self.journal.id,
            'currency_id': self.env.ref('base.EGP').id,
            'partner_id': self.partner.id, 'invoice_date': fields.Date.today() - timedelta(days=age),
            'invoice_line_ids': [Command.create({'name': 'History test item', 'account_id': self.income.id,
                'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})]})
        move.action_post(); return move

    def document(self, move):
        return {'internalID': move.name, 'dateTimeIssued': str(move.invoice_date) + 'T00:00:00Z',
            'documentType': 'I', 'issuer': {'id': '123456789', 'address': {'country': 'EG', 'street': 'Street', 'regionCity': 'Cairo'}},
            'receiver': {'type': 'P', 'id': '', 'name': 'History test buyer', 'address': {'country': 'EG', 'street': 'Street'}},
            'invoiceLines': [{'itemCode': 'TEST', 'internalCode': 'TEST', 'itemType': 'EGS', 'description': 'Test item',
                             'quantity': 1, 'unitValue': {'currencySold': 'EGP', 'amountEGP': 100}, 'total': 100}],
            'totalAmount': 100, 'netAmount': 100, 'taxTotals': []}

    def review(self, move, receipts=(), proof=True, match=True, outgoing=None):
        job = move.eta_job_ids
        job.write({'state': 'review', 'historical_review': True})
        client = MagicMock(); source = self.document(move)
        history = {'from': fields.Datetime.now() - timedelta(days=400), 'to': fields.Datetime.now() - timedelta(minutes=1), 'receipts': {}} if proof else None
        with ExitStack() as stack:
            stack.enter_context(patch.object(type(move), 'currency_id', self.env.ref('base.EGP')))
            stack.enter_context(patch.object(type(job), '_historical_source', return_value=source))
            stack.enter_context(patch.object(type(job), '_submission_source', return_value=outgoing or source))
            stack.enter_context(patch.object(type(job), '_history_snapshot', return_value=history))
            candidates = stack.enter_context(patch.object(type(job), '_history_candidates', return_value=list(receipts)))
            stack.enter_context(patch.object(type(job), '_historical_matches', return_value=match))
            job._review_historical(client)
        self.assertFalse(any(c.args[0] == 'POST' for c in client.request.call_args_list))
        return job, client, candidates

    def test_full_enrollment_is_database_scoped_and_never_sends_http(self):
        move = self.invoice(); move.eta_job_ids.unlink(); before = (move.invoice_date, move.amount_total)
        jobs = self.env['tradeline.eta.job']
        self.assertEqual(jobs._enroll_historical(), 0)
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.historical_recovery_database', self.env.cr.dbname)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Enrollment sent HTTP')):
            jobs._enroll_historical(move_ids=move.ids); jobs._enroll_historical(move_ids=move.ids)
        self.assertEqual(len(move.eta_job_ids), 1)
        self.assertEqual(move.eta_job_ids.state, 'review')
        self.assertTrue(move.eta_job_ids.historical_fingerprint)
        self.assertEqual(before, (move.invoice_date, move.amount_total))

    def test_incomplete_history_is_waiting_and_cannot_create_a_submission(self):
        move = self.invoice(); job, client, candidates = self.review(move, proof=False)
        self.assertEqual(job.state, 'review'); self.assertTrue(job.next_attempt)
        candidates.assert_not_called(); client.request.assert_not_called()

    def test_approved_date_retry_with_prior_attempts_can_complete_history_review(self):
        move = self.invoice(age=3); job = move.eta_job_ids
        job.write({'state': 'blocked', 'attempts': 2, 'attempted_at': fields.Datetime.now(),
            'safe_to_retry': True, 'last_error': 'CF313',
            'payload': json.dumps({'documents': [self.document(move)]})})
        before = (move.invoice_date, move.amount_total, move.amount_tax, job.attempts)
        job.action_approve_current_issue_date()
        self.assertFalse(job.attempted_at)
        self.assertTrue(job.safe_to_retry)
        job, client, candidates = self.review(move)
        candidates.assert_called_once()
        self.assertEqual(job.state, 'queued')
        self.assertTrue(job.historical_submission_verified)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, job.attempts))
        client.request.assert_not_called()

    def test_unscoped_enrollment_accepts_null_filter_without_http_or_accounting_edits(self):
        move = self.invoice(); before = (move.invoice_date, move.amount_total, move.amount_tax, move.state)
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.historical_recovery_database', self.env.cr.dbname)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Enrollment sent HTTP')):
            self.env['tradeline.eta.job']._enroll_historical(limit=0)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.state))

    def test_complete_absence_queues_old_invoice_with_approved_date_only(self):
        move = self.invoice(age=10); before = (move.invoice_date, move.amount_total, move.amount_tax, move.state)
        job, client, _ = self.review(move)
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.historical_submission_verified)
        self.assertEqual(job.issue_date_policy, 'current')
        self.assertFalse(job.attempted_at or move.e_invoice_uuid)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.state))
        client.request.assert_not_called()

    def test_selected_canary_scans_full_history_without_trusting_partial_index(self):
        move = self.invoice(age=10)
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.historical_canary_move_ids', json.dumps([move.id]))
        job, _, candidates = self.review(move, proof=False)
        self.assertEqual(job.state, 'queued')
        proof = candidates.call_args.args[1]
        self.assertEqual(proof['from'], proof['to'])
        self.assertEqual(str(proof['from'].date()), '2025-12-01')

    def test_existing_approval_is_restored_without_another_post(self):
        move = self.invoice(); before = (move.invoice_date, move.amount_total, move.state)
        move.write({'e_invoice_uuid': 'old-invalid-copy', 'e_invoice_status': 'Invalid', 'e_invoice_sent': True})
        move.eta_job_ids.correction_priority_at = fields.Datetime.now()
        raw = {'uuid': 'original-approved', 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)}
        job, client, _ = self.review(move, [raw])
        self.assertEqual((job.state, move.e_invoice_uuid), ('valid', 'original-approved'))
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.state))
        self.assertEqual(move.l10n_eg_uuid, 'original-approved')
        self.assertFalse(job.correction_priority_at)
        client.request.assert_not_called()

    def test_generated_amount_mismatch_is_stopped_before_authority_checks(self):
        move = self.invoice(); job = move.eta_job_ids; source = self.document(move)
        source['totalAmount'] = 101
        job.write({'state': 'review', 'historical_review': True})
        client = MagicMock()
        with patch.object(type(move), 'currency_id', self.env.ref('base.EGP')), \
                patch.object(type(job), '_historical_source', return_value=source), \
                patch.object(type(job), '_history_snapshot') as proof:
            job._review_historical(client)
        self.assertEqual(job.state, 'blocked'); self.assertIn('serialization', job.last_error)
        self.assertEqual(move.amount_total, 100); proof.assert_not_called(); client.request.assert_not_called()

    def test_receipt_matching_preserves_withholding_tax_signs(self):
        move = self.invoice(); move.button_draft()
        withholding = self.env['account.tax'].create({'name': 'History withholding', 'amount': -10,
            'amount_type': 'percent', 'type_tax_use': 'sale', 'company_id': self.company.id})
        move.invoice_line_ids.tax_ids = withholding
        move.action_post(); self.assertEqual(move.amount_total, 90)
        source = self.document(move); source.update(totalAmount=90, netAmount=100,
            taxTotals=[{'taxType': 'T4', 'amount': 10}])
        raw = {'document': source}
        with patch.object(type(self.company), 'vat', '123456789'), \
                patch.object(type(self.env['product.product']), 'search_count', return_value=0):
            self.assertTrue(move.eta_job_ids._historical_matches(raw, source))

    def test_approved_source_mismatch_keeps_original_identifiers_and_holds(self):
        move = self.invoice(); move.e_invoice_uuid = 'known-copy'
        raw = {'uuid': 'original-approved', 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)}
        raw['document']['totalAmount'] = 200
        job, _, _ = self.review(move, [raw], match=False)
        self.assertEqual(job.state, 'blocked'); self.assertEqual(move.e_invoice_uuid, 'known-copy')
        self.assertIn('totalAmount', job.last_error)

    def test_multiple_approvals_and_cancelled_originals_are_never_reissued(self):
        for statuses in (['Valid', 'Valid'], ['Cancelled']):
            move = self.invoice()
            receipts = [{'uuid': 'candidate-%s' % i, 'internalId': move.name, 'status': status, 'document': self.document(move)} for i, status in enumerate(statuses)]
            job, _, _ = self.review(move, receipts)
            self.assertEqual(job.state, 'blocked'); self.assertFalse(job.historical_submission_verified)

    def test_unchanged_receiver_rejection_remains_an_error(self):
        move = self.invoice()
        raw = {'uuid': 'invalid-receipt', 'internalId': move.name, 'status': 'Invalid', 'document': self.document(move),
               'validationResults': {'errorCode': 'Err04', 'innerError': [{'errorCode': 'NI310', 'error': 'Invalid customer ID'}]}}
        job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'invalid'); self.assertIn('NI310', job.last_error)
        self.assertFalse(job.historical_submission_verified)

    def test_optional_id_only_rejection_is_recovered_after_complete_history(self):
        move = self.invoice(); source = self.document(move); source['receiver']['id'] = '1'
        before = (move.invoice_date, move.amount_total, move.amount_tax)
        raw = {'uuid': 'bad-id', 'internalId': move.name, 'status': 'Invalid', 'document': source,
               'validationResults': {'errorCode': 'Err04', 'innerError': [{'errorCode': 'NI310'}, {'errorCode': 'SF307'}]}}
        with patch.object(self, 'document', return_value=source):job, client, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.omit_optional_receiver_id)
        self.assertTrue(job.historical_submission_verified)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax))

        client.request.assert_not_called()
        self.assertTrue(self.env['ir.attachment'].search_count([('res_model', '=', 'account.move'), ('res_id', '=', move.id)]))

    def test_enrollment_preserves_a_durable_unknown_attempt_and_future_retry(self):
        move = self.invoice(age=3); job = move.eta_job_ids
        payload = json.dumps({'documents': [self.document(move)]})
        job.write({'state': 'unknown', 'payload': payload,
                   'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
                   'attempted_at': fields.Datetime.now()-timedelta(hours=25), 'attempts': 1,
                   'next_attempt': fields.Datetime.now()+timedelta(minutes=20),
                   'last_error': 'Lost response; original outcome is unknown.'})
        keys = ['state','payload','payload_hash','attempted_at','attempts','next_attempt',
                'last_error','historical_fingerprint','historical_review']
        before = job.read(keys)
        self.env['ir.config_parameter'].sudo().set_param(
            'tradeline_eta_reliability.historical_recovery_database', self.env.cr.dbname)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Enrollment sent HTTP')):
            job._enroll_historical(move_ids=move.ids)
        self.assertEqual(before, job.read(keys))

    def test_enrollment_preserves_documented_duplicate_cooldown_and_retained_bytes(self):
        self.env['ir.config_parameter'].sudo().set_param(
            'tradeline_eta_reliability.historical_recovery_database', self.env.cr.dbname)
        for offset in (-1, 20):
            move = self.invoice(); job = move.eta_job_ids
            payload = json.dumps({'documents': [self.document(move)]})
            digest = hashlib.sha256(payload.encode()).hexdigest()
            deadline = fields.Datetime.now()+timedelta(minutes=offset)
            job.write({'state': 'unknown', 'payload': payload, 'payload_hash': digest,
                       'attempted_at': fields.Datetime.now()-timedelta(hours=1), 'attempts': 1,
                       'duplicate_retry_at': deadline, 'duplicate_payload_hash': digest,
                       'next_attempt': deadline, 'last_error': 'ETA DuplicateSubmission cooldown.'})
            keys = ['state','payload','payload_hash','attempted_at','attempts','next_attempt',
                    'duplicate_retry_at','duplicate_payload_hash','last_error','historical_fingerprint']
            before = job.read(keys)
            with patch('requests.sessions.Session.request', side_effect=AssertionError('Enrollment sent HTTP')):
                job._enroll_historical(move_ids=move.ids)
            self.assertEqual(before, job.read(keys))

    def test_historical_absence_after_25_hours_cannot_release_an_uncertain_attempt(self):
        move = self.invoice(age=3); job = move.eta_job_ids
        payload = json.dumps({'documents': [self.document(move)]})
        attempted = fields.Datetime.now()-timedelta(hours=25)
        job.write({'payload': payload, 'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
                   'attempted_at': attempted, 'attempts': 1, 'last_error': 'Lost response.'})
        before = (move.invoice_date,move.amount_total,move.amount_tax,job.payload,job.payload_hash,job.attempted_at,job.attempts)
        job, client, candidates = self.review(move)
        self.assertEqual(job.state, 'unknown'); self.assertFalse(job.historical_submission_verified)
        self.assertEqual(before,(move.invoice_date,move.amount_total,move.amount_tax,job.payload,job.payload_hash,job.attempted_at,job.attempts))
        candidates.assert_not_called(); client.request.assert_not_called()

    def test_older_approval_cannot_replace_a_newer_uncertain_request_during_history_review(self):
        move = self.invoice(age=3); job = move.eta_job_ids
        current = self.document(move); current['signatures'] = [{'signatureType':'I','value':'new-request'}]
        old = json.loads(json.dumps(current)); old['signatures'][0]['value'] = 'old-request'
        payload = json.dumps({'documents':[current]})
        job.write({'payload':payload,'payload_hash':hashlib.sha256(payload.encode()).hexdigest(),
                   'attempted_at':fields.Datetime.now(),'attempts':1})
        receipt = {'uuid':'old-approval','internalId':move.name,'status':'Valid','document':old}
        with patch.object(self,'document',return_value=current):
            job, client, candidates = self.review(move,[receipt])
        self.assertEqual(job.state,'unknown'); self.assertEqual(job.payload,payload)
        self.assertEqual(job.attempts,1); self.assertFalse(move.e_invoice_uuid)
        candidates.assert_not_called(); client.request.assert_not_called()

    def test_legacy_sent_flag_does_not_expire_into_permission_to_submit(self):
        move = self.invoice(age=3); job = move.eta_job_ids
        payload = json.dumps({'documents':[self.document(move)]})
        move.write({'e_invoice_sent':True,'e_invoice_date':fields.Datetime.now()-timedelta(hours=25)})
        job.write({'payload':payload,'payload_hash':hashlib.sha256(payload.encode()).hexdigest()})
        job, client, _ = self.review(move)
        self.assertEqual(job.state,'unknown'); self.assertEqual(job.payload,payload)
        self.assertTrue(move.e_invoice_sent); self.assertFalse(job.attempted_at)
        self.assertFalse(job.historical_submission_verified); client.request.assert_not_called()

    def test_manual_refresh_cannot_route_a_linked_unknown_attempt_into_history(self):
        move = self.invoice(); self.native_conflict(move); job = move.eta_job_ids
        job.write({'state':'unknown','payload':'retained signed request','attempts':1,
                   'attempted_at':fields.Datetime.now(),'historical_review':True,
                   'next_attempt':fields.Datetime.now()+timedelta(minutes=20)})
        keys=['state','payload','attempts','attempted_at','next_attempt','historical_review',
              'historical_submission_verified','duplicate_retry_at','duplicate_payload_hash']
        before=job.read(keys)
        with patch('requests.sessions.Session.request',side_effect=AssertionError('Manual refresh sent HTTP')):
            job.action_recheck()
        self.assertEqual(before,job.read(keys))

    def test_unknown_attempt_uses_request_reconciliation_despite_a_legacy_history_flag(self):
        move=self.invoice();job=move.eta_job_ids
        payload=json.dumps({'documents':[self.document(move)]})
        job.write({'state':'unknown','payload':payload,'attempted_at':fields.Datetime.now(),
                   'attempts':1,'historical_review':True})
        client=MagicMock()
        client.request.return_value={'result':[],'metadata':{'continuationToken':'EndofResultSet'}}
        with patch.object(type(job),'_review_historical',side_effect=AssertionError('Uncertain attempt entered history')):
            job._refresh(client)
        self.assertEqual(job.state,'unknown');self.assertEqual(job.payload,payload)
        self.assertFalse(job.historical_review);self.assertEqual(job.attempts,1)
        self.assertTrue(client.request.called)
        self.assertTrue(all(c.args[0]=='GET' for c in client.request.call_args_list))

    def test_enrollment_preserves_attempt_count_when_timestamp_is_unavailable(self):
        move=self.invoice();job=move.eta_job_ids
        job.write({'state':'unknown','attempts':1,'first_submission_candidate':True})
        self.env['ir.config_parameter'].sudo().set_param(
            'tradeline_eta_reliability.historical_recovery_database',self.env.cr.dbname)
        with patch('requests.sessions.Session.request',side_effect=AssertionError('Enrollment sent HTTP')):
            job._enroll_historical(move_ids=move.ids)
        self.assertEqual(job.state,'unknown');self.assertFalse(job.historical_fingerprint)
        self.assertEqual(job.attempts,1);self.assertFalse(job.attempted_at)

    def test_history_cannot_clear_attempt_count_when_timestamp_is_missing(self):
        move=self.invoice();job=move.eta_job_ids
        payload=json.dumps({'documents':[self.document(move)]})
        job.write({'attempts':1,'payload':payload,'first_submission_candidate':True})
        job,client,candidates=self.review(move)
        self.assertEqual(job.state,'unknown');self.assertEqual(job.attempts,1)
        self.assertFalse(job.attempted_at);self.assertEqual(job.payload,payload)
        self.assertFalse(job.historical_submission_verified)
        client.request.assert_not_called();candidates.assert_not_called()

    def test_explicitly_rejected_unsent_job_still_enters_complete_history_recovery(self):
        move=self.invoice();job=move.eta_job_ids
        job.write({'state':'blocked','safe_to_retry':True,'attempted_at':fields.Datetime.now(),
                   'attempts':1,'last_error':'ETA rejected the submission (2). {"code":"2"}'})
        self.env['ir.config_parameter'].sudo().set_param(
            'tradeline_eta_reliability.historical_recovery_database',self.env.cr.dbname)
        with patch('requests.sessions.Session.request',side_effect=AssertionError('Enrollment sent HTTP')):
            job._enroll_historical(move_ids=move.ids)
        self.assertEqual(job.state,'review');self.assertTrue(job.historical_fingerprint)
        self.assertTrue(job.safe_to_retry);self.assertEqual(job.attempts,1)

    def test_optional_id_recovery_rejects_mixed_product_errors_and_required_ids(self):
        move = self.invoice(); source = self.document(move); source['receiver']['id'] = '1'; job = move.eta_job_ids
        ni = {'innerError': [{'errorCode': 'NI303'}]}
        self.assertTrue(job._optional_person_id_rejection(source, source, ni))
        mixed = {'innerError': [{'errorCode': 'NI303'}, {'errorCode': 'CV302'}]}
        self.assertFalse(job._optional_person_id_rejection(source, source, mixed))
        for change in ({'type': 'B'}, {'type': 'F'}, {'address': {'country': 'US'}}):
            other = json.loads(json.dumps(source)); other['receiver'].update(change)
            self.assertFalse(job._optional_person_id_rejection(other, source, ni))
        high = json.loads(json.dumps(source)); high.update(totalAmount=25000, netAmount=25000)
        self.assertFalse(job._optional_person_id_rejection(high, source, ni))
        raw = {'uuid': 'mixed', 'internalId': move.name, 'status': 'Invalid', 'document': source, 'validationResults': mixed}
        with patch.object(self, 'document', return_value=source), patch.object(type(job), '_catalogue_code_approved', return_value=False):
            job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'invalid'); self.assertFalse(job.omit_optional_receiver_id)

    def test_optional_id_recovery_does_not_bypass_unknown_or_incomplete_proof(self):
        move = self.invoice(); job = move.eta_job_ids; source = self.document(move); source['receiver']['id'] = '1'
        job.write({'attempted_at': fields.Datetime.now(), 'payload': json.dumps({'documents': [source]}),
            'last_error': 'ETA rejected the submission (1). ' + json.dumps({'code': '1', 'details': [{'code': 'NI310'}]})})
        with patch.object(self, 'document', return_value=source):job, client, _ = self.review(move)
        self.assertEqual(job.state, 'unknown'); self.assertFalse(job.omit_optional_receiver_id)
        self.assertTrue(job.last_error.startswith('ETA rejected the submission (1).'))
        self.assertTrue(job.attempted_at); client.request.assert_not_called()
        job.write({'safe_to_retry': True, 'last_error': 'ETA rejected the submission (1). ' + json.dumps({'code': '1', 'details': [{'code': 'NI310'}]})})
        with patch.object(self, 'document', return_value=source):job, client, _ = self.review(move, proof=False)
        self.assertEqual(job.state, 'review'); self.assertFalse(job.omit_optional_receiver_id)
        client.request.assert_not_called()
        with patch.object(self, 'document', return_value=source):job, client, _ = self.review(move)
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.omit_optional_receiver_id)
        self.assertFalse(job.attempted_at); client.request.assert_not_called()

    def test_approved_anonymous_person_receipt_keeps_strict_nonempty_identity_checks(self):
        move = self.invoice(); job = move.eta_job_ids; original = self.document(move)
        current = json.loads(json.dumps(original)); current['receiver']['id'] = '1'
        with patch.object(type(self.company), 'vat', '123456789'), patch.object(type(self.env['product.product']), 'search_count', return_value=0):
            self.assertTrue(job._historical_matches({'status': 'Valid', 'document': original}, current))
            self.assertFalse(job._historical_matches({'status': 'Submitted', 'document': original}, current))
            conflicting = json.loads(json.dumps(original)); conflicting['receiver']['id'] = '12345678901234'
            self.assertFalse(job._historical_matches({'status': 'Valid', 'document': conflicting}, current))
            current['receiver']['name'] = 'Different person'
            self.assertFalse(job._historical_matches({'status': 'Valid', 'document': original}, current))
        self.assertEqual(original['receiver']['id'], '')

    def test_optional_id_policy_does_not_apply_to_other_invalid_validation_steps(self):
        move = self.invoice(); job = move.eta_job_ids; doc = self.document(move); doc['receiver']['id'] = '1'
        profile = {'status': 'Invalid', 'validationSteps': [{'name': 'Step-05. TaxpayerProfile Validator', 'status': 'Invalid'}]}
        self.assertTrue(job._optional_person_id_rejection(doc, doc, profile))
        profile['validationSteps'].append({'name': 'Step-03. ITIDA Signature Validator', 'status': 'Invalid'})
        self.assertFalse(job._optional_person_id_rejection(doc, doc, profile))

    def test_date_only_rejection_is_recoverable_after_complete_history(self):
        move = self.invoice(age=10); move.write({'e_invoice_uuid': 'date-rejection', 'e_invoice_status': 'Invalid', 'e_invoice_sent': True})
        raw = {'uuid': 'date-rejection', 'internalId': move.name, 'status': 'Invalid', 'document': self.document(move),
               'validationResults': {'errorCode': 'Err01', 'innerError': [{'errorCode': 'CF313'}]}}
        job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'queued'); self.assertEqual(job.issue_date_policy, 'current')
        self.assertFalse(move.e_invoice_uuid); self.assertTrue(job.historical_submission_verified)

    def test_recent_uncertain_post_stays_in_reconciliation_window(self):
        move = self.invoice(); job = move.eta_job_ids
        job.attempted_at = fields.Datetime.now(); before = job.attempted_at
        job, _, _ = self.review(move)
        self.assertEqual(job.state, 'unknown'); self.assertEqual(job.attempted_at, before)
        self.assertFalse(job.historical_submission_verified)

    def test_manual_retry_cannot_bypass_incomplete_historical_proof(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'state': 'blocked', 'historical_fingerprint': job._historical_financial_fingerprint(),
                   'historical_reviewed_at': fields.Datetime.now(), 'historical_submission_verified': False})
        job.action_recheck(); client = MagicMock()
        with patch.object(type(move), 'currency_id', self.env.ref('base.EGP')), \
                patch.object(type(job), '_historical_source', return_value=self.document(move)), \
                patch.object(type(job), '_history_snapshot', return_value=None):
            job._submit(client)
        self.assertEqual(job.state, 'review'); client.request.assert_not_called()

    def test_stale_queue_proof_is_refreshed_before_any_post(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'historical_fingerprint': job._historical_financial_fingerprint(), 'historical_submission_verified': True,
                   'historical_reviewed_at': fields.Datetime.now() - timedelta(minutes=16)})
        client = MagicMock()
        with patch.object(type(move), 'currency_id', self.env.ref('base.EGP')), \
                patch.object(type(job), '_historical_source', return_value=self.document(move)), \
                patch.object(type(job), '_history_snapshot', return_value=None):
            job._submit(client)
        self.assertEqual(job.state, 'review'); client.request.assert_not_called()

    def test_history_pagination_requires_explicit_end_marker(self):
        move = self.invoice(); job = move.eta_job_ids; client = MagicMock()
        client.request.return_value = {'result': [], 'metadata': {}}
        proof = {'receipts': {}, 'to': fields.Datetime.now() - timedelta(minutes=1)}
        with self.assertRaises(EtaError):job._history_candidates(client, proof)
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def test_duplicate_reference_is_checked_even_outside_cached_index(self):
        move = self.invoice(); job = move.eta_job_ids; client = MagicMock()
        original = 'ORIGINAL12345678901234567890'
        client.request.side_effect = [
            {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}},
            {'uuid': 'copy', 'internalId': move.name, 'status': 'Invalid', 'document': self.document(move), 'validationResults': {'errorCode': 'DS301', 'error': 'Duplicate UUID: ' + original}},
            {'uuid': original, 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)}]
        result = job._history_candidates(client, {'receipts': {'copy': 'Invalid'}, 'to': fields.Datetime.now() - timedelta(minutes=1)})
        self.assertEqual([r['uuid'] for r in result], ['copy', original])
        self.assertTrue(all(call.args[0] == 'GET' for call in client.request.call_args_list))

    def test_historical_pages_and_raw_receipts_keep_transport_rate_limits(self):
        move = self.invoice(); job = move.eta_job_ids; client = EtaClient(self.company); client.token = 'test-token'
        clock = [100.0]; starts = []
        responses = [
            {'result': [], 'metadata': {'continuationToken': 'next-page'}},
            {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}},
            {'uuid': 'approved', 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)}]
        def request(method, url, **kwargs):
            self.assertEqual(method, 'GET')
            starts.append(clock[0]); clock[0] += .2
            response = MagicMock(); response.ok = True; response.json.return_value = responses.pop(0)
            return response
        def sleep(seconds):
            clock[0] += seconds
        try:
            with patch.object(client, '_authorize'), patch.object(client.session, 'request', side_effect=request), \
                    patch('odoo.addons.tradeline_eta_reliability.models.client.time.monotonic', side_effect=lambda: clock[0]), \
                    patch('odoo.addons.tradeline_eta_reliability.models.client.time.sleep', side_effect=sleep):
                result = job._history_candidates(client, {'receipts': {'approved': 'Valid'},
                    'to': fields.Datetime.now() - timedelta(minutes=1)})
            self.assertEqual([r['uuid'] for r in result], ['approved'])
            self.assertEqual(len(starts), 3)
            self.assertGreaterEqual(starts[0], 102.1)
            self.assertGreaterEqual(starts[1] - starts[0], 2.1)
            self.assertGreaterEqual(starts[2] - starts[1], .6)
        finally:
            client.close()

    def test_history_index_cannot_cross_companies_or_databases(self):
        move = self.invoice(); job = move.eta_job_ids
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'proof.sqlite3')
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript('CREATE TABLE meta(key TEXT,value TEXT);CREATE TABLE scans(company INTEGER,history_from TEXT,history_to TEXT,complete INTEGER,updated_at TEXT);CREATE TABLE receipts(company INTEGER,uuid TEXT,invoice TEXT,status TEXT);')
                db.execute('INSERT INTO meta VALUES(?,?)', ['database', 'wrong-database'])
            with patch('odoo.addons.tradeline_eta_reliability.models.historical_recovery.HISTORY_INDEX', path):
                with self.assertRaises(UserError):job._history_snapshot()
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute("UPDATE meta SET value=? WHERE key='database'", [self.env.cr.dbname])
                    db.execute('INSERT INTO scans VALUES(?,?,?,?,?)', [self.company.id, '2025-12-01', '2026-10-29', 0, str(fields.Datetime.now())])
                self.assertIsNone(job._history_snapshot())

    def test_corrected_source_reenters_automatic_historical_review(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'state': 'blocked', 'historical_fingerprint': job._historical_financial_fingerprint(),
                   'historical_reviewed_at': fields.Datetime.now() - timedelta(minutes=5), 'historical_source_hash': 'prior-source'})
        with patch.object(type(job), '_historical_source', return_value=self.document(move)):
            job._requeue_changed_historical()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertFalse(job.historical_submission_verified)

    def test_status_only_write_does_not_loop_an_unchanged_rejection(self):
        move = self.invoice(); job = move.eta_job_ids; source = self.document(move)
        digest = hashlib.sha256(json.dumps(fiscal(source), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        job.write({'state': 'invalid', 'historical_fingerprint': job._historical_financial_fingerprint(),
                   'historical_reviewed_at': fields.Datetime.now() - timedelta(minutes=5), 'historical_source_hash': digest})
        with patch.object(type(job), '_historical_source', return_value=source):
            job._requeue_changed_historical()
        self.assertEqual(job.state, 'invalid'); self.assertFalse(job.historical_review)

    def test_cached_rejection_uses_receipt_check_time_when_review_checkpoint_is_missing(self):
        move = self.invoice(); job = move.eta_job_ids
        retry_at = fields.Datetime.now() + timedelta(minutes=15)
        job.write({'state': 'invalid', 'historical_fingerprint': job._historical_financial_fingerprint(),
                   'checked_at': fields.Datetime.now() - timedelta(minutes=5),
                   'historical_source_hash': 'prior-source', 'authority_retry_at': retry_at})
        self.assertFalse(job.historical_reviewed_at)
        with patch.object(type(job), '_historical_source', return_value=self.document(move)):
            job._requeue_changed_historical()
        self.assertEqual(job.state, 'review')
        self.assertEqual(job.next_attempt, retry_at)

    def test_completed_history_is_bound_to_taxpayer_and_environment(self):
        move = self.invoice(); job = move.eta_job_ids; rin = '123456789'
        scope = hashlib.sha256((self.company.config_type + '|' + rin).encode()).hexdigest()
        with TemporaryDirectory() as folder:
            path = str(Path(folder) / 'proof.sqlite3')
            with closing(sqlite3.connect(path)) as db, db:
                db.executescript('CREATE TABLE meta(key TEXT PRIMARY KEY,value TEXT);CREATE TABLE scans(company INTEGER,history_from TEXT,history_to TEXT,complete INTEGER,updated_at TEXT);CREATE TABLE receipts(company INTEGER,uuid TEXT,invoice TEXT,status TEXT);')
                db.execute('INSERT INTO meta VALUES(?,?)', ['database', self.env.cr.dbname])
                db.execute('INSERT INTO scans VALUES(?,?,?,?,?)', [self.company.id, '2025-12-01', '2026-10-29', 1, str(fields.Datetime.now())])
                db.execute('INSERT INTO receipts VALUES(?,?,?,?)', [self.company.id, 'own-uuid', move.name, 'Invalid'])
                db.execute('INSERT INTO receipts VALUES(?,?,?,?)', [self.company.id + 100, 'other-company', move.name, 'Valid'])
            with patch('odoo.addons.tradeline_eta_reliability.models.historical_recovery.HISTORY_INDEX', path), \
                    patch.object(type(self.company), 'vat', rin):
                with self.assertRaises(UserError):job._history_snapshot()
                with closing(sqlite3.connect(path)) as db, db:
                    db.execute('INSERT INTO meta VALUES(?,?)', ['scope:%s' % self.company.id, scope])
                self.assertEqual(job._history_snapshot()['receipts'], {'own-uuid': 'Invalid'})

    def test_wrong_authority_receipt_identity_cannot_be_reconciled(self):
        move = self.invoice(); job = move.eta_job_ids; client = MagicMock()
        client.request.side_effect = [{'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}},
                                     {'uuid': 'wrong-uuid', 'internalId': move.name, 'status': 'Valid'}]
        with self.assertRaises(UserError):job._history_candidates(client, {'receipts': {'expected-uuid': 'Valid'}, 'to': fields.Datetime.now() - timedelta(minutes=1)})
        self.assertFalse(move.e_invoice_uuid)

    def test_failed_history_review_is_visible_in_operations_attention(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'state': 'review', 'historical_review': True, 'failures': 1, 'last_error': 'Authority history scan stopped advancing.'})
        self.assertTrue(job.needs_attention)
        self.assertIn(job, self.env['tradeline.eta.job'].search([('needs_attention', '=', True)]))
        self.assertIn('IT must restore', job.required_action)

    def test_restored_original_does_not_keep_a_rejected_attempt_timestamp(self):
        move = self.invoice(age=10); job = move.eta_job_ids
        job.write({'issue_date_policy': 'current', 'current_issue_datetime': fields.Datetime.now(),
                   'issue_date_approved_by': self.env.uid, 'issue_date_approved_at': fields.Datetime.now(), 'issue_date_approval_note': 'Test approval'})
        raw = {'uuid': 'old-approved-original', 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)}
        job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'valid'); self.assertFalse(job.current_issue_datetime)
        self.assertEqual(job.issue_date_policy, 'invoice')
        self.assertEqual(json.loads(job.payload)['documents'][0]['dateTimeIssued'], raw['document']['dateTimeIssued'])

    def test_fiscal_matching_allows_only_verified_metadata_and_subcent_money(self):
        move = self.invoice(); original = self.document(move); current = json.loads(json.dumps(original))
        current['totalAmount'] += .004
        self.assertTrue(match_document(original, current))
        current['invoiceLines'][0]['quantity'] += .004
        self.assertFalse(match_document(original, current))
        current = json.loads(json.dumps(original)); current['receiver']['id'] = '12345678901234'
        self.assertFalse(match_document(original, current))
        current = json.loads(json.dumps(original)); current['invoiceLines'][0]['itemCode'] = 'OTHER'
        self.assertFalse(match_document(original, current, safe_codes=['TEST', 'OTHER']))
        current = json.loads(json.dumps(original)); current['invoiceLines'][0]['description'] = 'Updated label'
        self.assertFalse(match_document(original, current)); self.assertTrue(match_document(original, current, safe_codes=['TEST']))
        self.assertEqual(leaf_codes({'errorCode': 'Err01', 'innerError': [{'errorCode': 'CF313'}]}), ['CF313'])

    def preflight(self, move, receipts=(), proof=True):
        job = move.eta_job_ids
        doc = self.document(move)
        job.payload = json.dumps({'documents': [doc]})
        history = {'from': fields.Datetime.now() - timedelta(days=400),
                   'to': fields.Datetime.now() - timedelta(minutes=1), 'receipts': {}} if proof else None
        stack = ExitStack()
        stack.enter_context(patch.object(type(job), '_historical_source', return_value=doc))
        stack.enter_context(patch.object(type(job), '_submission_source', return_value=doc))
        stack.enter_context(patch.object(type(job), '_history_snapshot', return_value=history))
        stack.enter_context(patch.object(type(job), '_history_candidates', return_value=list(receipts)))
        stack.enter_context(patch.object(type(job), '_historical_matches', return_value=True))
        stack.enter_context(patch.object(type(move), 'currency_id', self.env.ref('base.EGP')))
        return job, doc, stack

    def test_new_invoice_also_requires_complete_authority_proof_before_post(self):
        move = self.invoice(); job, doc, stack = self.preflight(move, proof=False)
        client = MagicMock()
        with stack, self.assertRaises(EtaError):
            job._submit(client)
        client.request.assert_not_called()
        self.assertFalse(job.attempted_at)

    def test_approval_arriving_after_historical_review_prevents_post(self):
        move = self.invoice(); doc = self.document(move)
        raw = {'uuid': 'late-approval', 'internalId': move.name, 'status': 'Valid', 'document': doc}
        job, _, stack = self.preflight(move, [raw])
        job.write({'historical_fingerprint': job._historical_financial_fingerprint(),
            'historical_submission_verified': True, 'historical_reviewed_at': fields.Datetime.now(),
            'authority_receipt_hash': job._receipt_set_hash([])})
        client = MagicMock()
        with stack:
            job._submit(client)
        self.assertEqual(job.state, 'valid'); self.assertEqual(move.e_invoice_uuid, 'late-approval')
        client.request.assert_not_called(); self.assertFalse(job.attempted_at)

    def test_new_invoice_with_complete_absence_posts_only_after_preflight(self):
        move = self.invoice(); job, doc, stack = self.preflight(move)
        client = MagicMock(); client.request.return_value = {
            'acceptedDocuments': [{'internalId': move.name, 'uuid': 'first-approval'}]}
        with stack, patch.object(self.env.cr, 'commit'):
            job._submit(client)
        self.assertEqual(job.state, 'accepted')
        self.assertEqual(client.request.call_args.args[:2], ('POST', '/api/v1.0/documentsubmissions'))

    def test_preflight_changed_invalid_set_reenters_review_without_post(self):
        move = self.invoice(); doc = self.document(move)
        raw = {'uuid': 'rejection', 'internalId': move.name, 'status': 'Invalid', 'document': doc,
               'validationResults': {'errorCode': 'NI310'}}
        job, _, stack = self.preflight(move, [raw]); client = MagicMock()
        with stack:
            job._submit(client)
        self.assertEqual(job.state, 'invalid'); self.assertFalse(job.attempted_at)
        client.request.assert_not_called()

    def test_preflight_known_rejection_proof_does_not_loop_forever(self):
        move = self.invoice(); old = self.document(move); old['dateTimeIssued'] = '2000-01-01T00:00:00Z'
        raw = {'uuid': 'date-rejection', 'internalId': move.name, 'status': 'Invalid', 'document': old,
               'validationResults': {'errorCode': 'CF313'}}
        job, doc, stack = self.preflight(move, [raw])
        job.write({'historical_submission_verified': True, 'authority_receipt_hash': job._receipt_set_hash([raw])})
        with stack:
            self.assertTrue(job._preflight_submission(MagicMock()))

    def test_receipt_from_another_taxpayer_cannot_mark_invoice_valid(self):
        move = self.invoice(); doc = self.document(move); doc['issuer']['id'] = '987654321'
        with self.assertRaisesRegex(UserError, 'issuer'):
            move.eta_job_ids._apply_remote({'uuid': 'wrong-taxpayer', 'internalId': move.name, 'status': 'Valid', 'document': doc})
        self.assertFalse(move.e_invoice_uuid)

    def test_ledger_change_after_durable_marker_retains_unknown_without_http(self):
        move = self.invoice(); job, _, stack = self.preflight(move); client = MagicMock()
        def changed():
            self.env.cr.execute('UPDATE account_move SET name=%s WHERE id=%s', ['CHANGED', move.id])
        # TransactionCase.assertRaises adds a savepoint rollback; use an
        # explicit catch to inspect the marker with the commit mocked here.
        with stack, patch.object(self.env.cr, 'commit', side_effect=changed):
            try:
                job._submit(client)
            except EtaError as caught:
                self.assertIn('before document transmission', str(caught))
                self.assertEqual(caught.prepost_abort['reason'], 'source_changed')
            else:
                self.fail('A changed ledger identity reached ETA transmission')
        self.assertEqual(job.state, 'unknown'); self.assertTrue(job.attempted_at)
        client.request.assert_not_called()

    def test_legacy_sample_sender_never_posts_a_tax_document(self):
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Legacy test sent HTTP')):
            with self.assertRaisesRegex(UserError, 'sample-document'):
                self.company.test_call_e_invoice_api()

    def test_missing_custom_credentials_cannot_fall_back_to_native_sender(self):
        move = self.invoice(); self.company.client_secret = False
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Native sender sent HTTP')):
            result = self.env.ref('l10n_eg_edi_eta.edi_eg_eta')._l10n_eg_edi_post_invoice(move)
        self.assertEqual(result[move]['blocking_level'], 'error')
        self.assertIn('credentials', result[move]['error'])

    def test_catalogue_approval_is_exact_active_and_requester_scoped(self):
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc)
        publication = {'itemCode': 'EG-OTHER-ITEM', 'active': True}
        row = {'itemCode': 'EG-OTHER-ITEM', 'status': 'Approved', 'active': True,
               'requesterTaxpayer': {'rin': '123456789'}}
        self.assertTrue(approved_usage(publication, {'result': [row]}, 'EG-OTHER-ITEM', '123456789', now))
        for change in ({'status': 'Submitted'}, {'active': False}, {'requesterTaxpayer': {'rin': '987654321'}},
                       {'itemCode': 'EG-DIFFERENT'}, {'activeTo': '2000-01-01T00:00:00Z'}):
            self.assertFalse(approved_usage(publication, {'result': [dict(row, **change)]}, 'EG-OTHER-ITEM', '123456789', now))
        self.assertFalse(approved_usage(dict(publication, active=False), {'result': [row]}, 'EG-OTHER-ITEM', '123456789', now))
        proof = {'scope': 'uat|123456789|EGS|EG-OTHER-ITEM', 'publication': publication, 'usage': {'result': [row]}}
        unrelated = dict(row, itemCode='EG-UNRELATED', codeUsageRequestID=999)
        foreign = dict(row, requesterTaxpayer={'rin': '987654321'}, codeUsageRequestID=1000)
        self.assertEqual(approval_identity(proof), approval_identity(dict(proof, usage={'result': [row, unrelated, foreign]})))

    def test_approved_code_can_release_old_cv302_but_not_a_mixed_id_error(self):
        move = self.invoice(); doc = self.document(move)
        raw = {'uuid': 'code-rejection', 'internalId': move.name, 'status': 'Invalid', 'document': doc,
               'validationResults': {'errorCode': 'CV302'}}
        with patch.object(type(move.eta_job_ids), '_catalogue_code_approved', return_value=True):
            job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.authority_receipt_hash)
        raw['validationResults'] = {'details': [{'errorCode': 'CV302'}, {'errorCode': 'NI310'}]}
        with patch.object(type(job), '_catalogue_code_approved', return_value=True):
            job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'invalid')

    def test_unrelated_label_change_does_not_release_unchanged_bad_code(self):
        move = self.invoice(); old = self.document(move); old['invoiceLines'][0]['description'] = 'Old label'
        raw = {'uuid': 'bad-code', 'internalId': move.name, 'status': 'Invalid', 'document': old,
               'validationResults': {'errorCode': 'CV302'}}
        with patch.object(type(move.eta_job_ids), '_catalogue_code_approved', return_value=False):
            job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'invalid')

    def test_same_taxpayer_across_companies_shares_invoice_number_namespace(self):
        move = self.invoice(); egp = self.env.ref('base.EGP')
        def sibling(vat, code):
            values = {'name': 'Namespace sibling ' + code, 'is_company': True, 'vat': vat,
                      'country_id': self.env.ref('base.eg').id}
            for key, value in [('company_size', 'small'), ('company_device', 1)]:
                if key in self.env['res.partner']._fields:
                    values[key] = value
            partner = self.env['res.partner'].with_context(no_vat_validation=True).create(values)
            company = self.env['res.company'].create({'name': values['name'], 'partner_id': partner.id,
                'currency_id': egp.id, 'config_type': 'uat', 'client_id': 'other-client', 'client_secret': 'other-secret',
                'activity_code_id': self.company.activity_code_id.id, 'type_code_id': self.company.type_code_id.id,
                'sub_type_code_id': self.company.sub_type_code_id.id})
            receivable = self.env['account.account'].with_company(company).create({'name': 'Sibling receivable',
                'code': code + 'RCV', 'account_type': 'asset_receivable', 'reconcile': True,
                'company_ids': [Command.set(company.ids)]})
            income = self.env['account.account'].with_company(company).create({'name': 'Sibling income',
                'code': code + 'INC', 'account_type': 'income', 'company_ids': [Command.set(company.ids)]})
            self.partner.with_company(company).property_account_receivable_id = receivable
            journal = self.env['account.journal'].create({'name': 'Sibling sale', 'code': code, 'type': 'sale',
                'company_id': company.id, 'edi_format_ids': [Command.clear()]})
            invoice = self.env['account.move'].with_company(company).create({'move_type': 'out_invoice',
                'journal_id': journal.id, 'partner_id': self.partner.id, 'invoice_date': fields.Date.today(),
                'invoice_line_ids': [Command.create({'name': 'Sibling item', 'quantity': 1, 'price_unit': 100,
                    'account_id': income.id, 'tax_ids': [Command.clear()]})]})
            invoice.action_post()
            self.env.cr.execute('UPDATE account_move SET name=%s WHERE id=%s', [move.name, invoice.id])
            invoice.invalidate_recordset()
            return company
        other = sibling('123456789', 'SIBL')
        with self.assertRaisesRegex(UserError, 'across Odoo companies'):
            move.eta_job_ids._assert_eta_number_unique()
        other.config_type = 'prod'
        move.eta_job_ids._assert_eta_number_unique()
        # Create a different taxpayer correctly from the outset; enterprise
        # accounting rightly forbids changing a company's VAT after posting.
        sibling('987654321', 'DIFF')
        move.eta_job_ids._assert_eta_number_unique()

    def test_catalogue_approval_evidence_is_cached_per_taxpayer_and_preserved(self):
        move = self.invoice(); job = move.eta_job_ids; code = 'EG-OTHER-ITEM'
        publication = {'itemCode': code, 'active': True}
        usage = {'result': [{'itemCode': code, 'active': True, 'status': 'Approved',
                            'requesterTaxpayer': {'rin': '123456789'}}]}
        client = MagicMock()
        with patch.object(type(job), '_catalogue_get', side_effect=[publication, usage]) as get:
            self.assertTrue(job._catalogue_code_approved(client, code))
            self.assertTrue(job._catalogue_code_approved(client, code))
        self.assertEqual(get.call_count, 2)
        self.assertTrue(self.env['ir.attachment'].search_count([
            ('res_model', '=', 'account.move'), ('res_id', '=', move.id), ('name', 'like', 'ETA_catalogue_approval_%')]))
        with patch.object(type(job), '_catalogue_get', side_effect=EtaError('Missing', status=404)):
            self.assertFalse(job._catalogue_code_approved(client, 'EG-MISSING'))

    def test_catalogue_throttle_survives_job_rollback_and_defers_other_jobs(self):
        move = self.invoice(); job = move.eta_job_ids
        client = MagicMock(); client.api = 'https://catalogue-unit-test.invalid'
        key = 'tradeline_eta_reliability.catalogue_next_get.' + hashlib.sha256(client.api.encode()).hexdigest()
        real_cursor = self.env.registry._db.cursor
        def cleanup():
            with real_cursor() as cr:
                api.Environment(cr, self.env.uid, {})['ir.config_parameter'].sudo().search([('key', '=', key)]).unlink()
                cr.commit()
        cleanup(); self.addCleanup(cleanup)
        client.request.side_effect = EtaError('Throttled', status=429, retry_after=120)
        # Odoo normally proxies all test cursors onto one rollback connection.
        # Real separate transactions are essential to verify durable pacing.
        with patch.object(self.env.registry, 'cursor', side_effect=real_cursor), \
                patch('odoo.addons.tradeline_eta_reliability.models.catalogue_recovery.time.sleep'):
            with self.assertRaises(EtaError):
                job._catalogue_get(client, '/catalogue-unit-test')
            with real_cursor() as cr:
                cr.execute('SELECT value FROM ir_config_parameter WHERE key=%s', [key])
                row = cr.fetchone()
                self.assertTrue(row, 'The catalogue deadline was not committed independently')
                import time
                self.assertGreater(float(row[0]), time.time() + 60, 'Retry-After was not retained')
            with self.assertRaisesRegex(EtaError, 'cooldown'):
                job._catalogue_get(client, '/catalogue-unit-test')
        self.assertEqual(client.request.call_count, 1)

    def test_catalogue_rejection_after_approved_retry_cannot_loop_on_same_proof(self):
        move = self.invoice(); job = move.eta_job_ids; doc = self.document(move)
        publication = {'itemCode': 'TEST', 'active': True}
        row = {'itemCode': 'TEST', 'active': True, 'status': 'Approved', 'codeUsageRequestID': 1,
               'requesterTaxpayer': {'rin': '123456789'}}
        raw = {'uuid': 'old-rejection', 'internalId': move.name, 'status': 'Invalid', 'document': doc,
               'dateTimeReceived': '2026-03-01T00:00:00Z', 'validationResults': {'errorCode': 'CV302'}}
        with patch.object(type(job), '_catalogue_get', side_effect=[publication, {'result': [row]}]):
            job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.catalogue_evidence_hash)
        old_hash = job.catalogue_evidence_hash
        raw['dateTimeReceived'] = (fields.Datetime.now() + timedelta(seconds=1)).isoformat() + 'Z'
        job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'invalid'); self.assertEqual(job.catalogue_evidence_hash, old_hash)
        # A fresh read timestamp or label change is not a changed approval.
        proof = {'publication': publication, 'usage': {'result': [row]}}
        self.assertEqual(approval_identity(proof), approval_identity(dict(proof, captured_utc='2099-01-01')))
        _scope, key = job._catalogue_cache_key('TEST')
        self.env['ir.config_parameter'].sudo().search([('key', '=', key)]).unlink()
        changed = dict(row, codeUsageRequestID=2)
        with patch.object(type(job), '_catalogue_get', side_effect=[publication, {'result': [changed]}]):
            job, _, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'queued'); self.assertNotEqual(job.catalogue_evidence_hash, old_hash)

    @contextmanager
    def personal_details_fields(self, partner):
        # Community QA lacks the hosted contact extension. Supply only its
        # absent address fields; exercise the real serializer on both hosts.
        with ExitStack() as stack:
            for name, value in [('mobile_type', 'local'), ('floor', False),
                                ('room', False), ('landmark', False), ('additional_info', False)]:
                if name not in partner._fields:
                    stack.enter_context(patch.object(type(partner), name, value, create=True))
            if 'mobile_type' in partner._fields and partner.mobile_type != 'local':
                partner.mobile_type = 'local'
            yield

    def test_preflight_accepts_authorized_optional_id_omission_without_editing_customer(self):
        move = self.invoice(); job = move.eta_job_ids
        move.partner_id.with_context(no_vat_validation=True).write({
            'vat': '12345678901234', 'country_id': self.env.ref('base.eg').id, 'city': 'Cairo', 'street': 'Test'})
        job.omit_optional_receiver_id = True
        before = (move.partner_id.vat, move.invoice_date, move.amount_total)
        def source(invoice):
            document = self.document(invoice)
            document['receiver'] = invoice._get_eta_personal_details(invoice.partner_id, invoice.amount_total)
            return document
        proof = {'from': fields.Datetime.now() - timedelta(days=400),
                 'to': fields.Datetime.now() - timedelta(minutes=1), 'receipts': {}}
        with self.personal_details_fields(move.partner_id), \
                patch.object(type(move), '_eta_correction_document', source), \
                patch.object(type(job), '_history_snapshot', return_value=proof), \
                patch.object(type(job), '_history_candidates', return_value=[]):
            outgoing = source(move)
            self.assertEqual(outgoing['receiver']['id'], '')
            self.assertEqual(job._historical_source()['receiver']['id'], before[0])
            job.payload = json.dumps({'documents': [outgoing]})
            self.assertTrue(job._preflight_submission(MagicMock()))
        self.assertEqual(before, (move.partner_id.vat, move.invoice_date, move.amount_total))

    def test_preflight_accepts_small_sale_placeholder_omission_from_existing_data(self):
        move = self.invoice(); job = move.eta_job_ids
        move.partner_id.country_id = self.env.ref('base.eg')
        if 'mobile_type' in move.partner_id._fields:
            move.partner_id.mobile_type = 'local'
        # Simulate the malformed legacy value seen in production without
        # weakening the hosted contact module's normal input validation.
        self.env.flush_all()
        self.env.cr.execute("UPDATE res_partner SET vat='1' WHERE id=%s", [move.partner_id.id])
        move.partner_id.invalidate_recordset()
        def source(invoice):
            document = self.document(invoice)
            document['receiver'] = invoice._get_eta_personal_details(invoice.partner_id, invoice.amount_total)
            return document
        proof = {'from': fields.Datetime.now() - timedelta(days=400),
                 'to': fields.Datetime.now() - timedelta(minutes=1), 'receipts': {}}
        with self.personal_details_fields(move.partner_id), \
                patch.object(type(move), '_eta_correction_document', source), \
                patch.object(type(job), '_history_snapshot', return_value=proof), \
                patch.object(type(job), '_history_candidates', return_value=[]):
            outgoing = source(move)
            self.assertEqual(outgoing['receiver']['id'], '')
            job.payload = json.dumps({'documents': [outgoing]})
            self.assertTrue(job._preflight_submission(MagicMock()))
        self.assertEqual(move.partner_id.vat, '1')

    def test_mixed_id_and_catalogue_rejection_requires_both_corrections(self):
        for approved in (False, True):
            move = self.invoice(); job = move.eta_job_ids
            source = self.document(move); source['receiver']['id'] = '123456789012345'
            raw = {'uuid': 'mixed-id-code', 'internalId': move.name, 'status': 'Invalid', 'document': source,
                'validationResults': {'details': [{'errorCode': 'NI310'}, {'errorCode': 'SF307'}, {'errorCode': 'CV302'}]}}
            before = (move.invoice_date, move.amount_total, move.partner_id.vat)
            with patch.object(self, 'document', return_value=source), \
                    patch.object(type(job), '_catalogue_code_approved', return_value=approved):
                job, client, _ = self.review(move, [raw])
            self.assertEqual(job.state, 'queued' if approved else 'invalid')
            self.assertEqual(bool(job.omit_optional_receiver_id), approved)
            self.assertEqual(before, (move.invoice_date, move.amount_total, move.partner_id.vat))
            client.request.assert_not_called()

    def test_new_empty_id_rejection_cannot_retry_using_older_nonempty_id(self):
        move = self.invoice(); job = move.eta_job_ids
        source = self.document(move); source['receiver']['id'] = '123456789012345'
        outgoing = json.loads(json.dumps(source)); outgoing['receiver']['id'] = ''
        receipts = [{'uuid': 'older-id', 'internalId': move.name, 'status': 'Invalid', 'document': source,
                     'validationResults': {'errorCode': 'NI310'}},
                    {'uuid': 'newer-empty', 'internalId': move.name, 'status': 'Invalid', 'document': outgoing,
                     'validationResults': {'errorCode': 'CF305'}}]
        with patch.object(self, 'document', return_value=source):
            job, client, _ = self.review(move, receipts, outgoing=outgoing)
        self.assertEqual(job.state, 'invalid'); self.assertFalse(job.historical_submission_verified)
        self.assertIn('CF305', job.last_error); client.request.assert_not_called()

    def test_mixed_rejection_never_omits_mandatory_id(self):
        move = self.invoice(); move.button_draft(); move.invoice_line_ids.price_unit = 25000; move.action_post()
        job = move.eta_job_ids; source = self.document(move)
        source.update(totalAmount=25000, netAmount=25000); source['receiver']['id'] = '123456789012345'
        raw = {'uuid': 'required-id', 'internalId': move.name, 'status': 'Invalid', 'document': source,
            'validationResults': {'details': [{'errorCode': 'NI310'}, {'errorCode': 'CV302'}]}}
        with patch.object(self, 'document', return_value=source), \
                patch.object(type(job), '_catalogue_code_approved', return_value=True):
            job, client, _ = self.review(move, [raw])
        self.assertEqual(job.state, 'invalid'); self.assertFalse(job.omit_optional_receiver_id)
        client.request.assert_not_called()

    def test_cached_negative_quantity_is_rejected_before_authority_lookup(self):
        move = self.invoice(); source = self.document(move); source['invoiceLines'][0]['quantity'] = -1
        with patch.object(self, 'document', return_value=source):
            job, _doc, stack = self.preflight(move)
        client = MagicMock()
        with stack, self.assertRaisesRegex(UserError, 'positive quantities'):
            job._preflight_submission(client)
        client.request.assert_not_called(); self.assertFalse(job.attempted_at)

    def test_known_schema_rejection_is_held_for_finance_without_uncertainty_or_resend(self):
        move = self.invoice(); job = move.eta_job_ids; source = self.document(move)
        source['invoiceLines'][0]['quantity'] = -1
        rejected = 'ETA rejected the submission (2). ' + json.dumps({'code': '2', 'details': [
            {'message': 'ArrayItemNotValid', 'propertyPath': '#/invoiceLines[0]'}]})
        job.write({'payload': json.dumps({'documents': [source]}), 'attempted_at': fields.Datetime.now(),
                   'safe_to_retry': True, 'last_error': rejected})
        before = (move.invoice_date, move.amount_total, move.amount_tax, move.partner_id.vat)
        with patch.object(self, 'document', return_value=source):
            job, client, _ = self.review(move)
        self.assertEqual(job.state, 'blocked'); self.assertIn('positive quantities', job.last_error)
        self.assertTrue(job.needs_attention); self.assertIn('credit-note', job.required_action)
        self.assertFalse(job.historical_submission_verified); client.request.assert_not_called()
        saved = self.env['ir.attachment'].search([('res_model', '=', 'account.move'), ('res_id', '=', move.id),
            ('name', '=', 'ETA_historical_recovery_%s.json' % job.id)], order='id desc', limit=1)
        self.assertEqual(json.loads(saved.raw)['prior_job_error'], rejected)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.partner_id.vat))

    def test_uncertain_negative_quantity_request_retains_its_reconciliation_marker(self):
        move = self.invoice(); job = move.eta_job_ids; source = self.document(move)
        source['invoiceLines'][0]['quantity'] = -1
        payload = json.dumps({'documents': [source]}); attempted = fields.Datetime.now()
        job.write({'payload': payload, 'attempted_at': attempted, 'safe_to_retry': False})
        with patch.object(self, 'document', return_value=source):
            job, client, _ = self.review(move)
        self.assertEqual(job.state, 'unknown'); self.assertEqual(job.attempted_at, attempted)
        self.assertEqual(job.payload, payload); self.assertIn('uncertain', job.last_error)
        client.request.assert_not_called()

    def test_new_submission_quantity_rules_do_not_discard_an_existing_approval(self):
        move = self.invoice(); source = self.document(move); source['invoiceLines'][0]['quantity'] = -1
        receipt = {'uuid': 'retained-approved', 'internalId': move.name, 'status': 'Valid', 'document': source}
        with patch.object(self, 'document', return_value=source):
            job, client, _ = self.review(move, [receipt])
        self.assertEqual(job.state, 'valid'); self.assertEqual(move.e_invoice_uuid, 'retained-approved')
        client.request.assert_not_called()

    def test_unchanged_explicit_schema_rejection_is_not_relabelled_uncertain_or_resent(self):
        move = self.invoice(); job = move.eta_job_ids; doc = self.document(move)
        reason = 'ETA rejected the submission (2). ' + json.dumps({'code': '2', 'message': 'Schema rejected'})
        job.write({'payload': json.dumps({'documents': [doc]}), 'attempted_at': fields.Datetime.now(),
                   'safe_to_retry': True, 'last_error': reason})
        job, client, _ = self.review(move)
        self.assertEqual(job.state, 'blocked'); self.assertEqual(job.last_error, reason)
        self.assertTrue(job.needs_attention); self.assertFalse(job.historical_submission_verified)
        client.request.assert_not_called()

    def test_code_one_customer_refusal_keeps_its_rejection_after_history_review(self):
        move = self.invoice(); job = move.eta_job_ids
        reason = 'ETA rejected the submission (1). ' + json.dumps({'code': '1',
            'details': [{'code': 'CF320', 'message': 'Receiver country mismatch'}]})
        payload = json.dumps({'documents': [self.document(move)]})
        job.write({'payload': payload, 'attempts': 1, 'attempted_at': fields.Datetime.now(),
            'safe_to_retry': True, 'last_error': reason})
        move.write({'e_invoice_status': 'Error', 'e_invoice_issue': reason})
        before = (job.payload, job.attempts, job.attempted_at, move.invoice_date, move.amount_total)
        job, client, candidates = self.review(move)
        candidates.assert_called_once()
        self.assertEqual(job.state, 'blocked'); self.assertEqual(job.staff_state, 'invalid')
        self.assertEqual(job.last_error, reason); self.assertFalse(job.next_attempt)
        self.assertEqual(before, (job.payload, job.attempts, job.attempted_at, move.invoice_date, move.amount_total))
        client.request.assert_not_called()

    def test_corrected_schema_request_can_retry_after_full_negative_history_without_24hour_wait(self):
        move = self.invoice(); job = move.eta_job_ids; original = self.document(move)
        original['invoiceLines'][0]['quantity'] = '1'  # Previously invalid JSON type; current source is numeric.
        reason = 'ETA rejected the submission (2). ' + json.dumps({'code': '2', 'message': 'Schema rejected'})
        job.write({'payload': json.dumps({'documents': [original]}), 'attempted_at': fields.Datetime.now(),
                   'safe_to_retry': True, 'last_error': reason})
        before = (move.invoice_date, move.amount_total, move.amount_tax)
        job, client, _ = self.review(move)
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.historical_submission_verified)
        self.assertFalse(job.attempted_at or job.payload); client.request.assert_not_called()
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax))

    def test_schema_rejection_without_retained_request_stays_held(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'payload': False, 'attempted_at': fields.Datetime.now(), 'safe_to_retry': True,
                   'last_error': 'ETA rejected the submission (2). {"code":"2"}'})
        job, client, _ = self.review(move)
        self.assertEqual(job.state, 'blocked'); self.assertIn('unreadable', job.last_error)
        client.request.assert_not_called()

    def issuer_alias_document(self, move):
        doc = self.document(move)
        doc['issuer'].update(type='B', name='Known old company')
        doc['issuer']['address'].update(branchID='0', governate='Old state', buildingNumber='10', postalCode='10000')
        current = json.loads(json.dumps(doc)); current['issuer']['name'] = 'Known current company'
        current['issuer']['address'].update(governate='Current state', street='Current street', regionCity='Current city',
                                            buildingNumber='20', postalCode='20000')
        return doc, current

    def test_verified_same_taxpayer_company_alias_can_match_existing_approval_without_rewriting_documents(self):
        original, current = self.issuer_alias_document(self.invoice())
        before = (json.dumps(original, sort_keys=True), json.dumps(current, sort_keys=True))
        names = {'Known old company', 'Known current company'}
        self.assertTrue(match_document(original, current, trusted_issuer=True, issuer_name_aliases=names))
        self.assertEqual(before, (json.dumps(original, sort_keys=True), json.dumps(current, sort_keys=True)))
        self.assertFalse(match_document(original, current, trusted_issuer=False, issuer_name_aliases=names))
        self.assertFalse(match_document(original, current, trusted_issuer=True))

    def test_issuer_alias_comparison_keeps_branch_country_identity_and_all_fiscal_fields_strict(self):
        original, current = self.issuer_alias_document(self.invoice()); names = {'Known old company', 'Known current company'}
        for path, value in [('issuer.id', '987654321'), ('issuer.type', 'F'), ('issuer.name', 'Unverified company'),
                            ('issuer.address.branchID', '1'), ('issuer.address.country', 'SA'),
                            ('receiver.id', '12345678901234'), ('totalAmount', 101)]:
            changed = json.loads(json.dumps(current)); target = changed
            for key in path.split('.')[:-1]:target = target[key]
            target[path.split('.')[-1]] = value
            self.assertFalse(match_document(original, changed, trusted_issuer=True, issuer_name_aliases=names), path)
        for key, value in [('quantity', 2), ('itemCode', 'DIFFERENT'), ('unitType', 'C62')]:
            changed = json.loads(json.dumps(current)); changed['invoiceLines'][0][key] = value
            self.assertFalse(match_document(original, changed, trusted_issuer=True, issuer_name_aliases=names), key)

    def alias_company(self, name, vat='123456789', environment='uat', client='test-client', secret='test-secret'):
        values = {'name': name, 'is_company': True, 'vat': vat, 'country_id': self.env.ref('base.eg').id}
        for key, value in [('company_size', 'small'), ('company_device', 1)]:
            if key in self.env['res.partner']._fields:values[key] = value
        partner = self.env['res.partner'].with_context(no_vat_validation=True).create(values)
        return self.env['res.company'].create({'name': name, 'partner_id': partner.id,
            'currency_id': self.env.ref('base.EGP').id, 'config_type': environment,
            'client_id': client, 'client_secret': secret, 'activity_code_id': self.company.activity_code_id.id,
            'type_code_id': self.company.type_code_id.id, 'sub_type_code_id': self.company.sub_type_code_id.id})

    def test_company_name_aliases_are_scoped_to_taxpayer_environment_and_both_credentials(self):
        move = self.invoice(); allowed = self.alias_company('Allowed issuer alias')
        excluded = [self.alias_company('Different taxpayer', vat='987654321'),
                    self.alias_company('Different environment', environment='prod'),
                    self.alias_company('Different client', client='different-client'),
                    self.alias_company('Different secret', secret='different-secret')]
        names = move.eta_job_ids._historical_issuer_name_aliases()
        self.assertIn(allowed.name, names); self.assertIn(self.company.name, names)
        for company in excluded:self.assertNotIn(company.name, names)

    def test_company_alias_restore_requires_valid_authority_status_and_previously_approved_current_issuer(self):
        move = self.invoice(); trusted = self.invoice().eta_job_ids
        alias = self.alias_company('Known registered issuer alias')
        self.company.partner_id.write({'street': 'Current street', 'city': 'Current city'})
        source = self.document(move); source['issuer'].update(type='B', name=self.company.partner_id.display_name)
        source['issuer']['address'].update(branchID='0', governate='Current state', buildingNumber='20')
        original = json.loads(json.dumps(source)); original['issuer']['name'] = alias.name
        original['issuer']['address'].update(governate='Old state', street='Old street', regionCity='Old city', buildingNumber='10')
        raw = {'uuid': 'approved-old-name', 'internalId': move.name, 'status': 'Valid', 'document': original}
        job = move.eta_job_ids
        self.assertFalse(job._historical_matches(raw, source))
        trusted.write({'state': 'valid', 'payload': json.dumps({'documents': [source]})})
        self.assertTrue(job._historical_matches(raw, source))
        self.assertFalse(job._historical_matches(dict(raw, status='Submitted'), source))
        alias.client_secret = 'different-secret'
        self.assertFalse(job._historical_matches(raw, source))

    def presentation_documents(self, move):
        original = self.document(move)
        original['invoiceLines'][0].update(itemCode='EXACT-EGS', internalCode='OLD-UPC', unitType='C62')
        current = json.loads(json.dumps(original))
        original['documentType'] = 'i'
        current['invoiceLines'][0].update(itemType='egs', internalCode='CURRENT-SKU', unitType='EA')
        current.update(purchaseOrderReference='PO-123', salesOrderDescription='Normal VAT sales',
                       proformaInvoiceNumber='', purchaseOrderDescription='',
                       payment={'bankName': '', 'bankAddress': '', 'bankAccountNo': '',
                                'bankAccountIBAN': '', 'swiftCode': '', 'terms': ''},
                       delivery={'approach': '', 'packaging': '', 'dateValidity': '', 'exportPort': '',
                                 'countryOfOrigin': 'EG', 'grossWeight': 0, 'netWeight': 0, 'terms': ''})
        proof = {'item_code': 'EXACT-EGS', 'quantity': 1, 'internal_codes': ['OLD-UPC', 'CURRENT-SKU'],
                 'base_unit_codes': ['C62', 'EA']}
        return original, current, [proof]

    def test_verified_legacy_presentation_matches_without_mutating_signed_documents(self):
        original, current, proofs = self.presentation_documents(self.invoice())
        before = json.dumps([original, current], sort_keys=True)
        old, new = approved_presentation_pair(original, current, proofs)
        self.assertTrue(match_document(old, new))
        self.assertEqual(json.dumps([original, current], sort_keys=True), before)
        self.assertFalse(match_document(original, current))

    def test_units_and_skus_are_not_global_aliases(self):
        original, current, proofs = self.presentation_documents(self.invoice())
        for evidence in ([], [{}], [dict(proofs[0], item_code='OTHER')],
                         [dict(proofs[0], quantity=2)], [dict(proofs[0], base_unit_codes=[])],
                         [dict(proofs[0], internal_codes=['CURRENT-SKU'])]):
            self.assertFalse(match_document(*approved_presentation_pair(original, current, evidence)))
        changed = json.loads(json.dumps(original)); changed['invoiceLines'][0]['internalCode'] = ''
        self.assertTrue(match_document(*approved_presentation_pair(changed, current, proofs)))

    def test_missing_legacy_sku_requires_the_same_full_product_description(self):
        original, current, proofs = self.presentation_documents(self.invoice())
        original['invoiceLines'][0].update(internalCode='', description='[OLD-REF] Apple iPad 11"  A16 128GB Silver')
        current['invoiceLines'][0]['description'] = 'Apple iPad 11 A16 128GB Silver'
        self.assertTrue(match_document(*approved_presentation_pair(original, current, proofs), safe_codes=['EXACT-EGS']))
        for description in ('Apple iPad 11 A16 256GB Silver', 'Apple iPad 11 A16 128GB Blue',
                            'Other product', 'Warranty Two Years', None):
            changed = json.loads(json.dumps(original)); changed['invoiceLines'][0]['description'] = description
            old, new = approved_presentation_pair(changed, current, proofs)
            self.assertFalse(match_document(old, new, safe_codes=['EXACT-EGS']))

    def test_presentation_compatibility_keeps_fiscal_identity_and_amount_changes_blocked(self):
        original, current, proofs = self.presentation_documents(self.invoice())
        for path, value in [('totalAmount', 101), ('netAmount', 101), ('internalID', 'OTHER'),
                            ('documentType', 'C'), ('documentTypeVersion', '0.9'),
                            ('receiver.id', '99999999999999'), ('receiver.name', 'Different buyer'),
                            ('issuer.id', '987654321'), ('issuer.address.branchID', '2'),
                            ('invoiceLines.0.itemCode', 'OTHER'), ('invoiceLines.0.quantity', 2),
                            ('invoiceLines.0.unitType', 'BOX'), ('invoiceLines.0.itemType', 'GS1'),
                            ('invoiceLines.0.unitValue.amountEGP', 101)]:
            changed = json.loads(json.dumps(current)); node = changed; parts = path.split('.')
            for part in parts[:-1]:
                node = node[int(part)] if isinstance(node, list) else node.setdefault(part, {})
            node[parts[-1]] = value
            self.assertFalse(match_document(*approved_presentation_pair(original, changed, proofs)), path)
        for field, value in [('rate', 0), ('subType', 'V001'), ('taxType', 'T4'), ('amount', 13)]:
            a, b = json.loads(json.dumps(original)), json.loads(json.dumps(current))
            a['invoiceLines'][0]['taxableItems'] = [{'taxType': 'T1', 'subType': 'V009', 'rate': 14, 'amount': 14}]
            b['invoiceLines'][0]['taxableItems'] = [dict(a['invoiceLines'][0]['taxableItems'][0], **{field: value})]
            self.assertFalse(match_document(*approved_presentation_pair(a, b, proofs)), field)

    def test_nonempty_references_payment_shipping_and_unknown_extensions_stay_strict(self):
        original, current, proofs = self.presentation_documents(self.invoice())
        for field, a, b in [('purchaseOrderReference', 'DIFFERENT', 'PO-123'),
                            ('salesOrderReference', None, 'SO-123'),
                            ('payment', None, {'bankAccountNo': '123'}),
                            ('payment', None, {'newField': ''}),
                            ('delivery', None, dict(current['delivery'], grossWeight=1)),
                            ('delivery', None, dict(current['delivery'], countryOfOrigin='US')),
                            ('references', ['old-credit-source'], ['different-credit-source'])]:
            old, new = json.loads(json.dumps(original)), json.loads(json.dumps(current))
            if a is not None: old[field] = a
            new[field] = b
            self.assertFalse(match_document(*approved_presentation_pair(old, new, proofs)), field)

    def test_only_valid_authority_receipts_enable_presentation_compatibility(self):
        move = self.invoice(); original, current, proofs = self.presentation_documents(move); job = move.eta_job_ids
        with patch.object(type(job), '_historical_presentation_proofs', return_value=proofs), \
                patch.object(type(self.env['product.product']), 'search_count', return_value=1):
            self.assertTrue(job._historical_matches({'status': 'Valid', 'document': original}, current))
            for status in ('Invalid', 'Submitted', 'Cancelled', None):
                self.assertFalse(job._historical_matches({'status': status, 'document': original}, current))

    def test_formatting_only_approval_restores_uuid_without_any_transport_or_financial_change(self):
        move = self.invoice(); original, current, proofs = self.presentation_documents(move); job = move.eta_job_ids
        raw = {'uuid': 'already-approved-format', 'internalId': move.name, 'status': 'Valid', 'document': original}
        before = (move.invoice_date, move.amount_total, move.amount_tax, move.line_ids.mapped('balance'))
        history = {'from': fields.Datetime.now() - timedelta(days=400), 'to': fields.Datetime.now(), 'receipts': {raw['uuid']: 'Valid'}}
        job.write({'state': 'review', 'historical_review': True})
        client = MagicMock()
        with patch.object(type(job), '_historical_source', return_value=current), \
                patch.object(type(job), '_history_snapshot', return_value=history), \
                patch.object(type(job), '_history_candidates', return_value=[raw]), \
                patch.object(type(job), '_historical_presentation_proofs', return_value=proofs), \
                patch.object(type(self.env['product.product']), 'search_count', return_value=1), \
                patch('requests.sessions.Session.request', side_effect=AssertionError('Reconciliation sent HTTP')):
            job._review_historical(client)
        self.assertEqual(job.state, 'valid'); self.assertEqual(move.e_invoice_uuid, raw['uuid'])
        self.assertEqual(move.l10n_eg_uuid, raw['uuid']); client.request.assert_not_called()
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.line_ids.mapped('balance')))

    def native_conflict(self, move):
        attachment = self.env['ir.attachment'].create({'name': 'Existing native ETA evidence',
            'res_model': 'account.move', 'res_id': move.id, 'company_id': move.company_id.id,
            'mimetype': 'application/json', 'raw': json.dumps({'request': self.document(move),
                'response': {'l10n_eg_uuid': 'native-original'}}).encode()})
        move.write({'l10n_eg_eta_json_doc_id': attachment.id, 'e_invoice_uuid': 'custom-later',
                    'e_invoice_status': 'Invalid', 'e_invoice_sent': True})
        self.assertEqual(move.l10n_eg_uuid, 'native-original')
        return attachment

    def conflict_receipts(self, move, native='Invalid', custom='Invalid'):
        return [{'uuid': uuid, 'internalId': move.name, 'status': status,
                 'document': self.document(move), 'validationResults': {'errorCode': 'CV302'}}
                for uuid, status in [('native-original', native), ('custom-later', custom)]]

    def test_manual_refresh_of_held_native_conflict_reconciles_history_without_discarding_evidence(self):
        move = self.invoice(); attachment = self.native_conflict(move); job = move.eta_job_ids
        job.write({'payload': 'retained signed request', 'attempted_at': fields.Datetime.now(),
                   'safe_to_retry': True, 'historical_submission_verified': True})
        job._historical_hold('Native and custom ETA receipts differ; reconcile both existing receipts.')
        self.assertFalse(job.historical_review)
        before = (job.payload, job.attempted_at, job.safe_to_retry, move.l10n_eg_eta_json_doc_id,
                  move.e_invoice_uuid, move.l10n_eg_uuid, move.invoice_date, move.amount_total)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Refresh sent HTTP')):
            job.action_recheck()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertFalse(job.historical_submission_verified)
        self.assertEqual(before, (job.payload, job.attempted_at, job.safe_to_retry, move.l10n_eg_eta_json_doc_id,
                                 move.e_invoice_uuid, move.l10n_eg_uuid, move.invoice_date, move.amount_total))
        self.assertTrue(attachment.exists())
        with patch.object(type(job), '_review_historical') as history:
            job._refresh(MagicMock())
        history.assert_called_once()

    def test_manual_refresh_of_native_only_receipt_does_not_turn_into_a_first_submission(self):
        move = self.invoice(); attachment = self.native_conflict(move); move.e_invoice_uuid = False
        job = move.eta_job_ids
        job.write({'state': 'blocked', 'safe_to_retry': True, 'payload': 'retained native request',
                   'attempted_at': fields.Datetime.now()})
        before = (job.payload, job.attempted_at, move.e_invoice_sent, move.l10n_eg_uuid)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Refresh sent HTTP')):
            job.action_recheck()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertEqual(before, (job.payload, job.attempted_at, move.e_invoice_sent, move.l10n_eg_uuid))
        self.assertEqual(move.l10n_eg_eta_json_doc_id, attachment)

    def test_manual_refresh_of_held_historical_source_difference_cannot_clear_it_by_polling_one_uuid(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'prior-approval', 'e_invoice_status': 'Valid'})
        job.historical_fingerprint = job._historical_financial_fingerprint()
        job._historical_hold('Existing Valid receipt differs from the current posted invoice.')
        reason = job.last_error
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Refresh sent HTTP')):
            job.action_recheck()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertEqual(job.last_error, reason); self.assertEqual(move.e_invoice_uuid, 'prior-approval')
        with patch.object(type(job), '_review_historical') as history:
            job._refresh(MagicMock())
        history.assert_called_once()

    def test_manual_refresh_of_unambiguous_live_receipt_keeps_normal_validation_polling(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'newly-accepted', 'e_invoice_status': 'Submitted'})
        job.write({'state': 'accepted', 'payload': 'retained request', 'attempted_at': fields.Datetime.now()})
        before = (job.payload, job.attempted_at)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Refresh sent HTTP')):
            job.action_recheck()
        self.assertEqual(job.state, 'accepted'); self.assertFalse(job.historical_review)
        self.assertEqual(before, (job.payload, job.attempted_at))

    def test_manual_refresh_of_unresolved_timeout_without_receipts_keeps_uncertain_marker(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'state': 'unknown', 'payload': 'retained uncertain request',
                   'attempted_at': fields.Datetime.now(), 'safe_to_retry': False})
        before = (job.state, job.payload, job.attempted_at)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Refresh sent HTTP')):
            job.action_recheck()
        self.assertEqual(before, (job.state, job.payload, job.attempted_at))

    def test_native_status_update_keeps_duplicate_audit_until_complete_history_reconciliation(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'kept-approved', 'e_invoice_status': 'Valid'})
        reason = 'Multiple currently Valid ETA receipts use this invoice number; audit requires reconciliation.'
        job.write({'state': 'valid', 'last_error': reason,
                   'historical_fingerprint': job._historical_financial_fingerprint()})
        before = (move.invoice_date, move.amount_total, move.amount_tax, move.e_invoice_uuid,
                  job.payload, job.attempted_at, job.attempts)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Status action sent HTTP')):
            move.action_update_electronic_invoice_status()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertFalse(job.historical_submission_verified); self.assertEqual(job.last_error, reason)
        self.assertTrue(job.needs_attention)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.e_invoice_uuid,
                                  job.payload, job.attempted_at, job.attempts))
        receipts = [{'uuid': uuid, 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)}
                    for uuid in ('kept-approved', 'other-approved')]
        job, client, _ = self.review(move, receipts)
        self.assertEqual(job.state, 'blocked'); self.assertTrue(job.needs_attention)
        self.assertTrue(job.last_error.startswith('Multiple currently Valid ETA receipts'))
        self.assertFalse(job.historical_submission_verified); client.request.assert_not_called()
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.e_invoice_uuid,
                                  job.payload, job.attempted_at, job.attempts))

    def test_native_status_update_routes_both_conflicting_and_native_only_receipts_through_history(self):
        for native_only in (False, True):
            move = self.invoice(); attachment = self.native_conflict(move); job = move.eta_job_ids
            if native_only:move.e_invoice_uuid = False
            job.write({'state': 'blocked', 'payload': 'retained signed request',
                       'attempted_at': fields.Datetime.now(), 'safe_to_retry': True,
                       'last_error': 'Native and custom ETA receipts differ; reconcile their history.'})
            before = (job.payload, job.attempted_at, job.safe_to_retry, move.e_invoice_uuid,
                      move.l10n_eg_uuid, move.l10n_eg_eta_json_doc_id, job.last_error)
            with patch('requests.sessions.Session.request', side_effect=AssertionError('Status action sent HTTP')):
                move.action_update_electronic_invoice_status()
            self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
            self.assertFalse(job.historical_submission_verified)
            self.assertEqual(before, (job.payload, job.attempted_at, job.safe_to_retry, move.e_invoice_uuid,
                                      move.l10n_eg_uuid, move.l10n_eg_eta_json_doc_id, job.last_error))
            self.assertTrue(attachment.exists())

    def test_native_status_update_cannot_poll_away_a_held_historical_source_comparison(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'prior-approval', 'e_invoice_status': 'Valid'})
        job.historical_fingerprint = job._historical_financial_fingerprint()
        job._historical_hold('Existing Valid receipt differs from the current posted invoice.')
        before = (job.last_error, job.payload, job.attempted_at, move.e_invoice_uuid,
                  move.invoice_date, move.amount_total)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Status action sent HTTP')):
            move.action_update_electronic_invoice_status()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)
        self.assertFalse(job.historical_submission_verified)
        self.assertEqual(before, (job.last_error, job.payload, job.attempted_at, move.e_invoice_uuid,
                                  move.invoice_date, move.amount_total))

    def test_native_status_update_preserves_normal_unambiguous_receipt_polling(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'newly-accepted', 'e_invoice_status': 'Submitted'})
        job.write({'state': 'accepted', 'payload': 'retained request', 'attempted_at': fields.Datetime.now()})
        before = (job.payload, job.attempted_at)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Status action sent HTTP')):
            move.action_update_electronic_invoice_status()
        self.assertEqual(job.state, 'accepted'); self.assertFalse(job.historical_review)
        self.assertEqual(before, (job.payload, job.attempted_at))

    def test_native_status_update_preserves_unresolved_timeout_without_receipt_links(self):
        move = self.invoice(); job = move.eta_job_ids
        job.write({'state': 'unknown', 'payload': 'retained uncertain request',
                   'attempted_at': fields.Datetime.now(), 'safe_to_retry': False})
        before = (job.state, job.payload, job.attempted_at, job.safe_to_retry,
                  job.historical_review, job.historical_submission_verified)
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Status action sent HTTP')):
            move.action_update_electronic_invoice_status()
        self.assertEqual(before, (job.state, job.payload, job.attempted_at, job.safe_to_retry,
                                  job.historical_review, job.historical_submission_verified))

    def test_manual_refresh_release_does_not_automatically_retry_unchanged_v22_correction_holds(self):
        move = self.invoice(); self.native_conflict(move); job = move.eta_job_ids
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.historical_recovery_database', self.env.cr.dbname)
        job.write({'state': 'blocked', 'processing_revision': '18.0.1.0.22',
                   'last_error': 'Native and custom ETA receipts differ; reconcile both existing receipts.'})
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Maintenance sent HTTP')):
            job._requeue_software_holds(move_ids=move.ids)
        self.assertEqual(job.state, 'blocked')
        job.action_recheck()
        self.assertEqual(job.state, 'review'); self.assertTrue(job.historical_review)

    def test_conflicting_receipt_history_fetches_both_known_uuids_even_when_missing_from_index(self):
        move = self.invoice(); self.native_conflict(move); job = move.eta_job_ids
        receipts = self.conflict_receipts(move)
        def response(method, path, **kwargs):
            self.assertEqual(method, 'GET')
            if path.endswith('/search'):
                return {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}}
            return next(row for row in receipts if path.endswith('/%s/raw' % row['uuid']))
        client = MagicMock(); client.request.side_effect = response
        proof = {'to': fields.Datetime.now(), 'receipts': {}}
        with patch('odoo.addons.tradeline_eta_reliability.models.historical_recovery.time.sleep'):
            found = job._history_candidates(client, proof)
        self.assertEqual({r['uuid'] for r in found}, {'native-original', 'custom-later'})
        self.assertEqual(sum('/raw' in c.args[1] for c in client.request.call_args_list), 2)
        self.assertEqual((move.l10n_eg_uuid, move.e_invoice_uuid), ('native-original', 'custom-later'))

    def test_conflicting_links_restore_only_the_sole_matching_approval_without_post(self):
        move = self.invoice(); attachment = self.native_conflict(move)
        before = (move.invoice_date, move.amount_total, move.amount_tax)
        job, client, _ = self.review(move, self.conflict_receipts(move, native='Valid'))
        self.assertEqual((job.state, move.e_invoice_uuid, move.l10n_eg_uuid), ('valid', 'native-original', 'native-original'))
        self.assertTrue(attachment.exists()); client.request.assert_not_called()
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax))
        archive = self.env['ir.attachment'].search([('name', '=', 'ETA_historical_recovery_%s.json' % job.id)])
        saved = json.loads(archive.raw)
        self.assertEqual(saved['prior_native_attachment_id'], attachment.id)
        self.assertEqual((saved['prior_native_uuid'], saved['prior_uuid']), ('native-original', 'custom-later'))

    def test_two_rejected_links_can_queue_only_after_catalogue_approval_and_complete_history(self):
        move = self.invoice(); attachment = self.native_conflict(move); job = move.eta_job_ids
        before = (move.invoice_date, move.amount_total, move.amount_tax, move.partner_id.vat)
        with patch.object(type(job), '_catalogue_rejection_resolved', return_value=True) as approved:
            job, client, _ = self.review(move, self.conflict_receipts(move))
        self.assertEqual(job.state, 'queued'); self.assertTrue(job.historical_submission_verified)
        self.assertEqual(approved.call_count, 2)
        self.assertFalse(move.l10n_eg_uuid or move.e_invoice_uuid or move.l10n_eg_eta_json_doc_id)
        self.assertTrue(attachment.exists()); client.request.assert_not_called()
        self.assertFalse(job.attempted_at or job.payload)
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.partner_id.vat))

    def test_two_rejected_links_keep_their_original_evidence_when_code_approval_is_missing(self):
        move = self.invoice(); attachment = self.native_conflict(move); job = move.eta_job_ids
        with patch.object(type(job), '_catalogue_rejection_resolved', return_value=False):
            job, client, _ = self.review(move, self.conflict_receipts(move))
        self.assertEqual(job.state, 'invalid'); self.assertIn('CV302', job.last_error)
        self.assertFalse(job.historical_submission_verified); client.request.assert_not_called()
        self.assertEqual(move.l10n_eg_eta_json_doc_id, attachment)
        self.assertEqual((move.l10n_eg_uuid, move.e_invoice_uuid), ('native-original', 'custom-later'))

    def test_conflicting_links_never_reissue_multiple_valid_or_cancelled_or_buyer_rejected_receipts(self):
        for native, custom in [('Valid', 'Valid'), ('Cancelled', 'Invalid'), ('Rejected', 'Invalid')]:
            move = self.invoice(); attachment = self.native_conflict(move)
            job, client, _ = self.review(move, self.conflict_receipts(move, native, custom))
            self.assertEqual(job.state, 'blocked'); self.assertFalse(job.historical_submission_verified)
            self.assertEqual(move.l10n_eg_eta_json_doc_id, attachment)
            self.assertEqual((move.l10n_eg_uuid, move.e_invoice_uuid), ('native-original', 'custom-later'))
            client.request.assert_not_called()

    def test_conflicting_links_cannot_queue_from_a_partial_receipt_set(self):
        move = self.invoice(); attachment = self.native_conflict(move); job = move.eta_job_ids
        with patch.object(type(job), '_catalogue_rejection_resolved', return_value=True) as approved:
            job, client, _ = self.review(move, self.conflict_receipts(move)[1:])
        self.assertEqual(job.state, 'blocked'); self.assertIn('both recorded receipts', job.last_error)
        approved.assert_not_called(); client.request.assert_not_called()
        self.assertEqual(move.l10n_eg_eta_json_doc_id, attachment)
        self.assertFalse(job.historical_submission_verified)

    def test_pending_conflicting_receipt_is_polled_without_replacing_links_or_sending_another_copy(self):
        move = self.invoice(); attachment = self.native_conflict(move)
        job, client, _ = self.review(move, self.conflict_receipts(move, custom='Submitted'))
        self.assertEqual(job.state, 'review'); self.assertTrue(job.next_attempt)
        self.assertIn('still pending', job.last_error)
        self.assertFalse(job.historical_submission_verified); client.request.assert_not_called()
        self.assertEqual(move.l10n_eg_eta_json_doc_id, attachment)
        self.assertEqual((move.l10n_eg_uuid, move.e_invoice_uuid), ('native-original', 'custom-later'))

    def test_conflicting_native_receipt_with_wrong_invoice_identity_stops_the_full_history_check(self):
        move = self.invoice(); attachment = self.native_conflict(move); job = move.eta_job_ids
        receipts = self.conflict_receipts(move); receipts[0]['internalId'] = 'ANOTHER-INVOICE'
        def response(method, path, **kwargs):
            self.assertEqual(method, 'GET')
            if path.endswith('/search'):
                return {'result': [], 'metadata': {'continuationToken': 'EndofResultSet'}}
            return next(row for row in receipts if path.endswith('/%s/raw' % row['uuid']))
        client = MagicMock(); client.request.side_effect = response
        with patch('odoo.addons.tradeline_eta_reliability.models.historical_recovery.time.sleep'), self.assertRaisesRegex(UserError, 'invoice number and UUID'):
            job._history_candidates(client, {'to': fields.Datetime.now(), 'receipts': {}})
        self.assertEqual(move.l10n_eg_eta_json_doc_id, attachment)
        self.assertEqual((move.l10n_eg_uuid, move.e_invoice_uuid), ('native-original', 'custom-later'))

    def test_native_conflict_rechecks_once_per_release_and_still_enters_history_before_submission(self):
        move = self.invoice(); self.native_conflict(move); job = move.eta_job_ids
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.historical_recovery_database', self.env.cr.dbname)
        job.write({'state': 'blocked', 'last_error': 'Native and custom ETA receipts differ; reconcile both existing receipts.',
                   'processing_revision': '18.0.1.0.21'})
        with patch('requests.sessions.Session.request', side_effect=AssertionError('Requeue sent HTTP')):
            job._requeue_software_holds(move_ids=move.ids)
            self.assertEqual(job.state, 'review'); self.assertFalse(job.historical_submission_verified)
            job._historical_hold('Native and custom ETA receipts differ; still needs reconciliation.')
            job._requeue_software_holds(move_ids=move.ids)
            self.assertEqual(job.state, 'blocked')

    def test_known_duplicate_approval_warning_stays_visible_while_history_proof_is_unavailable(self):
        move = self.invoice(); job = move.eta_job_ids
        reason = 'Multiple currently Valid ETA receipts use this invoice number; audit requires reconciliation.'
        job.write({'state': 'valid', 'last_error': reason})
        job, client, _ = self.review(move, proof=False)
        self.assertEqual(job.state, 'review'); self.assertEqual(job.last_error, reason)
        self.assertTrue(job.needs_attention); self.assertTrue(job.next_attempt)
        client.request.assert_not_called(); self.assertFalse(job.historical_submission_verified)

    def test_duplicate_audit_warning_clears_only_after_full_history_finds_a_sole_matching_approval(self):
        move = self.invoice(); job = move.eta_job_ids
        move.write({'e_invoice_uuid': 'kept-approved', 'e_invoice_status': 'Valid'})
        job.write({'state': 'valid', 'last_error': 'Multiple currently Valid ETA receipts use this invoice number.'})
        receipts = [{'uuid': 'kept-approved', 'internalId': move.name, 'status': 'Valid', 'document': self.document(move)},
                    {'uuid': 'finance-cancelled', 'internalId': move.name, 'status': 'Cancelled', 'document': self.document(move)}]
        before = (move.invoice_date, move.amount_total, move.amount_tax)
        job, client, _ = self.review(move, receipts)
        self.assertEqual(job.state, 'valid'); self.assertFalse(job.last_error or job.needs_attention)
        self.assertEqual(move.e_invoice_uuid, 'kept-approved'); client.request.assert_not_called()
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax))

    def allocation_documents(self, move):
        original = self.document(move)
        original['invoiceLines'] *= 2
        original['invoiceLines'] = json.loads(json.dumps(original['invoiceLines']))
        for line in original['invoiceLines']:
            line.update(netTotal=100, salesTotal=100, total=113,
                taxableItems=[{'taxType': 'T1', 'subType': 'V009', 'rate': 14, 'amount': 14},
                              {'taxType': 'T4', 'subType': 'W002', 'rate': 1, 'amount': 1}])
        original.update(netAmount=200, totalSalesAmount=200, totalAmount=226, totalDiscountAmount=0,
            extraDiscountAmount=0, totalItemsDiscountAmount=0,
            taxTotals=[{'taxType': 'T1', 'amount': 28}, {'taxType': 'T4', 'amount': 2}])
        current = json.loads(json.dumps(original))
        current['invoiceLines'][0].update(total=112.99,
            taxableItems=[{'taxType': 'T1', 'subType': 'V009', 'rate': 14, 'amount': 13.995},
                          {'taxType': 'T4', 'subType': 'W002', 'rate': 1, 'amount': 1.005}])
        current['invoiceLines'][1].update(total=113.01,
            taxableItems=[{'taxType': 'T1', 'subType': 'V009', 'rate': 14, 'amount': 14.005},
                          {'taxType': 'T4', 'subType': 'W002', 'rate': 1, 'amount': .995}])
        return original, current

    def test_exact_header_line_allocation_needs_balanced_arithmetic_and_unchanged_fiscal_inputs(self):
        original, current = self.allocation_documents(self.invoice())
        before = json.dumps([original, current], sort_keys=True)
        self.assertTrue(verified_egp_line_allocation(original, current))
        self.assertEqual(before, json.dumps([original, current], sort_keys=True))
        for path, value in [('totalAmount', 226.01), ('netAmount', 200.01), ('totalDiscountAmount', .01),
                            ('taxTotals.0.amount', 28.001), ('invoiceLines.0.total', 112.989),
                            ('invoiceLines.0.quantity', 2), ('invoiceLines.0.netTotal', 100.001),
                            ('invoiceLines.0.unitValue.amountEGP', 100.001),
                            ('invoiceLines.0.unitValue.currencySold', 'USD'), ('invoiceLines.0.itemsDiscount', .001),
                            ('invoiceLines.0.taxableItems.0.rate', 0),
                            ('invoiceLines.0.taxableItems.0.subType', 'V001'),
                            ('invoiceLines.0.taxableItems.0.taxType', 'T2')]:
            changed = json.loads(json.dumps(current)); node = changed; parts = path.split('.')
            for part in parts[:-1]: node = node[int(part)] if isinstance(node, list) else node.setdefault(part, {})
            node[parts[-1]] = value
            self.assertFalse(verified_egp_line_allocation(original, changed), path)
        changed = json.loads(json.dumps(current))
        for index, (vat, wht, total) in enumerate([(13.994, 1.006, 112.988), (14.006, .994, 113.012)]):
            changed['invoiceLines'][index]['taxableItems'][0]['amount'] = vat
            changed['invoiceLines'][index]['taxableItems'][1]['amount'] = wht
            changed['invoiceLines'][index]['total'] = total
        self.assertFalse(verified_egp_line_allocation(original, changed))

    def test_line_allocation_restores_valid_only_with_no_transport_or_ledger_change(self):
        move = self.invoice(); move.button_draft()
        vat = self.env['account.tax'].create({'name': 'Allocation VAT', 'amount': 14,
            'type_tax_use': 'sale', 'company_id': self.company.id})
        wht = self.env['account.tax'].create({'name': 'Allocation WHT', 'amount': -1,
            'type_tax_use': 'sale', 'company_id': self.company.id})
        move.write({'invoice_line_ids': [Command.clear()] + [Command.create({'name': name,
            'account_id': self.income.id, 'quantity': 1, 'price_unit': 100,
            'tax_ids': [Command.set((vat + wht).ids)]}) for name in ('Allocation A', 'Allocation B')]})
        move.action_post(); self.assertEqual((move.amount_untaxed, move.amount_total), (200, 226))
        # The shared Community QA company is USD. Supply the EGP company
        # context required by this receipt-only, cent-booked EGP policy.
        currency = patch.object(type(self.company), 'currency_id', self.env.ref('base.EGP'))
        currency.start(); self.addCleanup(currency.stop)
        original, current = self.allocation_documents(move); job = move.eta_job_ids
        raw = {'uuid': 'ORIGINALALLOCATION1234567890', 'internalId': move.name, 'status': 'Valid', 'document': original}
        self.assertTrue(job._historical_matches(raw, current))
        for status in ('Invalid', 'Submitted', 'Cancelled'):
            self.assertFalse(job._historical_matches(dict(raw, status=status), current))
        before = (move.invoice_date, move.amount_total, move.amount_tax, move.line_ids.mapped('balance'), job.attempts)
        history = {'from': fields.Datetime.now() - timedelta(days=400), 'to': fields.Datetime.now(), 'receipts': {raw['uuid']: 'Valid'}}
        job.write({'state': 'review', 'historical_review': True}); client = MagicMock()
        with patch.object(type(job), '_historical_source', return_value=current), \
                patch.object(type(job), '_history_snapshot', return_value=history), \
                patch.object(type(job), '_history_candidates', return_value=[raw]), \
                patch('requests.sessions.Session.request', side_effect=AssertionError('Restoration sent HTTP')):
            job._review_historical(client)
        self.assertEqual((job.state, move.e_invoice_uuid), ('valid', raw['uuid'])); client.request.assert_not_called()
        self.assertEqual(before, (move.invoice_date, move.amount_total, move.amount_tax, move.line_ids.mapped('balance'), job.attempts))
        self.assertEqual(json.loads(job.payload)['documents'][0], original)

    def receiver_confirmation_fixture(self):
        move, other = self.invoice(), self.invoice(); job = move.eta_job_ids
        original = self.document(move); original['receiver'].update(type='B', id='987654321', name='Earlier business name')
        current = json.loads(json.dumps(original)); current['receiver'].update(name='Confirmed current business name',
            address={'country': 'EG', 'street': 'Current verified address'})
        raw = {'uuid': 'ORIGINALRECEIVER1234567890', 'internalId': move.name, 'status': 'Valid', 'document': original}
        confirmation = {'uuid': 'CONFIRMEDRECEIVER1234567890', 'internalId': other.name, 'status': 'Valid',
                        'document': dict(current, internalID=other.name)}
        other.write({'e_invoice_uuid': confirmation['uuid'], 'e_invoice_status': 'Valid'})
        proof = {'job': job.id, 'move': move.id, 'partner': move.partner_id.id, 'company': move.company_id.id,
            'environment': move.company_id.config_type, 'issuer_rin': '123456789', 'confirmation_move': other.id,
            'captured_utc': datetime.now(timezone.utc).isoformat(), 'original_receipt': raw, 'confirmation_receipt': confirmation}
        content = json.dumps(proof).encode()
        attachment = self.env['ir.attachment'].create({'name': 'ETA_receiver_reconciliation_proof_%s.json' % job.id,
            'res_model': job._name, 'res_id': job.id, 'company_id': job.company_id.id, 'public': False,
            'mimetype': 'application/json', 'raw': content})
        self.env['ir.config_parameter'].sudo().set_param('tradeline_eta_reliability.receiver_reconciliation.%s' % job.id,
                                                       hashlib.sha256(content).hexdigest())
        return job, other, raw, current, proof, attachment

    def test_receiver_alias_requires_a_fresh_scoped_checksum_sealed_government_proof(self):
        job, other, raw, current, proof, attachment = self.receiver_confirmation_fixture()
        before = json.dumps([raw, current], sort_keys=True)
        self.assertTrue(job.with_context(bin_size=True)._historical_receiver_confirmed(raw, current))
        self.assertTrue(job._historical_matches(raw, current))
        self.assertEqual(before, json.dumps([raw, current], sort_keys=True))
        key = 'tradeline_eta_reliability.receiver_reconciliation.%s' % job.id
        for path, value in [('job', job.id + 1), ('move', job.move_id.id + 1), ('partner', job.move_id.partner_id.id + 1),
                            ('company', job.company_id.id + 1), ('environment', 'different'), ('issuer_rin', '987654321'),
                            ('captured_utc', (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()),
                            ('original_receipt.status', 'Cancelled'), ('original_receipt.uuid', 'OTHER'),
                            ('confirmation_receipt.status', 'Invalid'), ('confirmation_receipt.internalId', 'OTHER'),
                            ('confirmation_receipt.document.receiver.id', '111111111')]:
            changed = json.loads(json.dumps(proof)); node = changed; parts = path.split('.')
            for part in parts[:-1]: node = node[part]
            node[parts[-1]] = value; content = json.dumps(changed).encode(); attachment.raw = content
            self.env['ir.config_parameter'].sudo().set_param(key, hashlib.sha256(content).hexdigest())
            self.assertFalse(job._historical_receiver_confirmed(raw, current), path)
        attachment.raw = json.dumps(proof).encode()
        self.assertFalse(job._historical_receiver_confirmed(raw, current), 'Unsealed attachment replacement')
        self.env['ir.config_parameter'].sudo().set_param(key, hashlib.sha256(attachment.raw).hexdigest())
        self.assertTrue(job._historical_receiver_confirmed(raw, current))
        other.e_invoice_status = 'Cancelled'
        self.assertFalse(job._historical_receiver_confirmed(raw, current))

    def test_confirmed_receiver_drift_never_changes_nonempty_person_ids_names_or_country(self):
        original = self.document(self.invoice()); current = json.loads(json.dumps(original))
        original['receiver'].update(id='', name='Same person')
        current['receiver'].update(id='12345678901234', name='Same person', address={'country': 'EG', 'street': 'New address'})
        a, b, foreign = confirmed_receiver_pair(original, current, confirmed=True, optional_person=True)
        self.assertEqual(a['receiver']['id'], ''); self.assertEqual(b['receiver']['id'], '12345678901234')
        self.assertEqual(a['receiver']['address'], {'country': 'EG'}); self.assertFalse(foreign)
        for old_id, name, country, optional in [('12345678901234', 'Same person', 'EG', True),
                                               ('', 'Different person', 'EG', True), ('', 'Same person', 'US', True),
                                               ('', 'Same person', 'EG', False)]:
            old = json.loads(json.dumps(original)); old['receiver'].update(id=old_id, name=name)
            new = json.loads(json.dumps(current)); new['receiver']['address']['country'] = country
            left, right, foreign = confirmed_receiver_pair(old, new, confirmed=True, optional_person=optional)
            self.assertEqual((left, right), (old, new))
        current['receiver'].update(type='F', id='200012345A', name='Confirmed PTE. LTD.', address={'country': 'SG', 'street': 'Current'})
        original['receiver'].update(type='F', id='200012345A', name='Confirmed PTE. LTD.', address={'country': 'SG', 'street': 'Old'})
        left, right, foreign = confirmed_receiver_pair(original, current, confirmed=True)
        self.assertTrue(foreign); self.assertEqual(left['receiver'], right['receiver'])
        for field, value in [('id', '200012346A'), ('name', 'Different company'), ('type', 'P')]:
            changed = json.loads(json.dumps(current)); changed['receiver'][field] = value
            self.assertEqual(confirmed_receiver_pair(original, changed, confirmed=True), (original, changed, False))
        self.assertEqual(confirmed_receiver_pair(original, current), (original, current, False))

    def test_credit_placeholder_reference_requires_the_actual_posted_reversal_link(self):
        source = self.invoice()
        credit = self.env['account.move'].create({'move_type': 'out_refund', 'journal_id': self.journal.id,
            'currency_id': self.env.ref('base.EGP').id, 'partner_id': self.partner.id,
            'invoice_date': fields.Date.today(), 'reversed_entry_id': source.id,
            'ref': 'Reversal of: ' + source.name + ', recorded reason',
            'invoice_line_ids': [Command.create({'name': 'Posted credit item', 'account_id': self.income.id,
                'quantity': 1, 'price_unit': 100, 'tax_ids': [Command.clear()]})]})
        credit.action_post(); job = credit.eta_job_ids
        # reference_number is a hosted Ahmed extension, absent from the
        # minimal Community QA compatibility module.
        reference = patch.object(type(credit), 'reference_number', 'NA', create=True)
        reference.start(); self.addCleanup(reference.stop)
        original = self.document(credit); original.update(documentType='c', purchaseOrderReference=credit.ref)
        current = json.loads(json.dumps(original)); current.update(documentType='C', purchaseOrderReference='NA',
            delivery={'approach': '', 'packaging': '', 'dateValidity': '', 'exportPort': '',
                      'countryOfOrigin': 'EG', 'grossWeight': 0, 'netWeight': 0, 'terms': ''})
        raw = {'uuid': 'ORIGINALCREDIT123456789012', 'internalId': credit.name, 'status': 'Valid', 'document': original}
        self.assertTrue(job._historical_matches(raw, current))
        self.assertFalse(job._historical_matches(dict(raw, status='Submitted'), current))
        changed = json.loads(json.dumps(current)); changed['references'] = ['different-original']
        self.assertFalse(job._historical_matches(raw, changed))
        credit.reversed_entry_id = False
        self.assertFalse(job._historical_matches(raw, current))
