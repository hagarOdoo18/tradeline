# -*- coding: utf-8 -*-
from odoo import api, fields, models


class ProductTemplate(models.Model):
    _inherit = "product.template"

    # Non-stored flag telling the POS frontend whether selling this product
    # requires the category survey. Evaluated against the current company's
    # survey configuration (enable flag + trigger categories).
    survey_triggers = fields.Boolean(
        string="Triggers Category Survey",
        compute="_compute_survey_triggers",
    )

    @api.depends("categ_id")
    def _compute_survey_triggers(self):
        company = self.env.company
        category_ids = set()
        if company.survey_enabled and company.survey_category_ids:
            category_ids = set(
                self.env["product.category"]
                .search([("id", "child_of", company.survey_category_ids.ids)])
                .ids
            )
        for product in self:
            product.survey_triggers = bool(category_ids) and (
                product.categ_id.id in category_ids
            )


class ProductProduct(models.Model):
    _inherit = "product.product"

    @api.model
    def _load_pos_data_fields(self, config_id):
        fields_list = super()._load_pos_data_fields(config_id)
        if "survey_triggers" not in fields_list:
            fields_list = fields_list + ["survey_triggers"]
        return fields_list
