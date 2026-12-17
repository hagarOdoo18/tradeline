import unittest

from ..industry import classify


class TestIndustry(unittest.TestCase):
    def test_name_suggestions(self):
        for name, industry in [
            ("Nile School LLC", "Education"),
            ("شَرِكَة الأمل للأدوية", "Healthcare"),
            ("Delta S.A.E.", "Unclassified"),
        ]:
            result = classify(name, False, False)
            self.assertTrue(result["candidate"])
            self.assertTrue(result["review"])
            self.assertEqual(result["industry"], industry)

    def test_name_only_company(self):
        result = classify("River LLC", False, "")
        self.assertEqual(result["evidence"], "llc")
        self.assertEqual(result["industry"], "Unclassified")

    def test_conflict(self):
        result = classify("Nile Bank", True, "Retail")
        self.assertEqual(result["industry"], "Financial services")
        self.assertEqual(result["comparison"], "Different")
        self.assertEqual(result["hints"], "Financial services")
        self.assertTrue(result["review"])

    def test_ambiguous(self):
        result = classify("University Hospital", True, False)
        self.assertEqual(result["status"], "Ambiguous")
        self.assertEqual(result["industry"], "Unclassified")

    def test_person(self):
        self.assertIsNone(classify("Phil Banks", False, False))

    def test_saved(self):
        result = classify("Delta", True, "Retail")
        self.assertTrue(result["review"])
        self.assertEqual(result["industry"], "Unclassified")
        self.assertEqual(result["comparison"], "Needs research")

    def test_local_activity(self):
        for name, industry in [
            ("شركة للتجارة والتطوير العقاري", "Real estate"),
            ("شركه الامل للصناعات الغذائيه", "Food & beverage"),
            ("دلتا للتوريدات", "Trade & distribution"),
            ("AQUACAP Company", "Printing & packaging"),
        ]:
            result = classify(name, True, "")
            self.assertEqual(result["industry"], industry)
            self.assertEqual(result["comparison"], "Missing in Odoo")
            self.assertEqual(result["industry"], classify(name, True, "Banking")["industry"])

    def test_aliases(self):
        self.assertEqual(classify("River Bank", True, "Banking")["comparison"], "Match")
        self.assertEqual(classify("Delta", True, "", "Delta University")["industry"], "Education")

    def test_exact_public_names(self):
        from ..industry import PUBLIC_NAMES, SECTORS
        for name, (sector, link) in PUBLIC_NAMES.items():
            result = classify(name, True, "Other")
            self.assertIn(sector, SECTORS)
            self.assertEqual(result["industry"], sector)
            self.assertEqual(result["origin"], "Approved source")
            self.assertEqual(result["status"], "Approved")
            self.assertTrue(link.startswith("https://"))
            self.assertEqual(result["reference"], link)
            self.assertEqual(result["comparison"], "Different")
        self.assertEqual(classify("Trading as Horizon Egypt Developments", True, "")["reference"], "")
        result = classify("Horizon Egypt Developments", True, "", ["NAT Egypt"])
        self.assertEqual(result["status"], "Ambiguous")
        self.assertFalse(result["reference"])
        self.assertEqual(classify("Other", True, "", ["NAT", "Egypt"])["industry"], "Unclassified")
        self.assertEqual(classify("Other", True, "", ["NAT Egypt"])["industry"], "Technology")

    def test_manual_review_overrides_name_and_saved_industry(self):
        self.assertEqual(classify("النيل للتوريدات الصناعية", True, "")["industry"], "Unclassified")
        held = classify("Leader Group", True, "Retail", ["Nile Bank"])
        self.assertEqual(held["industry"], "Unclassified")
        self.assertTrue(held["review"])
        self.assertEqual(classify("شركة العاشر للصناعات الهندسية", True, "")["industry"], "Engineering")

    def test_reviewed_account_scope_and_status(self):
        from hashlib import sha256
        from unittest.mock import patch
        from ..industry import ACCOUNT_RESEARCH, normalize

        key, name = "p123", "Example Unit"
        digest = sha256((key + "\0" + normalize(name)).encode()).hexdigest()
        for decision in ("Tentative", "Proposed"):
            entry = ("Retail", decision, "Medium", "Name judgment", "Test", "")
            with patch.dict(ACCOUNT_RESEARCH, {digest: entry}):
                row = classify(name, True, "Retail", account_key=key)
                self.assertEqual(row["status"], decision)
                self.assertEqual(row["hints"], "Retail")
                if decision == "Tentative":
                    self.assertEqual(row["industry"], "Retail")
                    self.assertEqual(row["comparison"], "Match")
                    self.assertTrue(row["review"])
                else:
                    self.assertEqual(row["industry"], "Retail")
                    self.assertEqual(row["comparison"], "Match")
                for other_name, other_key in [(name, "p124"), ("Renamed", key), (name, None)]:
                    self.assertEqual(classify(other_name, True, "", account_key=other_key)["industry"],
                                     "Unclassified")
                self.assertIsNone(classify(name, False, "", account_key=key))

    def test_account_research_integrity(self):
        from collections import Counter
        from ..industry import ACCOUNT_RESEARCH, SECTORS
        totals = Counter()
        for digest, (sector, decision, confidence, method, reason, url) in ACCOUNT_RESEARCH.items():
            self.assertRegex(digest, r"^[a-f0-9]{64}$")
            self.assertIn(sector, SECTORS)
            self.assertIn(confidence, {"High", "Medium", "Low"})
            self.assertTrue(method and reason)
            self.assertTrue(not url or url.startswith("https://"))
            totals[decision] += 1
        self.assertEqual(totals, {"Proposed": 959, "Tentative": 210})

    def test_review_queue_notes(self):
        from ..industry import ACCOUNT_RESEARCH, REVIEW_NOTES
        self.assertTrue(REVIEW_NOTES.keys().isdisjoint(ACCOUNT_RESEARCH))
        for digest, (label, note) in REVIEW_NOTES.items():
            self.assertRegex(digest, r"^[a-f0-9]{64}$")
            self.assertIn(label, {"Identity needed", "More evidence"})
            self.assertTrue(note)

    def test_tag_comparison(self):
        from ..industry import apply_tags, tag_sector
        def check(tags, saved="", industry="Unclassified", conflict=False):
            c = dict(tags=tags, industry=industry, saved=saved, company=True, typeConflict=conflict,
                     status="Proposed", origin="Research", comparison="Missing in Odoo")
            apply_tags(c)
            self.assertEqual(c["saved"], " | ".join(sorted({tag_sector(t) for t in tags} - {None})))
            return c

        self.assertEqual(check(["Retail"], industry="Retail")["comparison"], "Match")
        self.assertEqual(check(["Retail"], industry="Media")["comparison"], "Different")
        self.assertEqual(check(["Retail", "Media"])["comparison"], "Tag conflict")
        self.assertEqual(check(["Retail"], "Media", "Retail")["comparison"], "Match")
        self.assertEqual(check([], "Retail", "Retail")["comparison"], "Missing in Odoo")
        self.assertEqual(check(["Supplier (B2B)", "B2B Or SMB"])["industry"], "Unclassified")
        self.assertEqual(check(["Retail"], conflict=True)["industry"], "Unclassified")
        tag = check(["Computer services", "System intergartor"])
        self.assertEqual((tag["industry"], tag["comparison"]), ("Technology", "Tag only"))
        self.assertTrue(tag["review"])
