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
        self.assertEqual(result["industry"], "Retail")
        self.assertEqual(result["hints"], "Financial services")
        self.assertTrue(result["review"])

    def test_ambiguous(self):
        result = classify("University Hospital", True, False)
        self.assertEqual(result["status"], "Ambiguous")
        self.assertEqual(result["industry"], "Unclassified")

    def test_person(self):
        self.assertIsNone(classify("Phil Banks", False, False))

    def test_saved(self):
        self.assertFalse(classify("Delta", True, "Retail")["review"])

    def test_aliases(self):
        self.assertEqual(classify("River Bank", True, "Banking")["status"], "Odoo")
        self.assertEqual(classify("Delta", True, "", "Delta University")["industry"], "Education")
