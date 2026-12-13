# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

YES_NO_SELECTION = [
    ("yes", "Yes"),
    ("no", "No"),
]


class CategorySurveyResponse(models.Model):
    _name = "tradeline.category.survey.response"
    _description = "Category Survey Response"
    _order = "create_date desc"
    _rec_name = "order_name"

    # Order source. A response is linked to exactly one order; the sale link is
    # defined here, the POS link is added by the point-of-sale bridge module.
    sale_order_id = fields.Many2one(
        comodel_name="sale.order",
        string="Sale Order",
        ondelete="cascade",
        index=True,
    )
    # Denormalised context, populated by whichever flow creates the response
    # (sale wizard or POS order) so the model stays independent of the source.
    order_name = fields.Char(string="Order Reference", index=True)
    partner_id = fields.Many2one(
        comodel_name="res.partner",
        string="Customer",
        index=True,
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        string="Company",
        index=True,
        default=lambda self: self.env.company,
    )
    # Q1 - Have you used a Mac before?
    used_mac_before = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Used a Mac before?",
        required=True,
    )
    # Q2 - Will you be using the Mac for business?
    use_for_business = fields.Selection(
        selection=YES_NO_SELECTION,
        string="Using the Mac for business?",
        required=True,
    )
    # Q3 - Company name (required when Q2 = yes)
    customer_company_name = fields.Char(
        string="Company Name",
    )
    response_user_id = fields.Many2one(
        comodel_name="res.users",
        string="Answered By",
        default=lambda self: self.env.user,
        required=True,
    )
    response_date = fields.Datetime(
        string="Answered On",
        default=fields.Datetime.now,
        required=True,
    )

    _sql_constraints = [
        (
            "unique_sale_order",
            "unique(sale_order_id)",
            "A survey response already exists for this sale order.",
        ),
    ]

    @api.constrains("use_for_business", "customer_company_name")
    def _check_business_company_name(self):
        for response in self:
            if response.use_for_business == "yes" and not (
                response.customer_company_name
                and response.customer_company_name.strip()
            ):
                raise ValidationError(
                    _(
                        "Company name is required when the Mac will be used "
                        "for business."
                    )
                )
