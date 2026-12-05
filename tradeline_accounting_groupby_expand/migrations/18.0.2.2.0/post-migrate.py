# -*- coding: utf-8 -*-
"""Recompute stored billing_month values with the new (end-month) logic.

Only the tables flagged by pre-migrate (i.e. that already held values from a
previous version) are refreshed, in batches, to keep memory and transaction
size bounded on large tables.  Changing a compute method's code does not make
Odoo recompute existing rows on its own, so this step is what actually applies
the relabelling to already-stored records.
"""

import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)

TABLE_TO_MODEL = {
    "account_move": "account.move",
    "account_move_line": "account.move.line",
    "sale_order": "sale.order",
}
PARAM_KEY = "tradeline_accounting_groupby_expand.billing_month_recompute_tables"
BATCH_SIZE = 5000


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    raw = env["ir.config_parameter"].get_param(PARAM_KEY, "")
    tables = [t for t in raw.split(",") if t]

    for table in tables:
        model_name = TABLE_TO_MODEL.get(table)
        if not model_name or model_name not in env:
            continue
        Model = env[model_name].with_context(active_test=False)
        record_ids = Model.search([]).ids
        total = len(record_ids)
        _logger.info(
            "tradeline billing_month: recomputing %s record(s) on %s",
            total, model_name,
        )
        for start in range(0, total, BATCH_SIZE):
            batch = Model.browse(record_ids[start:start + BATCH_SIZE])
            batch._compute_billing_month()
            batch.flush_recordset(["billing_month"])
            env.invalidate_all()
            cr.commit()
        _logger.info("tradeline billing_month: done recomputing %s", model_name)

    # clean up the handshake parameter
    env["ir.config_parameter"].set_param(PARAM_KEY, "")
