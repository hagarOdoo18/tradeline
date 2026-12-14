# -*- coding: utf-8 -*-
{
    "name": "Tradeline Category Survey - POS",
    "version": "18.0.1.0.0",
    "category": "Point of Sale",
    "summary": (
        "Require the mandatory category survey in the POS before moving to the "
        "payment screen."
    ),
    "description": """
Category Survey - Point of Sale
===============================
Phase 2 of the category survey feature.

When a POS order contains a product from a configured survey category (and the
feature is enabled), the cashier is prompted with the survey questions when
pressing "Payment". The order only proceeds to the payment screen once the
questions are answered. Answers are stored on the POS order and recorded in the
same reporting model used by the sale-order flow.
""",
    "author": "Tradeline",
    "license": "LGPL-3",
    "depends": [
        "tradeline_category_survey",
        "point_of_sale",
    ],
    "data": [
        "views/category_survey_response_views.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "tradeline_category_survey_pos/static/src/app/survey_popup.js",
            "tradeline_category_survey_pos/static/src/app/survey_popup.xml",
            "tradeline_category_survey_pos/static/src/js/pos_store.js",
            "tradeline_category_survey_pos/static/src/js/control_buttons.js",
            "tradeline_category_survey_pos/static/src/xml/control_buttons.xml",
        ],
    },
    "installable": True,
    "application": False,
}
