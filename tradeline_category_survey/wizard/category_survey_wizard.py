# -*- coding: utf-8 -*-
from odoo import fields, models, _
from odoo.exceptions import UserError

YES_NO_SELECTION = [
    ("yes", "Yes"),
    ("no", "No"),
]


class CategorySurveyWizard(models.TransientModel):
    _name = "tradeline.category.survey.wizard"
    _description = "Category Survey Wizard"

    sale_order_id = fields.Many2one(
        comodel_name="sale.order",
        string="Sale Order",
        required=True,
        ondelete="cascade",
    )
    partner_id = fields.Many2one(
        related="sale_order_id.partner_id",
        string="Customer",
        readonly=True,
    )
    # Q1 - Have you used a Mac before?
    used_mac_before = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Have you used a Mac before?",
        required=True,
    )
    # Q2 - Will you be using the Mac for business?
    use_for_business = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Will you be using the Mac for business?",
        required=True,
    )
    # Q3 - What is your company name? (required when Q2 = yes)
    customer_company_name = fields.Char(
        string="What is your company name?",
    )

    def action_submit(self):
        self.ensure_one()
        if self.use_for_business == "yes" and not (
            self.customer_company_name and self.customer_company_name.strip()
        ):
            raise UserError(
                _("Please enter the company name for business use.")
            )
        order = self.sale_order_id
        self.env["tradeline.category.survey.response"].create(
            {
                "sale_order_id": order.id,
                "order_name": order.name,
                "partner_id": order.partner_id.id,
                "company_id": order.company_id.id,
                "used_mac_before": self.used_mac_before,
                "use_for_business": self.use_for_business,
                "customer_company_name": (
                    self.customer_company_name
                    if self.use_for_business == "yes"
                    else False
                ),
            }
        )
        return self.sale_order_id.with_context(
            survey_submitted=True
        ).action_confirm()
