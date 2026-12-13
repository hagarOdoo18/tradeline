# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    survey_enabled = fields.Boolean(
        related="company_id.survey_enabled",
        readonly=False,
        string="Enable Category Survey",
    )
    survey_category_ids = fields.Many2many(
        related="company_id.survey_category_ids",
        readonly=False,
        string="Survey Categories",
    )
