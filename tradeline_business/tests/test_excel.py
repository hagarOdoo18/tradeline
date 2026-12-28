from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree

from odoo.tests.common import TransactionCase, tagged

from ..excel import workbook


@tagged("post_install", "-at_install")
class BusinessExcelTest(TransactionCase):
    def test_export(self):
        data = dict(
            digits=2, company="Test", currency="EGP", period="2025", scope="Companies", notes="",
            metrics=[50, 1, 1, 0, 1, 0],
            ranking=[[1, "=1+2", 50, 1, 0, 1, 1, 1, "iPhone", "2025-02-03", "A", 1, 1]],
            customers=[["Company"] + [""] * 22 + ["https://example.org/research", "Medium", "Retail"]], reps=[], months=[["2025-02", 50]], sectors=[["Education", 50]],
            families=[["iPhone", 50]], mix=[["iPhone", 50]], lines=[[""] * 14 + [3, 50, 1, 2, "p1", "Business"]],
        )
        with ZipFile(BytesIO(workbook(data))) as archive:
            charts = [name for name in archive.namelist() if name.startswith("xl/charts/chart")]
            self.assertEqual(len(charts), 4)
            summary = ElementTree.fromstring(archive.read("xl/worksheets/sheet1.xml"))
            self.assertEqual(float(summary.find(".//{*}c[@r='H7']/{*}v").text), 0)
            self.assertEqual(float(summary.find(".//{*}c[@r='C9']/{*}v").text), 3)
            self.assertEqual(float(summary.find(".//{*}c[@r='E9']/{*}v").text), 1)
            for heading in (b"Untaxed Amount", b"Product Quantity", b"Count"):
                self.assertIn(heading, archive.read("xl/sharedStrings.xml"))
            self.assertIn(b"https://example.org/research", archive.read("xl/sharedStrings.xml"))
            self.assertIn(b"Retail", archive.read("xl/sharedStrings.xml"))
            self.assertIn(b"Medium", archive.read("xl/sharedStrings.xml"))
            self.assertIn(b"=1+2", archive.read("xl/sharedStrings.xml"))
            self.assertNotIn(b"<f>", archive.read("xl/worksheets/sheet2.xml"))
            self.assertIn(b"autoFilter", archive.read("xl/worksheets/sheet9.xml"))
        data["months"] = [["2025-02-01", 0], ["2025-02-02", 50]]
        with ZipFile(BytesIO(workbook(data))) as archive:
            self.assertIn(b"Daily Untaxed Amount", archive.read("xl/charts/chart1.xml"))
            self.assertIn(b"Days!", archive.read("xl/charts/chart1.xml"))
