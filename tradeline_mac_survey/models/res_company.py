# -*- coding: utf-8 -*-
from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    mac_survey_category_ids = fields.Many2many(
        comodel_name="product.category",
        relation="res_company_mac_survey_category_rel",
        column1="company_id",
        column2="category_id",
        string="Mac Survey Categories",
        help=(
            "Sale orders containing a product from any of these product "
            "categories (or their sub-categories) require the Mac device "
            "survey before they can be confirmed."
        ),
    )
