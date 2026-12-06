# -*- coding: utf-8 -*-
"""Custom "accounting month" grouping that runs from the 21st to the 20th.

Each period starts on the 21st of a calendar month and ends on the 20th of the
following month.  A period is labelled by the month it ENDS in, e.g.

    21 Oct 2026 -> 20 Nov 2026   ==>   "November 2026"

The period key is computed as
``date_trunc('month', <date> - interval '20 days') + interval '1 month'``:
subtracting 20 days pushes any day in 1..20 back into the previous calendar
month while leaving days 21..31 in the current one; truncating to the month
start yields the period's START month, and adding one month gives the END month
used for the label.  The resulting ``billing_month`` field holds the first day
of that end month and is grouped with ``:month`` so the search panel shows a
normal "Month Year" label.

Exposed on four reporting models so the 21->20 month is available in the
Accounting, Sales and POS analysis views.
"""

from datetime import datetime, timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.tools.sql import SQL


BILLING_SHIFT_DAYS = 20
BILLING_MONTH_LABEL = "Tradeline Month"


def _billing_month_py(value):
    """Python counterpart of the SQL expression, for stored computes."""
    if not value:
        return False
    if isinstance(value, datetime):
        value = value.date()
    start = (value - timedelta(days=BILLING_SHIFT_DAYS)).replace(day=1)
    return start + relativedelta(months=1)


def _billing_month_sql(date_column, state_column=None):
    """Return the SQL fragment that buckets ``date_column`` into its 21->20 month.

    ``date_column`` / ``state_column`` are trusted, code-supplied column
    references (never user input), so plain string interpolation is safe here.
    When ``state_column`` is given, cancelled records resolve to NULL so they do
    not fall into any Tradeline Month bucket.
    """
    expr = (
        "(date_trunc('month', (%s - interval '%d days')) + interval '1 month')::date"
        % (date_column, BILLING_SHIFT_DAYS)
    )
    if state_column:
        expr = "CASE WHEN %s = 'cancel' THEN NULL ELSE %s END" % (state_column, expr)
    return expr


def _append_select_column(base, column_sql, alias):
    """Append ``column_sql AS alias`` to a report ``_select`` result.

    Handles both the legacy plain-string style and the Odoo 18 ``SQL`` object
    style so the same helper works across report models.
    """
    if isinstance(base, SQL):
        return SQL("%s, %s AS %s", base, SQL(column_sql), SQL(alias))
    return "%s, %s AS %s" % (base, column_sql, alias)


def _append_group_by(base, group_sql):
    """Append ``group_sql`` to a report ``_group_by`` result (string or SQL)."""
    if isinstance(base, SQL):
        return SQL("%s, %s", base, SQL(group_sql))
    return "%s, %s" % (base, group_sql)


class AccountInvoiceReportBillingMonth(models.Model):
    _inherit = "account.invoice.report"

    billing_month = fields.Date(string=BILLING_MONTH_LABEL, readonly=True)

    def _select(self) -> SQL:
        base_select = super()._select()
        return _append_select_column(
            base_select,
            _billing_month_sql("move.invoice_date", "move.state"),
            "billing_month",
        )


class AccountMoveLineBillingMonth(models.Model):
    _inherit = "account.move.line"

    billing_month = fields.Date(
        string=BILLING_MONTH_LABEL,
        compute="_compute_billing_month",
        store=True,
        index=True,
        readonly=True,
    )

    @api.depends("date", "move_id.state")
    def _compute_billing_month(self):
        for line in self:
            if line.move_id.state == "cancel":
                line.billing_month = False
            else:
                line.billing_month = _billing_month_py(line.date)


class SaleReportBillingMonth(models.Model):
    _inherit = "sale.report"

    billing_month = fields.Date(string=BILLING_MONTH_LABEL, readonly=True)

    def _select_additional_fields(self):
        res = super()._select_additional_fields()
        res["billing_month"] = _billing_month_sql("s.date_order", "s.state")
        return res

    def _group_by_sale(self):
        res = super()._group_by_sale()
        res += ",\n            %s" % _billing_month_sql("s.date_order", "s.state")
        return res


class PosOrderReportBillingMonth(models.Model):
    _inherit = "report.pos.order"

    billing_month = fields.Date(string=BILLING_MONTH_LABEL, readonly=True)

    def _select(self):
        return _append_select_column(
            super()._select(),
            _billing_month_sql("s.date_order", "s.state"),
            "billing_month",
        )

    def _group_by(self):
        return _append_group_by(
            super()._group_by(),
            _billing_month_sql("s.date_order", "s.state"),
        )


class SaleOrderBillingMonth(models.Model):
    _inherit = "sale.order"

    billing_month = fields.Date(
        string=BILLING_MONTH_LABEL,
        compute="_compute_billing_month",
        store=True,
        index=True,
        readonly=True,
    )

    @api.depends("date_order", "state")
    def _compute_billing_month(self):
        for order in self:
            if order.state == "cancel":
                order.billing_month = False
            else:
                order.billing_month = _billing_month_py(order.date_order)


class AccountMoveBillingMonth(models.Model):
    _inherit = "account.move"

    billing_month = fields.Date(
        string=BILLING_MONTH_LABEL,
        compute="_compute_billing_month",
        store=True,
        index=True,
        readonly=True,
    )

    @api.depends("invoice_date", "date", "state")
    def _compute_billing_month(self):
        for move in self:
            if move.state == "cancel":
                move.billing_month = False
            else:
                move.billing_month = _billing_month_py(move.invoice_date or move.date)
