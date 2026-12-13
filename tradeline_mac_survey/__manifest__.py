# -*- coding: utf-8 -*-
{
    "name": "Tradeline Mac Device Survey",
    "version": "18.0.1.0.0",
    "category": "Sales",
    "summary": (
        "Collect a mandatory Mac device information survey before confirming a "
        "sale order that contains Mac-category products."
    ),
    "description": """
Mac Device Survey
=================
When a sale order contains a product that belongs to a configured Mac product
category (or any of its sub-categories), the salesperson must complete a short
mandatory survey before the order can be confirmed. Responses are stored and
reportable.

Phase 1:
    * Fixed set of three questions (Mac Device Information).
    * Pop-up wizard enforced on ``action_confirm``.
    * Configurable Mac product categories (Sales settings).
    * Response model with list / form / search views and a reporting menu.
""",
    "author": "Tradeline",
    "license": "LGPL-3",
    "depends": [
        "sale_management",
    ],
    "data": [
        "security/ir.model.access.csv",
        "wizard/mac_survey_wizard_views.xml",
        "views/mac_survey_response_views.xml",
        "views/res_config_settings_views.xml",
        "views/sale_order_views.xml",
    ],
    "installable": True,
    "application": False,
}
