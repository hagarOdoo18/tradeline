"""Ledger arithmetic must be reconstructed, never accepted by gap size."""
import unittest
from copy import deepcopy

from ..models.receipt_line_math import vat14_amounts


def example():
    return dict(documentType='I', totalAmount=3084.30, netAmount=2705.52632,
                totalSalesAmount=3006.14035, totalDiscountAmount=300.61404,
                extraDiscountAmount=0, totalItemsDiscountAmount=0,
                taxTotals=[dict(taxType='T1', amount=378.78)],
                invoiceLines=[
                    dict(quantity=1, salesTotal=sales, netTotal=net, total=gross,
                         unitValue=dict(currencySold='EGP', amountEGP=sales, amountSold=0, currencyExchangeRate=0),
                         discount=dict(rate=10, amount=reduction),
                         taxableItems=[dict(taxType='T1', subType='V009', amount=tax, rate=14)])
                    for sales, net, reduction, gross, tax in [
                        (1710.52632, 1539.47368, 171.05263, 1755, 215.53),
                        (1295.61404, 1166.05263, 129.5614, 1329.30, 163.25)]])


class TestIncludedVat(unittest.TestCase):
    def setUp(self):
        self.lines = [(1, 1950, 10, 1539.47, 1755), (1, 1477, 10, 1166.05, 1329.30)]
        self.totals = (2705.52, 378.78, 3084.30)

    def test_reproduces_original(self):
        doc = example()
        before = deepcopy(doc)
        self.assertTrue(vat14_amounts(doc, self.lines, *self.totals))
        self.assertEqual(before, doc)

    def test_no_tolerance_on_original(self):
        for key in ('netAmount', 'totalDiscountAmount', 'totalAmount', 'totalSalesAmount',
                    'totalItemsDiscountAmount', 'extraDiscountAmount'):
            doc = example()
            doc[key] += 0.00001
            self.assertIsNone(vat14_amounts(doc, self.lines, *self.totals), key)

    def test_second_line_must_match(self):
        for path, val in [('quantity', True), ('salesTotal', 1295.61405), ('netTotal', 1166.05264),
                          ('discount.rate', 11), ('discount.amount', 129.5615), ('total', 1329.31),
                          ('unitValue.currencySold', 'USD'), ('unitValue.currencyExchangeRate', 1),
                          ('unitValue.amountEGP', 1295.61405), ('itemsDiscount', 0.01),
                          ('taxableItems.0.amount', 163.24), ('taxableItems.0.subType', 'V010'),
                          ('taxableItems.0.rate', 0), ('taxableItems.0.taxType', 'T4')]:
            doc = example()
            row = doc['invoiceLines'][1]
            *parts, last = path.split('.')
            for part in parts:
                row = row[int(part) if part.isdigit() else part]
            row[last] = val
            self.assertIsNone(vat14_amounts(doc, self.lines, *self.totals), path)

    def test_rejects_missing_duplicated_and_reordered_lines(self):
        for lines in (self.lines[:1], self.lines[::-1], self.lines * 2, []):
            self.assertIsNone(vat14_amounts(example(), lines, *self.totals))

    def test_rejects_conflicting_books(self):
        for totals in [(2705.53, 378.77, 3084.30), (2705.52, 378.78, 3084.31), (2705.52, 0, 2705.52)]:
            self.assertIsNone(vat14_amounts(example(), self.lines, *totals))

    def test_rejects_ambiguous_or_invalid_data(self):
        for key, val in [('documentType', 'C'), ('taxTotals', []), ('totalAmount', float('nan')),
                         ('netAmount', '2705.52632'), ('invoiceLines', None)]:
            doc = example()
            doc[key] = val
            self.assertIsNone(vat14_amounts(doc, self.lines, *self.totals))
