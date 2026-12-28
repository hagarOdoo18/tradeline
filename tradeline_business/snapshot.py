"""Bounded, administrator-only startup cache. All report queries run without sudo."""
from datetime import date, timedelta
import base64
import json
import zlib

from odoo import api, fields, models


class BusinessSnapshot(models.Model):
    _name = "tradeline.business.snapshot"
    _description = "Private Tradeline Business report"
    _rec_name = "company_id"

    company_id = fields.Many2one("res.company", required=True, ondelete="cascade")
    signature = fields.Char(required=True)
    prepared = fields.Datetime(required=True)
    payload = fields.Binary(attachment=False, required=True)
    _sql_constraints = [("company_unique", "unique(company_id)", "Only one snapshot per company.")]


class BusinessStartup(models.AbstractModel):
    _inherit = "tradeline.business.dashboard"

    def _signature(self, today, report_signature=None):
        # A manual decision, access change or different language invalidates the snapshot.
        review = self.env["tradeline.business.review"].sudo().search(
            [("company_id", "=", self.env.company.id)], order="id desc", limit=1)
        if report_signature is None:
            _, report_signature = self._invoice_analysis(date(2026, 1, 1), today)
        return json.dumps([10, report_signature, self._industries().revision, today.isoformat(), self._report_scope(), self.env.lang,
                           sorted(self.env.user.groups_id.ids), review.id or 0])

    def _snapshot_row(self):
        return self.env["tradeline.business.snapshot"].sudo().with_context(bin_size=False).search(
            [("company_id", "=", self.env.company.id)], limit=1)

    @api.model
    def _prepare_snapshot(self):
        # A scheduled job must never generate the data as superuser.
        self._check_reviewer()
        admin = self.env.ref("base.user_admin")
        service = self.with_user(admin).with_context(
            {}, allowed_company_ids=[admin.company_id.id], lang=admin.lang, tz=admin.tz or "UTC")
        service._check_reviewer()
        if not admin.active or not service.can_resume(service._report_scope()):
            return
        today = fields.Date.context_today(service)
        prepared = fields.Datetime.now()
        data = service.report(date(2026, 1, 1), today)
        if data["incomplete"]:
            return
        signature = service._signature(today, data.get("reportSignature"))
        vals = dict(company_id=service.env.company.id, signature=signature, prepared=prepared,
                    payload=base64.b64encode(zlib.compress(json.dumps(
                        data, ensure_ascii=False, separators=(",", ":")).encode(), 7)))
        row = service._snapshot_row()
        if row:
            row.write(vals)
        else:
            service.env["tradeline.business.snapshot"].sudo().create(vals)

    @api.model
    def open_report(self, start, end, packed=False):
        self._check_reviewer()
        today = fields.Date.context_today(self)
        if (start == "2026-01-01" and end == today.isoformat()
                and self.can_resume(self._report_scope())):
            row = self._snapshot_row()
            if (row and row.prepared >= fields.Datetime.now() - timedelta(minutes=15)
                    and row.signature == self._signature(today)):
                if packed:
                    return dict(deflate=row.payload.decode("ascii"), asOf=fields.Datetime.to_string(row.prepared))
                data = json.loads(zlib.decompress(base64.b64decode(row.payload)))
                data["asOf"] = fields.Datetime.to_string(row.prepared)
                return data
        return self.report(start, end)
