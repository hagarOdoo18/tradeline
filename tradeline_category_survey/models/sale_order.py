# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = "sale.order"

    survey_response_ids = fields.One2many(
        comodel_name="tradeline.category.survey.response",
        inverse_name="sale_order_id",
        string="Survey Responses",
    )
    survey_required = fields.Boolean(
        string="Survey Required",
        compute="_compute_survey_required",
    )
    survey_done = fields.Boolean(
        string="Survey Completed",
        compute="_compute_survey_done",
    )

    # ------------------------------------------------------------------
    # Trigger-category detection
    # ------------------------------------------------------------------
    def _survey_category_ids(self):
        """Configured categories expanded to include every sub-category."""
        self.ensure_one()
        categories = self.company_id.survey_category_ids
        if not categories:
            return self.env["product.category"]
        return self.env["product.category"].search(
            [("id", "child_of", categories.ids)]
        )

    def _order_has_survey_product(self):
        self.ensure_one()
        if not self.company_id.survey_enabled:
            return False
        category_ids = set(self._survey_category_ids().ids)
        if not category_ids:
            return False
        for line in self.order_line:
            if line.display_type or not line.product_id:
                continue
            if line.product_id.categ_id.id in category_ids:
                return True
        return False

    @api.depends(
        "order_line.product_id",
        "order_line.product_id.categ_id",
        "company_id.survey_enabled",
        "company_id.survey_category_ids",
    )
    def _compute_survey_required(self):
        for order in self:
            order.survey_required = order._order_has_survey_product()

    @api.depends("survey_response_ids")
    def _compute_survey_done(self):
        for order in self:
            order.survey_done = bool(order.survey_response_ids)

    # ------------------------------------------------------------------
    # Confirmation gate
    # ------------------------------------------------------------------
    def _is_survey_exempt(self):
        """Shopify orders are confirmed by the sync, with no salesperson there
        to answer the wizard. The connector is not a dependency of this module,
        so its field may be missing."""
        self.ensure_one()
        return "shopify_order_ref" in self._fields and bool(
            self.shopify_order_ref
        )

    def _survey_wizard_action(self):
        """Return a wizard action if any order still needs the survey."""
        pending = self.filtered(
            lambda o: o.survey_required
            and not o.survey_done
            and not o._is_survey_exempt()
        )
        if not pending:
            return False
        if len(self) > 1:
            raise UserError(
                _(
                    "Orders that require a survey must be confirmed one at a "
                    "time so the survey can be completed. Please open and "
                    "confirm each order individually."
                )
            )
        order = pending[0]
        return {
            "type": "ir.actions.act_window",
            "name": _("Mac Device Information"),
            "res_model": "tradeline.category.survey.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_sale_order_id": order.id},
        }

    def action_confirm(self):
        if not self.env.context.get("survey_submitted"):
            wizard_action = self._survey_wizard_action()
            if wizard_action:
                return wizard_action
        return super().action_confirm()

    def action_view_category_survey(self):
        self.ensure_one()
        response = self.survey_response_ids[:1]
        action = {
            "type": "ir.actions.act_window",
            "name": _("Category Survey"),
            "res_model": "tradeline.category.survey.response",
            "view_mode": "form",
            "target": "current",
        }
        if response:
            action["res_id"] = response.id
        else:
            action["view_mode"] = "list,form"
            action["domain"] = [("sale_order_id", "=", self.id)]
        return action
