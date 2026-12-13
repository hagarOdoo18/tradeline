"""Preserve the signed unit prices on an exact full EGP reversal."""
from decimal import Decimal


def restore_prices(invoice, credit):
    # DR315 compares prices more strictly than the monetary totals. Only
    # redistribute rounding when every line and the original sums reconcile.
    if (invoice.get('documentType') != 'I' or credit.get('documentType') != 'C'
            or any(invoice.get(k) != credit.get(k) for k in
                   ('totalAmount', 'netAmount', 'totalSalesAmount', 'taxTotals'))):
        return False
    source = invoice.get('invoiceLines') or []
    lines = credit.get('invoiceLines') or []
    if not lines or len(lines) != len(source):
        return False
    changes = []
    for old, new in zip(source, lines):
        if (new.get('quantity') != 1 or not new.get('itemCode')
                or {k: v for k, v in old.items() if k not in PRICE_FIELDS}
                != {k: v for k, v in new.items() if k not in PRICE_FIELDS}):
            return False
        for line in (old, new):
            unit = line.get('unitValue') or {}
            price = unit.get('amountEGP')
            if (unit.get('currencySold') != 'EGP' or not price
                    or line.get('salesTotal') != price or line.get('netTotal') != price):
                return False
        before, after = Decimal(str(new['netTotal'])), Decimal(str(old['netTotal']))
        if abs(before - after) > Decimal('0.0005'):
            return False
        changes.append((before, after))
    if not any(a > b for a, b in changes) or sum(a - b for a, b in changes):
        return False
    for old, new in zip(source, lines):
        new['unitValue']['amountEGP'] = new['salesTotal'] = new['netTotal'] = old['netTotal']
    return True


PRICE_FIELDS = {'unitValue', 'salesTotal', 'netTotal'}
