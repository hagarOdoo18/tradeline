from odoo import Command, api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


from .dashboard import archive_key, archive_scope
from .industry import apply_tags, canonical, classify, compare


class IndustryReview(models.Model):
    _name = "tradeline.business.review"
    _description = "Business classification decisions"
    _order = "id desc"

    company_id = fields.Many2one("res.company", required=True, index=True)
    partner_id = fields.Many2one("res.partner", index=True, ondelete="cascade")
    archive_key = fields.Char(index=True)
    reviewer_id = fields.Many2one("res.users", required=True)
    customer_name = fields.Char(required=True)
    previous = fields.Char()
    industry_id = fields.Many2one("res.partner.industry", ondelete="set null")
    chosen = fields.Char(required=True)
    tags_only = fields.Boolean(default=False)


class ReviewService(models.AbstractModel):
    _inherit = "tradeline.business.dashboard"

    def _is_administrator(self):
        admin = self.env.ref("base.user_admin", raise_if_not_found=False)
        return bool(admin and self.env.uid == admin.id)

    def _check_reviewer(self):
        if not self._is_administrator():
            raise AccessError(_("Only the Administrator account can access Tradeline Business."))

    def _decisions(self, ids):
        # No public create/write ACL on the audit log. Limit reads to already visible accounts.
        decisions = {}
        if ids:
            history = self.env["tradeline.business.review"].sudo().search([
                ("company_id", "=", self.env.company.id), ("partner_id", "in", list(ids)), ("tags_only", "=", False),
            ], order="id desc")
            for entry in history:
                decisions.setdefault(entry.partner_id.id, entry)
        return decisions

    def _archive_decisions(self, keys):
        result = {}
        if keys:
            for entry in self.env["tradeline.business.review"].sudo().search([
                ("company_id", "=", self.env.company.id), ("archive_key", "in", list(keys)),
            ], order="id desc"):
                result.setdefault(entry.archive_key, entry)
        return result

    def _annotate_reviews(self, customers, rules=None):
        rules = rules or self._industries()
        decisions = self._decisions({c["partner"] for c in customers.values() if c["partner"]})
        archive = self._archive_decisions([key for key, c in customers.items() if not c["partner"]])
        for key, c in customers.items():
            if "tagSnapshot" not in c:
                partner = self.env["res.partner"].with_context(lang="en_US").browse(c["partner"])
                c["tagSnapshot"] = self._tag_snapshot(partner) if partner else []
            c["tags"] = [name for _, name in c["tagSnapshot"]]
            c["industryTags"] = [dict(name=name, sector=rules.resolve(name))
                                 for name in c["tags"] if rules.resolve(name)]
            decision = decisions.get(c["partner"]) if c["partner"] else archive.get(key)
            c["decision"] = decision.id if decision else 0
            if not decision:
                c["industry"] = rules.names.get(c["industry"], c["industry"])
                apply_tags(c, rules.resolve)
                continue
            c["audit"] = dict(by=decision.reviewer_id.name, date=fields.Datetime.to_string(decision.create_date),
                              previous=decision.previous or "", chosen=decision.chosen)
            if decision.customer_name == c["name"]:
                comparison = compare(decision.chosen, c.get("saved", decision.chosen))
                c.update(status="Verified", confidence="", industry=rules.names.get(canonical(decision.chosen), decision.chosen), origin="Administrator",
                         comparison=comparison, review=bool(c["partner"] and comparison != "Match"))
            c["industry"] = rules.names.get(c["industry"], c["industry"])
            apply_tags(c, rules.resolve)

    def _tag_snapshot(self, partner):
        return sorted([[tag.id, tag.name] for tag in partner.category_id if tag.active])

    def _sector_tags(self):
        categories = self.env["res.partner.category"].with_context(lang="en_US", active_test=True)
        return categories.search([("parent_id", "=", False), ("name", "in", list(self._industries().names.values()))])

    @api.model
    def review_choices(self, partner_id):
        self._check_reviewer()
        if not partner_id:
            return [dict(id="local:" + sector, name=sector, local=True) for sector in sorted(self._industries().names.values())]
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        if not partner:
            raise ValidationError(_("Customer no longer exists. Refresh the report."))
        partner.check_access("read")
        if not partner.has_access("write") or partner.commercial_partner_id != partner:
            return []
        existing = set(self._sector_tags().mapped("name"))
        return [dict(id="local:" + sector, name=sector, local=sector not in existing)
                for sector in sorted(self._industries().names.values())]

    @api.model
    def review_archive(self, invoice_id, choice, prior_decision, expected_name):
        """Only save a local decision, deriving the archive identity from an accessible invoice."""
        self._check_reviewer()
        if choice not in {"local:" + sector for sector in sorted(self._industries().names.values())}:
            raise ValidationError(_("Choose a Tradeline industry."))
        company = self.env.company
        domain = [
            ("id", "=", int(invoice_id)), ("company_id", "=", company.id),
            ("partner_id", "=", False), ("state", "in", ["paid", "open"]),
            ("invoice_type", "in", ["out_invoice", "out_refund"]),
            ("invoice_date", ">=", "2025-01-01"), ("invoice_date", "<=", "2025-12-31"),
        ] + archive_scope(company.name)
        branches = getattr(self.env.user, "branch_ids", False)
        if branches:
            domain.append(("source_team_name", "in", branches.mapped("name")))
        invoice = self.env["legacy.invoice"].search(domain, limit=1)
        if not invoice or (invoice.source_partner_name or "Unnamed company") != expected_name:
            raise ValidationError(_("Refresh the report to check this archive customer."))
        key = archive_key(invoice.source_db, invoice.source_partner_id, invoice.id)
        latest = self._archive_decisions([key]).get(key)
        if (latest.id if latest else 0) != prior_decision:
            raise ValidationError(_("Another review was saved. Refresh the report."))
        self.env["tradeline.business.review"].sudo().create(dict(
            company_id=company.id, archive_key=key, reviewer_id=self.env.uid,
            customer_name=expected_name, previous=latest.chosen if latest else False, chosen=self._industries().key(choice[6:])))
        result = dict(partner=False, name=expected_name, saved="")
        self._annotate_reviews({key: result})
        return result

    @api.model
    def review_industry(self, partner_id, choice, expected, prior_decision, expected_name,
                        sync=False, create_sector=False):
        self._check_reviewer()
        if choice not in ["local:" + sector for sector in sorted(self._industries().names.values())] or not isinstance(expected, list):
            raise ValidationError(_("Refresh the dashboard and choose a Tradeline industry."))
        sector = choice[6:]
        partner = self.env["res.partner"].with_context(active_test=True, lang="en_US").browse(int(partner_id)).exists()
        if not partner or partner.commercial_partner_id != partner:
            raise ValidationError(_("Select the commercial customer."))
        partner.check_access("read")
        partner.check_access("write")
        if partner.company_id and partner.company_id != self.env.company:
            raise AccessError(_("Switch to the customer's company before editing."))
        self.env.cr.execute("SELECT id FROM res_partner WHERE id = %s FOR UPDATE", [partner.id])
        latest = self._decisions([partner.id]).get(partner.id)
        if (self._tag_snapshot(partner) != expected or partner.name != expected_name
                or (latest.id if latest else 0) != prior_decision):
            raise ValidationError(_("Customer tags or review changed. Refresh the report."))
        rules = self._industries()
        current = partner.category_id.filtered(lambda tag: tag.active and rules.resolve(tag.name))
        previous = " | ".join(current.mapped("name"))
        if sync:
            keep = current.filtered(lambda tag: rules.resolve(tag.name) == sector)
            commands = [Command.unlink(tag.id) for tag in current - keep]
            if not keep:
                if rules.resolve(sector) != sector:
                    raise ValidationError(_("Assign a matching Odoo tag in Manage Industries & Tags or save for TradeLine only."))
                matches = self._sector_tags().filtered(lambda tag: tag.name == sector)
                if len(matches) > 1:
                    raise ValidationError(_("Duplicate industry tags exist. Review them in Contacts."))
                if not matches:
                    if not create_sector:
                        raise ValidationError(_("Confirm creation of the new contact tag first."))
                    matches = matches.create({"name": sector})
                commands.append(Command.link(matches.id))
            if commands:
                partner.write({"category_id": commands})
        self.env["tradeline.business.review"].sudo().create(dict(
            company_id=self.env.company.id, partner_id=partner.id, reviewer_id=self.env.uid,
            customer_name=partner.name, previous=previous, chosen=rules.key(sector), tags_only=sync))
        updated = dict(partner=partner.id, name=partner.name, **classify(partner.name, True, ""))
        self._annotate_reviews({partner.id: updated})
        return updated


class BusinessMenu(models.Model):
    _inherit = "ir.ui.menu"

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible = super()._visible_menu_ids(debug=debug)
        if self.env["tradeline.business.dashboard"]._is_administrator():
            return visible
        # Core caches by group membership. Filter the returned set by identity without mutating it.
        hidden = [self.env.ref("tradeline_business." + name, raise_if_not_found=False)
                  for name in ("business_root", "business_report")]
        return visible.difference(menu.id for menu in hidden if menu)
