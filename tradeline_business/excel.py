"""Format the current browser selection as an Excel report without persisting data."""
import io
import json

import xlsxwriter
from werkzeug.exceptions import BadRequest, Forbidden

from odoo import http
from odoo.http import content_disposition, request


PERFORMANCE = ["Market share", "Prior Untaxed Amount", "Change"]
RANK = ["Rank", "Name", "Untaxed Amount", "Invoices", "Credits", "Product Quantity", "Accounts",
        "Industries", "Top family", "Last sale", "Leading rep"] + PERFORMANCE
TABLES = {
    "ranking": ("Rankings", RANK + ["Net iPhones", "iPhone orders", "Group", "Group Untaxed Amount"]),
    "customers": ("Companies", ["Company", "Industry", "Untaxed Amount", "Leading rep", "Next step",
                                "Net iPhones", "iPhone orders", "Last iPhone", "Purchases",
                                "Odoo industry (tags)", "Suggested industry", "Status",
                                "Evidence", "Customer ID", "Reviewed by", "Reviewed at (UTC)",
                                "Previous industry", "Verified industry", "Classified by", "Comparison",
                                "Public source", "Confidence", "Odoo tags"] + PERFORMANCE),
    "reps": ("Sales reps", RANK),
    "months": ("Months", ["Month", "Untaxed Amount"]),
    "sectors": ("Industries", ["Industry", "Untaxed Amount"]),
    "families": ("Families", ["Product family", "Untaxed Amount"]),
    "mix": ("Product mix", ["Positive families", "Untaxed Amount"]),
    "lines": ("Invoice lines", ["Date", "Document", "Source", "Type", "Company", "Industry",
                                "Sales rep", "Branch", "Product", "SKU", "Family", "Raw family",
                                "Category", "Basis", "Product Quantity", "Untaxed Amount", "Document ID",
                                "Line ID", "Customer ID"]),
}
GREEN = "#007C48"
INK = "#122A22"
COLORS = [GREEN, "#54C992", "#506C9B", "#ECAD50", "#9673C0", "#B8C2CA"]


def current_columns(data):
    """Translate uploads from tabs opened before the dashboard update."""
    if data.get("version") == 2:
        return data
    customers = []
    for row in data["customers"]:
        if len(row) not in (15, 19, 23, 24, 25, 26):
            raise ValueError()
        row = row + [""] * (26 - len(row))
        customers.append(row[:9] + row[10:21] + row[23:] + [None] * 3)
    return dict(data, version=2, customers=customers,
                ranking=[r[:11] + [None] * 3 + r[11:] + ["", ""] for r in data["ranking"]],
                reps=[r + [None] * 3 for r in data["reps"]],
                lines=[r[:19] if len(r) == 20 else r for r in data["lines"]])


def workbook(data):
    data = current_columns(data)
    buffer = io.BytesIO()
    book = xlsxwriter.Workbook(buffer, {"strings_to_formulas": False, "strings_to_urls": False,
                                        "constant_memory": len(data["lines"]) > 30000})
    digits = max(0, min(int(data["digits"]), 6))
    # Match Invoice Analysis visually but retain full precision for the variance.
    number = "#,##0.00;[Red](#,##0.00);0.00"
    title = book.add_format(dict(bold=True, font_size=17, font_color=INK, bottom=2, bottom_color=GREEN))
    sub = book.add_format(dict(font_color="#51635D", font_size=10))
    heading = book.add_format(dict(bg_color=INK, font_color="white", bold=True, valign="vcenter"))
    alert = book.add_format(dict(font_color="#8B4A08", text_wrap=True, valign="vcenter"))
    big = [book.add_format(dict(bold=True, font_size=14, font_color=GREEN, bg_color="#E7F7EE",
                                num_format=fmt, align="left", valign="vcenter"))
           for fmt in (number, "#,##0")]
    styles = [{kind: book.add_format(dict(bg_color=color, font_color=INK, num_format=fmt,
                                          valign="vcenter"))
               for kind, fmt in (("money", number), ("plain", "General"), ("qty", number),
                                ("percent", "0.0%;[Red](0.0%);0.0%"))}
              for color in ("#FFFFFF", "#F1F6F4")]
    context = f"{data['company']}   /   {data['period']}   /   {data['currency']} before tax"

    def sheet(name, label, last):
        ws = book.add_worksheet(name)
        ws.hide_gridlines(2)
        ws.set_landscape()
        ws.fit_to_pages(1, 0)
        ws.set_margins(0.3, 0.3, 0.5, 0.5)
        ws.set_footer("&LTradeline Business&R&P / &N")
        ws.set_tab_color(GREEN if name == "Overview" else "#83B5A0")
        ws.set_column(0, 0, 2)
        ws.set_row(1, 29)
        ws.merge_range(1, 1, 1, last, label, title)
        ws.write_string(2, 1, context, sub)
        return ws

    main = sheet("Overview", "Tradeline Business   /   Performance", 7)
    main.set_column(1, 7, 22)
    main.write_string(3, 1, data["scope"], sub)
    main.set_row(5, 23)
    main.write_row(5, 1, ["Untaxed Amount", "Companies", "Invoices", "Credits", "iPhone to Mac",
                         "Needs review", "Line variance"], heading)
    main.set_row(6, 28)
    for i, value in enumerate(data["metrics"]):
        main.write(6, 1 + i, value, big[int(i != 0)])
    last_line = len(data["lines"]) + 5
    main.write_formula(6, 7, f"=ROUND(B7-SUM('Invoice lines'!Q6:Q{last_line}),{digits})", big[0],
                       round(data["metrics"][0] - sum(r[15] for r in data["lines"]), digits))
    main.write(8, 1, "Product Quantity", heading)
    main.write_formula(8, 2, f"=SUM('Invoice lines'!P6:P{last_line})", big[0],
                       sum(r[14] or 0 for r in data["lines"]))
    main.write(8, 3, "Count", heading)
    main.write_formula(8, 4, f"=COUNT('Invoice lines'!S6:S{last_line})", big[1], len(data["lines"]))
    main.set_row(8, 24)
    main.set_row(7, 32)
    main.merge_range(7, 1, 7, 7, data["notes"] or
                     "Line variance should be zero. Sales follow the selected filters. Buying patterns use the full loaded period.", alert)

    daily = bool(data["months"] and len(str(data["months"][0][0])) == 10)
    tables = dict(TABLES)
    if daily:
        tables["months"] = ("Days", ["Date", "Untaxed Amount"])
    for key, (name, headers) in tables.items():
        rows = data[key]
        if len(rows) > 1048571:
            raise BadRequest("Too many lines for Excel. Narrow the date range.")
        add_share = key in ("months", "sectors", "families", "mix", "lines")
        if add_share:
            headers = headers + ["Market share"]
        ws = sheet(name, "Tradeline Business   /   " + name, max(len(headers), 3))
        ws.write_string(3, 1, data["scope"], sub)
        if key == "customers":
            ws.write_comment("G5", "iPhone figures and purchases use the full loaded period across sales reps.")
        ws.freeze_panes(5, 2)
        ws.repeat_rows(0, 4)
        ws.set_row(4, 23)
        ws.write_row(4, 1, headers, heading)
        for col, label in enumerate(headers, 1):
            width = max([len(label) + 6, 16] + [len(str(r[col-1])) + 3 for r in rows[:300] if col <= len(r)])
            ws.set_column(col, col, min(width, 54))
        kinds = ["money" if h in ("Untaxed Amount", "Prior Untaxed Amount", "Group Untaxed Amount") else
                 "percent" if h in ("Market share", "Change") else "qty" if h == "Product Quantity" else "plain"
                 for h in headers]
        sales_col = headers.index("Untaxed Amount")
        total = data["metrics"][0]
        for index, row in enumerate(rows, 5):
            ws.set_row(index, 19)
            if add_share:
                row = row + [row[sales_col] * 100 / total if total > 0 else None]
            for col, (v, kind) in enumerate(zip(row, kinds), 1):
                if kind == "percent" and v is not None:
                    v /= 100
                ws.write(index, col, v, styles[index % 2][kind])
        if rows:
            ws.autofilter(4, 1, 4 + len(rows), len(headers))
            if key == "customers":
                status_col = headers.index("Status") + 1
                amber = book.add_format({"bg_color": "#FFF0CD", "font_color": "#804300", "bold": True})
                for status in ("Tentative", "Tagged"):
                    ws.conditional_format(5, status_col, 4 + len(rows), status_col, {
                        "type": "cell", "criteria": "==", "value": f'"{status}"', "format": amber,
                    })
            col = headers.index("Untaxed Amount") + 1
            if key != "lines":
                ws.conditional_format(5, col, 4 + len(rows), col,
                                      {"type": "data_bar", "bar_color": "#94DEB7"})

    def chart(key, kind, label, cell, limit=None):
        name = tables[key][0]
        count = min(len(data[key]), limit or len(data[key]))
        if not count:
            main.write(cell, label + " · No data", sub)
            return
        graph = book.add_chart({"type": kind})
        options = {"categories": [name, 5, 1, count + 4, 1],
                   "values": [name, 5, 2, count + 4, 2], "name": "Untaxed Amount"}
        if kind == "line":
            options.update(line={"color": GREEN, "width": 2.5},
                           marker={"type": "circle", "size": 4, "fill": {"color": GREEN}})
        elif kind == "pie":
            options.update(points=[{"fill": {"color": c}} for c in COLORS],
                           data_labels={"percentage": True, "position": "best_fit"})
        else:
            options["fill"] = {"color": GREEN}
        graph.add_series(options)
        graph.set_title({"name": label, "name_font": {"size": 12, "color": INK}})
        graph.set_legend({"position": "right"} if kind == "pie" else {"none": True})
        graph.set_chartarea({"border": {"none": True}})
        if kind == "bar":
            graph.set_y_axis({"reverse": True})
        graph.set_size({"width": 530, "height": 274})
        main.insert_chart(cell, graph, {"x_offset": 74 if cell.startswith("E") else 0})

    chart("months", "line", "Daily Untaxed Amount" if daily else "Monthly Untaxed Amount", "B10")
    chart("mix", "pie", "Product mix · positive family sales", "E10")
    chart("sectors", "bar", "Top industries by Untaxed Amount", "B25", 8)
    chart("families", "bar", "Top families by Untaxed Amount", "E25", 8)
    main.print_area("B2:H40")
    main.fit_to_pages(1, 1)
    book.close()
    return buffer.getvalue()


class BusinessExport(http.Controller):
    @http.route("/tradeline_business/excel", type="http", auth="user", methods=["POST"])
    def export_excel(self, snapshot, **kwargs):
        if not request.env["tradeline.business.dashboard"]._is_administrator():
            raise Forbidden()
        try:
            data = json.load(snapshot)
            if not data["lines"] or len(data["metrics"]) != 6:
                raise ValueError()
            data = current_columns(data)
            for key, (_, headers) in TABLES.items():
                if any(len(row) != len(headers) for row in data[key]):
                    raise ValueError()
            content = workbook(data)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError) as exc:
            raise BadRequest("Invalid report selection.") from exc
        return request.make_response(content, headers=[
            ("Content-Type", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("Content-Disposition", content_disposition("Tradeline Business.xlsx")),
            ("Cache-Control", "no-store"),
        ])
