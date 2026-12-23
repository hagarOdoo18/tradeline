import re
from collections import defaultdict
from datetime import date

from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError


class WeeklyAllocation(models.Model):
    _name = "tradeline.weekly.allocation"
    _description = "Private Excel allocation snapshot"
    _rec_name = "company_id"

    company_id = fields.Many2one("res.company", required=True, ondelete="cascade")
    payload = fields.Json(required=True)
    review_config = fields.Json(copy=False)
    revision = fields.Integer(default=1, copy=False)
    _sql_constraints = [
        ("weekly_company", "unique(company_id)", "One snapshot per company."),
    ]

    def _snapshot(self):
        if not self.env.user.has_group("tradeline_business.group_apple_reporting"):
            raise AccessError("Apple Reporting access required.")
        company = self.env.company.id
        return self.sudo().search([("company_id", "=", company)], limit=1)

    @api.model
    def weekly_rows(self):
        return self._snapshot().payload or []

    @api.model
    def replace_weekly_rows(self, rows):
        snapshot = self._snapshot()
        if not self.env.user.has_group("base.group_system"):
            raise AccessError("Administrator access required to replace the Excel snapshot.")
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
            snapshot.write({"payload": rows, "revision": snapshot.revision + 1})
        else:
            self.sudo().create({"company_id": self.env.company.id, "payload": rows})
        return len(rows)

    def _review(self):
        # Preserve manual assignments on refresh, including explicit unassignments.
        stored = self.review_config or {}
        assignments = stored.get("assignments", {})
        classes = dict(stored.get("classifications", {}))
        industries = set(stored.get("industries", []))
        current = {}
        for row in self.payload or []:
            name, sector = row[2], row[13]
            if name in current:
                continue
            if name in assignments:
                current[name] = assignments[name]
                continue
            if sector:
                industries.add(sector)
                classes.setdefault(sector, sector)
            current[name] = sector
        return {"industries": sorted(industries), "classifications": classes, "assignments": current}

    def _aliases(self, names):
        # Restrict to active, readable company contacts. No VAT leaves the server.
        def key(name):
            return " ".join(name.casefold().split())

        targets = {key(name) for name in names}
        ids = defaultdict(set)
        groups = defaultdict(list)
        partners = self.env["res.partner"].search_read([
            ("is_company", "=", True), ("vat", "!=", False),
            ("company_id", "in", [False, self.env.company.id]),
            "|", ("country_id", "=", False), ("country_id.code", "=", "EG"),
        ], ["name", "vat"])
        for p in partners:
            name = key(p["name"] or "")
            if name in targets:
                ids[name].add(re.sub(r"^EG|[.\s-]", "", p["vat"].strip().upper()))
        for name in names:
            candidates = set(ids[key(name)])
            for match in re.findall(r"\b(?:VAT|TCN)\s*[:#]?\s*(\d{3}-\d{3}-\d{3})\b", name, re.I):
                candidates.add(match.replace("-", ""))
            if len(candidates) != 1:
                continue
            vat = next(iter(candidates))
            if (re.fullmatch("[0-9]{9}", vat) and len(set(vat)) >= 4
                    and vat not in ("123456789", "987654321", "123456780", "012345678")):
                groups[vat].append(name)
        return [sorted(group) for group in groups.values() if len(group) > 1]

    @api.model
    def weekly_dashboard(self):
        snapshot = self._snapshot()
        config = snapshot._review()
        return {"rows": snapshot.payload or [], "revision": snapshot.revision or 0,
                "config": config, "aliases": self._aliases(config["assignments"])}

    @api.model
    def weekly_revision(self):
        # Poll only the company revision, without prefetching the Excel payload.
        snapshot = self._snapshot()
        return snapshot.with_context(prefetch_fields=False).revision or 0

    @api.model
    def save_weekly_review(self, config, revision):
        snapshot = self._snapshot()
        if not snapshot:
            raise ValidationError("Load the Excel snapshot first.")
        self.env.cr.execute("SELECT COALESCE(revision, 0) FROM tradeline_weekly_allocation WHERE id = %s FOR UPDATE",
                            [snapshot.id])
        if self.env.cr.fetchone() != (revision,):
            raise ValidationError("The report changed. Reload it before saving your review.")
        if not isinstance(config, dict):
            raise ValidationError("Invalid review.")
        sectors = config.get("industries")
        classes = config.get("classifications")
        assigned = config.get("assignments")

        def valid(label):
            return (isinstance(label, str) and 0 < len(label) <= 160 and label.strip() == label
                    and label.casefold() not in ("unclassified", "__proto__", "constructor", "prototype"))

        if (not isinstance(sectors, list) or not isinstance(classes, dict) or not isinstance(assigned, dict)
                or not all(valid(label) for label in [*sectors, *classes])
                or len(set(s.casefold() for s in sectors)) != len(sectors)
                or len(set(c.casefold() for c in classes)) != len(classes)
                or any(value not in sectors for value in classes.values())
                or set(assigned) != {row[2] for row in snapshot.payload}
                or any(not isinstance(value, str) or (value and value not in classes)
                       for value in assigned.values())):
            raise ValidationError("Check classification names, industries and company assignments.")
        snapshot.write({"review_config": {"industries": sectors, "classifications": classes,
                                          "assignments": assigned}, "revision": revision + 1})
        return revision + 1
