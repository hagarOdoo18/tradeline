"""Read-only proof of a legacy product reference on a single Valid receipt."""
import json
import re
from copy import deepcopy
from datetime import datetime
from decimal import Decimal

from odoo import fields, models

from .certificate_recovery import document_signature
from .historical_recovery import fiscal
from .valid_receipt_match import _exact_numbers, _address_archive_proof


def _owned_reference(products, product, value):
    """Both identifier fields count, even on archived or other-company variants."""
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    return products.search(['|', ('barcode', '=', value), ('default_code', '=', value)],
                           limit=2).ids == [product.id]


class ReceiptProductProof(models.Model):
    _inherit = 'tradeline.eta.job'

    def _receipt_product_proof(self, raw, current, receipts=()):
        """Called after the review's history, ownership and ledger guards.

        The earlier formatter used default_code. Ahmed uses the same posted
        variant's barcode, which may now be empty. Never change either source.
        """
        self.ensure_one()
        try:
            move = self.move_id
            doc = raw['document']
            if isinstance(doc, str):
                doc = json.loads(doc)
            if (raw['status'] != 'Valid' or not raw['uuid']
                    or move.state != 'posted' or move.company_id != self.company_id
                    or move.move_type != 'out_invoice' or doc['documentType'] != 'I'
                    or not (raw['internalId'] == doc['internalID'] == current['internalID'] == move.name)
                    or not document_signature(doc).strip() or not _exact_numbers(doc, current)):
                return False
            issued = datetime.strptime(doc['dateTimeIssued'], '%Y-%m-%dT%H:%M:%SZ')
            if receipts:
                if len(receipts) != 2 or not _address_archive_proof(self, raw, doc, receipts):
                    return False
            elif fields.Datetime.context_timestamp(move.with_context(tz='Africa/Cairo'), issued).date() != move.invoice_date:
                return False
            issuer, buyer = doc['issuer'], doc['receiver']
            if (issuer['type'] != 'B' or not re.fullmatch(r'[0-9]{9}', issuer['id'])
                    or issuer['id'] != re.sub(r'[^0-9]', '', self.company_id.vat)
                    or not issuer['name'].strip() or not issuer['address']['branchID'].strip()
                    or not buyer['name'].strip() or buyer['type'] not in ('P', 'B')
                    or issuer['address']['country'] != 'EG' or buyer['address']['country'] != 'EG'):
                return False
            if buyer['type'] == 'P' and buyer['id'] == '':
                if not (self._optional_person_id_scope(doc) and self._optional_person_id_scope(current)):
                    return False
            elif not re.fullmatch(r'[0-9]{14}' if buyer['type'] == 'P' else r'[0-9]{9}', buyer['id']):
                return False
            net, total = move._eta_posted_amounts()
            if any(Decimal(str(doc[key])) != Decimal(str(value))
                   for key, value in (('netAmount', net), ('totalAmount', total))):
                return False

            posted = move.invoice_line_ids.filtered(lambda line: line.product_id and line.quantity)
            candidate = deepcopy(current)
            lines = doc['invoiceLines']
            if not lines or len(posted) != len(lines) or len(lines) != len(candidate['invoiceLines']):
                return False
            products = self.env['product.product'].sudo().with_context(active_test=False)
            changed = False
            for source, old, new in zip(posted, lines, candidate['invoiceLines']):
                if old['internalCode'] == new['internalCode']:
                    continue
                product = source.product_id
                code = old['itemCode']
                if (not code or code != product.e_invoicing_code
                        or product._eta_catalogue_source_product(self.company_id) != product
                        or products.search([('e_invoicing_code', '=', code)], limit=2).ids != [product.id]
                        or source.quantity <= 0 or source.quantity != old['quantity']
                        or not old['description'].strip() or not old['unitType'].strip()
                        or old['itemType'].lower() != product.code_type
                        or old['internalCode'] != product.default_code
                        or new['internalCode'] != (product.barcode or '')
                        or not _owned_reference(products, product, old['internalCode'])
                        or (product.barcode and not _owned_reference(products, product, product.barcode))):
                    return False
                new['internalCode'] = old['internalCode']
                changed = True
            if not changed:
                return False
            # Compare every other field exactly. The only additional exception
            # is an issuer street/city already trusted by historical recovery.
            if issuer != candidate['issuer']:
                old_address = issuer['address']
                new_address = candidate['issuer']['address']
                if not all(old_address[key].strip() and new_address[key].strip()
                           for key in ('street', 'regionCity')):
                    return False
                if not self._historical_matches(raw, candidate):
                    return False
                for key in ('street', 'regionCity'):
                    new_address[key] = old_address[key]
            return fiscal(doc) == fiscal(candidate)
        except (ArithmeticError, AttributeError, IndexError, KeyError, TypeError, ValueError):
            return False
