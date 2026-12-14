"""Standalone tests runnable without an Odoo database."""
import ast
from datetime import datetime, timezone
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import MagicMock

MODELS = Path(__file__).resolve().parents[1] / 'models'
spec = importlib.util.spec_from_file_location('review', MODELS / 'rejection_review.py')
review = importlib.util.module_from_spec(spec)
spec.loader.exec_module(review)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        parties = {'issuer': {'id': '1'}, 'receiver': {'id': '2'}}
        self.credit = dict(parties, documentType='C', references=['ref'])
        self.data = dict(status='Valid', document=dict(parties, documentType='I', internalID='inv'),
                         rejectRequestDate='2026-12-10T01:00:00Z',
                         rejectRequestDelayedDate='2026-12-15T01:00:00Z')

    def state(self):
        return review.rejection_state(self.data, 'ref', 'inv', self.credit,
                                      datetime(2026, 12, 14, tzinfo=timezone.utc))

    def test_approval_requires_separate_confirmation(self):
        self.assertEqual(self.state(), 'pending')
        self.data['declineRejectRequestDate'] = '2026-12-13T01:00:00Z'
        self.assertEqual(self.state(), 'confirmed')

    def test_flat_live_details(self):
        self.data.update(self.data.pop('document'))
        self.data.update(uuid='ref', declineRejectRequestDate='2026-12-13T11:52:22.1899788Z',
                         rejectRequestDelayedDate=None)
        self.assertEqual(self.state(), 'confirmed')
        for uid in (None, 'wrong'):
            self.data['uuid'] = uid
            with self.assertRaises(ValueError):
                self.state()

    def test_missing_expired_and_stale(self):
        for date in (None, '2026-12-14T00:00:00Z'):
            self.data['rejectRequestDelayedDate'] = date
            self.assertEqual(self.state(), 'blocked')
        self.data['declineRejectRequestDate'] = '2026-12-09T00:00:00Z'
        self.assertEqual(self.state(), 'blocked')

    def test_final_rejection_and_cancel(self):
        self.data['status'] = 'Rejected'
        self.assertEqual(self.state(), 'blocked')
        self.data.update(status='Valid', cancelRequestDate='2026-12-12')
        self.assertEqual(self.state(), 'blocked')

    def test_wrong_reference_or_party(self):
        for change in (dict(references=['other']), dict(receiver={'id': '3'}), dict(issuer={})):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.credit = dict(self.credit, **change)
                self.state()

    def test_archived_attempt_requires_exact_receipt_and_hash(self):
        import hashlib
        import json
        old = dict(self.credit, internalID='credit')
        receipt = dict(uuid='uid', status='Invalid', internalId='credit', document=json.dumps(old))
        payload = json.dumps({'documents': [old]}, ensure_ascii=False, separators=(',', ':')).encode()
        digest = hashlib.sha256(payload).hexdigest()
        verify = review.verified_attempt
        self.assertEqual(verify(receipt, receipt, digest, 'credit', 'uid'), old)
        for change in (dict(uuid='other'), dict(status='Valid'), dict(internalId='other'), dict(document={})):
            self.assertIsNone(verify(receipt, dict(receipt, **change), digest, 'credit', 'uid'))
        self.assertIsNone(verify(receipt, receipt, 'mismatch', 'credit', 'uid'))

    def test_native_transport_signer_and_delegation(self):
        tree = ast.parse((MODELS / 'account_edi_format.py').read_text())
        ns = {'_': lambda s: s, 'UserError': ValueError}
        for cls in tree.body:
            if isinstance(cls, ast.ClassDef):
                for fn in cls.body:
                    if isinstance(fn, ast.FunctionDef):
                        exec(compile(ast.Module([fn], []), 'native', 'exec'), ns)
        self.assertEqual(ns['_l10n_eg_eta_connect_to_server'](None, {}, '', 'POST')['blocking_level'], 'error')
        with self.assertRaises(ValueError):
            ns['action_sign_invoices'](None, [])
        move = MagicMock(move_type='out_refund')
        result = ns['_l10n_eg_edi_post_invoice'](None, move)
        move._eta_native_result.assert_called_once_with()
        self.assertIs(result[move], move._eta_native_result.return_value)


if __name__ == '__main__':
    unittest.main()
