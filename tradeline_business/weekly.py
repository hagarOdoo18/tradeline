from datetime import date

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class WeeklyAllocation(models.Model):
    _name = "tradeline.weekly.allocation"
    _description = "Private Excel allocation snapshot"
    _rec_name = "company_id"

    company_id = fields.Many2one("res.company", required=True, ondelete="cascade")
    payload = fields.Json(required=True)
    _sql_constraints = [
        ("weekly_company", "unique(company_id)", "One snapshot per company."),
    ]

    def _snapshot(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError("Administrator access required.")
        company = self.env.company.id
        return self.sudo().search([("company_id", "=", company)], limit=1)

    @api.model
    def weekly_rows(self):
        return self._snapshot().payload or []

    @api.model
    def replace_weekly_rows(self, rows):
        snapshot = self._snapshot()
        if not isinstance(rows, list) or not rows:
            raise ValidationError("An allocation snapshot is required.")
        seen = set()
        for row in rows:
            if (not isinstance(row, list) or len(row) != 16
                    or not all(isinstance(row[i], str) for i in (*range(8), 11, 13, 14, 15))
                    or not all(type(row[i]) is int for i in (8, 9, 10, 12))
                    or not 1 <= row[12] <= 53
                    or row[1] not in ("SMB", "21", "2L", "QW", "VO", "1R", "M8")
                    or not row[2].strip() or not row[11] or row[10] < 2
                    or (row[11], row[10]) in seen):
                raise ValidationError("Invalid or repeated Excel source line.")
            try:
                if date.fromisoformat(row[0]).isoformat() != row[0]:
                    raise ValueError
            except ValueError:
                raise ValidationError("Invalid allocation date.")
            seen.add((row[11], row[10]))
        if snapshot:
            snapshot.write({"payload": rows})
        else:
            self.sudo().create({"company_id": self.env.company.id, "payload": rows})
        return len(rows)
