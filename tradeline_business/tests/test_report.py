from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class BusinessReportTest(TransactionCase):
    def setUp(self):
        super().setUp()
        self.admin = self.env.ref("base.user_admin")
        self.admin.groups_id = [
            Command.link(self.env.ref("account.group_account_readonly").id),
            Command.link(self.env.ref("accounting_customization.group_accounting_reporting_price_subtotal").id),
        ]
        self.service = self.env["tradeline.business.dashboard"].with_user(self.admin)
        # Each test starts with the built-in taxonomy, even after an interactive QA run.
        self.env["ir.config_parameter"].sudo().set_param(self.service._mapping_key(), False)

    def _vendor(self, name="ABM"):
        partners = self.env["res.partner"].with_context(active_test=False)
        return partners.search([("name", "=", name)], limit=1) or partners.create({"name": name})

    def test_sources(self):
        self.env.company.name = "Tradeline QA"
        customer = self.env["res.partner"].create({"name": "River School", "is_company": True})
        vendor = self._vendor()
        product = self.env["product.product"].create({"name": "iPhone 16", "type": "consu", "vendor_id": vendor.id})
        archive = self.env["legacy.invoice"]
        for i, (kind, state) in enumerate([
            ("out_invoice", "paid"), ("out_refund", "open"), ("out_invoice", "cancel"),
            ("out_invoice", "open"), ("out_invoice", "draft"),
        ], 1):
            invoice = archive.create({
                "source_db": "qa", "source_id": i, "partner_id": customer.id,
                "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
                "source_partner_name": customer.name, "source_partner_type": "company",
                "invoice_date": "2025-12-31", "amount_untaxed": 100 if i == 1 else 20,
                "state": state, "invoice_type": kind, "number": ("XPRS" if i == 4 else "TL") + str(i),
            })
            self.env["legacy.invoice.line"].create({
                "source_id": i, "invoice_id": invoice.id, "quantity": 1,
                "product_id": product.id, "source_family_name": "iPhone",
                "price_subtotal": invoice.amount_untaxed,
            })
        for kind, amount in [("out_invoice", 200), ("out_refund", 10)]:
            move = self.env["account.move"].create({
                "move_type": kind, "partner_id": customer.id, "invoice_date": "2026-01-02",
                "invoice_line_ids": [Command.create({
                    "product_id": product.id, "quantity": 1, "price_unit": amount,
                    "tax_ids": [Command.clear()],
                })],
            })
            move.action_post()
        result = self.service.report("2025-01-01", "2026-01-31")
        key = f"p{customer.id}"
        docs = [doc for doc in result["docs"] if doc["customer"] == key]
        self.assertEqual(result["customers"][key]["industry"], "Education")
        self.assertEqual(sorted(doc["net"] for doc in docs), [-20, -10, 100, 200])
        self.assertTrue(all(doc["items"][0]["vendor"] == "ABM" for doc in docs))
        self.assertFalse(any(doc["mismatch"] for doc in docs))
        self.assertEqual(sum(item["net"] for doc in docs for item in doc["items"]), 270)


    def test_archived_company_does_not_reclassify_a_live_individual(self):
        self.env.company.name = "Tradeline QA"
        partner = self.env["res.partner"].create({"name": "Mariam Hassan"})
        team = self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False
        invoice = self.env["legacy.invoice"].create({
            "source_db": "qa", "source_id": 909, "partner_id": partner.id, "source_team_name": team,
            "source_partner_name": "River School", "source_partner_tax_id": "123456789", "source_partner_type": "company",
            "invoice_date": "2025-12-31", "amount_untaxed": 12, "state": "paid", "invoice_type": "out_invoice",
        })
        for i, vendor in enumerate(["ABM", "158445"], 1):
            self.env["legacy.invoice.line"].create({
                "source_id": 9090 + i, "invoice_id": invoice.id, "quantity": 1,
                "source_family_name": "Mac", "source_vendor_name": vendor, "price_subtotal": 6,
            })
        vendor = self._vendor()
        product = self.env["product.product"].create({"name": "Cable", "vendor_id": vendor.id})
        move = self.env["account.move"].create({
            "move_type": "out_invoice", "partner_id": partner.id, "invoice_date": "2026-01-02",
            "invoice_line_ids": [Command.create({"product_id": product.id, "quantity": 1, "price_unit": 1})],
        })
        move.action_post()
        report = self.service.report("2025-12-31", "2026-01-02")
        self.assertTrue(any("numeric vendor codes" in note for note in report["notes"]))
        self.assertFalse(any(d["source"] == "Odoo" and d["id"] == move.id for d in report["docs"]))
        archived = next(d for d in report["docs"] if d["source"] == "Archive" and d["id"] == invoice.id)
        self.assertEqual([item["net"] for item in archived["items"]], [6])

    def test_archive_vendor_reference_and_inaccessible_variant(self):
        self.env.company.name = "Tradeline QA"
        other = self.env["res.company"].create({"name": "Separate QA company"})
        private = self.env["product.product"].sudo().create({
            "name": "Private linked variant", "company_id": other.id,
        })
        service = self.service.with_context(allowed_company_ids=[self.env.company.id])
        self.assertFalse(service.env["product.product"].search([("id", "=", private.id)]))
        team = self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False
        invoice = self.env["legacy.invoice"].create({
            "source_db": "live_11nov_2024", "source_id": 919, "source_team_name": team,
            "source_partner_name": "River School", "source_partner_tax_id": "123456789", "source_partner_type": "company",
            "invoice_date": "2025-12-31", "amount_untaxed": 60, "state": "paid", "invoice_type": "out_invoice",
        })
        for i, (label, vendor_id) in enumerate([
            ("158445", 0), ("", 158445), ("173540", 0), ("158445", 173540), ("Other", 158445), ("99999", 0)
        ], 1):
            self.env["legacy.invoice.line"].sudo().create({
                "source_id": 9190 + i, "invoice_id": invoice.id, "quantity": i, "price_subtotal": 10,
                "source_vendor_name": label, "source_vendor_id": vendor_id,
                "product_id": private.id, "name": "MacBook Air",
            })
        self.env.invalidate_all()
        result = service.report("2025-12-31", "2025-12-31")
        doc = next(d for d in result["docs"] if d["id"] == invoice.id)
        self.assertEqual(sorted(i["qty"] for i in doc["items"]), [1, 2])
        self.assertTrue(all(i["vendor"] == "ABM" for i in doc["items"]))
        self.assertNotIn("Private linked variant", str(result))
        self.assertFalse(doc["mismatch"])

    def test_unlinked_archive_and_currency(self):
        self.env.company.name = "Tradeline QA"
        for i, currency in enumerate([self.env.company.currency_id.name, "OTHER"], 501):
            invoice = self.env["legacy.invoice"].create({
                "source_db": "qa", "source_id": i, "source_partner_id": 555,
                "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
                "source_partner_name": "Academy LLC", "source_partner_type": "company",
                "invoice_date": "2025-12-15", "amount_untaxed": 123,
                "state": "open", "invoice_type": "out_invoice", "source_currency_name": currency,
            })
            self.env["legacy.invoice.line"].create({
                "invoice_id": invoice.id, "source_id": i, "source_vendor_name": "ABM",
                "name": "Cable", "quantity": 1, "price_subtotal": 100,
            })
        result = self.service.report("2025-12-01", "2025-12-31")
        key = "legacy:qa:555"
        account = result["customers"][key]
        self.assertTrue(account["partial"])
        docs = [d for d in result["docs"] if d["customer"] == key]
        self.assertEqual(len(docs), 1)
        self.assertTrue(docs[0]["mismatch"])
        self.assertEqual(docs[0]["net"], 123)
        self.assertEqual([item["net"] for item in docs[0]["items"]], [100])

    def test_archive_source_type_and_vendor_take_precedence_over_linked_records(self):
        self.env.company.name = "Tradeline QA"
        partner = self.env["res.partner"].create({"name": "Hill Bank", "is_company": True})
        vendor = self._vendor()
        cable = self.env["product.product"].create({"name": "Cable", "vendor_id": vendor.id})
        invoices = self.env["legacy.invoice"].create([{
            "source_db": "qa", "source_id": i, "partner_id": partner.id,
            "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
            "source_partner_name": partner.name, "source_partner_type": kind,
            "invoice_date": "2025-12-15", "amount_untaxed": 50, "state": "open", "invoice_type": "out_invoice",
        } for i, kind in enumerate(("company", "person", False, "company"), 520)])
        # The last invoice has no source lines. Its header cannot create an ABM sale.
        for invoice in invoices[:-1]:
            self.env["legacy.invoice.line"].create([{
                "invoice_id": invoice.id, "source_id": i, "source_vendor_name": label,
                "source_vendor_id": vendor_id, "product_id": cable.id, "quantity": i, "price_subtotal": 10,
            } for i, (label, vendor_id) in enumerate([
                ("ABM", 0), (False, 0), ("ABM Egypt", 0), ("Other", 0), (False, 158445),
            ], 1)])
        report = self.service.report("2025-12-15", "2025-12-15")
        docs = [doc for doc in report["docs"] if doc["id"] in invoices.ids]
        self.assertEqual([doc["id"] for doc in docs], [invoices[0].id])
        self.assertEqual(sorted(item["qty"] for item in docs[0]["items"]), [1, 2])
        self.assertEqual(docs[0]["excludedLines"], 3)

    def test_archive_only_decision(self):
        from odoo.exceptions import AccessError, ValidationError
        self.env.company.name = "Tradeline QA"
        doc = self.env["legacy.invoice"].create({
            "source_db": "qa", "source_id": 654, "source_partner_id": 765,
            "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
            "source_partner_name": "Unnamed QA LLC", "source_partner_type": "company",
            "invoice_date": "2025-12-15", "amount_untaxed": 123,
            "state": "open", "invoice_type": "out_invoice",
        })
        self.env["legacy.invoice.line"].create({
            "invoice_id": doc.id, "source_id": 654, "source_vendor_name": "ABM",
            "name": "iPhone", "quantity": 1, "price_subtotal": 123,
        })
        key = "legacy:qa:765"
        report = lambda: self.service.report("2025-12-01", "2025-12-31")["customers"][key]
        self.assertEqual(report()["industry"], "Unclassified")
        args = (doc.id, "local:Education", 0, doc.source_partner_name)
        with self.assertRaises(AccessError):
            self.service.with_user(self.env.ref("base.public_user")).review_archive(*args)
        saved = self.service.review_archive(*args)
        self.assertEqual(saved["industry"], "Education")
        self.assertEqual(report()["status"], "Verified")
        self.assertFalse(doc.partner_id)
        with self.assertRaises(ValidationError):
            self.service.review_archive(*args)

    def test_individual_billing_contact_and_tagged_person_are_not_company_sales(self):
        parent = self.env["res.partner"].create({"name": "Hill Bank", "is_company": True})
        tag = self.env["res.partner.category"].create({"name": "Telecom"})
        contacts = self.env["res.partner"].create([
            {"name": "Buyer", "parent_id": parent.id, "type": "invoice"},
            {"name": "Nile QA", "category_id": [Command.link(tag.id)]},
        ])
        vendor = self._vendor()
        product = self.env["product.product"].create({"name": "iPhone", "vendor_id": vendor.id})
        moves = self.env["account.move"].create([{
            "move_type": "out_invoice", "partner_id": contact.id, "invoice_date": "2026-01-03",
            "invoice_line_ids": [Command.create({
                "product_id": product.id, "quantity": 1, "price_unit": 120, "tax_ids": [Command.clear()],
            })],
        } for contact in contacts])
        moves.action_post()
        self.assertEqual(moves[0].commercial_partner_id, parent)
        self.assertEqual(moves.mapped("company_type"), ["person", "person"])
        result = self.service.report("2026-01-03", "2026-01-03")
        self.assertFalse(any(doc["id"] in moves.ids for doc in result["docs"]))

    def test_company_abm_lines_match_invoice_reporting(self):
        # No business name, tag or VAT signal is necessary for a company invoice.
        partner = self.env["res.partner"].create({"name": "Nile QA", "is_company": True})
        vendor, other, lower = self._vendor(), self._vendor("ABM Egypt"), self._vendor("abm")
        mac, cable, case, service, phone = self.env["product.product"].create([
            {"name": "MacBook Air", "vendor_id": vendor.id},
            {"name": "iPhone cable", "vendor_id": vendor.id},
            {"name": "iPad case", "vendor_id": other.id},
            {"name": "Repair service"},
            {"name": "iPhone", "vendor_id": lower.id},
        ])
        tax = self.env["account.tax"].create({"name": "Test 14%", "amount": 14, "amount_type": "percent",
                                               "type_tax_use": "sale", "price_include_override": "tax_excluded"})
        day = "2026-01-04"
        dozen = self.env.ref("uom.product_uom_dozen")
        mixed = [(mac, 100), (cable, 20), (case, 50), (service, 20), (phone, 10)]
        moves = self.env["account.move"].create([{
            "move_type": kind, "partner_id": partner.id, "invoice_date": day,
            "invoice_line_ids": [Command.create({
                "product_id": product.id, "price_unit": price, "quantity": 1,
                "product_uom_id": (dozen if product == cable else product.uom_id).id,
                "tax_ids": [Command.set(tax.ids)],
            }) for product, price in items],
        } for kind, items in [
            ("out_invoice", mixed), ("out_refund", mixed), ("out_invoice", [(case, 15)]),
            ("out_invoice", [(mac, 99)]),  # Leave the final invoice in draft.
        ]])
        moves[:-1].action_post()
        self.assertEqual(moves[0].amount_total, 228)
        reference = self.service.env["account.invoice.report"].search([
            ("company_id", "=", self.env.company.id), ("state", "=", "posted"),
            ("invoice_date", "=", day), ("move_type", "in", ["out_invoice", "out_refund"]),
            ("move_id.company_type", "=", "company"), ("vendor_id.name", "=", "ABM"),
            ("move_id", "in", moves.ids),
        ])
        self.assertEqual(len(reference), 4)
        self.assertEqual(sorted(round(row.quantity, 6) for row in reference), [-12, -1, 1, 12])
        result = self.service.report(day, day)
        docs = [doc for doc in result["docs"] if doc["id"] in moves.ids]
        self.assertEqual(sorted(doc["net"] for doc in docs), [-200, 200])
        self.assertTrue(all(doc["excludedLines"] == 3 and not doc["mismatch"] for doc in docs))
        items = [item for doc in docs for item in doc["items"]]
        self.assertCountEqual([item["line"] for item in items], reference.ids)
        expected = {row.id: row for row in reference}
        for doc in docs:
            for item in doc["items"]:
                row = expected[item["line"]]
                self.assertEqual(doc["id"], row.move_id.id)
                self.assertEqual(item["vendor"], "ABM")
                self.assertAlmostEqual(item["qty"], row.quantity)
                self.assertAlmostEqual(item["net"], row.price_subtotal)
        signatures = [result["reportSignature"]]
        self.assertTrue(self.service.can_resume(result["scope"], signatures=signatures))
        cable.vendor_id = other
        self.assertFalse(self.service.can_resume(result["scope"], signatures=signatures))

    def test_duplicate_abm_name_requires_review(self):
        from odoo.exceptions import ValidationError
        self._vendor()
        self.env["res.partner"].create({"name": "ABM"})
        with self.assertRaisesRegex(ValidationError, "ABM"):
            self.service.report("2026-01-04", "2026-01-04")

    def test_reporting_untaxed_amount_permission_is_required(self):
        from odoo.exceptions import AccessError
        group = self.env.ref("accounting_customization.group_accounting_reporting_price_subtotal")
        self.admin.groups_id = [Command.unlink(group.id)]
        with self.assertRaises(AccessError):
            self.service.report("2026-01-04", "2026-01-04")

    def test_guide_uses_only_reported_tags(self):
        from ..dashboard import classification_guide
        result = classification_guide({
            "a": {"tags": ["Computer services", "Supplier (B2B)"]},
            "b": {"tags": ["Telecom", "Computer services"]},
        })
        self.assertEqual(result, [
            {"sector": "Technology", "tags": ["Computer services", "Telecom"]},
            {"sector": "", "tags": ["Supplier (B2B)"]},
        ])
        self.assertEqual(classification_guide({}), [])

    def test_combined_tags_require_independent_evidence(self):
        from ..dashboard import consolidate
        from ..industry import supplier_tag
        self.assertTrue(all(supplier_tag(s) for s in ("Supplier (B2B)", "Suppliers", "Reseller", "الموردين")))
        self.assertFalse(supplier_tag("Systems integrator"))
        customers = {
            str(i): dict(taxKeys={"same"}, partner=i, name=str(i), tags=["Retail"], aliases=[],
                         industry="Retail", status="Tagged", supplier=False, partial=False, decision=0, review=True)
            for i in [1, 2]
        }
        group = consolidate(customers, [])["same"]
        self.assertEqual(group["comparison"], "Tag only")

    def test_scope_tax_tags_and_mixed_devices(self):
        from ..dashboard import tax_key
        self.env.company.name = "Tradeline QA"
        tags = self.env["res.partner.category"]
        supplier = tags.create({"name": "Suppliers"})
        child = tags.create({"name": "Channel", "parent_id": supplier.id})
        tech = tags.create({"name": "Telecom"})
        contacts = self.env["res.partner"].create([
            {"name": "Vodafone Egypt", "vat": "123456789", "category_id": [Command.set([tech.id])]},
            {"name": "Vodafone مصر", "vat": "123456789", "category_id": [Command.set([child.id])]},
        ])
        self.assertFalse(tax_key("000000000"))
        self.assertFalse(tax_key(None))
        key = tax_key("EG ١٢٣-٤٥٦-٧٨٩")
        self.assertEqual(key, tax_key("123456789"))
        for i, partner in enumerate(contacts, 810):
            doc = self.env["legacy.invoice"].create({
                "source_db": "qa", "source_id": i, "partner_id": partner.id,
                "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
                "source_partner_name": partner.name, "source_partner_type": "company",
                "invoice_date": "2025-12-10", "amount_untaxed": 160,
                "state": "open", "invoice_type": "out_invoice",
            })
            for j, (vendor, amount) in enumerate([(" abm ", 100), ("Other", 40), (False, 20)]):
                self.env["legacy.invoice.line"].create({
                    "invoice_id": doc.id, "source_id": i * 10 + j, "source_family_name": "iPhone",
                    "source_vendor_name": vendor, "quantity": 1, "price_subtotal": amount,
                })
        report = self.service.report("2025-12-10", "2025-12-10")
        group = report["customers"][key]
        self.assertEqual({c["partner"] for c in group["members"]}, set(contacts.ids))
        self.assertTrue(group["supplier"])
        self.assertEqual(group["saved"], "Technology")
        docs = [d for d in report["docs"] if d["customer"] == key]
        self.assertEqual(len(docs), 2)
        self.assertTrue(all(d["excludedLines"] == 2 and not d["mismatch"] for d in docs))
        self.assertEqual(sum(item["net"] for d in docs for item in d["items"]), 200)

    def test_supplier_outside_period(self):
        from ..dashboard import tax_key
        tags = self.env["res.partner.category"]
        parent = tags.create({"name": "Reseller"})
        child = tags.create({"name": "Indirect", "parent_id": parent.id})
        partner = self.env["res.partner"].create({
            "name": "No recent sales", "vat": "123456789", "category_id": [Command.set([child.id])]})
        key = tax_key("EG 123-456-789")
        unrelated = tax_key("987654321")
        accounts = {k: {"supplier": False} for k in (key, unrelated, "p7")}
        self.service._apply_supplier_directory(accounts)
        self.assertTrue(accounts[key]["supplier"])
        self.assertEqual(accounts[key]["supplierLinks"][0]["partner"], partner.id)
        self.assertNotIn("123456789", str(accounts[key]))
        self.assertFalse(accounts[unrelated]["supplier"])
        self.assertFalse(accounts["p7"]["supplier"])
        parent.active = False
        accounts = {key: {"supplier": False}}
        self.service._apply_supplier_directory(accounts)
        self.assertFalse(accounts[key]["supplier"])

    def test_create_sector_needs_explicit_confirmation(self):
        from odoo.exceptions import ValidationError
        partner = self.env["res.partner"].create({"name": "Hill Works", "is_company": True})
        tags = self.env["res.partner.category"]
        tags.search([("name", "=", "Business services")]).write({"active": False})
        args = (partner.id, "local:Business services", [], 0, partner.name, True)
        with self.assertRaises(ValidationError):
            self.service.review_industry(*args)
        result = self.service.review_industry(*args, create_sector=True)
        self.assertNotEqual(result["status"], "Verified")
        self.assertEqual(partner.category_id.name, "Business services")
        self.assertFalse(partner.industry_id)

    def test_tag_review(self):
        from odoo.exceptions import AccessError, ValidationError
        service = self.service
        partner = self.env["res.partner"].create({"name": "North Bank", "is_company": True})
        partner.industry_id = self.env["res.partner.industry"].create({"name": "Education"})
        tags = self.env["res.partner.category"]
        other = tags.create({"name": "Supplier (B2B)"})
        wrong = tags.create({"name": "Computer services"})
        partner.category_id = other | wrong
        snapshot = service._tag_snapshot(partner)
        args = (partner.id, "local:Education", snapshot, 0, partner.name)
        with self.assertRaises(AccessError):
            service.with_user(self.env.ref("base.public_user")).review_industry(*args)
        self.assertIn("local:Education", [row["id"] for row in service.review_choices(partner.id)])
        local = service.review_industry(*args, sync=False)
        self.assertEqual(local["comparison"], "Different")
        self.assertEqual(local["saved"], "Technology")
        self.assertEqual(partner.category_id, other | wrong)
        with self.assertRaises(ValidationError):
            service.review_industry(partner.id, "local:Retail", [], local["decision"], partner.name, True)
        result = service.review_industry(partner.id, "local:Retail", snapshot, local["decision"],
                                         partner.name, True, True)
        self.assertEqual(result["status"], "Verified")
        self.assertEqual(result["industry"], "Education")
        self.assertEqual(result["comparison"], "Different")
        self.assertEqual(result["saved"], "Retail")
        self.assertEqual(partner.industry_id.name, "Education")
        self.assertIn(other, partner.category_id)
        self.assertNotIn(wrong, partner.category_id)
        self.assertEqual(result["audit"]["by"], self.admin.name)
        with self.assertRaises(ValidationError):
            service.review_industry(*args)

    def test_resume_access(self):
        from odoo.exceptions import AccessError
        self.assertTrue(self.service.can_resume(self.service._report_scope()))
        self.assertFalse(self.service.can_resume([]))
        with self.assertRaises(AccessError):
            self.service.with_user(self.env.ref("base.public_user")).can_resume([])

    def test_only_designated_administrator(self):
        from odoo.exceptions import AccessError
        from odoo.tests.common import new_test_user
        other = new_test_user(self.env, login="business_other_admin", groups="base.group_system")
        service = self.service.with_user(other)
        menu = self.env.ref("tradeline_business.business_root")
        self.assertTrue(self.service._is_administrator())
        self.assertFalse(service._is_administrator())
        private = self.env["tradeline.business.review"]
        self.assertTrue(self.env.ref("tradeline_business.access_business_review_private"))
        for user in (self.admin, other, self.env.ref("base.public_user")):
            for op in ("read", "write", "create", "unlink"):
                self.assertFalse(private.with_user(user).has_access(op))
        self.assertIn(menu.id, menu.with_user(self.admin)._visible_menu_ids())
        self.assertNotIn(menu.id, menu.with_user(other)._visible_menu_ids(debug=True))
        self.assertNotIn(menu.id, menu.with_user(other)._visible_menu_ids())
        self.assertIn(menu.id, menu.with_user(self.admin)._visible_menu_ids())
        with self.assertRaises(AccessError):
            service.report("2025-01-01", "2025-01-31")
        with self.assertRaises(AccessError):
            service.review_choices(self.admin.partner_id.id)
        with self.assertRaises(AccessError):
            service.review_industry(self.admin.partner_id.id, 1, False, 0, "Admin")

    def test_private_snapshot(self):
        from odoo import fields
        from odoo.exceptions import AccessError
        from unittest.mock import patch
        from datetime import timedelta
        service = self.service.with_context({}, allowed_company_ids=[self.admin.company_id.id],
                                            lang=self.admin.lang, tz=self.admin.tz or "UTC")
        today = fields.Date.context_today(service).isoformat()
        args = ("2026-01-01", today)
        sample = dict(incomplete=False, customers={}, docs=[], scope=service._report_scope())
        with patch.object(type(service), "report", return_value=sample) as report:
            job = self.env.ref("tradeline_business.cron_business_snapshot")
            self.assertEqual(job.user_id, self.admin)
            job.ir_actions_server_id.with_user(job.user_id).run()
            report.assert_called_once_with(fields.Date.to_date(args[0]), fields.Date.to_date(today))
            report.reset_mock()
            self.assertIn("asOf", service.open_report(*args))
            import base64, json, zlib
            wire = service.open_report(*args, packed=True)
            self.assertEqual(json.loads(zlib.decompress(base64.b64decode(wire["deflate"]))), sample)
            report.assert_not_called()
            self.assertNotIn("asOf", service.open_report("2025-01-01", today))
            report.assert_called_once_with("2025-01-01", today)
            report.reset_mock()
            with self.assertRaises(AccessError):
                service.with_user(self.env.ref("base.public_user")).open_report(*args)
            self.assertFalse(service.env["tradeline.business.snapshot"].has_access("read"))
            row = service._snapshot_row()
            row.signature = "different"
            self.assertNotIn("asOf", service.open_report(*args))
            row.signature = service._signature(fields.Date.context_today(service))
            row.prepared = fields.Datetime.now() - timedelta(minutes=16)
            self.assertNotIn("asOf", service.open_report(*args))
            self.assertEqual(report.call_count, 2)

    def test_assigned_branches_only(self):
        from odoo.tests.common import new_test_user
        if not self.env.ref("branch.res_branch_user_rule", raise_if_not_found=False):
            self.skipTest("Branch module unavailable")
        branches = self.env["res.branch"].create([
            dict(name=name, company_id=self.env.company.id) for name in ("Alpha", "Beta", "Other")])
        user = new_test_user(self.env, login="tlb_assigned", groups="branch.group_branch_user")
        user.branch_ids = [Command.set(branches[:2].ids)]
        visible = branches.with_user(user).search([("id", "in", branches.ids)])
        self.assertEqual(set(visible.ids), set(branches[:2].ids))

    def test_rep_evidence(self):
        resolve = self.service._resolve_rep
        pos = ("Ada", "A", 5, "POS order")
        sale = ("Ada", "A", 5, "Sales order")
        other = ("Bob", "B", 6, "Sales order")
        self.assertEqual(resolve(False, False, False, [pos, sale])[0], "Ada")
        self.assertEqual(resolve(False, False, False, [pos, other])[-1], "Conflicting rep records")
        self.assertEqual(resolve("Bob", "B", 6, [pos])[0], "Bob")
        self.assertFalse(resolve(False, "B", 6, [pos])[0])
        self.assertFalse(resolve(False, False, False, [])[0])

    def test_digest_totals(self):
        from datetime import date
        from ..digest import summaries
        def doc(day, amount):
            return dict(date="2026-03-" + day, refund=amount < 0,
                        customer="x", rep="", branch="", items=[dict(net=amount, product="Air", sku="a", family="Mac")])
        data = dict(docs=[doc("01", 20), doc("02", 15), doc("02", -5)],
                    customers={"x": dict(name="Demo", industry="Technology")}, digits=2, currency="EGP", company="Demo")
        day, month = summaries(data, date(2026, 3, 2))
        self.assertEqual((day["total"], month["total"]), ("10.00", "30.00"))
        self.assertEqual((month["unassigned"], day["credits"]), ("30.00", 1))
        self.assertFalse(day["boards"][0][1])
        self.assertEqual(month["boards"][3][1][0][1], "30.00")

    def test_digest_delivery(self):
        from datetime import date
        from unittest.mock import patch
        from odoo.exceptions import AccessError, ValidationError
        service = self.service
        with self.assertRaises(AccessError):
            service.with_user(self.env.ref("base.public_user")).digest_settings()
        with self.assertRaises(ValidationError):
            service.save_digest_settings("bad", True)
        self.assertFalse(service.save_digest_settings("", False)["enabled"])
        params = self.env["ir.config_parameter"].sudo()
        params.set_param("database.is_neutralized", False)
        clock = type("Clock", (), {"send_hour": 7, "timezone": "Africa/Cairo"})()
        files = [(dict(scope=x, period="Sample", total="10", currency="EGP"), b"%PDF-sample") for x in ["Daily", "MTD"]]
        with patch.object(type(service), "_clock", return_value=clock), patch.object(type(service), "_digest_files", return_value=files):
            cfg = service.save_digest_settings("one@example.invalid, two@example.invalid, one@example.invalid", True)
            self.assertEqual(cfg["timing"], "07:00 · Africa/Cairo")
            for _ in range(2):
                service._queue_day(date(2026, 3, 31))
            mails = self.env["mail.mail"].search([("email_to", "in", ["one@example.invalid", "two@example.invalid"])])
            self.assertEqual(len(mails), 2)
            self.assertEqual(len(mails.attachment_ids), 4)
            self.assertTrue(all(m.state == "outgoing" for m in mails))

    def test_manage_industries(self):
        from odoo.exceptions import AccessError, ValidationError
        service = self.service
        tags = self.env["res.partner.category"].create([
            dict(name="Computer services"), dict(name="QA telecom group"), dict(name="Supplier (QA)")])
        self.env["res.partner.category"].create(dict(name="Protected child", parent_id=tags[-1].id))
        partner = self.env["res.partner"].create(dict(
            name="River School", is_company=True, category_id=[Command.set(tags.ids)]))
        vendor = self._vendor()
        product = self.env["product.product"].create({"name": "iPhone 16", "vendor_id": vendor.id})
        move = self.env["account.move"].create(dict(
            move_type="out_invoice", partner_id=partner.id, invoice_date="2026-01-02",
            invoice_line_ids=[Command.create(dict(product_id=product.id, quantity=2,
                                                  price_unit=90, tax_ids=[Command.clear()]))]))
        move.action_post()
        dates = ["2026-01-02"] * 2
        catalog = service.industry_manager()
        key = f"p{partner.id}"
        draft = dict(company=catalog["company"], revision=catalog["revision"], key="",
                     label="QA networks", selected=["computer services", "qa telecom group"])
        with self.assertRaises(AccessError):
            service.with_user(self.env.ref("base.public_user")).industry_manager()
        for invalid in [dict(label="Technology"), dict(company=-1), dict(selected=["supplier qa"]), dict(selected=["protected child"])]:
            with self.assertRaises(ValidationError):
                service.preview_industry(dict(draft, **invalid), *dates)
        preview = service.preview_industry(draft, *dates)
        self.assertEqual(len(preview["moves"]), 2)
        self.assertEqual(preview["customers"][key]["saved"], draft["label"])
        self.assertEqual(preview["customers"][key]["net"], 180)
        self.assertEqual(service.report(*dates)["customers"][key]["saved"], "Technology")
        with self.assertRaises(ValidationError):
            service.save_industry(dict(draft, label="Another name"), preview["token"])
        revision = service.save_industry(draft, preview["token"])
        with self.assertRaises(ValidationError):
            service.save_industry(draft, preview["token"])
        self.assertFalse(service.can_resume(service._report_scope(), draft["revision"]))
        customer = service.report(*dates)["customers"][key]
        self.assertEqual(customer["saved"], draft["label"])
        self.assertTrue(customer["supplier"])
        service.review_industry(partner.id, "local:QA networks", customer["tagSnapshot"], 0, partner.name)
        draft.update(key=draft["label"], label="QA mobile", revision=revision, selected=["qa telecom group"])
        preview = service.preview_industry(draft, *dates)
        self.assertEqual(len(preview["moves"]), 1)
        service.save_industry(draft, preview["token"])
        customer = service.report(*dates)["customers"][key]
        self.assertEqual(customer["industry"], "QA mobile")
        self.assertEqual(customer["saved"], "QA mobile")
        self.assertEqual(customer["status"], "Verified")
        self.assertEqual(set(partner.category_id.ids), set(tags.ids))

    def test_contact_tags(self):
        from odoo.exceptions import AccessError, ValidationError
        service = self.service
        cats = self.env["res.partner.category"].create([
            dict(name="Computer services"), dict(name="School"), dict(name="Supplier QA"), dict(name="Internal QA")])
        child = cats.create(dict(name="Dealer QA", parent_id=cats[2].id))
        a, b = self.env["res.partner"].create([dict(name="River QA", category_id=[Command.set(cats[:1].ids)]),
                                              dict(name="Green QA", category_id=[Command.link(cats[3].id)])])
        def draft(tags):
            return dict(company=service.env.company.id, revision=0, tags=tags,
                        contacts=[dict(id=p.id, name=p.name, snapshot=service._tag_snapshot(p)) for p in (b, a)])
        with self.assertRaises(AccessError):
            service.with_user(self.env.ref("base.public_user")).preview_contact_tags(draft(child.ids))
        opts = service.contact_tag_options()["tags"]
        self.assertTrue(next(t for t in opts if t["id"] == child.id)["supplier"])
        data = draft(cats[:1].ids)
        plan = service.preview_contact_tags(data)
        self.assertFalse(plan["rows"][0]["add"])
        self.assertEqual(b.category_id, cats[3])
        for bad in [dict(company=-1), dict(tags=[]), dict(contacts=data["contacts"] * 51)]:
            with self.assertRaises(ValidationError):
                service.preview_contact_tags(dict(data, **bad))
        with self.assertRaises(ValidationError):
            service.apply_contact_tags(draft(cats[1].ids), plan["token"], True)
        self.assertEqual(service.apply_contact_tags(data, plan["token"]), 1)
        self.assertEqual(set(b.category_id.ids), {cats[0].id, cats[3].id})
        with self.assertRaises(ValidationError):
            service.apply_contact_tags(data, plan["token"])
        data = draft([child.id, cats[1].id])
        plan = service.preview_contact_tags(data)
        self.assertTrue(all(r["conflict"] and r["supplier"] for r in plan["rows"]))
        with self.assertRaises(ValidationError):
            service.apply_contact_tags(data, plan["token"])
        self.assertEqual(service.apply_contact_tags(data, plan["token"], True), 2)
        self.assertTrue(all(child in p.category_id and cats[1] in p.category_id for p in (a,b)))
        self.assertFalse(service._decisions([a.id, b.id]))
        stale = draft(cats[3].ids)
        preview = service.preview_contact_tags(stale)
        b.name = "Changed name"
        with self.assertRaises(ValidationError):
            service.apply_contact_tags(stale, preview["token"])
        self.assertNotIn(cats[3], a.category_id)
