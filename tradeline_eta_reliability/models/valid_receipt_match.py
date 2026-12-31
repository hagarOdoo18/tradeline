"""Read-only comparison for an independently verified, sole Valid receipt."""
import hashlib
import json
import re
from copy import deepcopy

from odoo import models

from .certificate_recovery import document_signature
from .historical_recovery import fiscal


def _exact_numbers(left, right):
    """Disallow even the historical matcher's sub-cent allocation tolerance."""
    if isinstance(left, dict) and isinstance(right, dict):
        return all(_exact_numbers(left[k], right[k]) for k in left.keys() & right.keys())
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(_exact_numbers(a, b) for a, b in zip(left, right))
    if type(left) in (int, float) or type(right) in (int, float):
        return type(left) in (int, float) and type(right) in (int, float) and left == right
    return True


def _local_presentation(document):
    result = deepcopy(fiscal(document))
    for role in ('issuer', 'receiver'):
        address = result[role]['address']
        if address['country'] == 'EG':
            for field in ('street', 'regionCity', 'governate', 'buildingNumber', 'postalCode',
                          'floor', 'room', 'landmark', 'additionalInformation'):
                address.pop(field, None)
    for line in result['invoiceLines']:
        if isinstance(line.get('description'), str):
            line['description'] = ' '.join(line['description'].split())
    return result


def _signed_archive(job, uuid, document, signature):
    """All retained evidence must agree with the entire original, including issue time."""
    move = job.move_id
    if any(value and value != uuid for value in (move.e_invoice_uuid, move.l10n_eg_uuid)):
        return False
    if move.static_signature and move.static_signature != signature:
        return False
    originals = []
    if job.payload or job.payload_hash:
        if not job.payload or hashlib.sha256(job.payload.encode()).hexdigest() != job.payload_hash:
            return False
        signed, = json.loads(job.payload)['documents']
        originals.append(signed)
    if move.l10n_eg_eta_json_doc_id:
        saved = move._eta_saved_vat_document()
        if not saved or saved[0] != uuid:
            return False
        originals.append(saved[1])
    if move.e_invoice_json:
        saved = move._eta_saved_document()
        if not saved or (saved.get('signatures') and saved != document):
            return False
        if move.invoice_signed and move.static_signature and move.e_invoice_uuid == uuid:
            originals.append(saved)
    return bool(originals) and all(item == document and _exact_numbers(item, document) for item in originals)


class EtaValidReceiptMatch(models.Model):
    _inherit = 'tradeline.eta.job'

    def _verified_existing_match(self, raw, current):
        """Called only after full history, ownership and ledger checks. Never enable a send."""
        self.ensure_one()
        try:
            doc = raw['document']
            if isinstance(doc, str):
                doc = json.loads(doc)
            if (raw['status'] != 'Valid' or not raw['uuid'] or not doc['dateTimeIssued']
                    or not (raw['internalId'] == self.move_id.name == doc['internalID'] == current['internalID'])
                    or not doc['invoiceLines'] or not _exact_numbers(doc, current)):
                return False
            signature = document_signature(doc)
            for role in ('issuer', 'receiver'):
                old, new = doc[role], current[role]
                if (not old['name'] or any(old[k] != new[k] for k in ('type', 'id', 'name'))
                        or not old['address']['country'] or old['address']['country'] != new['address']['country']):
                    return False
            branch = doc['issuer']['address']['branchID']
            if (not isinstance(signature, str) or not signature.strip()
                    or not branch or branch != current['issuer']['address']['branchID']
                    or not re.fullmatch(r'[0-9]{9}', doc['issuer']['id'])):
                return False
            buyer = doc['receiver']
            if buyer['type'] == 'P' and not buyer['id']:
                if not (self._optional_person_id_scope(doc) and self._optional_person_id_scope(current)):
                    return False
            elif not buyer['id'] or buyer['type'] not in ('P', 'B', 'F'):
                return False
            if self._historical_matches(raw, current):
                return 'Verified posted source'
            if (_local_presentation(doc) == _local_presentation(current)
                    and _signed_archive(self, raw['uuid'], doc, signature)):
                return 'Exact signed archive and posted transaction'
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return False
        return False
