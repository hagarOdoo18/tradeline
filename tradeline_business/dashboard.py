from collections import defaultdict
from datetime import date
from functools import lru_cache
from hashlib import sha256
import json
import re
import unicodedata

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError
from odoo.osv import expression

from .industry import apply_tags, classify, supplier_tag, tag_industry, tag_sector
from .products import family_for


def archive_scope(company):
    # Same operating-business split as tradeline_customer_intelligence.
    markers = expression.OR([
        [(field, "ilike", token)]
        for field in ("source_journal_name", "source_journal_code", "source_team_name",
                      "number", "source_name", "source_reference_number")
        for token in ("xprs", "-x/")
    ])
    if "xprs" in company.lower():
        return markers
    if "tradeline" in company.lower():
        return ["!"] + markers
    return [("id", "=", 0)]


def archive_key(source_db, source_partner_id, invoice_id):
    return f"legacy:{source_db}:{source_partner_id or 'invoice-' + str(invoice_id)}"


def tax_key(value):
    """Keep tax identifiers out of browser payloads and stable across comparison periods."""
    text = unicodedata.normalize("NFKC", value or "").upper()
    text = re.sub(r"[\s./-]", "", text)
    text = "".join(str(unicodedata.decimal(c)) if c.isdecimal() else c for c in text)
    if re.fullmatch(r"EG[0-9]{9}", text):
        text = text[2:]
    # Reject placeholders and personal national IDs. Keep significant leading zeroes.
    if (not re.fullmatch(r"(?:[A-Z]{2})?[0-9]{6,13}", text)
            or len(set(text.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"))) < 2):
        return ""
    return "tax:" + sha256(text.encode()).hexdigest()


def consolidate(customers, docs, resolve=tag_sector):
    """Group for reporting only. Keep each source record available for its own review."""
    groups = defaultdict(list)
    keys = {}
    for key, customer in customers.items():
        ids = customer.pop("taxKeys")
        target = next(iter(ids)) if len(ids) == 1 else key
        keys[key] = target
        groups[target].append(customer)
    for doc in docs:
        doc["customer"] = keys[doc["customer"]]
    result = {}
    for key, members in groups.items():
        if len(members) == 1:
            result[key] = members[0]
            continue
        members.sort(key=lambda c: (c["status"] != "Verified",
                                    -c["decision"] if c["status"] == "Verified" else 0,
                                    c["industry"] == "Unclassified", c["status"] == "Tagged",
                                    not c["partner"], c["name"]))
        main = members[0]
        names = {name for c in members for name in [c["name"], *c["aliases"]]}
        tags = sorted({name for c in members for name in c["tags"]})
        group = dict(main, members=members, aliases=sorted(names - {main["name"]}), tags=tags,
                     supplier=any(c["supplier"] for c in members), partial=any(c["partial"] for c in members))
        sectors = {c["industry"] for c in members if c["industry"] != "Unclassified" and c["status"] != "Tagged"}
        if len(sectors) > 1 and main["status"] != "Verified":
            group.update(industry="Unclassified", status="Ambiguous", hints=", ".join(sorted(sectors)),
                         origin="Conflicting classifications", review=True)
        if main["status"] == "Tagged":
            # A tag copied into an empty industry must never corroborate itself.
            group.update(industry="Unclassified", hints="", status="Unknown", origin="Needs research")
        apply_tags(group, resolve)
        group["review"] |= any(c["review"] for c in members) or len(sectors) > 1
        result[key] = group
    return result


def archive_vendor(line):
    # The source account.invoice.line.vendor_name is a res.partner relation.
    # Some imports serialized its ID as text. IDs have meaning only in that DB.
    label = (line.source_vendor_name or "").strip()
    vendor_id = line.source_vendor_id
    if line.source_db == "live_11nov_2024":
        if vendor_id and label.isdecimal() and str(vendor_id) != label:
            return label  # Conflicting source evidence cannot certify a device.
        code = str(vendor_id or label)
        if code == "158445" and label.casefold() in ("", "158445", "abm"):
            return "ABM"
        if code == "173540":
            return "ABM Egypt"
    return label or (str(vendor_id) if vendor_id else "")


def classification_guide(customers, resolve=tag_sector):
    """Use only labels already visible on the reported accounts, including merged members."""
    groups = defaultdict(list)
    for name in sorted({" ".join(name.split()) for c in customers.values() for name in c["tags"]}, key=str.casefold):
        groups[resolve(name) or ""].append(name)
    # Lead with a real many-to-one example and keep unmapped labels separate.
    return [dict(sector=sector, tags=groups[sector])
            for sector in sorted(groups, key=lambda s: (not s, -len(groups[s]), s))]


def batches(model, domain, names):
    last = 0
    while True:
        # Use the ORM's access-checked query without materializing retail invoice records.
        query = model._search(domain + [("id", ">", last)], order="id", limit=32000)
        columns = ["id", *names]
        sql = query.select(*(model._field_to_sql(query.table, n, query) for n in columns))
        rows = [dict(zip(columns, row)) for row in model.env.execute_query(sql)]
        if not rows:
            break
        yield rows
        last = rows[-1]["id"]
        if len(rows) < 32000:
            break


class BusinessDashboard(models.AbstractModel):
    _name = "tradeline.business.dashboard"
    _description = "Business sales"

    def _report_scope(self):
        branches = getattr(self.env.user, "branch_ids", False)
        return [self.env.uid, self.env.company.id, sorted(self.env.companies.ids),
                sorted(branches.ids) if branches else []]

    @api.model
    def can_resume(self, scope, revision=None, signatures=None):
        self._check_reviewer()
        if revision is not None and revision != self._industries().revision:
            return False
        if scope != self._report_scope() or not all(self.env[name].has_access("read") for name in (
                "account.invoice.report", "account.move", "account.move.line", "legacy.invoice",
                "legacy.invoice.line", "res.partner")):
            return False
        if signatures:
            if not isinstance(signatures, list) or len(signatures) > 2:
                return False
            for cached in signatures:
                if not isinstance(cached, list) or len(cached) != 3:
                    return False
                start, end = map(fields.Date.to_date, cached[:2])
                if not start or not end or not date(2026, 1, 1) <= start <= end <= fields.Date.context_today(self):
                    return False
                _, current = self._invoice_analysis(start, end)
                if current != cached:
                    return False
        return True

    def _invoice_analysis(self, start, end):
        """Read the pivot's signed measures and use its move-line IDs as the inclusion list."""
        # Resolve the exact contact in this database. A name search on the
        # many2one itself would also include similarly named vendors.
        vendors = self.env["res.partner"].with_context(active_test=False).search([("name", "=", "ABM")])
        if len(vendors) > 1:
            raise ValidationError(_("More than one vendor is named ABM. Check the vendor records."))
        domain = [
            ("company_id", "=", self.env.company.id), ("state", "=", "posted"),
            ("move_type", "in", ["out_invoice", "out_refund"]),
            ("invoice_date", ">=", start), ("invoice_date", "<=", end),
            ("move_id.company_type", "=", "company"), ("vendor_id", "in", vendors.ids),
        ]
        branches = getattr(self.env.user, "branch_ids", False)
        if branches:
            domain.append(("branch_id", "in", branches.ids))
        # The custom SQL report joins this field without declaring it in
        # Odoo's _depends. Include vendor changes made in this transaction.
        self.env["product.product"].flush_model(["vendor_id"])
        rows = self.env["account.invoice.report"].search_read(
            domain, ["move_id", "price_subtotal", "quantity", "invoice_date", "move_type",
                     "partner_id", "product_id", "sales_rep_id", "branch_id"], order="id", load=None)
        # A valid snapshot must still represent the same lines, dates, amounts,
        # quantities and attribution when a user opens or returns to the report.
        digest = sha256(json.dumps(rows, default=str, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
        return {row["id"]: row for row in rows}, [start.isoformat(), end.isoformat(), digest]

    @api.model
    def report(self, start, end):
        self._check_reviewer()
        return self._build_report(start, end, self._industries())

    def _build_report(self, start, end, rules):
        start, end = fields.Date.to_date(start), fields.Date.to_date(end)
        if not start or not end or not date(2025, 1, 1) <= start <= end <= fields.Date.context_today(self):
            raise ValidationError(_("Select dates between January 2025 and today."))
        company = self.env.company
        currency = company.currency_id
        branches = getattr(self.env.user, "branch_ids", False)
        customers, docs, notes = {}, [], []
        incomplete = False
        report_signature = None
        excluded_keys = set()
        if start.year == 2025:
            model = self.env["legacy.invoice"]
            domain = [
                ("company_id", "=", company.id), ("active", "=", True),
                ("invoice_type", "in", ["out_invoice", "out_refund"]),
                ("state", "in", ["open", "paid"]), ("source_partner_type", "=", "company"),
                ("invoice_date", ">=", start), ("invoice_date", "<=", min(end, date(2025, 12, 31))),
            ] + archive_scope(company.name)
            if branches:
                domain.append(("source_team_name", "in", branches.mapped("name")))
                notes.append("2025 includes exact archive team / allowed branch name matches only.")
            if not model.has_access("read") or not self.env["legacy.invoice.line"].has_access("read"):
                incomplete = True
                notes.append("2025 unavailable. Archive read permission required.")
            elif not any(x in company.name.lower() for x in ("tradeline", "xprs")):
                incomplete = True
                notes.append("2025 unavailable. No operating company mapping.")
            else:
                excluded, numeric_vendors = self._collect(model, domain, True, customers, docs, excluded_keys, rules.resolve)
                if numeric_vendors:
                    notes.append(f"2025 totals may be understated. {numeric_vendors:,} archived lines "
                                 "have numeric vendor codes that could not be verified as ABM.")
                if excluded:
                    notes.append(f"Excluded {excluded} archive documents outside {currency.name}. "
                                 "Affected accounts require review before outreach.")
                if not docs:
                    incomplete = True
                    notes.append("No matching archived business invoices in the selected period.")
        if end.year >= 2026:
            analysis, report_signature = self._invoice_analysis(max(start, date(2026, 1, 1)), end)
            moves = {row["move_id"] for row in analysis.values()}
            if moves:
                self._collect(self.env["account.move"], [("id", "in", list(moves))], False, customers, docs,
                              resolve=rules.resolve, analysis=analysis)
                included = sum(len(d["items"]) for d in docs if d["source"] == "Odoo")
                if included != len(analysis):
                    incomplete = True
                    notes.append("Some Invoice Analysis lines are unavailable. Check invoice and contact access.")
        if incomplete:
            notes.append("Exclusive purchase patterns are paused because archive coverage is incomplete.")
        active = {doc["customer"] for doc in docs}
        customers = {key: c for key, c in customers.items() if key in active}
        for key, customer in customers.items():
            customer["partial"] = key in excluded_keys or not customer["partner"]
            customer["aliases"] = sorted(customer["aliases"])
            customer.update(classify(customer["name"], True, customer["saved"], customer["aliases"],
                                     account_key=key if company.name.strip().casefold() == "tradeline" else None))
        self._annotate_reviews(customers, rules)
        customers = consolidate(customers, docs, rules.resolve)
        self._apply_supplier_directory(customers)
        return dict(scope=self._report_scope(), incomplete=incomplete, customers=customers, docs=docs, notes=notes, company=company.name,
                    currency=currency.name, digits=currency.decimal_places, mappingRevision=rules.revision, reportSignature=report_signature,
                    tagGuide=classification_guide(customers, rules.resolve))

    def _apply_supplier_directory(self, customers):
        """Find supplier evidence even when a matching billing record had no sales."""
        wanted = {k for k, c in customers.items() if k.startswith("tax:") and not c["supplier"]}
        if not wanted:
            return
        categories = self.env["res.partner.category"].with_context(lang="en_US", active_test=True)
        labels = {}
        for tag in categories.search([]):
            parent = tag
            while parent and parent.active:
                if supplier_tag(parent.name):
                    labels[tag.id] = tag.name
                    break
                parent = parent.parent_id
        if not labels:
            return
        # Match only commercial billing identities visible to this user. Never
        # send raw tax IDs or append outside sales to a report.
        partners = self.env["res.partner"].with_context(active_test=False)
        rows = partners.search_read([
            ("company_id", "in", [False, self.env.company.id]),
            ("category_id", "in", list(labels)), ("vat", "!=", False),
        ], ["name", "vat", "commercial_partner_id", "category_id"], load=None, order="id")
        for row in rows:
            key = tax_key(row["vat"])
            if key not in wanted or row["id"] != row["commercial_partner_id"]:
                continue
            tags = [labels[t] for t in row["category_id"] if t in labels]
            if tags:
                customers[key]["supplier"] = True
                customers[key].setdefault("supplierLinks", []).append(
                    dict(name=row["name"], partner=row["id"], tags=tags))

    def _collect(self, model, domain, old, customers, docs, excluded_keys=None, resolve=tag_sector, analysis=None):
        excluded = numeric_vendors = 0
        currency = self.env.company.currency_id
        partners = self.env["res.partner"].with_context(active_test=False)
        keys = ["partner_id", "source_partner_name", "source_partner_tax_id",
                "source_db", "source_partner_id", "currency_id", "source_currency_name"] if old else ["commercial_partner_id"]
        identity = lru_cache(maxsize=32768)(tax_key)
        # The source domain determines eligibility. Names, tags, reviews and
        # tax IDs can classify and group the selected accounts only.
        for rows in batches(model, domain, keys):
            field = keys[0]
            ids = {r[field] for r in rows if r[field]}
            if old:
                contacts = partners.search_read([("id", "in", list(ids))], ["commercial_partner_id"], load=None)
                mapping = {p["id"]: p["commercial_partner_id"] for p in contacts}
            else:
                mapping = {key: key for key in ids}
            # Read narrow projections once. Avoid building a recordset per retail
            # invoice or prefetching every contact field to obtain size and devices.
            fields_needed = ["name", "vat", "category_id"] + [
                f for f in ("company_size", "company_device") if f in partners._fields]
            if old:
                # Partition once instead of evaluating archive_scope on the entire ledger twice.
                domestic = []
                for row in rows:
                    if (row["currency_id"] == currency.id and
                            row["source_currency_name"] in (None, False, currency.name)):
                        domestic.append(row)
                    else:
                        excluded += 1
                        root = mapping.get(row["partner_id"])
                        excluded_keys.add(f"p{root}" if root else archive_key(
                            row["source_db"], row["source_partner_id"], row["id"]))
                rows = domestic
            roots = partners.search_read([("id", "in", list(set(mapping.values())))],
                                         fields_needed, load=None, order="id")
            tag_ids = {tid for root in roots for tid in root["category_id"]}
            categories = self.env["res.partner.category"].with_context(active_test=True, lang="en_US")
            labels = {tag.id: tag.name for tag in categories.browse(list(tag_ids)) if tag.active}
            supplier_ids = set()
            for tag in categories.browse(list(labels)):
                parent = tag
                while parent and parent.active:
                    if supplier_tag(parent.name):
                        supplier_ids.add(tag.id)
                        break
                    parent = parent.parent_id
            snapshots = {r["id"]: sorted([[t, labels[t]] for t in r["category_id"] if t in labels])
                         for r in roots if r["category_id"]}
            sectors = {pid: tag_industry((label for _, label in values), resolve) for pid, values in snapshots.items()}
            roots_by_id = {r["id"]: r for r in roots}
            parents = {key: roots_by_id.get(value) for key, value in mapping.items()}
            selected = {}
            for row in rows:
                partner = parents.get(row[field])
                if not old and not partner:
                    continue
                alias = row.get("source_partner_name") or ""
                pid = partner["id"] if partner else False
                name = (partner and partner["name"]) or alias or "Unnamed company"
                saved = sectors.get(pid, "")
                tags = snapshots.get(pid, [])
                key = f"p{pid}" if partner else archive_key(
                    row["source_db"], row["source_partner_id"], row["id"])
                tax = identity((partner or {}).get("vat")) or identity(row.get("source_partner_tax_id"))
                if key not in customers:
                    customers[key] = dict(
                        name=name, partner=pid, saved=saved,
                        tagSnapshot=snapshots.get(pid, []) if partner else [],
                        archiveInvoice=False if partner else row["id"],
                        aliases=set(), taxKeys=set(), supplier=any(t in supplier_ids for t, _ in tags),
                        size=(partner or {}).get("company_size") or "",
                        devices=(partner or {}).get("company_device") or 0)
                customer = customers[key]
                if tax:
                    customer["taxKeys"].add(tax)
                if alias and alias != name:
                    customer["aliases"].add(alias)
                selected[row["id"]] = key
            if selected:
                numeric_vendors += self._documents(model.browse(list(selected)), selected, old, docs, analysis)
            # Release prefetched fields between batches on large retail ledgers.
            model.browse([r["id"] for r in rows]).invalidate_recordset()
            partners.browse(list(roots_by_id)).invalidate_recordset()

        return excluded, numeric_vendors

    def _linked_reps(self, records, old, lines):
        """Only resolve missing headers. Never substitute salesperson login or cashier."""
        evidence = defaultdict(list)
        if old:
            for record in records:
                if not record.source_sales_rep_name:
                    for line in lines[record.id]:
                        if line.source_line_sales_rep_name:
                            evidence[record.id].append((line.source_line_sales_rep_name,
                                line.source_line_sales_rep_code, line.source_line_sales_rep_id, "Archive line"))
            return evidence
        missing = records.filtered(lambda move: not move.sales_rep_id)
        if not missing:
            return evidence
        def add(move_id, seller, source):
            if seller:
                evidence[move_id].append((seller.name, seller.code, seller.id, source))
        company = self.env.company
        original = self.env["account.move"].search([
            ("id", "in", missing.reversed_entry_id.ids), ("company_id", "=", company.id),
            ("move_type", "=", "out_invoice"), ("state", "=", "posted")])
        by_id = {move.id: move.sales_rep_id for move in original}
        for move in missing:
            if move.move_type == "out_refund":
                add(move.id, by_id.get(move.reversed_entry_id.id), "Original invoice")
        if "pos.order" in self.env:
            pos = self.env["pos.order"]
            if "sales_rep_id" in pos._fields and pos.has_access("read"):
                for order in pos.search([("account_move", "in", missing.ids),
                                         ("company_id", "=", company.id), ("state", "!=", "cancel")]):
                    add(order.account_move.id, order.sales_rep_id, "POS order")
        sale = self.env["sale.order"]
        if sale.has_access("read") and self.env["sale.order.line"].has_access("read"):
            items = self.env["account.move.line"].search([
                ("move_id", "in", missing.ids), ("sale_line_ids", "!=", False)])
            orders = sale.search([("id", "in", items.sale_line_ids.order_id.ids),
                                  ("company_id", "=", company.id), ("state", "=", "sale")])
            sellers = {order.id: order.sales_rep_id for order in orders}
            for item in items:
                for order in item.sale_line_ids.order_id:
                    add(item.move_id.id, sellers.get(order.id), "Sales order")
        return evidence

    @staticmethod
    def _resolve_rep(name, code, rep_id, candidates):
        if name:
            return name, code, rep_id, "Invoice Sales Rep"
        if not candidates:
            return "", "", 0, "No recorded rep"
        identities = {(n, c, i) for n, c, i, _ in candidates}
        n, c, i = candidates[0][:3]
        if len(identities) != 1 or (rep_id and rep_id != i) or (code and code != c):
            return "", "", 0, "Conflicting rep records"
        return n, c, i, " + ".join(sorted({row[3] for row in candidates}))

    def _documents(self, records, selected, old, docs, analysis):
        currency = self.env.company.currency_id
        lines = defaultdict(list)
        if old:
            items = self.env["legacy.invoice.line"].search([("invoice_id", "in", records.ids)])
        else:
            items = self.env["account.move.line"].search([
                ("move_id", "in", records.ids), ("display_type", "=", "product")])
        # Batch only fields the dashboard consumes, including product metadata.
        records.fetch(["invoice_date"] + ([
            "number", "invoice_type", "amount_untaxed", "source_sales_rep_name",
            "source_sales_rep_code", "source_sales_rep_id", "source_team_name"
        ] if old else ["name", "move_type", "amount_untaxed_signed", "sales_rep_id"] +
            (["branch_id"] if "branch_id" in records._fields else [])))
        items.fetch(["product_id", "name", "item_code"] + ([
            "invoice_id", "source_db", "source_vendor_id", "source_vendor_name", "product_name", "quantity", "source_family_name",
            "source_sub_category_name", "product_category_id", "price_subtotal"
        ] if old else ["move_id", "family_id", "categ_id"]))
        if old:
            # An archived invoice can point to a current variant owned by a
            # different company. Look up fallbacks with ordinary record rules.
            product_model = self.env["product.product"].with_context(active_test=False)
            visible_products = {p.id: p for p in product_model.search([("id", "in", items.product_id.ids)])}
        for item in items:
            lines[(item.invoice_id if old else item.move_id).id].append(item)
        numeric_vendors = 0
        evidence = self._linked_reps(records, old, lines)
        for record in records:
            refund = (record.invoice_type if old else record.move_type) == "out_refund"
            sign = -1 if refund else 1
            total = record.amount_untaxed * sign if old else record.amount_untaxed_signed
            rep = record.source_sales_rep_name if old else record.sales_rep_id.name
            code = record.source_sales_rep_code if old else record.sales_rep_id.code
            rep_id = record.source_sales_rep_id if old else record.sales_rep_id.id
            rep, code, rep_id, rep_source = self._resolve_rep(rep, code, rep_id, evidence.get(record.id))
            source = "Archive" if old else "Odoo"
            # The legacy Salesperson is a user, distinct from the CRM sales rep.
            # Display it as context for review only, never as ranking evidence.
            hint = ""
            if old and not rep and "source_salesperson_name" in items._fields:
                names = {line.source_salesperson_name for line in lines[record.id] if line.source_salesperson_name}
                if len(names) == 1:
                    hint = names.pop()
                elif names:
                    hint = "Multiple salespeople"
            products = []
            excluded_lines = 0
            for line in lines[record.id]:
                if old:
                    product = visible_products.get(line.product_id.id, product_model)
                    vendor = archive_vendor(line) or product.vendor_id.name or ""
                    if vendor.strip().casefold() != "abm":
                        if vendor.strip().isdecimal():
                            numeric_vendors += 1
                        excluded_lines += 1
                        continue
                    # product_name and product_category_id are stored computations
                    # from the linked variant. Use only original invoice fields
                    # when the current variant is outside this company.
                    restricted = line.product_id and not product
                    name = (not restricted and line.product_name) or line.name or product.display_name or line.item_code
                    family = line.source_family_name or product.family_id.name
                    category = (line.source_sub_category_name or
                                (not restricted and line.product_category_id.display_name) or product.categ_id.display_name)
                    net = currency.round(line.price_subtotal * sign)
                    quantity = line.quantity * sign
                else:
                    row = analysis.get(line.id)
                    if not row:
                        excluded_lines += 1
                        continue
                    product = line.product_id
                    name = product.display_name or line.name
                    family = line.family_id.name or product.family_id.name
                    category = line.categ_id.display_name or product.categ_id.display_name
                    net, quantity = row["price_subtotal"], row["quantity"]
                name, family, category = name or "Unnamed line", family or "", category or ""
                bucket, basis = family_for(name, family, category)
                products.append(dict(product=name, vendor="ABM", raw=family, category=category, family=bucket,
                                     basis=basis, net=net, qty=quantity,
                                     line=line.id, itemCode=(line.item_code or (not old and product.barcode) or ""),
                                     sku=(line.item_code if old else product.default_code) or ""))
            if not products:
                continue
            # Keep the original header for drill-down only. A header difference
            # is never a vendor-tagged line and cannot change the pivot measures.
            mismatch = not excluded_lines and not currency.is_zero(total - sum(p["net"] for p in products))
            docs.append(dict(id=record.id, source=source, customer=selected[record.id], excludedLines=excluded_lines,
                             number=(record.number if old else record.name) or str(record.id),
                             date=fields.Date.to_string(record.invoice_date), refund=refund,
                             rep=rep or "", repSource=rep_source, repHint=hint, code=str(code or ""), repId=rep_id or 0,
                             branch=(record.source_team_name if old else (record.branch_id.name if "branch_id" in record._fields else "")) or "",
                             net=currency.round(total), mismatch=mismatch, items=products))
        return numeric_vendors
