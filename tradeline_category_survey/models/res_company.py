# -*- coding: utf-8 -*-
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    survey_enabled = fields.Boolean(
        string="Enable Category Survey",
        default=True,
        help=(
            "When enabled, sale orders containing a product from the configured "
            "survey categories require a mandatory survey before confirmation."
        ),
    )
    survey_category_ids = fields.Many2many(
        comodel_name="product.category",
        relation="res_company_survey_category_rel",
        column1="company_id",
        column2="category_id",
        string="Survey Categories",
        help=(
            "Sale orders containing a product from any of these product "
            "categories (or their sub-categories) require the survey before "
            "they can be confirmed."
        ),
    )
