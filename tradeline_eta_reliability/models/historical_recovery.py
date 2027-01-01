"""Complete historical enrollment and proof-based receipt/submission recovery."""
import ast
import hashlib
import json
import re
import sqlite3
import time
from copy import deepcopy
from contextlib import closing
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from odoo import api, fields, models, _
from odoo.exceptions import UserError
from odoo.tools import SQL

from .client import EtaError
from .eta_job import EtaJob, PROCESSING_REVISION
from .attachment_content import attachment_bytes

HISTORY_INDEX = '/home/odoo/data/eta-2026-authority-index.sqlite3'


def fiscal(document):
    return {k: v for k, v in document.items() if k not in ('signatures', 'dateTimeIssued')}


def fiscal_equal(a, b, path='', monetary_tolerance=Decimal('0.005')):
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(fiscal_equal(a[k], b[k], path + '.' + k, monetary_tolerance) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(fiscal_equal(x, y, path + '[%s]' % i, monetary_tolerance) for i, (x, y) in enumerate(zip(a, b)))
    monetary = bool(re.fullmatch(r'\.(netAmount|totalAmount|totalSalesAmount|totalDiscountAmount|totalItemsDiscountAmount|extraDiscountAmount)', path)
                    or re.fullmatch(r'\.taxTotals\[\d+\]\.amount', path)
                    or re.fullmatch(r'\.invoiceLines\[\d+\]\.(salesTotal|netTotal|total|taxableFees|valueDifference|itemsDiscount)', path)
                    or re.fullmatch(r'\.invoiceLines\[\d+\]\.(unitValue\.(amountEGP|amountSold)|discount\.amount|taxableItems\[\d+\]\.amount)', path))
    if monetary and type(a) in (int, float) and type(b) in (int, float):
        return abs(Decimal(str(a)) - Decimal(str(b))) < monetary_tolerance
    return type(a) == type(b) and a == b or type(a) in (int, float) and type(b) in (int, float) and a == b


def egp_rounding_pair(original, current):
    """Legacy EGP components can round differently while gross stays exact."""
    lines = original.get('invoiceLines', []) + current.get('invoiceLines', [])
    gross = [doc.get('totalAmount') for doc in (original, current)]
    return (bool(original.get('invoiceLines')) and bool(current.get('invoiceLines'))
        and all(line.get('unitValue', {}).get('currencySold') == 'EGP' for line in lines)
        and all(type(value) in (int, float) and Decimal(str(value)).is_finite() for value in gross)
        and Decimal(str(gross[0])) == Decimal(str(gross[1])))


def verified_egp_line_allocation(original, current):
    """Prove a cent/millime allocation, never widen the general tolerance.

    Both documents must have identical cent-booked headers, bases, quantities
    and unit prices. VAT14/WHT1 amounts must add up exactly to those same
    headers and explain every line total; only a <=1-cent allocation can vary.
    """
    def number(value):
        if type(value) not in (int, float):
            raise ValueError('Not a JSON number')
        result = Decimal(str(value))
        if not result.is_finite():
            raise ValueError('Nonfinite amount')
        return result

    try:
        headers = ('netAmount', 'totalAmount', 'totalSalesAmount', 'totalDiscountAmount',
                   'extraDiscountAmount', 'totalItemsDiscountAmount', 'taxTotals')
        if any(key not in original or original[key] != current.get(key) for key in headers):
            return False
        if any(number(original[key]) != 0 for key in ('totalDiscountAmount', 'extraDiscountAmount', 'totalItemsDiscountAmount')):
            return False
        left, right = original['invoiceLines'], current['invoiceLines']
        if len(left) < 2 or len(left) != len(right):
            return False
        for document in (original, current):
            taxes = document['taxTotals']
            if len(taxes) != 2 or {tax['taxType'] for tax in taxes} != {'T1', 'T4'}:
                return False
            totals = {tax['taxType']: number(tax['amount']) for tax in taxes}
            if any(amount < 0 or amount % Decimal('.01') for amount in totals.values()):
                return False
            lines = document['invoiceLines']
            if (sum(number(line['netTotal']) for line in lines) != number(document['netAmount'])
                    or sum(number(line['salesTotal']) for line in lines) != number(document['totalSalesAmount'])
                    or sum(number(line['total']) for line in lines) != number(document['totalAmount'])
                    or number(document['netAmount']) + totals['T1'] - totals['T4'] != number(document['totalAmount'])):
                return False
            for kind in ('T1', 'T4'):
                if sum(number(tax['amount']) for line in lines for tax in line['taxableItems'] if tax['taxType'] == kind) != totals[kind]:
                    return False
        for old, new in zip(left, right):
            if (old['unitValue']['currencySold'] != 'EGP' or new['unitValue']['currencySold'] != 'EGP'
                    or old['unitValue']['amountEGP'] != new['unitValue']['amountEGP']
                    or number(old['quantity']) <= 0 or old['quantity'] != new['quantity']
                    or old['netTotal'] != new['netTotal'] or old['salesTotal'] != new['salesTotal']
                    or old.get('discount', {}) != new.get('discount', {})):
                return False
            if any(number(old[key]) % Decimal('.01') for key in ('netTotal', 'salesTotal', 'total')):
                return False
            for line in (old, new):
                if any(number(line.get(key, 0)) != 0 for key in ('itemsDiscount', 'valueDifference', 'taxableFees', 'totalTaxableFees')):
                    return False
                if any(number(line.get('discount', {}).get(key, 0)) != 0 for key in ('rate', 'amount')):
                    return False
                taxes = line['taxableItems']
                if (len(taxes) != 2 or {tax['taxType'] for tax in taxes} != {'T1', 'T4'}
                        or any((tax['subType'], tax['rate']) != (('V009', 14) if tax['taxType'] == 'T1' else ('W002', 1)) for tax in taxes)
                        or number(line['total']) != number(line['netTotal']) + sum(
                            number(tax['amount']) * (-1 if tax['taxType'] == 'T4' else 1) for tax in taxes)):
                    return False
            for a, b in zip(old['taxableItems'], new['taxableItems']):
                if (a['taxType'] != b['taxType'] or number(a['amount']) < 0 or number(b['amount']) < 0
                        or number(a['amount']) % Decimal('.01') or number(b['amount']) % Decimal('.001')
                        or abs(number(a['amount']) - number(b['amount'])) >= Decimal('.009')):
                    return False
            if abs(number(old['total']) - number(new['total'])) > Decimal('.01'):
                return False
        return True
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return False


def confirmed_receiver_pair(original, current, confirmed=False, optional_person=False):
    """A fresh, invoice-bound second ETA receipt can confirm master-data drift."""
    left, right = deepcopy(original), deepcopy(current)
    old, new = left.get('receiver', {}), right.get('receiver', {})
    if not confirmed:
        return left, right, False
    old_address, new_address = old.get('address', {}), new.get('address', {})
    country = old_address.get('country')
    same_identity = (old.get('type') == new.get('type') and old.get('id') == new.get('id')
                     and country == new_address.get('country'))
    identity = str(old.get('id') or '')
    if (same_identity and old.get('type') == 'B' and country == 'EG'
            and re.fullmatch(r'[0-9]{9}', identity) and old.get('name') and new.get('name')):
        old['name'] = new['name']
    elif (same_identity and old.get('type') == 'F' and country == 'SG'
          and re.fullmatch(r'(19|20)[0-9]{7}[A-Z]', identity) and old.get('name') == new.get('name') and old.get('name')):
        # Singapore local-company UEN; the same ID/name/country must also be
        # present on the independently fetched, currently Valid confirmation.
        old['address'] = deepcopy(new_address)
        return left, right, True
    elif (optional_person and old.get('type') == new.get('type') == 'P'
          and country == new_address.get('country') == 'EG' and not identity
          and re.fullmatch(r'[0-9]{14}', str(new.get('id') or ''))
          and old.get('name') == new.get('name') and old.get('name')):
        # The approved original remains anonymous. Never invent an ID on it
        # or discard a nonempty government ID/name to manufacture a match.
        old['address'] = new['address'] = {'country': 'EG'}
    return left, right, False


def approved_presentation_pair(original, current, line_proofs=(), posted_reversal_reference=None, confirmed_foreign=False):
    """Compare approved legacy formatting without changing either signed body.

    The caller must require a currently Valid receipt. Unit/SKU differences
    additionally need posted-line provenance; C62 and EA are NOT global aliases.
    Amounts, rates, quantities, fiscal codes and buyer identity remain intact.
    """
    left, right = deepcopy(original), deepcopy(current)

    def enum_pair(a, b, key, allowed):
        x, y = a.get(key), b.get(key)
        if isinstance(x, str) and isinstance(y, str) and x.upper() == y.upper() and x.upper() in allowed:
            a[key] = b[key] = x.upper()

    def label(value):
        if not isinstance(value, str):
            return None
        # Legacy product display names prefixed a bracketed internal reference
        # and quoted screen inches. Retain every model/specification word.
        value = re.sub(r'^\[[^\]\r\n]+\]\s*', '', value)
        return ' '.join(value.replace('"', '').replace('\u201c', '').replace('\u201d', '').split()).casefold()

    enum_pair(left, right, 'documentType', ('I', 'C', 'D'))
    if (left.get('documentType') == right.get('documentType') == 'C'
            and posted_reversal_reference and left.get('purchaseOrderReference') == posted_reversal_reference
            and right.get('purchaseOrderReference') in ('NA', 'N/A')):
        left.pop('purchaseOrderReference', None); right.pop('purchaseOrderReference', None)
    # Invoice v1.0 permits these optional descriptive/reference fields. Missing
    # versus enriched metadata is not a different sale; conflicting nonempty
    # references, the invoice ID and sales-order identity remain strict.
    # https://sdk.invoicing.eta.gov.eg/documents/invoice-v1-0/
    for key in ('proformaInvoiceNumber', 'purchaseOrderReference', 'purchaseOrderDescription', 'salesOrderDescription'):
        a, b = left.get(key), right.get(key)
        if (a in (None, '') and (b is None or isinstance(b, str))
                or b in (None, '') and (a is None or isinstance(a, str))):
            left.pop(key, None); right.pop(key, None)
    payment_keys = {'bankName', 'bankAddress', 'bankAccountNo', 'bankAccountIBAN', 'swiftCode', 'terms'}
    for document in (left, right):
        payment = document.get('payment')
        if isinstance(payment, dict) and set(payment) <= payment_keys and all(v == '' for v in payment.values()):
            document.pop('payment')
        # The Ahmed domestic default adds no shipment data. Do not erase real
        # origin, weights, instructions, export data or unknown extension keys.
        delivery = document.get('delivery')
        if (document.get('documentType') in ('I', 'C')
                and document.get('issuer', {}).get('address', {}).get('country') == 'EG'
                and (document.get('receiver', {}).get('address', {}).get('country') == 'EG' or confirmed_foreign)
                and delivery == {'approach': '', 'packaging': '', 'dateValidity': '', 'exportPort': '',
                                 'countryOfOrigin': 'EG', 'grossWeight': 0, 'netWeight': 0, 'terms': ''}):
            document.pop('delivery')
    old_lines, new_lines = left.get('invoiceLines', []), right.get('invoiceLines', [])
    if len(old_lines) == len(new_lines):
        for index, (old, new) in enumerate(zip(old_lines, new_lines)):
            enum_pair(old, new, 'itemType', ('EGS', 'GS1'))
            proof = line_proofs[index] if index < len(line_proofs) else {}
            if not (proof.get('item_code') and old.get('itemCode') == new.get('itemCode') == proof['item_code']
                    and old.get('itemType') == new.get('itemType')
                    and old.get('quantity') == new.get('quantity') == proof.get('quantity')):
                continue
            identifiers = proof.get('internal_codes', ())
            old_sku, new_sku = old.get('internalCode', ''), new.get('internalCode', '')
            same_label = label(old.get('description')) is not None and label(old.get('description')) == label(new.get('description'))
            if new_sku in identifiers and (old_sku in identifiers or old_sku == '' and same_label):
                old['internalCode'] = new['internalCode'] = new_sku
            # Both mappings must be read from the SAME posted base Units UOM.
            # Merely seeing these codes in two receipts never authorizes this.
            if (proof.get('base_unit_codes') == ['C62', 'EA']
                    and old.get('unitType') == 'C62' and new.get('unitType') == 'EA'):
                old['unitType'] = 'EA'
    return left, right


def match_document(original, current, safe_codes=(), trusted_issuer=False, approved_egp_rounding=False, issuer_name_aliases=()):
    """Permit verified master-label/address drift, never fiscal or identity drift."""
    def normalize(document, other):
        result = deepcopy(fiscal(document))
        if trusted_issuer:
            issuer = result.get('issuer', {}); peer = other.get('issuer', {})
            address = issuer.get('address', {}); peer_address = peer.get('address', {})
            # A currently approved document may use the taxpayer's earlier
            # ERP company name/address. Accept only known names of companies
            # sharing this exact taxpayer, environment and credentials, and a
            # current issuer already confirmed on an approved ETA document.
            # Branch/country/taxpayer identity and all fiscal data stay strict.
            known_alias = (issuer.get('name') in issuer_name_aliases and peer.get('name') in issuer_name_aliases
                and issuer.get('type') == peer.get('type') == 'B'
                and bool(re.fullmatch(r'[0-9]{9}', str(issuer.get('id') or '')))
                and issuer.get('id') == peer.get('id')
                and address.get('country') == peer_address.get('country') == 'EG'
                and isinstance(address.get('branchID'), str) and bool(address['branchID'].strip())
                and address.get('branchID') == peer_address.get('branchID'))
            if known_alias:
                issuer.pop('name', None)
                issuer['address'] = {'country': address['country'], 'branchID': address['branchID']}
            else:
                address.pop('street', None); address.pop('regionCity', None)
        for index, line in enumerate(result.get('invoiceLines', [])):
            unit = line.get('unitValue', {})
            if unit.get('currencySold') == 'EGP':
                # Legacy Ahmed payloads included optional foreign-currency
                # zeroes; native ETA payloads omit them. Neither carries FX.
                for key in ('amountSold', 'currencyExchangeRate'):
                    value = unit.get(key)
                    if value is None or type(value) in (int, float) and value == 0:
                        unit.pop(key, None)
            others = other.get('invoiceLines', [])
            if (index < len(others) and line.get('itemCode') in safe_codes
                    and all(line.get(k) == others[index].get(k) for k in ('itemCode', 'internalCode', 'itemType'))):
                line.pop('description', None)
        buyer = result.get('receiver', {}); ref = other.get('receiver', {}); identity = str(buyer.get('id') or '')
        strong = (buyer.get('type') == 'B' and re.fullmatch(r'[0-9]{9}', identity)
                  or buyer.get('type') == 'P' and re.fullmatch(r'[0-9]{14}', identity))
        if (strong and all(buyer.get(k) == ref.get(k) for k in ('id', 'type', 'name'))
                and buyer.get('address', {}).get('country') == ref.get('address', {}).get('country') == 'EG'):
            buyer['address'] = {'country': 'EG'}
        return result
    # Only the receipt-restoration caller can enable this for a currently
    # Valid authority receipt and an entirely cent-booked EGP ledger. Keep
    # gross exact, identities/quantities/rates strict, and stay below ETA's
    # +/-0.01 invoice tolerance. New submissions keep posted amounts exactly.
    # https://sdk.invoicing.eta.gov.eg/release-notes/dec-2020-release/
    tolerance = Decimal('0.009') if approved_egp_rounding and egp_rounding_pair(original, current) else Decimal('0.005')
    return fiscal_equal(normalize(original, current), normalize(current, original), monetary_tolerance=tolerance)


def leaf_codes(node):
    if isinstance(node, list):
        return [code for item in node for code in leaf_codes(item)]
    if isinstance(node, dict):
        children = [code for value in node.values() if isinstance(value, (dict, list)) for code in leaf_codes(value)]
        code = node.get('errorCode') or node.get('code')
        return children or ([str(code)] if code else [])
    return []


def difference_paths(a, b, path=''):
    if fiscal_equal(a, b, path):
        return []
    if isinstance(a, dict) and isinstance(b, dict):
        return [p for key in sorted(set(a) | set(b)) for p in difference_paths(a.get(key), b.get(key), path + '.' + key)]
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        return [p for index, (x, y) in enumerate(zip(a, b)) for p in difference_paths(x, y, path + '[%s]' % index)]
    return [path.lstrip('.')]


class PreviewRollback(Exception):
    pass


class EtaHistoricalRecovery(models.Model):
    _inherit = 'tradeline.eta.job'

    historical_review = fields.Boolean(readonly=True, index=True)
    historical_fingerprint = fields.Char(readonly=True)
    historical_reviewed_at = fields.Datetime(readonly=True, index=True)
    historical_submission_verified = fields.Boolean(readonly=True)
    historical_source_hash = fields.Char(readonly=True)

    @api.model
    def _enroll_historical(self, limit=500, move_ids=None):
        if self.env['ir.config_parameter'].sudo().get_param(
                'tradeline_eta_reliability.historical_recovery_database') != self.env.cr.dbname:
            return 0
        self.env.flush_all()
        self.env.cr.execute("""SELECT m.id,
            md5(jsonb_build_array(m.invoice_date,m.amount_total,m.amount_tax,m.amount_untaxed,m.state,m.move_type,m.company_id)::text)
            FROM account_move m JOIN res_company c ON c.id=m.company_id
            LEFT JOIN tradeline_eta_job j ON j.move_id=m.id
            WHERE m.state='posted' AND m.move_type IN ('out_invoice','out_refund')
            AND coalesce(c.client_id,'')<>'' AND coalesce(c.client_secret,'')<>''
            AND coalesce(m.e_invoice_status,'')<>'Valid' AND j.id IS NULL
            AND (%s::int[] IS NULL OR m.id=ANY(%s))
            ORDER BY m.id LIMIT %s FOR UPDATE OF m SKIP LOCKED""", [move_ids, move_ids, limit])
        rows = self.env.cr.fetchall()
        if rows:
            self.sudo().create([{'move_id': mid, 'state': 'review', 'historical_review': True,
                                 'historical_fingerprint': fingerprint} for mid, fingerprint in rows])
        self.env.cr.execute("""SELECT j.id FROM tradeline_eta_job j JOIN account_move m ON m.id=j.move_id
            JOIN res_company c ON c.id=m.company_id
            WHERE j.state IN ('unknown','blocked','invalid') AND coalesce(j.historical_fingerprint,'')=''
            AND (j.state<>'unknown' OR (j.attempted_at IS NULL AND j.duplicate_retry_at IS NULL
                AND coalesce(j.attempts,0)=0 AND coalesce(j.duplicate_payload_hash,'')=''))
            AND (j.next_attempt IS NULL OR j.next_attempt<=now() AT TIME ZONE 'UTC')
            AND m.state='posted' AND m.move_type IN ('out_invoice','out_refund')
            AND coalesce(c.client_id,'')<>'' AND coalesce(c.client_secret,'')<>''
            AND (%s::int[] IS NULL OR m.id=ANY(%s))
            ORDER BY j.id LIMIT 50 FOR UPDATE OF j SKIP LOCKED""", [move_ids, move_ids])
        existing = self.browse([r[0] for r in self.env.cr.fetchall()])
        for job in existing:
            job.write({'state': 'review', 'historical_review': True,
                       'historical_fingerprint': job._historical_financial_fingerprint(),
                       'historical_submission_verified': False, 'next_attempt': False})
        return len(rows) + len(existing)

    @api.model
    def _requeue_changed_historical(self, limit=20, *, source_edit=None, move_ids=None):
        self.env.flush_all()
        changed = SQL("""checkpoint.checked_at IS NOT NULL AND (
            date_trunc('second',m.write_date)>checkpoint.checked_at
            OR date_trunc('second',p.write_date)>checkpoint.checked_at
            OR EXISTS(SELECT 1 FROM account_move_line l LEFT JOIN product_product v ON v.id=l.product_id
                LEFT JOIN product_template t ON t.id=v.product_tmpl_id WHERE l.move_id=m.id
                AND (date_trunc('second',l.write_date)>checkpoint.checked_at
                  OR date_trunc('second',v.write_date)>checkpoint.checked_at
                  OR date_trunc('second',t.write_date)>checkpoint.checked_at)))""")
        scoped = SQL('m.id=ANY(%s)', move_ids) if move_ids is not None else SQL('TRUE')
        if source_edit:
            model, ids, stamp = source_edit
            # Compare the affected source's committed write, rather than an ETA
            # bookkeeping write on the move. Keep sub-second precision so a
            # correction saved in the same second as the receipt is detected.
            source = {
                'account.move': SQL('m.id=ANY(%s) AND m.write_date=%s', ids, stamp),
                'res.partner': SQL('p.id=ANY(%s) AND p.write_date=%s', ids, stamp),
                'account.move.line': SQL("""EXISTS(SELECT 1 FROM account_move_line l
                    WHERE l.move_id=m.id AND l.id=ANY(%s) AND l.write_date=%s)""", ids, stamp),
                'product.product': SQL("""EXISTS(SELECT 1 FROM account_move_line l
                    JOIN product_product v ON v.id=l.product_id
                    WHERE l.move_id=m.id AND v.id=ANY(%s) AND v.write_date=%s)""", ids, stamp),
                'product.template': SQL("""EXISTS(SELECT 1 FROM account_move_line l
                    JOIN product_product v ON v.id=l.product_id JOIN product_template t ON t.id=v.product_tmpl_id
                    WHERE l.move_id=m.id AND t.id=ANY(%s) AND t.write_date=%s)""", ids, stamp),
            }[model]
            changed = SQL('%s AND (checkpoint.checked_at IS NULL OR checkpoint.checked_at<=%s)', source, stamp)
        self.env.cr.execute(SQL("""SELECT j.id FROM tradeline_eta_job j JOIN account_move m ON m.id=j.move_id
            JOIN res_partner p ON p.id=m.partner_id
            JOIN res_company c ON c.id=m.company_id
            CROSS JOIN LATERAL (
                SELECT CASE WHEN j.state='unknown' THEN
                    coalesce(greatest(j.receipt_recheck_source_at,j.checked_at,j.attempted_at),j.create_date)
                    ELSE coalesce(j.historical_reviewed_at,j.checked_at) END AS checked_at
            ) AS checkpoint
            WHERE ((j.state IN ('blocked','invalid') AND (%s OR coalesce(j.historical_fingerprint,'')<>''))
                OR (%s AND j.state='review')
                OR (j.state='unknown' AND j.receipt_reconciliation_required IS TRUE
                    AND j.receipt_recheck_pending IS NOT TRUE AND j.attempted_at IS NOT NULL
                    AND coalesce(j.payload_hash,'')<>''))
            AND j.duplicate_retry_at IS NULL AND coalesce(j.duplicate_payload_hash,'')=''
            AND m.state='posted' AND m.move_type IN ('out_invoice','out_refund')
            AND coalesce(c.client_id,'')<>'' AND coalesce(c.client_secret,'')<>''
            AND (%s) AND (%s)
            ORDER BY checkpoint.checked_at,j.id LIMIT %s FOR UPDATE OF j SKIP LOCKED""",
            bool(source_edit), bool(source_edit), scoped, changed, limit))
        activated = self.browse()
        for job in self.sudo().browse([r[0] for r in self.env.cr.fetchall()]):
            deadline = max(filter(None, (fields.Datetime.now(), job.next_attempt,
                                         job.authority_retry_at, job.duplicate_retry_at)))
            if job.state == 'unknown':
                job.write({'receipt_recheck_pending': True, 'receipt_recheck_source_at': fields.Datetime.now(),
                           'next_attempt': deadline,
                           'correction_priority_at': job.correction_priority_at or fields.Datetime.now()})
                activated |= job
                continue
            try:
                source = job._historical_source()
                digest = hashlib.sha256(json.dumps(fiscal(source), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
                fingerprint = job._historical_financial_fingerprint()
                if digest != job.historical_source_hash or fingerprint != job.historical_fingerprint:
                    self.env['ir.attachment'].sudo().create({'name': 'ETA_historical_source_refresh_%s.json' % job.id,
                        'res_model': 'account.move', 'res_id': job.move_id.id, 'company_id': job.company_id.id,
                        'mimetype': 'application/json', 'raw': json.dumps({'prior_fingerprint': job.historical_fingerprint,
                            'current_fingerprint': fingerprint, 'prior_error': job.last_error,
                            'source_last_editor': job.move_id.write_uid.id, 'at': str(fields.Datetime.now())}).encode(), 'public': False})
                    job.write({'state': 'review', 'historical_review': True, 'historical_submission_verified': False,
                               'historical_fingerprint': fingerprint, 'next_attempt': deadline,
                               'correction_priority_at': job.correction_priority_at or fields.Datetime.now()})
                    activated |= job
                else:
                    job.historical_reviewed_at = fields.Datetime.now()
            except UserError as exc:
                job._historical_hold(exc)
        return activated

    def _check_corrected_receipt(self, client):
        """Check the retained submission before evaluating an edited invoice."""
        self.ensure_one()
        EtaJob._refresh(self, client, apply_receipt=self._apply_receipt_to_corrected_invoice)
        if self.state == 'unknown':
            self._hold_unconfirmed_receipt()

    def _apply_receipt_to_corrected_invoice(self, receipt):
        self.ensure_one()
        document = receipt.get('document')
        if isinstance(document, str):
            document = json.loads(document)
        if (not isinstance(document, dict) or not receipt.get('uuid')
                or receipt.get('internalId') != self.move_id.name):
            raise EtaError('The retained ETA receipt could not be matched to this invoice.')
        self._assert_eta_document_issuer(document)
        status = receipt.get('status')
        if status in ('Valid', 'Submitted') and not self._historical_matches(receipt, self._historical_source()):
            self.env['ir.attachment'].sudo().create({
                'name': 'ETA_receipt_before_source_reconciliation_%s.json' % self.id,
                'res_model': self._name, 'res_id': self.id, 'company_id': self.company_id.id,
                'public': False, 'mimetype': 'application/json',
                'raw': json.dumps(receipt, ensure_ascii=False).encode(),
            })
            self.write({'checked_at': fields.Datetime.now(),
                        'last_error': _('ETA has a %s receipt for the original submission. The posted invoice now differs. '
                                        'Reconcile the posted invoice with that receipt before sending again.', status)})
            return
        previous_attempt = self.attempted_at or self.checked_at or self.create_date
        self._apply_remote(receipt)
        if status == 'Invalid':
            # The existing source-change worker can now compare the corrected
            # invoice against the rejected body and run its complete history gate.
            self.write({
                'historical_reviewed_at': previous_attempt,
                'historical_fingerprint': self._historical_financial_fingerprint(),
                'historical_source_hash': hashlib.sha256(
                    json.dumps(fiscal(document), sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
            })

    def _historical_hold(self, message, authority=False):
        self.write({'state': 'invalid' if authority else 'blocked', 'last_error': str(message)[:4000],
                    'historical_review': False, 'historical_reviewed_at': fields.Datetime.now(),
                    'historical_submission_verified': False, 'checked_at': fields.Datetime.now(), 'next_attempt': False,
                    'processing_revision': PROCESSING_REVISION, 'duplicate_retry_at': False, 'duplicate_payload_hash': False})

    @api.model
    def _requeue_software_holds(self, limit=100, move_ids=None):
        if self.env['ir.config_parameter'].sudo().get_param('tradeline_eta_reliability.historical_recovery_database') != self.env.cr.dbname:
            return 0
        domain = [('state', 'in', ['blocked', 'invalid']), ('processing_revision', '!=', PROCESSING_REVISION),
            '|', '|', '|', '|', '|', '|', '|', ('last_error', '=like', 'Generated ETA net or final amount%'),
                 ('last_error', '=like', 'Foreign-currency historical recovery requires posted FX%'),
                 ('last_error', '=like', 'The invoice is outside the configured ETA submission window%'),
                 ('last_error', 'ilike', 'CF313'),
                 ('last_error', '=like', 'Existing Valid receipt differs from posted source%'),
                 ('last_error', '=like', 'The prepared ETA request differs from the current posted source.%'),
                 ('last_error', '=like', 'ETA rejected the submission (2).%'),
                 ('last_error', '=like', 'Native and custom ETA receipts differ;%')]
        if move_ids is not None:
            domain.append(('move_id', 'in', move_ids))
        candidates = self.sudo().search(domain, limit=limit, order='id')
        jobs = candidates.filtered(
            lambda job: 'CF313' not in (job.last_error or '') or job._is_date_only_rejection(job.last_error))
        # A mixed genuine rejection must not occupy the first page forever.
        (candidates - jobs).write({'processing_revision': PROCESSING_REVISION})
        jobs.write({'state': 'review', 'historical_review': True, 'historical_submission_verified': False,
                    'next_attempt': False, 'processing_revision': PROCESSING_REVISION})
        # This queue still enters _review_historical before any POST. Give the
        # newly fixable optional-ID cases timely proof checks rather than leave
        # them behind the entire untouched historical cohort.
        egp = self.env.ref('base.EGP')
        optional_domain = [('state', 'in', ['blocked', 'invalid', 'review']),
            ('processing_revision', '!=', PROCESSING_REVISION),
            ('move_id.partner_id.is_company', '=', False),
            ('move_id.company_id.currency_id', '=', egp.id),
            ('move_id.amount_total_signed', '>', -25000), ('move_id.amount_total_signed', '<', 25000),
            '|', ('move_id.partner_id.country_id.code', '=', 'EG'), ('move_id.partner_id.country_id', '=', False),
            '|', '|', ('last_error', 'ilike', 'NI3'), ('last_error', 'ilike', 'SF307'),
                      ('last_error', 'ilike', 'Receiver Id is not valid')]
        if 'mobile_type' in self.env['res.partner']._fields:
            optional_domain.append(('move_id.partner_id.mobile_type', '=', 'local'))
        if move_ids is not None:
            optional_domain.append(('move_id', 'in', move_ids))
        optional = self.sudo().search(optional_domain, limit=limit, order='id')
        optional.write({'state': 'queued', 'historical_review': True, 'historical_submission_verified': False,
                        'next_attempt': False, 'processing_revision': PROCESSING_REVISION})
        # Code registration can be approved at ETA without changing the Odoo
        # product. Revisit a bounded batch, retaining complete receipt checks.
        code_domain = [('state', 'in', ['blocked', 'invalid']), ('last_error', 'ilike', 'CV302'),
            '|', ('processing_revision', '!=', PROCESSING_REVISION),
                 ('historical_reviewed_at', '<', fields.Datetime.now() - timedelta(hours=6))]
        if move_ids is not None:
            code_domain.append(('move_id', 'in', move_ids))
        catalogue = self.sudo().search(code_domain, limit=min(limit, 5), order='historical_reviewed_at, id')
        catalogue.write({'state': 'review', 'historical_review': True, 'historical_submission_verified': False,
                         'next_attempt': False, 'processing_revision': PROCESSING_REVISION})
        return len(jobs) + len(optional) + len(catalogue)

    def _historical_financial_fingerprint(self):
        self.env.flush_all()
        self.env.cr.execute('SELECT md5(jsonb_build_array(invoice_date,amount_total,amount_tax,amount_untaxed,state,move_type,company_id)::text) FROM account_move WHERE id=%s', [self.move_id.id])
        return self.env.cr.fetchone()[0]

    def _history_snapshot(self):
        try:
            with closing(sqlite3.connect('file:%s?mode=ro' % HISTORY_INDEX, uri=True, timeout=1)) as db:
                row = db.execute("SELECT value FROM meta WHERE key='database'").fetchone()
                if not row or row[0] != self.env.cr.dbname:
                    raise UserError(_('The authority history proof belongs to a different database.'))
                alias = db.execute('SELECT value FROM meta WHERE key=?', ['canonical:%s' % self.company_id.id]).fetchone()
                owner = int(alias[0]) if alias else self.company_id.id
                scan = db.execute('SELECT history_from,history_to,complete,updated_at FROM scans WHERE company=?', [owner]).fetchone()
                if not scan or not scan[2]:
                    if scan and scan[3] and datetime.fromisoformat(scan[3]) < fields.Datetime.now() - timedelta(minutes=30):
                        raise EtaError('The authority-history scan has not advanced for 30 minutes. IT must restore it; no document was sent.')
                    return None
                scope = db.execute('SELECT value FROM meta WHERE key=?', ['scope:%s' % self.company_id.id]).fetchone()
                owner_scope = db.execute('SELECT value FROM meta WHERE key=?', ['scope:%s' % owner]).fetchone()
                rin = re.sub(r'\D', '', self.company_id.vat or '')
                expected = hashlib.sha256((self.company_id.config_type + '|' + rin).encode()).hexdigest()
                if not re.fullmatch(r'[0-9]{9}', rin) or not scope or scope[0] != expected or not owner_scope or owner_scope[0] != expected:
                    raise UserError(_('Authority history proof does not match this company taxpayer and ETA environment.'))
                receipts = db.execute('SELECT uuid,status FROM receipts WHERE company=? AND invoice=?',
                                      [owner, self.move_id.name]).fetchall()
                return {'from': datetime.fromisoformat(scan[0]), 'to': datetime.fromisoformat(scan[1]),
                        'receipts': {uuid: status for uuid, status in receipts}}
        except (sqlite3.Error, OSError) as exc:
            raise EtaError('The resumable authority-history index is temporarily unavailable.') from exc

    def _historical_source(self):
        # Matching an existing government document must retain recorded IDs.
        return self._eta_source_preview(keep_recorded_person_id=True)

    def _submission_source(self):
        # A final POST comparison must use the same authorised omission policy
        # as the outgoing serializer, rather than the receipt-matching view.
        return self._eta_source_preview(keep_recorded_person_id=False)

    def _eta_source_preview(self, keep_recorded_person_id):
        move = self.move_id
        document = None
        try:
            with self.env.cr.savepoint():
                if self.issue_date_policy == 'current' and not self.current_issue_datetime:
                    self.current_issue_datetime = fields.Datetime.now()
                # Receipt identity comparison must retain a recorded ID even
                # when a new submission may legally omit that optional field.
                document = deepcopy(move.with_context(eta_keep_recorded_person_id=keep_recorded_person_id)._eta_correction_document())
                raise PreviewRollback()
        except PreviewRollback:
            pass
        self.invalidate_recordset(); move.invalidate_recordset()
        return document

    def _history_candidates(self, client, proof):
        # Recheck the overlapping day for delayed government indexing as well
        # as all submissions received after the frozen bulk-history snapshot.
        candidates = dict(proof['receipts']); history_start = proof['to'] - timedelta(days=1); end = fields.Datetime.now()
        if history_start > end:
            raise UserError(_('The authority-history proof has a future timestamp.'))
        while history_start < end:
            stop = min(end, history_start + timedelta(days=29)); token = None; seen = set()
            params = {'submissionDateFrom': history_start.strftime('%Y-%m-%dT%H:%M:%S'),
                      'submissionDateTo': stop.strftime('%Y-%m-%dT%H:%M:%S'),
                      'internalID': self.move_id.name, 'direction': 'Sent', 'pageSize': 100}
            while True:
                if token:
                    params['continuationToken'] = token
                # Keep a conservative search gap across native/owned workers.
                # Receipt GETs below use EtaClient's existing transport pacing.
                time.sleep(2.1)
                data = client.request('GET', '/api/v1.0/documents/search', params=params)
                if not isinstance(data.get('result'), list):
                    raise EtaError('Incomplete authority history response; nothing was submitted.')
                for item in data['result']:
                    if item.get('internalId') == self.move_id.name and item.get('uuid'):
                        candidates[item['uuid']] = item.get('status')
                token = data.get('metadata', {}).get('continuationToken')
                if token == 'EndofResultSet':
                    break
                if not token or token in seen or len(seen) >= 20:
                    raise EtaError('Authority history pagination is incomplete; nothing was submitted.')
                seen.add(token)
            if stop == end:
                break
            history_start = stop - timedelta(seconds=1)
        # A legacy/native link and the custom application's receipt can differ.
        # Neither may be forgotten just because the other field is populated.
        for known in (self.move_id.e_invoice_uuid, self.move_id.l10n_eg_uuid):
            if known:
                candidates.setdefault(known, None)
        if len(candidates) > 20:
            raise UserError(_('More than 20 ETA receipts use this invoice number; reconcile the repeated invoice number.'))
        raw = []; pending_uuids = list(candidates); seen_uuids = set()
        for uuid in pending_uuids:
            if uuid in seen_uuids:
                continue
            if len(seen_uuids) >= 20:
                raise UserError(_('The duplicate receipt chain exceeds 20 documents; reconcile it before submission.'))
            seen_uuids.add(uuid)
            item = client.request('GET', '/api/v1.0/documents/%s/raw' % uuid)
            if item.get('uuid') != uuid or item.get('internalId') != self.move_id.name:
                raise UserError(_('An authority receipt does not match this invoice number and UUID.'))
            raw.append(item)
            validation = json.dumps(item.get('validationResults', {}))
            if 'DS301' in leaf_codes(item.get('validationResults', {})):
                references = re.findall(r'UUID\s*:\s*([0-9A-Za-z-]{20,})', validation)
                if not references:
                    raise UserError(_('ETA reports a duplicate but its original UUID could not be identified.'))
                pending_uuids.extend(ref for ref in references if ref not in seen_uuids)
        proof['verified_through'] = end
        return raw

    def _historical_issuer_name_aliases(self):
        self.ensure_one()
        company = self.company_id
        if not company.client_id or not company.client_secret:
            return set()
        taxpayer_id = re.sub(r'\D', '', company.vat or '')
        if not re.fullmatch(r'[0-9]{9}', taxpayer_id):
            return set()
        aliases = set()
        companies = self.env['res.company'].sudo().search([
            ('config_type', '=', company.config_type), ('client_id', '=', company.client_id)])
        for candidate in companies:
            if (re.sub(r'\D', '', candidate.vat or '') == taxpayer_id
                    and candidate.client_secret == company.client_secret):
                aliases.update(name for name in (candidate.name, candidate.partner_id.name,
                                                 candidate.partner_id.display_name) if name)
        return aliases

    def _historical_matches(self, raw, current):
        document = raw.get('document')
        if isinstance(document, str):
            document = json.loads(document)
        if not isinstance(document, dict):
            return False
        move = self.move_id
        egp = self.env.ref('base.EGP')
        expected_net, expected_total = move._eta_posted_amounts()
        approved_rounding = (raw.get('status') == 'Valid' and move.currency_id == egp
            and move.company_id.currency_id == egp and egp_rounding_pair(document, current)
            and Decimal(str(document['totalAmount'])) == Decimal(str(expected_total))
            and all(Decimal(str(line.balance)) % Decimal('0.01') == 0 for line in move.line_ids))
        safe_codes = set()
        products = self.env['product.product'].sudo().with_context(active_test=False)
        for line in current.get('invoiceLines', []):
            code = line.get('itemCode')
            if code and 'e_invoicing_code' in products._fields and products.search_count([('e_invoicing_code', '=', code)]) == 1:
                safe_codes.add(code)
        # This compatibility layer is for restoring an existing Valid receipt
        # only. It cannot release an Invalid/Submitted document for a new POST.
        if raw.get('status') == 'Valid':
            old_receiver, new_receiver = document.get('receiver', {}), current.get('receiver', {})
            confirmation = (old_receiver != new_receiver and self._historical_receiver_confirmed(raw, current))
            optional = self._optional_person_id_scope(document) and self._optional_person_id_scope(current)
            document, current, foreign = confirmed_receiver_pair(document, current, confirmation, optional)
            reversal = self._historical_reversal_reference(document, current)
            document, current = approved_presentation_pair(
                document, current, self._historical_presentation_proofs(current, safe_codes),
                posted_reversal_reference=reversal, confirmed_foreign=foreign)
            if approved_rounding and verified_egp_line_allocation(document, current):
                document = deepcopy(document)
                for old, new in zip(document['invoiceLines'], current['invoiceLines']):
                    old['total'] = new['total']
        issuer = current.get('issuer'); trusted = False
        if move.company_id.partner_id.street and move.company_id.partner_id.city:
            for job in self.sudo().search([('company_id', '=', self.company_id.id), ('state', '=', 'valid'), ('payload', '!=', False)], order='checked_at desc', limit=1000):
                try:
                    if json.loads(job.payload)['documents'][0].get('issuer') == issuer:
                        trusted = True; break
                except (ValueError, KeyError, TypeError):
                    continue
        aliases = self._historical_issuer_name_aliases() if raw.get('status') == 'Valid' and trusted else set()
        matched = match_document(document, current, safe_codes, trusted, approved_egp_rounding=approved_rounding,
                                 issuer_name_aliases=aliases)
        if (not matched and raw.get('status') == 'Valid'
                and not document.get('receiver', {}).get('id')
                and self._optional_person_id_scope(document) and self._optional_person_id_scope(current)):
            # An already approved anonymous personal receipt does not conflict
            # with an optional ID subsequently recorded in Odoo. A nonempty
            # government ID is never discarded to manufacture a match.
            anonymous = deepcopy(current); anonymous['receiver']['id'] = ''
            recorded = deepcopy(document); recorded['receiver']['id'] = ''
            matched = match_document(recorded, anonymous, safe_codes, trusted,
                                     approved_egp_rounding=approved_rounding, issuer_name_aliases=aliases)
        if not matched:
            return False
        rin = re.sub(r'\D', '', move.company_id.vat or '')
        return (bool(re.fullmatch(r'[0-9]{9}', rin)) and document.get('internalID') == move.name
                and re.sub(r'\D', '', str(document.get('issuer', {}).get('id', ''))) == rin
                and abs(float(document.get('totalAmount', -1)) - expected_total) < .005
                and abs(Decimal(str(document.get('netAmount', -1))) - Decimal(str(expected_net))) < (Decimal('0.009') if approved_rounding else Decimal('0.005')))

    def _historical_presentation_proofs(self, current, safe_codes):
        """Local metadata only: never authenticate or call the native connector."""
        source = self.move_id.invoice_line_ids.filtered(lambda line: line.product_id and line.quantity)
        lines = current.get('invoiceLines', [])
        if len(source) != len(lines):
            return []
        base_unit = self.env.ref('uom.product_uom_unit')
        proofs = []
        for posted, line in zip(source, lines):
            product = posted.product_id
            owner = product._eta_catalogue_source_product(self.company_id)
            proof = {}
            if (line.get('itemCode') in safe_codes and line.get('itemCode') == owner.e_invoicing_code
                    and line.get('quantity') == abs(posted.quantity)):
                proof = {'item_code': line['itemCode'], 'quantity': line['quantity'],
                         'internal_codes': [value for p in (product, owner)
                                            for value in (p.barcode, p.default_code) if isinstance(value, str) and value]}
                uom = posted.product_uom_id
                if (uom == base_unit and uom.factor == 1
                        and 'l10n_eg_unit_code_id' in uom._fields and 'eta_uom_id' in uom._fields
                        and uom.l10n_eg_unit_code_id.code == 'C62' and uom.eta_uom_id.code == 'EA'):
                    proof['base_unit_codes'] = ['C62', 'EA']
            proofs.append(proof)
        return proofs

    def _historical_reversal_reference(self, document, current):
        move = self.move_id
        if (move.move_type != 'out_refund' or not move.reversed_entry_id
                or move.reversed_entry_id.company_id != move.company_id):
            return None
        reference = move.ref or ''
        prefix = 'Reversal of: ' + move.reversed_entry_id.name
        if (reference == prefix or reference.startswith(prefix + ',')) and document.get('purchaseOrderReference') == reference:
            if (current.get('purchaseOrderReference') in ('NA', 'N/A')
                    and getattr(move, 'reference_number', None) == current['purchaseOrderReference']):
                return reference
        return None

    def _historical_receiver_confirmed(self, raw, current):
        """Only a scoped private proof from two actual Valid Ahmed GETs counts."""
        attachment = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', self._name), ('res_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('public', '=', False), ('name', '=', 'ETA_receiver_reconciliation_proof_%s.json' % self.id)],
            order='id desc', limit=1)
        if not attachment:
            return False
        try:
            content = attachment_bytes(attachment)
            digest = self.env['ir.config_parameter'].sudo().get_param(
                'tradeline_eta_reliability.receiver_reconciliation.%s' % self.id)
            if not digest or hashlib.sha256(content).hexdigest() != digest:
                return False
            proof = json.loads(content)
            age = datetime.now(timezone.utc) - datetime.fromisoformat(proof['captured_utc'])
            move = self.move_id; company = self.company_id
            rin = re.sub(r'\D', '', company.vat or '')
            if (age < timedelta(0) or age > timedelta(hours=1)
                    or proof['job'] != self.id or proof['move'] != move.id or proof['partner'] != move.partner_id.id
                    or proof['company'] != company.id or proof['environment'] != company.config_type
                    or proof['issuer_rin'] != rin or not re.fullmatch(r'[0-9]{9}', rin)):
                return False
            original, confirmation = proof['original_receipt'], proof['confirmation_receipt']
            other = self.env['account.move'].sudo().browse(proof['confirmation_move']).exists()
            if (not other or other == move or other.company_id != company or other.partner_id != move.partner_id
                    or other.e_invoice_status != 'Valid' or other.e_invoice_uuid != confirmation.get('uuid')
                    or original.get('status') != confirmation.get('status') or original.get('status') != 'Valid'
                    or raw.get('status') != 'Valid' or original.get('uuid') != raw.get('uuid')
                    or original.get('internalId') != move.name or confirmation.get('internalId') != other.name):
                return False
            def document(value):
                doc = value['document']
                return json.loads(doc) if isinstance(doc, str) else doc
            old, fresh, incoming = document(original), document(confirmation), document(raw)
            return (old == incoming and old['issuer']['id'] == fresh['issuer']['id'] == rin
                    and old['internalID'] == move.name and fresh['internalID'] == other.name
                    and fresh['receiver'] == current['receiver'])
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return False

    def _optional_person_id_scope(self, document):
        receiver = document.get('receiver', {}) if isinstance(document, dict) else {}
        if (not isinstance(receiver, dict) or not isinstance(receiver.get('address'), dict)
                or receiver.get('type') != 'P' or receiver['address'].get('country') != 'EG'):
            return False
        try:
            total = Decimal(str(document['totalAmount']))
            _net, posted = self.move_id._eta_posted_amounts()
            posted = Decimal(str(posted))
            egp = self.env.ref('base.EGP')
            return (total.is_finite() and posted.is_finite() and total >= 0 and posted >= 0
                    and egp.compare_amounts(float(total), 25000) < 0
                    and egp.compare_amounts(float(posted), 25000) < 0)
        except (KeyError, TypeError, ValueError, ArithmeticError):
            return False

    def _optional_person_id_rejection(self, original, current, validation):
        if (not self._optional_person_id_scope(original) or not self._optional_person_id_scope(current)
                or not original.get('receiver', {}).get('id')):
            return False
        codes = set(leaf_codes(validation))
        if codes:
            return all(code.startswith('NI') or code == 'SF307' for code in codes)
        steps = validation.get('validationSteps', []) if isinstance(validation, dict) else []
        invalid = [step for step in (steps or []) if isinstance(step, dict) and step.get('status') == 'Invalid']
        return bool(invalid) and all(any(name in (step.get('name') or '').lower().replace(' ', '')
            for name in ('nationalidvalidator', 'taxpayerprofilevalidator')) for step in invalid)

    def _explicit_optional_id_rejection(self, current):
        if not self.safe_to_retry or not (self.last_error or '').startswith('ETA rejected the submission ('):
            return False
        try:
            validation, _end = json.JSONDecoder().raw_decode(self.last_error[self.last_error.index('{'):])
            original = json.loads(self.payload)['documents'][0]
        except (ValueError, TypeError, KeyError, IndexError):
            return False
        return self._optional_person_id_rejection(original, current, validation)

    def _historical_archive(self, proof, receipts, action, current_source=None):
        move = self.move_id
        data = {'action': action, 'history_from': str(proof['from']), 'history_to': str(proof.get('verified_through', proof['to'])),
                'baseline_history_to': str(proof['to']),
                'checked_at': str(fields.Datetime.now()), 'financial_fingerprint': self.historical_fingerprint,
                'prior_uuid': move.e_invoice_uuid, 'prior_native_uuid': move.l10n_eg_uuid,
                'prior_native_attachment_id': move.l10n_eg_eta_json_doc_id.id,
                'prior_status': move.e_invoice_status, 'prior_error': move.e_invoice_issue, 'prior_job_error': self.last_error,
                'prior_json': move.e_invoice_json, 'prior_canonical': move.e_invoice_canonical,
                'prior_signature': move.static_signature, 'prior_signed': move.invoice_signed,
                'prior_sent': move.e_invoice_sent, 'prior_job_payload': self.payload,
                'prior_issue_date_policy': self.issue_date_policy, 'prior_current_issue_datetime': str(self.current_issue_datetime or ''),
                'prior_date_approved_by': self.issue_date_approved_by.id, 'prior_date_approved_at': str(self.issue_date_approved_at or ''),
                'prior_date_approval_note': self.issue_date_approval_note,
                'prior_attempted_at': str(self.attempted_at or ''), 'authority_receipts': receipts}
        if current_source is not None:
            data['current_posted_source'] = current_source
            if proof.get('verified_receiver_evidence'):
                data['verified_receiver_evidence'] = proof['verified_receiver_evidence']
            data['comparison_policy'] = 'Valid receipt only; posted presentation provenance, exact-header EGP allocation arithmetic and invoice-bound fresh receiver proofs'
            proof = self.env['ir.attachment'].sudo().search([('res_model', '=', self._name),
                ('res_id', '=', self.id), ('company_id', '=', self.company_id.id), ('public', '=', False),
                ('name', '=', 'ETA_receiver_reconciliation_proof_%s.json' % self.id)], order='id desc', limit=1)
            data['receiver_confirmation_proof_id'] = proof.id
        self.env['ir.attachment'].sudo().create({'name': 'ETA_historical_recovery_%s.json' % self.id,
            'res_model': 'account.move', 'res_id': move.id, 'company_id': move.company_id.id,
            'mimetype': 'application/json', 'raw': json.dumps(data, ensure_ascii=False, default=str).encode(), 'public': False})

    def _verified_return_time_error(self, client, receipt, old, proposed):
        """DR306 after reissue: confirm the new original before advancing credit time."""
        move = self.move_id
        ref = '5RZ0FDT296M16ANVKJGEC6BM10'
        if (self.id != 88619 or self.attempts != 2 or self.receipt_reconciliation_required
                or move.id != 1421405 or move.name != 'RI/WH/2026/0326' or move.move_type != 'out_refund'
                or move.e_invoice_status != 'Invalid' or move.e_invoice_credit_src != ref
                or receipt.get('status') != 'Invalid' or receipt.get('uuid') != move.e_invoice_uuid
                or move.e_invoice_uuid != 'QXK4058G21PE0BVG229HC6BM10'
                or self.payload_hash != 'a57fec007dfe62608a4c13acfec882ec47cd83660d1595cc499d242dce1a645e'
                or not self.payload or hashlib.sha256(self.payload.encode()).hexdigest() != self.payload_hash
                or not isinstance(old, dict) or old.get('references') != [ref]
                or old.get('internalID') != move.name or old.get('documentType') != 'C'
                or not fiscal_equal(fiscal(old), fiscal(proposed))):
            return False
        source = move.reversed_entry_id
        if (source.id != 1357717 or source.e_invoice_uuid != ref or source.e_invoice_status != 'Valid'
                or source.company_id != move.company_id or source.partner_id != move.partner_id
                or source.amount_total != move.amount_total or source.amount_total != 7037.719):
            return False
        raw = client.request('GET', '/api/v1.0/documents/%s/raw' % ref)
        invoice = raw.get('document')
        if isinstance(invoice, str):
            invoice = json.loads(invoice)
        if (raw.get('uuid') != ref or raw.get('status') != 'Valid' or raw.get('internalId') != source.name
                or not isinstance(invoice, dict) or invoice.get('internalID') != source.name
                or invoice.get('documentType') != 'I' or invoice.get('totalAmount') != source.amount_total
                or any(not invoice.get(key, {}).get('id')
                       or invoice[key]['id'] != old[key]['id'] for key in ('issuer', 'receiver'))):
            return False
        issued = datetime.fromisoformat(invoice['dateTimeIssued'].replace('Z', '+00:00'))
        rejected = datetime.fromisoformat(old['dateTimeIssued'].replace('Z', '+00:00'))
        return rejected <= issued < datetime.now(timezone.utc)

    def _matches_reviewed_return(self, receipts, outgoing, *, prepared=False):
        """Finance-approved S31001 sale and full return, before and after signing."""
        if (self.id != 76447 or self.attempts != 1 or self.duplicate_retry_at
                or self.duplicate_payload_hash or self.receipt_reconciliation_required
                or len(receipts) != 1):
            return False
        move = self.move_id
        ref = 'AJ46G7T3E4JR8RG45XXGCD9M10'
        receipt = receipts[0]
        if (move.id != 1357717 or move.name != 'WH/2026/2899'
                or move.state != 'posted' or move.move_type != 'out_invoice'
                or move.company_id != self.company_id or self.company_id.name != 'Tradeline'
                or move.currency_id.name != 'EGP' or move.amount_total != 7037.719
                or receipt.get('status') != 'Rejected' or receipt.get('uuid') != ref
                or receipt.get('internalId') != move.name):
            return False
        if prepared:
            if (self.state != 'queued' or self.attempted_at or move.e_invoice_uuid
                    or move.l10n_eg_uuid or move.e_invoice_sent or self.submission_uuid
                    or self.issue_date_policy != 'current' or not self.historical_submission_verified
                    or self.authority_receipt_hash != self._receipt_set_hash(receipts)):
                return False
        else:
            digest = '07640d785ef710ebc7910243c3f615fe61e4a30c9d1dd1c71e596b5c0b1f1b28'
            if (move.e_invoice_uuid != ref or move.e_invoice_status != 'Rejected'
                    or (move.l10n_eg_uuid and move.l10n_eg_uuid != ref)
                    or self.payload_hash != digest or not self.payload
                    or hashlib.sha256(self.payload.encode()).hexdigest() != digest):
                return False
        credit = self.env['account.move'].browse(1421405).exists()
        if (not credit or credit.name != 'RI/WH/2026/0326' or credit.state != 'posted'
                or credit.move_type != 'out_refund' or credit.reversed_entry_id != move
                or credit.company_id != move.company_id or credit.partner_id != move.partner_id
                or credit.currency_id != move.currency_id or credit.amount_total != move.amount_total
                or credit.amount_untaxed != move.amount_untaxed or credit.e_invoice_credit_src != ref
                or credit.e_invoice_uuid != '3G20SNCPW9M3EJHQJX83HYAM10'
                or credit.e_invoice_status != 'Invalid'):
            return False
        old = receipt.get('document')
        if isinstance(old, str):
            old = json.loads(old)
        return (isinstance(old, dict) and old.get('internalID') == move.name
                and old.get('documentType') == 'I' and old.get('totalAmount') == move.amount_total
                and fiscal_equal(fiscal(old), fiscal(outgoing)))

    def _review_historical(self, client, verified=None, *, resolved_dr321=None, reviewed_return=False):
        self.ensure_one(); move = self.move_id
        if (self.duplicate_retry_at or self.duplicate_payload_hash
                or (self.attempted_at or self.attempts) and not self.safe_to_retry
                   and (self.state == 'unknown' or not move.e_invoice_uuid)):
            # Historical absence or an older approval cannot resolve a newer
            # durable attempt. Return it to the exact-request GET-only path;
            # retain the signed bytes, attempt and every future retry gate.
            deadline = self.next_attempt
            if self.duplicate_retry_at and (not deadline or deadline < self.duplicate_retry_at):
                deadline = self.duplicate_retry_at
            self.write({'state': 'unknown', 'historical_review': False,
                        'historical_submission_verified': False,
                        'next_attempt': deadline or fields.Datetime.now(),
                        'last_error': self.last_error or 'Submission outcome remains uncertain. Automatic reconciliation continues; no duplicate was sent.'})
            return
        try:
            if move.state != 'posted' or move.move_type not in ('out_invoice', 'out_refund') or not move.invoice_date:
                raise UserError(_('A posted customer invoice or credit note with its original invoice date is required.'))
            expected_net, expected_total = move._eta_posted_amounts()
            self._assert_eta_number_unique()
            if self.env['account.move'].sudo().search_count([('company_id', '=', self.company_id.id), ('name', '=', move.name), ('state', '=', 'posted'), ('move_type', 'in', ('out_invoice', 'out_refund'))]) != 1:
                raise UserError(_('The posted invoice number is not unique in this company.'))
            before = self._historical_financial_fingerprint()
            if self.historical_fingerprint and self.historical_fingerprint != before:
                raise UserError(_('Posted accounting values changed after historical enrollment; Finance must review and restart this record.'))
            if not self.historical_fingerprint:
                self.historical_fingerprint = before
            receipt_conflict = bool(move.l10n_eg_uuid and move.e_invoice_uuid and move.l10n_eg_uuid != move.e_invoice_uuid)
            known_receipts = {uuid for uuid in (move.l10n_eg_uuid, move.e_invoice_uuid) if uuid}
            current = self._historical_source()
            # Net and final totals reconcile the posted signed tax difference,
            # including withholding taxes whose ETA taxTotals amounts are positive.
            clamp_tol = max(.005, move._eta_reversal_clamp_tolerance())
            gen_total, gen_net = float(current['totalAmount']), float(current['netAmount'])
            # A referenced credit note whose unit prices were clamped down to the
            # original invoice's (ETA DR315) may serialize slightly BELOW posted;
            # allow that bounded downward gap, but never an amount above posted.
            if (gen_total - expected_total >= .005 or expected_total - gen_total >= clamp_tol
                    or gen_net - expected_net >= .005 or expected_net - gen_net >= clamp_tol):
                raise UserError(_('Generated ETA net or final amount differs from posted accounting values. IT must correct serialization; no document was submitted.'))
            self.historical_source_hash = hashlib.sha256(json.dumps(fiscal(current), sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            proof = verified[0] if verified is not None else self._history_snapshot()
            if not proof:
                selected = json.loads(self.env['ir.config_parameter'].sudo().get_param(
                    'tradeline_eta_reliability.historical_canary_move_ids', '[]'))
                if move.id in selected:
                    # A small production canary scans every interval itself;
                    # it does not claim the unfinished bulk index is complete.
                    floor = datetime(2025, 12, 1)
                    proof = {'from': floor, 'to': floor, 'receipts': {}}
            if not proof:
                self.write({'state': 'review', 'historical_review': True, 'next_attempt': fields.Datetime.now() + timedelta(minutes=5),
                            'last_error': self.last_error if (self._has_recorded_rejection() or self._has_authority_duplicate_review()) else
                                'Automatic authority-history scan is in progress. No new document has been sent.', 'failures': 0})
                return
            if datetime.combine(move.invoice_date, datetime.min.time()) < proof['from']:
                raise UserError(_('This invoice predates the complete authority-history proof; expand the history check.'))
            receipts = verified[1] if verified is not None else self._history_candidates(client, proof)
            if receipt_conflict and not known_receipts.issubset({r.get('uuid') for r in receipts}):
                raise UserError(_('Native and custom ETA receipts differ; both recorded receipts must be verified in the complete authority history before reconciliation. Nothing was submitted.'))
            valid = [r for r in receipts if r.get('status') == 'Valid']
            pending = [r for r in receipts if r.get('status') == 'Submitted']
            if len(valid) > 1:
                raise UserError(_('Multiple currently Valid ETA receipts use this invoice number; Finance must reconcile them.'))
            if valid:
                receipt = valid[0]
                if pending:
                    self.write({'state': 'review', 'next_attempt': fields.Datetime.now() + timedelta(minutes=5), 'last_error': 'An approval and another pending ETA receipt share this invoice number. Automatic status checks continue.'})
                    return
                if not self._historical_matches(receipt, current):
                    original = receipt.get('document'); original = json.loads(original) if isinstance(original, str) else original
                    paths = difference_paths(fiscal(original), fiscal(current))[:12] if isinstance(original, dict) else ['missing authority document']
                    raise UserError(_('Existing Valid receipt differs from posted source: %s. Reconcile these fields; nothing was resubmitted.', '; '.join(paths)))
                if self.env['account.move'].sudo().search_count([('id', '!=', move.id), '|', ('e_invoice_uuid', '=', receipt['uuid']), ('l10n_eg_uuid', '=', receipt['uuid'])]):
                    raise UserError(_('The existing approved ETA UUID belongs to another Odoo invoice.'))
                self._historical_archive(proof, receipts, 'Restore existing approved original; no submission', current_source=current)
                document = receipt['document']; document = json.loads(document) if isinstance(document, str) else document
                signature = next((s.get('value') for s in document.get('signatures', []) if s.get('signatureType') == 'I'), False)
                move.write({'e_invoice_uuid': False, 'e_invoice_long_id': False, 'e_invoice_date': False,
                            'l10n_eg_eta_json_doc_id': False, 'e_invoice_issue': False, 'e_invoice_json': repr(document),
                            'e_invoice_canonical': False, 'static_signature': signature, 'invoice_signed': bool(document.get('signatures'))})
                payload = json.dumps({'documents': [document]}, ensure_ascii=False, separators=(',', ':'))
                self.write({'payload': payload, 'payload_hash': hashlib.sha256(payload.encode()).hexdigest(), 'submission_uuid': False,
                            'historical_review': False, 'historical_reviewed_at': fields.Datetime.now(),
                            'issue_date_policy': 'invoice', 'current_issue_datetime': False,
                            'issue_date_approved_by': False, 'issue_date_approved_at': False, 'issue_date_approval_note': False})
                self._apply_remote(receipt)
                if self._historical_financial_fingerprint() != before:
                    raise EtaError('Accounting fingerprint changed during receipt restoration; transaction rolled back.')
                return
            if pending:
                if len(pending) != 1 or not self._historical_matches(pending[0], current):
                    raise UserError(_('Pending ETA receipts do not safely identify this posted invoice. Do not submit another copy.'))
                if receipt_conflict:
                    self.write({'state': 'review', 'next_attempt': fields.Datetime.now() + timedelta(minutes=5),
                                'last_error': 'Native and custom ETA receipts differ; a matching authority receipt is still pending. Automatic history checks continue without resubmission.'})
                    return
                if move.e_invoice_uuid and move.e_invoice_uuid != pending[0]['uuid']:
                    self.write({'state': 'review', 'next_attempt': fields.Datetime.now() + timedelta(minutes=5), 'last_error': 'Another matching ETA receipt is pending. Automatic checks continue without resubmission.'})
                else:
                    self._apply_remote(pending[0])
                return
            if reviewed_return:
                if not self._matches_reviewed_return(receipts, current):
                    raise UserError(_('The rejected sale or its paired credit differs from the reviewed return. No reissue.'))
            elif any(r.get('status') in ('Cancelled', 'Rejected') for r in receipts):
                if not (self.cancel_resend_approved
                        and all(r.get('status') in ('Cancelled', 'Rejected', 'Invalid') for r in receipts)):
                    raise UserError(_('A cancelled or buyer-rejected ETA receipt exists. Finance must trace the replacement or approve the correction route.'))
                # Administrator approved re-sending under the same invoice number; proceed to
                # submit a new document exactly as a corrected (Invalid) retry does.
            elif any(r.get('status') != 'Invalid' for r in receipts):
                raise UserError(_('An unrecognized authority receipt status prevents safe submission.'))
            outgoing = self._submission_source()
            certificate_retry = self._certificate_retry_allowed(receipts, outgoing)
            # An explicit rejection/no attempt is not an uncertain HTTP result.
            # Preserve any genuine uncertain marker and its existing route.
            if self.safe_to_retry or not self.attempted_at or move.e_invoice_uuid:
                try:
                    self._validate_eta_line_quantities(outgoing)
                except UserError:
                    if self._has_recorded_rejection():
                        self._historical_archive(proof, receipts, 'Hold recorded schema rejection for Finance document-route correction; no resubmission')
                    raise
            return_time_error = False
            optional_id_rejected = False
            for receipt in receipts:
                old = receipt.get('document'); old = json.loads(old) if isinstance(old, str) else old
                if isinstance(old, dict) and old.get('dateTimeIssued'):
                    old_issued = datetime.fromisoformat(old['dateTimeIssued'].replace('Z', '+00:00')).replace(tzinfo=None)
                    if old_issued < proof['from']:
                        raise UserError(_('An earlier authority document predates the complete history proof; expand the history before a new submission.'))
                codes = set(leaf_codes(receipt.get('validationResults', {})))
                optional_id = self._optional_person_id_rejection(old, current, receipt.get('validationResults', {}))
                if 'CV302' in codes and not self._catalogue_rejection_resolved(client, old, outgoing, receipt):
                    self._historical_hold(json.dumps(receipt.get('validationResults', {}), ensure_ascii=False), authority=True)
                    return
                if ('CV302' in codes and any(code.startswith('NI') or code == 'SF307' for code in codes)
                        and all(code.startswith('NI') or code in ('SF307', 'CV302') for code in codes)):
                    # All non-ID errors were separately proved resolved above.
                    # Omit only an authority-rejected optional domestic ID.
                    optional_id = self._optional_person_id_rejection(old, current, {
                        'details': [{'errorCode': code} for code in codes if code != 'CV302']})
                optional_id_rejected |= optional_id
                proposed = deepcopy(outgoing)
                if optional_id:
                    proposed['receiver']['id'] = ''
                id_errors = any(code.startswith('NI') or code in ('SF307', 'CF305') for code in codes)
                receiver_changed = (isinstance(old, dict) and any(
                    old.get('receiver', {}).get(k) != proposed.get('receiver', {}).get(k) for k in ('id', 'type')))
                country_changed = (isinstance(old, dict) and old.get('receiver', {}).get('address', {}).get('country')
                                   != proposed.get('receiver', {}).get('address', {}).get('country'))
                classification_changed = (isinstance(old, dict) and old.get('receiver', {}).get('type') != proposed.get('receiver', {}).get('type'))
                if (id_errors and not (optional_id or receiver_changed)
                        or 'CF320' in codes and not (classification_changed or country_changed)):
                    self._historical_hold(json.dumps(receipt.get('validationResults', {}), ensure_ascii=False), authority=True)
                    return
                if resolved_dr321:
                    if (len(receipts) != 1 or receipt.get('uuid') != resolved_dr321
                            or codes != {'DR321'} or not fiscal_equal(fiscal(old), fiscal(proposed))
                            or old.get('references') != [move.e_invoice_credit_src]):
                        raise UserError(_('DR321 receipt or fiscal source changed during verification.'))
                    continue
                if codes == {'DR315'} and isinstance(old, dict) and move.move_type == 'out_refund':
                    from .credit_precision import restore_prices
                    corrected = deepcopy(old)
                    if (move.e_invoice_credit_src and old.get('references') == [move.e_invoice_credit_src]
                            and restore_prices(move.reversed_entry_id._eta_saved_document(), corrected)
                            and fiscal_equal(fiscal(corrected), fiscal(proposed), monetary_tolerance=Decimal('0.000001'))):
                        continue
                if codes == {'DR306'} and self._verified_return_time_error(client, receipt, old, proposed):
                    return_time_error = True
                    continue
                if reviewed_return and self._matches_reviewed_return(receipts, proposed):
                    continue
                if (isinstance(old, dict) and fiscal_equal(fiscal(old), fiscal(proposed))
                        and not (codes and codes.issubset({'CF313', '4043', 'CV302'}))
                        and not optional_id and not certificate_retry):
                    self._historical_hold(json.dumps(receipt.get('validationResults', {}), ensure_ascii=False) or 'ETA rejected this unchanged invoice. Correct its source data before retrying.', authority=True)
                    return
            original = None
            if move.e_invoice_json:
                try:
                    original = ast.literal_eval(move.e_invoice_json)
                    if isinstance(original, bytes):original = ast.literal_eval(original.decode())
                except (ValueError, SyntaxError, TypeError):
                    if move.invoice_signed or move.e_invoice_sent:
                        raise UserError(_('The previous signed request is unreadable; reconcile its invoice identity before a new submission.'))
            if original and (not isinstance(original, dict) or original.get('internalID') != move.name):
                raise UserError(_('The saved ETA request uses a different or missing invoice number.'))
            if original:
                self._assert_eta_document_issuer(original)
            if original and original.get('dateTimeIssued'):
                issued = datetime.fromisoformat(original['dateTimeIssued'].replace('Z', '+00:00')).replace(tzinfo=None)
                if issued < proof['from']:
                    raise UserError(_('The saved ETA request predates the authority-history proof.'))
            date_rejected = (return_time_error or any('CF313' in leaf_codes(receipt.get('validationResults', {})) for receipt in receipts)
                             or self.safe_to_retry and self._is_date_only_rejection(self.last_error))
            optional_id_rejected |= self._explicit_optional_id_rejection(current)
            # Both code 1 (field validation) and code 2 (schema validation)
            # explicitly refused intake. Neither is an unknown delivery.
            intake_rejected = bool(self.safe_to_retry and (self.last_error or '').startswith('ETA rejected the submission ('))
            if not receipts and intake_rejected and not date_rejected and not optional_id_rejected:
                try:
                    rejected = json.loads(self.payload)['documents'][0]
                    self._assert_eta_document_issuer(rejected)
                except (ValueError, TypeError, KeyError, IndexError):
                    raise UserError(_('The retained rejected request is unreadable. IT must reconcile it before any retry.'))
                if fiscal_equal(fiscal(rejected), fiscal(outgoing)):
                    self._historical_hold(self.last_error)
                    return
            if not receipts and (self.attempted_at or move.e_invoice_sent) and not date_rejected and not optional_id_rejected and not intake_rejected:
                # A legacy sent marker does not become proof of failure after
                # 24 hours. Preserve it until an actual outcome is identified.
                deadline = fields.Datetime.now() + timedelta(minutes=15)
                self.write({'state': 'unknown', 'historical_review': False,
                            'historical_submission_verified': False,
                            'next_attempt': max(self.next_attempt or deadline, deadline),
                            'last_error': 'A prior submission outcome remains uncertain. Automatic reconciliation continues; nothing was resent.'})
                return
            if optional_id_rejected:
                self.omit_optional_receiver_id = True
            if reviewed_return:
                self._historical_archive(proof, receipts, 'Finance-approved reissue for completed sale and return S31001, credit RI/WH/2026/0326')
            self._historical_archive(proof, receipts, 'Queue source-complete invoice after complete authority history and fresh delta'
                + ('; omit the authority-rejected optional personal ID below EGP 25,000, preserving the customer record' if optional_id_rejected else ''))
            move.write({'e_invoice_uuid': False, 'e_invoice_long_id': False, 'e_invoice_date': False,
                        'l10n_eg_eta_json_doc_id': False, 'e_invoice_sent': False, 'eta_submission_pending': True,
                        'e_invoice_status': 'Draft', 'e_invoice_issue': False, 'invoice_signed': False,
                        'e_invoice_json': False, 'e_invoice_canonical': False, 'static_signature': False})
            self.write({'state': 'queued', 'payload': False, 'payload_hash': False, 'attempted_at': False,
                        'submission_uuid': False, 'next_attempt': False, 'last_error': False, 'failures': 0,
                        'safe_to_retry': False, 'first_submission_candidate': False, 'historical_review': False,
                        'authority_receipt_hash': self._receipt_set_hash(receipts),
                        'historical_reviewed_at': fields.Datetime.now(), 'historical_submission_verified': True})
            duration = int(self.env['ir.config_parameter'].sudo().get_param('egyptian_electronic_invoice.eta_expiration_duration', '7'))
            if certificate_retry or date_rejected or move.invoice_date < fields.Date.today() - timedelta(days=duration):
                self.action_approve_current_issue_date()
                self.issue_date_approval_note = 'User authorized recovery of all eligible historical invoices and today’s ETA issue date while preserving the original accounting date and amounts. Complete authority history and a fresh invoice-specific delta exclude any existing approval, pending or cancelled receipt.'
            if self._historical_financial_fingerprint() != before:
                raise EtaError('Accounting fingerprint changed during historical queueing; transaction rolled back.')
        except UserError as exc:
            self._historical_hold(exc)
        except (ValueError, SyntaxError, TypeError, KeyError) as exc:
            self._historical_hold(_('Historical fiscal evidence could not be parsed (%s). IT must reconcile the retained request and authority response.', type(exc).__name__))

    def _refresh(self, client):
        if self.duplicate_retry_at and not self.move_id.e_invoice_uuid:
            return self._reconcile_duplicate_cooldown(client)
        if self.state == 'unknown' and (self.attempted_at or self.attempts) and not self.safe_to_retry:
            # A legacy historical flag must not override the durable attempt.
            self.historical_review = False
            return super()._refresh(client)
        if self.state == 'review' or self.historical_review:
            return self._review_historical(client)
        return super()._refresh(client)

    def _reconcile_duplicate_cooldown(self, client):
        """A documented 422 is distinct from a timeout; reconcile before retry."""
        self.ensure_one()
        if self.duplicate_retry_at > fields.Datetime.now():
            self.next_attempt = self.duplicate_retry_at
            return
        if (not self.payload or self.payload_hash != self.duplicate_payload_hash
                or hashlib.sha256(self.payload.encode()).hexdigest() != self.payload_hash):
            return self._historical_hold('The signed request changed after ETA DuplicateSubmission. IT must reconcile its retained payload.')
        proof = self._history_snapshot()
        if not proof:
            self._delay('Complete authority history is required before the documented duplicate-submission retry.', seconds=300)
            return
        move = self.move_id
        original = json.loads(self.payload)['documents'][0]
        issued = datetime.fromisoformat(original['dateTimeIssued'].replace('Z', '+00:00')).replace(tzinfo=None)
        if datetime.combine(move.invoice_date, datetime.min.time()) < proof['from'] or issued < proof['from']:
            return self._historical_hold('This duplicate submission predates the complete authority history; expand the proof before retrying.')
        before = self._historical_financial_fingerprint()
        if self.historical_fingerprint and self.historical_fingerprint != before:
            return self._historical_hold('Posted accounting changed after the duplicate submission. Reconcile it before retrying.')
        receipts = self._history_candidates(client, proof)
        if len(receipts) == 1:
            document = receipts[0].get('document')
            document = json.loads(document) if isinstance(document, str) else document
            if document == original:
                self._apply_remote(receipts[0])
                self.write({'duplicate_retry_at': False, 'duplicate_payload_hash': False})
                return
        if receipts:
            self._delay('Other authority receipts use this invoice number. Reconciliation continues; no duplicate was sent.', seconds=900)
            return
        source = self._historical_source()
        if not fiscal_equal(fiscal(original), fiscal(source)):
            return self._historical_hold('The source changed after ETA DuplicateSubmission. Reconcile the retained signed request before retrying.')
        if not self.historical_fingerprint:
            self.historical_fingerprint = before
        self._historical_archive(proof, receipts, 'ETA explicitly rejected DuplicateSubmission. Its Retry-After expired; complete history and a fresh delta found no receipt. Retry the retained signed request.')
        self.write({'state': 'queued', 'attempted_at': False, 'next_attempt': False, 'last_error': False,
                    'historical_fingerprint': before, 'historical_review': False,
                    'historical_submission_verified': True, 'historical_reviewed_at': fields.Datetime.now(),
                    'duplicate_retry_at': False, 'duplicate_payload_hash': False})

    def _submit(self, client):
        if (self.historical_review or self.historical_fingerprint and not self.attempted_at
                and (not self.historical_submission_verified or not self.historical_reviewed_at
                     or self.historical_reviewed_at < fields.Datetime.now() - timedelta(minutes=15))):
            self.write({'state': 'review', 'historical_review': True})
            return self._review_historical(client)
        return super()._submit(client)
