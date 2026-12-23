# -*- coding: utf-8 -*-
from odoo import api, fields, models

YES_NO_SELECTION = [
    ("yes", "Yes"),
    ("no", "No"),
]

SURVEY_FIELDS = (
    "survey_used_mac_before",
    "survey_use_for_business",
    "survey_customer_company_name",
)


class PosOrder(models.Model):
    _inherit = "pos.order"

    # Survey answers captured in the POS frontend before the payment screen.
    survey_used_mac_before = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Used a Mac before?",
        copy=False,
    )
    survey_use_for_business = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Using the Mac for business?",
        copy=False,
    )
    survey_customer_company_name = fields.Char(
        string="Survey Company Name",
        copy=False,
    )

    @api.model
    def _order_fields(self, ui_order):

        order_fields = super()._order_fields(ui_order)
        for fname in SURVEY_FIELDS:
            if fname in ui_order:
                order_fields[fname] = ui_order[fname]
        return order_fields

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._sync_category_survey_response()
        return orders

    def write(self, vals):
        res = super().write(vals)
        # An order first saved as a draft gets its answers through write().
        if any(fname in vals for fname in SURVEY_FIELDS):
            self._sync_category_survey_response()
        return res

    def _sync_category_survey_response(self):
        """Create the survey response of each answered order, or update it if
        the cashier changed the answers."""
        # sudo: cashiers do not necessarily have the Sales access rights that
        # the response model requires, and that must not block the order sync.
        Response = self.env["tradeline.category.survey.response"].sudo()
        for order in self:
            if not order.survey_used_mac_before or not order.survey_use_for_business:
                continue
            vals = {
                "order_name": order.pos_reference or order.name,
                "partner_id": order.partner_id.id,
                "used_mac_before": order.survey_used_mac_before,
                "use_for_business": order.survey_use_for_business,
                "customer_company_name": (
                    order.survey_customer_company_name
                    if order.survey_use_for_business == "yes"
                    else False
                ),
            }
            response = Response.search(
                [("pos_order_id", "=", order.id)], limit=1
            )
            if response:
                response.write(vals)
            else:
                Response.create(
                    {
                        **vals,
                        "pos_order_id": order.id,
                        "company_id": order.company_id.id,
                    }
                )
