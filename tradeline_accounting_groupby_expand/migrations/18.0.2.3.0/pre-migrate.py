# -*- coding: utf-8 -*-
"""Fast, set-based (re)population of the stored billing_month columns.

Runs BEFORE the models are loaded, so for each stored-field table it:

  1. Pre-creates the ``billing_month`` column when it is still missing. Because
     the column then already exists by the time Odoo's ``_auto_init`` runs, Odoo
     does NOT schedule its slow row-by-row ORM recompute for the newly added
     stored computed field - which is what made ``-u`` take so long on large
     tables such as account_move_line.
  2. Populates every row with one bulk SQL UPDATE that mirrors
     models/billing_month.py exactly: the 21->20 period labelled by its END
     month, with cancelled records resolving to NULL.

This replaces the earlier ORM-loop migrations (18.0.2.1.0 / 18.0.2.2.0), which
are now no-ops.
"""

import logging

from odoo.tools.sql import column_exists

_logger = logging.getLogger(__name__)

# table -> bulk UPDATE statement (end-month 21->20, cancelled => NULL)
_UPDATES = {
    "account_move": (
        "UPDATE account_move SET billing_month = "
        "CASE WHEN state = 'cancel' THEN NULL ELSE "
        "(date_trunc('month', (COALESCE(invoice_date, date) - interval '20 days')) "
        "+ interval '1 month')::date END"
    ),
    "sale_order": (
        "UPDATE sale_order SET billing_month = "
        "CASE WHEN state = 'cancel' THEN NULL ELSE "
        "(date_trunc('month', (date_order - interval '20 days')) "
        "+ interval '1 month')::date END"
    ),
    # account_move_line is cancelled via its parent move's state.
    "account_move_line": (
        "UPDATE account_move_line l SET billing_month = "
        "CASE WHEN m.state = 'cancel' THEN NULL ELSE "
        "(date_trunc('month', (l.date - interval '20 days')) "
        "+ interval '1 month')::date END "
        "FROM account_move m WHERE m.id = l.move_id"
    ),
}




def migrate(cr, version):
    for table, update_sql in _UPDATES.items():
        if not column_exists(cr, table, "billing_month"):
            cr.execute('ALTER TABLE "%s" ADD COLUMN billing_month date' % table)
            _logger.info("tradeline billing_month: pre-created column on %s", table)
        cr.execute(update_sql)
        _logger.info(
            "tradeline billing_month: bulk-populated %s row(s) on %s",
            cr.rowcount, table,
        )
