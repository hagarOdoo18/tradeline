import unittest

from ..products import family_for, requires_abm


class TestProducts(unittest.TestCase):
    def test_device(self):
        for name, expected in [("Apple iPhone 16 Pro", "iPhone"), ("MacBook Air M4", "Mac"),
                               ("iMac 24", "Mac"), ("iPad Pro", "iPad"), ("Unknown", "Unresolved")]:
            self.assertEqual(family_for(name, "", "")[0], expected)

    def test_exclusions(self):
        for name in ["Case for iPhone 16", "MacBook sleeve", "AppleCare for Mac", "iPhone cable"]:
            self.assertEqual(family_for(name, "iPhone", "")[0], "Accessories / services")

    def test_evidence(self):
        self.assertEqual(family_for("A123", "MacBook", "Computers"), ("Mac", "Family"))
        self.assertEqual(family_for("A123", "", "iPhone"), ("iPhone", "Category"))


    def test_conflicting_metadata(self):
        self.assertEqual(family_for("MacBook Air", "iPhone", "Devices")[0], "Unresolved")

    def test_vendor_scope(self):
        for name, family, category, expected in [
                ("iPhone", "", "", True), ("A123", "", "Devices / Tablets", True),
                ("Apple TV", "", "", True), ("Case for iPhone", "iPhone", "Devices", False),
                ("Delivery", "", "Services", False)]:
            fields = name, family, category
            self.assertEqual(requires_abm(*family_for(*fields), *fields), expected)
