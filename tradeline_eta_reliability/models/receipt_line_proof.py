"""Proof of a prior VAT-inclusive invoice, never a dispatch or correction route."""
import re
from copy import deepcopy
from decimal import Decimal

from odoo import models

from .certificate_recovery import document_signature
from .historical_recovery import fiscal
from .receipt_line_math import amount, rounded, vat14_amounts
from .receipt_product_proof import _owned_reference
from .valid_receipt_match import _address_archive_proof, _exact_numbers


def _identity(document, preview, job):
    """Keep the buyer, taxpayer, branch, country and order fixed."""
    for role in ('issuer', 'receiver'):
        a, b = document[role], preview[role]
        if (not a['name'].strip() or any(a[key] != b[key] for key in ('name', 'type', 'id'))
                or a['address']['country'] != 'EG' or b['address']['country'] != 'EG'):
            return False
    seller, buyer = document['issuer'], document['receiver']
    branch = seller['address']['branchID']
    if (seller['type'] != 'B' or not branch.strip() or branch != preview['issuer']['address']['branchID']
            or not re.fullmatch('[0-9]{9}', seller['id'])
            or seller['id'] != re.sub('[^0-9]', '', job.company_id.vat)):
        return False
    if buyer['type'] != 'P':
        return False
    if not buyer['id']:
        if (buyer['id'] != '' or not job._optional_person_id_scope(document)
                or not job._optional_person_id_scope(preview)):
            return False
        if buyer == preview['receiver']:
            return True
        # No ID to corroborate a changed street. Require the actual invoiced
        # POS order, the identical partner record and the original gross.
        move = job.move_id
        orders = getattr(move, 'pos_order_ids', False)
        return bool(orders and len(orders) == 1 and orders.state in ('paid', 'done', 'invoiced')
                    and orders.company_id == move.company_id and orders.currency_id == move.currency_id
                    and orders.partner_id and orders.partner_id == move.partner_id
                    and orders.name == move.invoice_origin and orders.amount_total == move.amount_total)
    return bool(re.fullmatch('[0-9]{14}', buyer['id']) and len(set(buyer['id'])) > 1)


def _preview_lines(original, preview, posted, products):
    """Prove the posted reconstruction before comparing the remaining fields."""
    candidate = deepcopy(fiscal(preview))
    if len(posted) != len(candidate['invoiceLines']):
        return False
    for source, line, old in zip(posted, candidate['invoiceLines'], original['invoiceLines']):
        product = source.product_id
        code = old['itemCode']
        if (not code or line['itemCode'] != code or product.e_invoicing_code != code
                or old['itemType'].lower() != product.code_type or not old['unitType'].strip()
                or line['quantity'] != source.quantity or old['quantity'] != source.quantity
                or not old['description'].strip() or not line['description'].strip()):
            return False
        if old['internalCode'] != line['internalCode'] or old['description'] != line['description']:
            if (products.search([('e_invoicing_code', '=', code)], limit=2).ids != [product.id]
                    or not _owned_reference(products, product, old['internalCode'])
                    or old['internalCode'] not in (product.default_code, product.barcode)
                    or line['internalCode'] != (product.barcode or '')
                    or (product.barcode and not _owned_reference(products, product, product.barcode))):
                return False
            line.update(internalCode=old['internalCode'], description=old['description'])
        base, gross = -amount(source.balance), amount(source.price_total)
        qty, discount = amount(source.quantity), amount(source.discount)
        sales = base / (1 - discount / 100)
        unit = line['unitValue']
        if (unit['currencySold'] != 'EGP' or amount(line['netTotal']) != base
                or amount(line['total']) != gross or amount(line['discount']['rate']) != discount
                or any(amount(unit.get(k, 0)) for k in ('amountSold', 'currencyExchangeRate'))
                or amount(line['taxableItems'][0]['amount']) != gross - base
                or len(line['taxableItems']) != 1):
            return False
        for target, field, value in ((unit, 'amountEGP', sales / qty), (line, 'salesTotal', sales),
                                     (line['discount'], 'amount', sales - base)):
            if amount(target[field]) != rounded(value, Decimal('.00001')):
                return False
        # Only replace amounts after independent reconstruction of both sides.
        # Compare all other keys, including order references, tax codes and units.
        for k in ('amountSold', 'currencyExchangeRate'):
            if k in old['unitValue']:
                unit[k] = old['unitValue'][k]
            else:
                unit.pop(k, None)
        unit['amountEGP'] = old['unitValue']['amountEGP']
        line['discount']['amount'] = old['discount']['amount']
        for key in ('salesTotal', 'netTotal'):
            line[key] = old[key]
    for role in ('issuer', 'receiver'):
        address = candidate[role]['address']
        for key in ('street', 'regionCity', 'governate', 'postalCode', 'buildingNumber'):
            # The identical archived signed original and refused copy retain
            # the contemporaneous address. Country and branch stay mandatory.
            if key in original[role]['address']:
                address[key] = original[role]['address'][key]
            else:
                address.pop(key, None)
    for header, field in (('totalSalesAmount', 'salesTotal'), ('totalDiscountAmount', None)):
        value = sum(amount(line[field] if field else line['discount']['amount']) for line in preview['invoiceLines'])
        if amount(preview[header]) != value:
            return False
        candidate[header] = original[header]
    candidate['netAmount'] = original['netAmount']
    return candidate == fiscal(original) and _exact_numbers(candidate, fiscal(original))


class ReceiptLineProof(models.Model):
    _inherit = 'tradeline.eta.job'

    def _receipt_line_proof(self, raw, original, preview, receipts, gaps=None):
        """Called only inside the locked reconciliation savepoint after a complete history GET."""
        self.ensure_one()
        move = self.move_id
        def missing(reason):
            if gaps is not None:
                gaps.append(reason)
            return False

        try:
            if (not self.receipt_audit_line_baseline or not self.receipt_audit_baseline
                    or self.state != 'blocked' or self.attempts or self.attempted_at
                    or move.eta_submission_pending or move.state != 'posted' or move.move_type != 'out_invoice'
                    or move.company_id != self.company_id or move.currency_id != self.env.ref('base.EGP')
                    or move.company_id.currency_id != move.currency_id or move.reversal_move_ids
                    or not move.invoice_origin or not move.invoice_origin.strip()
                    or not (move.invoice_origin == original['salesOrderReference'] == preview['salesOrderReference'])
                    or not (raw['internalId'] == original['internalID'] == preview['internalID'] == move.name)
                    or raw['status'] != 'Valid' or len(receipts) != 2 or not document_signature(original).strip()):
                return missing('Verify the order, document type, reversal links and submission history.')
            if not _identity(original, preview, self):
                return missing('Verify the buyer, issuer, branch and original POS order.')
            if not _address_archive_proof(self, raw, original, receipts):
                return missing('Compare the two signed copies, saved archive, DS301 reference and receipt times.')
            posted = move.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
            rows = []
            for line in posted:
                tax, = line.tax_ids
                if (not line.product_id or line.product_id._eta_catalogue_source_product(self.company_id) != line.product_id
                        or line.balance != -line.price_subtotal or tax.amount_type != 'percent'
                        or tax.amount != 14 or tax.type_code_id.code != 'T1' or tax.sub_type_code_id.code != 'V009'):
                    return missing('Check product ownership, posted line balances and VAT classification.')
                rows.append((line.quantity, line.price_unit, line.discount, line.price_subtotal, line.price_total))
            taxes = move.line_ids.filtered('tax_line_id')
            net, total = move._eta_posted_amounts()
            vat = move.amount_tax
            if (not taxes or any(t.tax_line_id.type_code_id.code != 'T1' or t.balance >= 0 for t in taxes)
                    or sum(-amount(t.balance) for t in taxes) != amount(vat)
                    or amount(preview['netAmount']) != amount(net) or amount(preview['totalAmount']) != amount(total)):
                return missing('Verify posted VAT journal entries and invoice totals.')
            result = vat14_amounts(original, rows, net, vat, total)
            if not result:
                return missing('Original ETA amounts could not be reproduced from the VAT-inclusive prices.')
            products = self.env['product.product'].sudo().with_context(active_test=False)
            if _preview_lines(original, preview, posted, products):
                return 'Signed DS301 original and posted sale. ' + result
        except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError):
            return missing('Incomplete signed document or ledger evidence.')
        return missing('Amounts reproduced. Verify stock identifiers, tax breakdown and remaining document fields.')
