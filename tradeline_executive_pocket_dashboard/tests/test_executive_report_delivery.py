from datetime import datetime, timedelta
from unittest.mock import patch

import pytz

from odoo import fields
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestExecutiveReportDelivery(TransactionCase):
    def setUp(self):
        super().setUp()
        self.company = self.env["res.company"].create({"name": "Executive delivery test"})
        self.schedule = self.env["tradeline.executive.report.schedule"].create({
            "name": "Executive delivery test",
            "company_id": self.company.id,
            "active": True,
            "send_hour": 1,
            "recipient_emails": "executive@example.com",
            "timezone": "UTC",
        })
        self.now = datetime(2030, 1, 10, 1, 5)
        self.report_date = self.now.date() - timedelta(days=1)

    def _run_cron(self, minutes=0):
        now = self.now + timedelta(minutes=minutes)
        with patch.object(fields.Datetime, "now", return_value=now), \
                patch.object(type(self.schedule), "_target_companies", return_value=self.company), \
                patch.object(type(self.schedule), "_local_now", return_value=pytz.UTC.localize(now)):
            self.schedule._cron_send_due_reports()

    def _mock_history(self, report_date, report_scope):
        return self.env["tradeline.executive.report.history"].create({
            "schedule_id": self.schedule.id,
            "company_id": self.company.id,
            "delivery_type": "scheduled",
            "report_scope": report_scope,
            "report_date": report_date,
            "period_start": report_date,
            "period_end": report_date,
            "payload_json": "{}",
        })

    def _mock_render(self, history):
        history.attachment_id = self.env["ir.attachment"].create({
            "name": f"{history.report_scope}.pdf",
            "raw": b"%PDF-1.4",
        })
        return history.attachment_id

    def _verify_smtp_boundary(self, mail, checkpoints):
        histories = self.schedule.history_ids
        self.assertEqual(history_states := set(histories.mapped("state")), {"unconfirmed"}, history_states)
        self.assertEqual(mail, histories.mail_id)
        self.assertEqual(len(mail.attachment_ids), 2)
        self.assertEqual(checkpoints[-1], ("cancel", {"unconfirmed"}))

    def _exercise_delivery(self, interrupted):
        history_type = type(self.env["tradeline.executive.report.history"])
        checkpoints = []

        def checkpoint():
            self.env.flush_all()
            histories = self.schedule.history_ids
            checkpoints.append((histories.mail_id.state, set(histories.mapped("state"))))

        def smtp(mail, raise_exception):
            self._verify_smtp_boundary(mail, checkpoints)
            if interrupted:
                raise KeyboardInterrupt("worker terminated after SMTP acceptance")
            mail.state = "sent"

        with patch.object(self.env.cr, "commit", side_effect=checkpoint), \
                patch.object(type(self.schedule), "_create_report_history", side_effect=self._mock_history) as create, \
                patch.object(history_type, "_render_and_attach_pdf", autospec=True, side_effect=self._mock_render), \
                patch.object(type(self.env["mail.mail"]), "send", autospec=True, side_effect=smtp) as send:
            self._run_cron()
            self.assertEqual(self.schedule.history_ids.mapped("report_scope"), ["daily"])
            send.assert_not_called()
            self._run_cron(minutes=1)
            self.assertEqual(set(self.schedule.history_ids.mapped("report_scope")), {"daily", "mtd"})
            send.assert_not_called()
            if interrupted:
                with self.assertRaises(KeyboardInterrupt):
                    self._run_cron(minutes=2)
                self.assertEqual(self.schedule.history_ids.mail_id.state, "cancel")
            else:
                self._run_cron(minutes=2)
                self.assertEqual(self.schedule.last_sent_on, self.report_date)
                self.assertEqual(set(self.schedule.history_ids.mapped("state")), {"sent"})

            self._run_cron(minutes=3)
            self.assertEqual(create.call_count, 2)
            self.assertEqual(send.call_count, 1)

    def test_cron_sends_one_email_with_both_pdfs(self):
        self._exercise_delivery(interrupted=False)

    def test_cron_holds_delivery_after_worker_interruption(self):
        self._exercise_delivery(interrupted=True)
