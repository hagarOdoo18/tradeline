from unittest import TestCase
from unittest.mock import Mock, patch

import requests

from ..models import configuration_day as daily


class TestMallBatches(TestCase):
    def setUp(self):
        self.worker = Mock()
        self.worker._cr.dbname = 'tradelinestores-production-25284095'
        self.params = Mock()
        self.params.sudo.return_value = self.params
        self.params.get_param.return_value = False
        self.worker.env.__getitem__ = Mock(side_effect={
            'ir.config_parameter': self.params, 'base.integration': Mock(),
        }.__getitem__)
        self.worker.env['base.integration'].search.return_value = False
        self.worker._prepare_invoices_day_line.return_value = []
        self.store = Mock(id=9)
        self.store.branch_id.id = 4
        self.store.branch_id.name = 'Test'
        self.worker.search.return_value = [self.store]

    def test_unconfirmed_post_never_closes_store(self):
        for error in [None, requests.Timeout()]:
            with patch.object(daily.requests, 'post', return_value=Mock(status_code=503), side_effect=error) as post:
                daily.ConfigurationDay._cron_post_new_invoices(self.worker)
                post.assert_called_once()
                self.assertEqual(post.call_args.kwargs['timeout'], (5, 300))
                self.store.write.assert_not_called()

    def test_commit_before_dispatch_and_resume(self):
        self.worker.search.return_value = [self.store, Mock(id=10)]
        with patch.object(daily, 'time') as clock, patch.object(daily.requests, 'post') as post:
            clock.monotonic.side_effect = [0, 1, 190]
            def accept(**kwargs):
                self.worker._cr.commit.assert_called_once()
                return Mock(status_code=200)
            post.side_effect = accept
            daily.ConfigurationDay._cron_post_new_invoices(self.worker)
            self.store.write.assert_called_once_with({'is_post': True, 'state': 'done'})
            self.worker.env.ref.return_value._trigger.assert_called_once()
            self.params.get_param.return_value = self.params.set_param.call_args.args[1]
            self.worker.search.return_value = []
            clock.monotonic.side_effect = [200]
            daily.ConfigurationDay._cron_post_new_invoices(self.worker)
            self.assertIn(('id', '>', 9), self.worker.search.call_args.args[0])
            post.assert_called_once()
