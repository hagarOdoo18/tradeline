# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import UserError


class SaleOrder(models.Model):
    _inherit = "sale.order"

    mac_survey_response_ids = fields.One2many(
        comodel_name="tradeline.mac.survey.response",
        inverse_name="sale_order_id",
        string="Mac Survey Responses",
    )
    mac_survey_required = fields.Boolean(
        string="Mac Survey Required",
        compute="_compute_mac_survey_required",
    )
    mac_survey_done = fields.Boolean(
        string="Mac Survey Completed",
        compute="_compute_mac_survey_done",
    )

    # ------------------------------------------------------------------
    # Mac category detection
    # ------------------------------------------------------------------
    def _mac_survey_category_ids(self):
        """Configured Mac categories expanded to include every sub-category."""
        self.ensure_one()
        categories = self.company_id.mac_survey_category_ids
        if not categories:
            return self.env["product.category"]
        return self.env["product.category"].search(
            [("id", "child_of", categories.ids)]
        )

    def _order_has_mac_product(self):
        self.ensure_one()
        mac_category_ids = set(self._mac_survey_category_ids().ids)
        if not mac_category_ids:
            return False
        for line in self.order_line:
            if line.display_type or not line.product_id:
                continue
            if line.product_id.categ_id.id in mac_category_ids:
                return True
        return False

    @api.depends(
        "order_line.product_id",
        "order_line.product_id.categ_id",
        "company_id.mac_survey_category_ids",
    )
    def _compute_mac_survey_required(self):
        for order in self:
            order.mac_survey_required = order._order_has_mac_product()

    @api.depends("mac_survey_response_ids")
    def _compute_mac_survey_done(self):
        for order in self:
            order.mac_survey_done = bool(order.mac_survey_response_ids)

    # ------------------------------------------------------------------
    # Confirmation gate
    # ------------------------------------------------------------------
    def _mac_survey_wizard_action(self):
        """Return a wizard action if any order still needs the Mac survey."""
        pending = self.filtered(
            lambda o: o.mac_survey_required and not o.mac_survey_done
        )
        if not pending:
            return False
        if len(self) > 1:
            raise UserError(
                _(
                    "Orders that contain Mac products must be confirmed one at "
                    "a time so the Mac device survey can be completed. Please "
                    "open and confirm each order individually."
                )
            )
        order = pending[0]
        return {
            "type": "ir.actions.act_window",
            "name": _("Mac Device Information"),
            "res_model": "tradeline.mac.survey.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_sale_order_id": order.id},
        }

    def action_confirm(self):
        if not self.env.context.get("mac_survey_submitted"):
            wizard_action = self._mac_survey_wizard_action()
            if wizard_action:
                return wizard_action
        return super().action_confirm()

    def action_view_mac_survey(self):
        self.ensure_one()
        response = self.mac_survey_response_ids[:1]
        action = {
            "type": "ir.actions.act_window",
            "name": _("Mac Device Survey"),
            "res_model": "tradeline.mac.survey.response",
            "view_mode": "form",
            "target": "current",
        }
        if response:
            action["res_id"] = response.id
        else:
            action["view_mode"] = "list,form"
            action["domain"] = [("sale_order_id", "=", self.id)]
        return action
