# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class CategorySurveyResponse(models.Model):
    _inherit = "tradeline.category.survey.response"

    pos_order_id = fields.Many2one(
        comodel_name="pos.order",
        string="POS Order",
        ondelete="cascade",
        index=True,
    )

    _sql_constraints = [
        (
            "unique_pos_order",
            "unique(pos_order_id)",
            "A survey response already exists for this POS order.",
        ),
    ]

    @api.constrains("sale_order_id", "pos_order_id")
    def _check_single_order_source(self):
        for response in self:
            if bool(response.sale_order_id) == bool(response.pos_order_id):
                raise ValidationError(
                    _(
                        "A survey response must be linked to exactly one order "
                        "(either a sale order or a POS order)."
                    )
                )
