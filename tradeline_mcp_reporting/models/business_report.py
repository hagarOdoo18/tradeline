"""Fixed read-only report. Never return raw customer records or snapshot payloads."""
from collections import defaultdict
from datetime import date
from decimal import Decimal

from odoo import fields
from odoo.exceptions import AccessError, ValidationError


DIMENSIONS = ("industry", "company", "product", "family", "invoice", "classification", "month", "rep")


def enabled(env):
    return bool(not env.is_superuser() and "tradeline.business.dashboard" in env
                and env.uid == env.ref("base.user_admin").id
                and env.user.has_group("base.group_system")
                and env["ai.copilot.settings"].sudo().search([], limit=1).enable_mcp_business)


def report(bridge, spec):
    bridge._assert_mcp_access()
    if not enabled(bridge.env):
        raise AccessError("Tradeline Business requires the Administrator account and separate Business reporting approval.")
    env = bridge.env
    service = env["tradeline.business.dashboard"].with_context(allowed_company_ids=[env.user.company_id.id])
    today = fields.Date.context_today(service).isoformat()
    options = validate(spec, today)
    data = service.open_report("2025-01-01", today)
    if data["incomplete"]:
        raise ValidationError("Invoice coverage is incomplete. Check Tradeline Business before reporting.")
    return summarize(data, options)


def validate(spec, today):
    allowed = {"group_by", "date_from", "date_to", "limit", "offset", "industry", "company",
               "family", "sku", "classification", "comparison", "product", "rep", "segment"}
    if not isinstance(spec, dict) or set(spec) - allowed:
        raise ValidationError("Unsupported Tradeline Business filters.")
    opts = dict(group_by="industry", date_from="2025-01-01", date_to=today, limit=20, offset=0)
    opts.update(spec)
    for k, v in opts.items():
        if k in ("limit", "offset"):
            if type(v) is not int or not (1 <= v <= 100 if k == "limit" else 0 <= v <= 100000):
                raise ValidationError("Use limit 1–100 and offset 0–100000.")
        elif not isinstance(v, str) or not v.strip() or len(v) > 512:
            raise ValidationError("Use nonempty text filters of up to 512 characters.")
    if opts.get("segment") not in (None, "iphone_only", "iphone_without_mac"):
        raise ValidationError("Use iphone_only or iphone_without_mac.")
    if opts["group_by"] not in DIMENSIONS:
        raise ValidationError("Unsupported ranking.")
    try:
        for key in ("date_from", "date_to"):
            if date.fromisoformat(opts[key]).isoformat() != opts[key]:
                raise ValueError
    except ValueError:
        raise ValidationError("Use YYYY-MM-DD dates.") from None
    if not "2025-01-01" <= opts["date_from"] <= opts["date_to"] <= today:
        raise ValidationError("Select a period between January 2025 and today.")
    return opts


def prospects(data, opts):
    # Use all visible history in the selected period, before applying product
    # filters. A phone-only query must not hide evidence of a Mac purchase.
    bought = defaultdict(set)
    units = defaultdict(Decimal)
    uncertain = set()
    for doc in data["docs"]:
        if not opts["date_from"] <= doc["date"] <= opts["date_to"]:
            continue
        key = doc["customer"]
        c = data["customers"][key]
        if doc.get("mismatch") or c.get("partial") or c.get("typeConflict"):
            uncertain.add(key)
        for item in doc["items"]:
            family = item["family"]
            if family == "Unresolved":
                uncertain.add(key)
            if not doc["refund"] and (item["qty"] > 0 or item["net"] > 0):
                bought[key].add(family)
            if family == "iPhone":
                units[key] += Decimal(str(item["qty"]))
    return {key for key, families in bought.items() if key not in uncertain and units[key] > 0
            and "iPhone" in families and "Mac" not in families
            and (opts["segment"] != "iphone_only" or len(families) == 1)}


def summarize(data, opts):
    dim = opts["group_by"]
    selected = prospects(data, opts) if opts.get("segment") else None
    groups = {}
    documents, accounts = set(), set()
    total = Decimal(0)
    reps = defaultdict(lambda: defaultdict(set))
    for doc in data["docs"]:
        if doc.get("code") and doc.get("repId"):
            reps[doc["code"]][doc["source"]].add(doc["repId"])
    for doc in data["docs"]:
        if not doc["business"] or not opts["date_from"] <= doc["date"] <= opts["date_to"]:
            continue
        if selected is not None and doc["customer"] not in selected:
            continue
        customer = data["customers"][doc["customer"]]
        status = customer["status"]
        classification = {"Proposed": "Recommended", "Verified": "Reviewed", "Approved": "Approved source",
                          "Tagged": "Tag only", "Tentative": "Tentative"}.get(status, "Rule-based")
        if customer["industry"] == "Unclassified":
            classification = "Unclassified"
        code = doc.get("code")
        rep_id = doc.get("repId")
        unique = code and rep_id and all(len(ids) == 1 for ids in reps[code].values())
        suffix = "#" + code if unique else doc["source"] + (" " + str(rep_id) if rep_id else "")
        labels = dict(company=customer["name"], classification=classification, industry=customer["industry"],
                      comparison=customer.get("comparison") or "", month=doc["date"][:7],
                      invoice=doc["number"], rep=doc["rep"] + " · " + suffix if doc["rep"] else "Unassigned")
        if any(k in opts and opts[k].casefold() != v.casefold() for k, v in labels.items()):
            continue
        document = (doc["source"], doc["id"])
        for item in doc["items"]:
            if any(k in opts and (item[k] or "").casefold() != opts[k].casefold() for k in ("product", "sku", "family")):
                continue
            if dim == "product":
                key = (item["product"], item["sku"])
            elif dim == "family":
                key = item["family"]
            elif dim == "invoice":
                key = document
            elif dim == "company":
                key = doc["customer"]
            else:
                key = labels[dim]
            if key not in groups:
                row = dict(name=item[dim] if dim in ("product", "family") else labels[dim],
                           net_sales=Decimal(0), net_units=Decimal(0), accounts=set(), invoices=set(), credits=set())
                if dim == "product":
                    row["sku"] = item["sku"]
                if dim in ("company", "invoice"):
                    row.update({k: labels[k] for k in ("industry", "classification", "comparison")})
                if dim == "invoice":
                    model = "account.move" if doc["source"] == "Odoo" else "legacy.invoice"
                    row.update(company=labels["company"], date=doc["date"], source=doc["source"],
                               path="/odoo/%s/%s" % (model, doc["id"]))
                groups[key] = row
            row = groups[key]
            amount = Decimal(str(item["net"]))
            total += amount
            row["net_sales"] += amount
            row["net_units"] += Decimal(str(item["qty"]))
            row["accounts"].add(doc["customer"])
            row["credits" if doc["refund"] else "invoices"].add(document)
            documents.add(document)
            accounts.add(doc["customer"])
    rows = sorted(groups.values(), key=lambda r: (dim == "rep" and r["name"] == "Unassigned", -r["net_sales"], r["name"]))
    start = opts["offset"]
    page = rows[start:start + opts["limit"]]
    for rank, row in enumerate(page, start + 1):
        row["rank"] = rank if dim != "rep" or row["name"] != "Unassigned" else None
        for k in ("accounts", "invoices", "credits"):
            row[k] = len(row[k])
        for k in ("net_sales", "net_units"):
            row[k] = float(row[k])
    end = start + len(page)
    return dict(title="Tradeline Business", currency=data["currency"], company=data["company"], filters=opts,
                rows=page, group_count=len(rows), next_offset=end if end < len(rows) else None,
                totals=dict(net_sales=float(total), accounts=len(accounts), documents=len(documents)),
                provenance=dict(source="Tradeline Business confirmed business invoices and credits, before tax",
                                prepared_utc=data.get("asOf"), coverage_notes=data.get("notes", []),
                                basis="Full dashboard classifications including recommended and tentative. Product filters count matching lines only. Totals cover all pages."))
