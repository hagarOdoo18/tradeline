"""Verify both sides of a DR321 reversal before allowing the normal correction flow."""
import json
from datetime import datetime, timezone


def _date(value):
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc)


def rejection_state(details, reference, invoice, credit, now):
    # ETA also returns invoice fields directly on DocumentDetails.
    document = details.get('document', details if details.get('uuid') == reference else None)
    if isinstance(document, str):
        document = json.loads(document)
    if not isinstance(document, dict):
        raise ValueError('Missing ETA invoice')
    if (details.get('uuid', reference) != reference
            or document.get('internalID') != invoice
            or document.get('documentType') != 'I'
            or credit.get('documentType') != 'C'
            or credit.get('references') != [reference]
            or any(not (document.get(key) or {}).get('id')
                   or document[key]['id'] != (credit.get(key) or {}).get('id')
                   for key in ('issuer', 'receiver'))):
        raise ValueError('Invoice or taxpayer mismatch')
    requested = _date(details.get('rejectRequestDate'))
    declined = _date(details.get('declineRejectRequestDate'))
    deadline = _date(details.get('rejectRequestDelayedDate'))
    if details.get('status') != 'Valid' or details.get('cancelRequestDate'):
        return 'blocked'
    if declined and (not requested or declined >= requested):
        return 'confirmed'
    if requested and requested <= now and deadline and now < deadline and not declined:
        return 'pending'
    return 'blocked'


def verified_attempt(receipt, archive, digest, number, uuid):
    import hashlib

    def document(r):
        data = r.get('document')
        return json.loads(data) if isinstance(data, str) else data

    if any(r.get('uuid') != uuid or r.get('status') != 'Invalid' or r.get('internalId') != number
           for r in (receipt, archive)):
        return None
    old = document(receipt)
    if not isinstance(old, dict) or old.get('internalID') != number or old != document(archive):
        return None
    payload = json.dumps({'documents': [old]}, ensure_ascii=False, separators=(',', ':')).encode()
    return old if hashlib.sha256(payload).hexdigest() == digest else None
