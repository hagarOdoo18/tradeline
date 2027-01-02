"""Reproduce historical VAT-inclusive EGP sales without changing the ledger or a receipt.

This only proves amounts. A caller must separately validate the exact signed
original, duplicate chain, order, parties, stock identifiers and document type.
"""
from decimal import Decimal, ROUND_HALF_UP


def amount(value):
    if type(value) not in (float, int):
        raise ValueError('Expected a JSON number')
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError('Non-finite amount')
    return result


def rounded(value, precision):
    return value.quantize(precision, rounding=ROUND_HALF_UP)


def vat14_amounts(document, ledger, net, vat, total):
    """Return an explanation or None. Ledger rows are (qty, inclusive unit, discount %, base, gross).

    No absolute-error threshold. A single historical precision must explain
    every line, discount and header. Each posted line must reproduce the
    actual VAT residual and gross, including the tax journal total.
    """
    try:
        net, vat, total = map(amount, (net, vat, total))
        if (not ledger or net <= 0 or vat <= 0 or net + vat != total
                or document['documentType'] != 'I' or amount(document['totalAmount']) != total
                or amount(document['extraDiscountAmount']) or amount(document['totalItemsDiscountAmount'])
                or len(document['invoiceLines']) != len(ledger)):
            return None
        tax, = document['taxTotals']
        if tax['taxType'] != 'T1' or amount(tax['amount']) != vat:
            return None
        gross_sum = posted_sum = sales_sum = discount_sum = Decimal(0)
        # The ledger precision may differ from the historical export precision.
        books = {Decimal('.01'), Decimal('.001')}
        formats = {Decimal('.0001'), Decimal('.00001')}
        for line, row in zip(document['invoiceLines'], ledger):
            qty, unit, discount, base, gross = map(amount, row)
            item, = line['taxableItems']
            price = line['unitValue']
            if (not (qty > 0 and unit > 0 and base > 0 and 0 <= discount < 100)
                    or price['currencySold'] != 'EGP'
                    or any(amount(price.get(k, 0)) for k in ('amountSold', 'currencyExchangeRate'))
                    or any(amount(line.get(k, 0)) for k in (
                        'valueDifference', 'totalTaxableFees', 'itemsDiscount', 'taxableFees'))
                    or amount(line['quantity']) != qty or amount(line['discount']['rate']) != discount
                    or item['taxType'] != 'T1' or item['subType'] != 'V009' or amount(item['rate']) != 14
                    or amount(line['total']) != gross or amount(item['amount']) != gross - base
                    or gross != unit * qty * (100 - discount) / 100):
                return None
            sales = unit * qty / Decimal('1.14')
            reduction = sales * discount / 100
            exact = gross / Decimal('1.14')
            books = {p for p in books if rounded(exact, p) == base and rounded(gross, p) == gross}
            formats = {p for p in formats if (
                rounded(unit / Decimal('1.14'), p) == amount(price['amountEGP'])
                and rounded(sales, p) == amount(line['salesTotal'])
                and rounded(reduction, p) == amount(line['discount']['amount'])
                and rounded(exact, p) == amount(line['netTotal']))}
            gross_sum += gross
            posted_sum += base
            sales_sum += sales
            discount_sum += reduction
        if gross_sum != total or posted_sum != net or not books:
            return None
        for p in sorted(formats):
            if (rounded(sales_sum, p) == amount(document['totalSalesAmount'])
                    and rounded(discount_sum, p) == amount(document['totalDiscountAmount'])
                    and rounded(gross_sum / Decimal('1.14'), p) == amount(document['netAmount'])):
                return 'VAT 14%% inclusive, %d receipt decimals, %d ledger decimals' % (
                    -p.as_tuple().exponent, -max(books).as_tuple().exponent)
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError):
        return None
    return None
