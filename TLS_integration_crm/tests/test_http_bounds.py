"""Transport failures must not become successful TVC invoice deliveries."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from ..models import invoices


class TestTVCHttpBounds(TestCase):
    def test_token_timeout_returns_no_token_without_retry(self):
        with patch.object(invoices.requests, 'post', side_effect=requests.Timeout) as post:
            self.assertFalse(invoices.AccountInvoice._get_token(None))
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['timeout'], (5, 30))

    def delivery(self, response=None, error=None):
        audit = SimpleNamespace(state='draft', invoice_number='TEST-ONLY', note=None)
        audit_model = Mock()
        audit_model.search.return_value = False
        audit_model.create.return_value = audit
        invoice = SimpleNamespace(name='TEST-ONLY', move_type='out_invoice',
                                  partner_id=SimpleNamespace(mobile='01000000000'),
                                  is_tvc=False, is_point=False)
        integration = SimpleNamespace(_context={}, env={'account.invoice.tvc': audit_model},
                                      _get_token=lambda: 'test-token', _cr=Mock())
        with patch.object(invoices.requests, 'post', return_value=response, side_effect=error) as post:
            invoices.AccountInvoice.post_tvc_invoice(integration, {}, invoice, False, 100, 'test')
        self.assertEqual(post.call_count, 1)
        self.assertEqual(post.call_args.kwargs['timeout'], (5, 300))
        return audit, invoice, integration

    def test_lost_response_is_unconfirmed_without_flags_or_retry(self):
        for error in (requests.Timeout(), requests.ConnectionError()):
            with self.subTest(error=type(error).__name__):
                audit, invoice, integration = self.delivery(error=error)
                self.assertEqual(audit.state, 'error')
                self.assertIn('Verify the invoice at TVC before retrying', audit.note)
                self.assertFalse(invoice.is_tvc)
                self.assertFalse(invoice.is_point)
                integration._cr.commit.assert_not_called()

    def test_confirmed_response_preserves_success_and_commit(self):
        audit, invoice, integration = self.delivery(response=SimpleNamespace(status_code=200, text='accepted'))
        self.assertEqual(audit.state, 'done')
        self.assertTrue(invoice.is_tvc)
        self.assertEqual(audit.note, 'accepted')
        integration._cr.commit.assert_called_once_with()

    def test_worker_resumes_after_ineligible_invoice_and_finishes_orders(self):
        worker = Mock()
        worker._cr.dbname = 'tradelinestores-production-25284095'
        params, orders = Mock(), Mock()
        worker.env = Mock()
        worker.env.__getitem__ = Mock(side_effect={'ir.config_parameter': params, 'sale.order': orders}.__getitem__)
        params.sudo.return_value = params
        params.get_param.return_value = False
        worker.sudo.return_value = worker
        worker.with_context.return_value = worker
        first, second, order = Mock(id=8), Mock(id=15), Mock(id=42)
        worker.search.side_effect = [[first, second], [second], []]
        orders.sudo.return_value.search.side_effect = [[order], []]
        with patch.object(invoices, 'time') as clock:
            clock.monotonic.side_effect = [0, 1, 181, 182, 183, 184]
            invoices.AccountInvoice.sent_TVC_invoice(worker)
            worker.post_invoiced.assert_called_once_with(first)
            worker.env.ref.return_value._trigger.assert_called_once()
            saved = params.set_param.call_args.args[1]
            self.assertEqual(invoices.json.loads(saved)[1:], [0, 8])
            params.get_param.return_value = saved
            invoices.AccountInvoice.sent_TVC_invoice(worker)
            self.assertIn(('id', '>', 8), worker.search.call_args_list[1].args[0])
            worker.post_invoiced.assert_called_with(second)
            worker.post_so.assert_called_once_with(order)
            params.set_param.assert_called_with(invoices.TVC_CURSOR, False)

    def test_daily_attempt_is_durable_before_post(self):
        worker, audit, params = Mock(), Mock(), Mock()
        worker._context = {'tvc_daily_cursor': 'checkpoint'}
        worker._get_token.return_value = 'mock'
        worker.env.__getitem__ = Mock(side_effect={
            'account.invoice.tvc': Mock(search=Mock(return_value=audit)),
            'ir.config_parameter': params,
        }.__getitem__)
        invoice = Mock(is_tvc=False)

        def lose_response(**kwargs):
            params.sudo.return_value.set_param.assert_called_once_with(invoices.TVC_CURSOR, 'checkpoint')
            audit.write.assert_called_once()
            self.assertEqual(worker._cr.commit.call_count, 2)
            raise requests.Timeout()

        with patch.object(invoices.requests, 'post', side_effect=lose_response) as post:
            invoices.AccountInvoice.post_tvc_invoice(worker, {}, invoice, False, 100, 'test')
            post.assert_called_once()
        self.assertFalse(invoice.is_tvc)
        self.assertEqual(audit.state, 'error')
