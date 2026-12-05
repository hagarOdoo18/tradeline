# -*- coding: utf-8 -*-
"""Flag the stored billing_month tables that already exist before this upgrade.

If a table already carries a ``billing_month`` column, it was populated by an
earlier version using the previous (start-month) logic and must be recomputed
after the new code loads.  If the column does not yet exist, Odoo will compute
it fresh when the field is added during this very upgrade, so no post-migration
recompute is needed for that model (avoids a wasteful double pass on large
tables such as account_move_line).
"""

import logging

from odoo import SUPERUSER_ID, api
from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

# table name -> irrelevant here, we only need the table names
STORED_TABLES = ("account_move", "account_move_line", "sale_order")
PARAM_KEY = "tradeline_accounting_groupby_expand.billing_month_recompute_tables"


def migrate(cr, version):
    pre_existing = [t for t in STORED_TABLES if column_exists(cr, t, "billing_month")]
    env = api.Environment(cr, SUPERUSER_ID, {})
    env["ir.config_parameter"].set_param(PARAM_KEY, ",".join(pre_existing))
    _logger.info(
        "tradeline billing_month: tables needing recompute after upgrade: %s",
        pre_existing or "(none - fresh field add)",
    )
