from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


class IndustryReview(models.Model):
    _name = "tradeline.business.review"
    _description = "Business classification decisions"
    _order = "id desc"

    company_id = fields.Many2one("res.company", required=True, index=True)
    partner_id = fields.Many2one("res.partner", required=True, index=True, ondelete="cascade")
    reviewer_id = fields.Many2one("res.users", required=True)
    customer_name = fields.Char(required=True)
    previous = fields.Char()
    industry_id = fields.Many2one("res.partner.industry", ondelete="set null")
    chosen = fields.Char(required=True)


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
                ("company_id", "=", self.env.company.id), ("partner_id", "in", list(ids)),
            ], order="id desc")
            for entry in history:
                decisions.setdefault(entry.partner_id.id, entry)
        return decisions

    def _annotate_reviews(self, customers):
        decisions = self._decisions({c["partner"] for c in customers.values() if c["partner"]})
        for c in customers.values():
            decision = decisions.get(c["partner"])
            c["decision"] = decision.id if decision else 0
            if not decision:
                continue
            c["audit"] = dict(by=decision.reviewer_id.name, date=fields.Datetime.to_string(decision.create_date),
                              previous=decision.previous or "", chosen=decision.chosen)
            if (decision.industry_id and decision.industry_id.id == c["industryId"]
                    and decision.customer_name == c["name"]):
                c.update(status="Verified", review=c["candidate"])

    @api.model
    def review_choices(self, partner_id):
        self._check_reviewer()
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        if not partner:
            raise ValidationError(_("Customer no longer exists. Refresh the report."))
        partner.check_access("read")
        if not partner.has_access("write") or partner.commercial_partner_id != partner:
            return []
        return self.env["res.partner.industry"].search_read([], ["name"], order="name, id")

    @api.model
    def review_industry(self, partner_id, industry_id, expected, prior_decision, expected_name):
        self._check_reviewer()
        partner = self.env["res.partner"].browse(int(partner_id)).exists()
        industry = self.env["res.partner.industry"].browse(int(industry_id)).exists()
        if not partner or not industry:
            raise ValidationError(_("Choose an existing customer and industry."))
        partner.check_access("read")
        partner.check_access("write")
        industry.check_access("read")
        if not industry.active or partner.commercial_partner_id != partner:
            raise ValidationError(_("Select an active industry on the commercial customer."))
        if partner.company_id and partner.company_id != self.env.company:
            raise AccessError(_("Switch to the customer's company before editing."))
        # Serialize confirmations too, even if the industry itself stays the same.
        self.env.cr.execute("SELECT id FROM res_partner WHERE id = %s FOR UPDATE", [partner.id])
        latest = self._decisions([partner.id]).get(partner.id)
        if (partner.industry_id.id != expected or partner.name != expected_name
                or (latest.id if latest else 0) != prior_decision):
            raise ValidationError(_("This customer changed after loading. Refresh before reviewing again."))
        previous = partner.industry_id.name
        if industry != partner.industry_id:
            partner.write({"industry_id": industry.id})
        self.env["tradeline.business.review"].sudo().create(dict(
            company_id=self.env.company.id, partner_id=partner.id, reviewer_id=self.env.uid,
            customer_name=partner.name, previous=previous, industry_id=industry.id, chosen=industry.name))
        # Send the authoritative decision back without reloading the full invoice ledger.
        updated = dict(partner=partner.id, name=partner.name, industryId=industry.id,
                       saved=industry.name, industry=industry.name, candidate=not partner.is_company)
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
