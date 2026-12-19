"""Private business digest. The Executive schedule supplies the clock only."""
import base64
from collections import defaultdict
from datetime import timedelta
import json
import re

from odoo import api, fields, http, models
from odoo.exceptions import ValidationError
from odoo.http import content_disposition, request
from odoo.tools.misc import file_open


def summaries(data, close):
    """Use the same documents, signed line amounts and SKU keys as the dashboard."""
    digits = data["digits"]
    factor = 10 ** digits
    docs = data["docs"]
    def money(v):
        return f"{v / factor:,.{digits}f}"
    daily = defaultdict(int)
    for d in docs:
        daily[d["date"]] += sum(round(i["net"] * factor) for i in d["items"])
    dates = [close.replace(day=n) for n in range(1, close.day + 1)]
    peak = max([1] + [abs(x) for x in daily.values()])
    trend = [(dt.day, round(76 * abs(daily[dt.isoformat()]) / peak), daily[dt.isoformat()] < 0)
             for dt in dates]
    best = max(dates, key=lambda dt: daily[dt.isoformat()])
    peak_label = best.strftime("%d %b") + " · " + money(daily[best.isoformat()])
    for scope, start in [("Daily", close), ("Month to date", dates[0])]:
        groups = {x: defaultdict(int) for x in ("Sales reps", "Industries", "Companies", "Products", "Families", "Branches")}
        reach = defaultdict(set)
        accounts = set()
        sales = credits = missing = total = 0
        for d in docs:
            if not start.isoformat() <= d["date"] <= close.isoformat():
                continue
            c = data["customers"][d["customer"]]
            accounts.add(d["customer"])
            amount = sum(round(i["net"] * factor) for i in d["items"])
            total += amount
            if d["refund"]:
                credits += 1
            else:
                sales += 1
            if d["rep"]:
                rep = (d["rep"], d["repId"], d["code"])
                groups["Sales reps"][rep] += amount
                if not d["refund"] and c["industry"] != "Unclassified":
                    reach[rep].add(c["industry"])
            else:
                missing += amount
            groups["Companies"][d["customer"]] += amount
            groups["Industries"][c["industry"]] += amount
            groups["Branches"][d["branch"] or "No branch"] += amount
            for item in d["items"]:
                value = round(item["net"] * factor)
                groups["Products"][item["product"] + (" · " + item["sku"] if item["sku"] else "")] += value
                groups["Families"][item["family"]] += value
        def board(title):
            def label(k):
                if title == "Sales reps":
                    return f"{k[0]} · #{k[2] or k[1]} · {len(reach[k])} industries"
                return data["customers"][k]["name"] if title == "Companies" else k
            top = sorted(groups[title].items(), key=lambda row: (-row[1], label(row[0]), str(row[0])))[:10]
            largest = max([1] + [abs(v) for _, v in top])
            return title, [(label(k), money(v), round(abs(v) * 100 / largest), v < 0,
                            f"{v / total:.1%}" if total > 0 else "—") for k, v in top]
        yield dict(peak=peak_label, scope=scope, period=(start.strftime("%d %b – ") if start != close else "") + close.strftime("%d %b %Y"),
                   company=data["company"], currency=data["currency"], total=money(total), unassigned=money(missing),
                   count=sales, credits=credits, buyers=len(accounts), trend=trend, boards=[board(x) for x in groups])


class Digest(models.AbstractModel):
    _inherit = "tradeline.business.dashboard"

    def _clock(self):
        model = "tradeline.executive.report.schedule"
        if model in self.env:
            return self.env[model].sudo().with_context(active_test=False).search(
                [("company_id", "=", self.env.company.id)], limit=1)
        return None

    def _digest_key(self):
        return "tradeline_business.delivery.%s" % self.env.company.id

    @api.model
    def digest_settings(self):
        self._check_reviewer()
        clock = self._clock()
        param = self.env["ir.config_parameter"].sudo().get_param
        saved = json.loads(param(self._digest_key(), "{}"))
        timing = f"{clock.send_hour:02d}:00 · {clock.timezone}" if clock else "Executive schedule unavailable"
        return dict(recipients=saved.get("recipients", ""), enabled=saved.get("enabled", False),
                    timing=timing, last=param(self._digest_key() + ".queued", ""),
                    available=bool(clock) and not param("database.is_neutralized"))

    @api.model
    def save_digest_settings(self, recipients, enabled):
        self._check_reviewer()
        addresses = list(dict.fromkeys(a.strip().lower() for a in re.split("[,;]", recipients) if a.strip()))
        if any(not re.fullmatch(r"[a-z0-9._+%-]+@[a-z0-9.-]+\.[a-z]{2,}", a) for a in addresses):
            raise ValidationError("Enter valid email addresses separated by commas.")
        if enabled and (not addresses or not self.digest_settings()["available"]):
            raise ValidationError("Delivery requires a recipient and an Executive schedule on a live database.")
        self.env["ir.config_parameter"].sudo().set_param(self._digest_key(), json.dumps(
            dict(recipients=", ".join(addresses), enabled=bool(enabled))))
        return self.digest_settings()

    def _digest_files(self, close):
        self._check_reviewer()
        data = self.report(close.replace(day=1), close)
        if data["incomplete"]:
            raise ValidationError("Business report coverage is incomplete.")
        with file_open("tradeline_business/static/description/tradeline_logo.png", "rb") as image:
            logo = "data:image/png;base64," + base64.b64encode(image.read()).decode()
        files = []
        for summary in summaries(data, close):
            html = self.env["ir.qweb"]._render("tradeline_business.business_brief", dict(s=summary, logo=logo))
            pdf = self.env["ir.actions.report"]._run_wkhtmltopdf([str(html)], landscape=False,
                specific_paperformat_args={"data-report-margin-top": 10, "data-report-margin-bottom": 10})
            files.append((summary, pdf))
        return files

    @api.model
    def _queue_digests(self):
        self._check_reviewer()
        for company in self.env.user.company_ids:
            service = self.with_context(allowed_company_ids=[company.id])
            config = service.digest_settings()
            if not config["enabled"] or not config["available"]:
                continue
            clock = service._clock()
            now = clock._local_now()
            close = now.date() - timedelta(days=1)
            if now.hour < clock.send_hour or config["last"] >= close.isoformat():
                continue
            service._queue_day(close)

    def _queue_day(self, close):
        self._check_reviewer()
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", (732014, self.env.company.id))
        config = self.digest_settings()
        if not config["enabled"] or not config["available"] or config["last"] >= close.isoformat():
            return
        files = self._digest_files(close)
        daily, mtd = (s for s, pdf in files)
        for address in config["recipients"].split(", "):
            self.env["mail.mail"].sudo().create({
                "email_from": "tradeline.odoo18@tradelinestores.com", "email_to": address,
                "subject": f"Tradeline Business | {self.env.company.name} | {daily['period']} | Daily & MTD",
                "body_html": f"""<div style="font-family:Arial;color:#18362e;border-top:5px solid #008353;padding:20px">
                    <b>TRADELINE &nbsp; / &nbsp; BUSINESS</b><h2>{daily['period']}</h2>
                    <p>Daily net sales &nbsp; <b>{daily['currency']} {daily['total']}</b></p>
                    <p>Month to date &nbsp; <b>{mtd['currency']} {mtd['total']}</b></p>
                    <p>Both PDFs include the top ten sales reps, industries, companies, products, families and branches.</p>
                    <small>Internal use only · Before tax, after credits</small></div>""",
                "attachment_ids": [fields.Command.create({
                    "name": f"Tradeline Business - {s['scope']} - {close}.pdf",
                    "datas": base64.b64encode(pdf), "mimetype": "application/pdf",
                }) for s, pdf in files],
                "auto_delete": True,
            })
        self.env["ir.config_parameter"].sudo().set_param(self._digest_key() + ".queued", close.isoformat())


class BusinessPreview(http.Controller):
    @http.route("/tradeline_business/brief/<int:company_id>/<string:period>", type="http", auth="user", methods=["GET"])
    def preview(self, company_id, period, **kw):
        service = request.env["tradeline.business.dashboard"].with_context(allowed_company_ids=[company_id])
        service._check_reviewer()
        clock = service._clock()
        close = (clock._local_now().date() if clock else fields.Date.context_today(service)) - timedelta(days=1)
        summary, pdf = service._digest_files(close)[int(period == "mtd")]
        return request.make_response(pdf, headers=[("Content-Type", "application/pdf"),
            ("Content-Disposition", content_disposition(f"Business {summary['scope']} {close}.pdf")),
            ("Cache-Control", "private, no-store")])
