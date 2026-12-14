from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class BusinessReportTest(TransactionCase):
    def setUp(self):
        super().setUp()
        self.admin = self.env.ref("base.user_admin")
        self.admin.groups_id = [Command.link(self.env.ref("account.group_account_readonly").id)]
        self.service = self.env["tradeline.business.dashboard"].with_user(self.admin)

    def test_sources(self):
        self.env.company.name = "Tradeline QA"
        customer = self.env["res.partner"].create({"name": "River School", "is_company": True})
        product = self.env["product.product"].create({"name": "iPhone 16", "type": "consu"})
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
        self.assertTrue(all(doc["customerType"] == "Business" and doc["business"] for doc in docs))
        self.assertFalse(any(doc["mismatch"] for doc in docs))
        self.assertEqual(sum(item["net"] for doc in docs for item in doc["items"]), 270)


    def test_unlinked_archive_and_currency(self):
        self.env.company.name = "Tradeline QA"
        for i, currency in enumerate([self.env.company.currency_id.name, "OTHER"], 501):
            self.env["legacy.invoice"].create({
                "source_db": "qa", "source_id": i, "source_partner_id": 555,
                "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
                "source_partner_name": "Academy LLC", "source_partner_type": "person",
                "invoice_date": "2025-12-15", "amount_untaxed": 123,
                "state": "open", "invoice_type": "out_invoice", "source_currency_name": currency,
            })
        result = self.service.report("2025-12-01", "2025-12-31")
        key = "legacy:qa:555"
        account = result["customers"][key]
        self.assertTrue(account["candidate"])
        self.assertTrue(account["partial"])
        docs = [d for d in result["docs"] if d["customer"] == key]
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0]["customerType"], "Individual")
        self.assertFalse(docs[0]["business"])
        self.assertTrue(docs[0]["mismatch"])
        self.assertEqual(docs[0]["items"][0]["net"], 123)

    def test_archive_only_decision(self):
        from odoo.exceptions import AccessError, ValidationError
        self.env.company.name = "Tradeline QA"
        doc = self.env["legacy.invoice"].create({
            "source_db": "qa", "source_id": 654, "source_partner_id": 765,
            "source_team_name": self.admin.branch_ids[:1].name if "branch_ids" in self.admin._fields else False,
            "source_partner_name": "Unnamed QA", "source_partner_type": "company",
            "invoice_date": "2025-12-15", "amount_untaxed": 123,
            "state": "open", "invoice_type": "out_invoice",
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

    def test_billing_contact_and_parent_disagree(self):
        self.env.company.name = "Tradeline QA"
        parent = self.env["res.partner"].create({"name": "Hill Bank", "is_company": True})
        child = self.env["res.partner"].create({"name": "Buyer", "parent_id": parent.id})
        move = self.env["account.move"].create({
            "move_type": "out_invoice", "partner_id": child.id, "invoice_date": "2026-01-03",
            "invoice_line_ids": [Command.create({
                "name": "Test", "quantity": 1, "price_unit": 120, "tax_ids": [Command.clear()],
            })],
        })
        move.action_post()
        result = self.service.report("2026-01-01", "2026-01-31")
        doc = next(d for d in result["docs"] if d["id"] == move.id)
        self.assertEqual(doc["customerType"], "Individual")
        self.assertFalse(doc["business"])
        self.assertTrue(result["customers"][doc["customer"]]["typeConflict"])

    def test_create_sector_needs_explicit_confirmation(self):
        from odoo.exceptions import ValidationError
        partner = self.env["res.partner"].create({"name": "Hill Works", "is_company": True})
        args = (partner.id, "local:Business services", False, 0, partner.name, True)
        with self.assertRaises(ValidationError):
            self.service.review_industry(*args)
        self.assertFalse(partner.industry_id)
        result = self.service.review_industry(*args, create_sector=True)
        self.assertEqual(result["comparison"], "Match")
        self.assertEqual(partner.industry_id.name, "Business services")

    def test_local_decision(self):
        partner = self.env["res.partner"].create({"name": "QA Tech", "is_company": True})
        result = self.service.review_industry(partner.id, "local:Education", False, 0, partner.name, False)
        self.assertEqual(result["comparison"], "Missing in Odoo")
        self.assertEqual(result["industry"], "Education")
        self.assertFalse(partner.industry_id)
        other = self.env["res.partner.industry"].create({"name": "Other industry QA"})
        partner.industry_id = other
        current = dict(partner=partner.id, name=partner.name, industryId=other.id, saved=other.name, candidate=False)
        self.service._annotate_reviews({"account": current})
        self.assertEqual(current["industry"], "Education")
        self.assertEqual(current["comparison"], "Different")
        self.assertTrue(current["review"])

    def test_classification_review(self):
        from odoo.exceptions import AccessError, ValidationError
        service = self.service
        partner = self.env["res.partner"].create({"name": "North Bank", "is_company": True})
        industry = self.env["res.partner.industry"].create({"name": "Retail QA"})
        args = (partner.id, industry.id, False, 0, partner.name)
        with self.assertRaises(AccessError):
            service.with_user(self.env.ref("base.public_user")).review_industry(*args)
        self.assertIn(industry.id, [row["id"] for row in service.review_choices(partner.id)])
        result = service.review_industry(*args)
        self.assertEqual(result["status"], "Verified")
        self.assertEqual(result["industryId"], industry.id)
        self.assertEqual(result["audit"]["chosen"], industry.name)
        self.assertEqual(partner.industry_id, industry)
        with self.assertRaises(ValidationError):
            service.review_industry(*args)
        customer = dict(partner=partner.id, name=partner.name, industryId=industry.id, candidate=False)
        service._annotate_reviews({"account": customer})
        self.assertEqual(customer["status"], "Verified")
        self.assertFalse(customer["review"])
        self.assertEqual(customer["audit"]["by"], self.admin.name)
        service.review_industry(partner.id, industry.id, industry.id, customer["decision"], partner.name)
        with self.assertRaises(ValidationError):
            service.review_industry(partner.id, industry.id, industry.id, customer["decision"], partner.name)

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
