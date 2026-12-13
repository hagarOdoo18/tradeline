# -*- coding: utf-8 -*-
from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    mac_survey_category_ids = fields.Many2many(
        related="company_id.mac_survey_category_ids",
        readonly=False,
        string="Mac Survey Categories",
    )
