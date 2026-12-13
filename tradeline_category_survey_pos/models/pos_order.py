# -*- coding: utf-8 -*-
from odoo import api, fields, models

YES_NO_SELECTION = [
    ("yes", "Yes"),
    ("no", "No"),
]


class PosOrder(models.Model):
    _inherit = "pos.order"

    # Survey answers captured in the POS frontend before the payment screen.
    survey_used_mac_before = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Used a Mac before?",
    )
    survey_use_for_business = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Using the Mac for business?",
    )
    survey_customer_company_name = fields.Char(
        string="Survey Company Name",
    )

    @api.model
    def _load_pos_data_fields(self, config_id):
        fields_list = super()._load_pos_data_fields(config_id)
        for fname in (
            "survey_used_mac_before",
            "survey_use_for_business",
            "survey_customer_company_name",
        ):
            if fname not in fields_list:
                fields_list.append(fname)
        return fields_list

    @api.model_create_multi
    def create(self, vals_list):
        orders = super().create(vals_list)
        orders._create_category_survey_response()
        return orders

    def _create_category_survey_response(self):
        Response = self.env["tradeline.category.survey.response"]
        for order in self:
            if not order.survey_used_mac_before or not order.survey_use_for_business:
                continue
            if Response.search_count([("pos_order_id", "=", order.id)]):
                continue
            Response.create(
                {
                    "pos_order_id": order.id,
                    "order_name": order.name or order.pos_reference,
                    "partner_id": order.partner_id.id,
                    "company_id": order.company_id.id,
                    "used_mac_before": order.survey_used_mac_before,
                    "use_for_business": order.survey_use_for_business,
                    "customer_company_name": (
                        order.survey_customer_company_name
                        if order.survey_use_for_business == "yes"
                        else False
                    ),
                }
            )
