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
