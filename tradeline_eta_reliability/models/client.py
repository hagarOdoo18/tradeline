"""Bounded ETA transport. Never logs tokens, signing PINs, or invoice bodies."""
import time
import hashlib
import math
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import requests
from .processing_window import check_processing_window

_TOKENS = {}
_REJECTED_TOKENS = set()
# Official Submit Documents signature; keep transport and timing aligned.
SUBMISSION_PATH = '/api/v1.0/documentsubmissions'
# Fits persisted integer waits and datetime arithmetic. An absurd larger
# authority delay stays paused for this horizon rather than retrying early.
MAX_RETRY_SECONDS = 2147483647


def retry_after_seconds(response, now=None):
    """RFC 9110: Retry-After is delay-seconds or an HTTP date, never hours.

    Include one second of margin. Do not shorten a valid authority cooldown
    to the old one-hour transport cap. Response Date protects against a
    clock skew when ETA supplies both date headers.
    """
    value = str(response.headers.get('Retry-After', '')).strip()
    try:
        if value.isascii() and value.isdigit():
            seconds = int(value)
        else:
            deadline = parsedate_to_datetime(value)
            deadline = deadline.replace(tzinfo=timezone.utc) if deadline.tzinfo is None else deadline
            reference = now or datetime.now(timezone.utc)
            try:
                server = parsedate_to_datetime(response.headers.get('Date', ''))
                server = server.replace(tzinfo=timezone.utc) if server.tzinfo is None else server
                reference = min(reference, server)
            except (ValueError, TypeError, OverflowError):
                pass
            seconds = math.ceil((deadline - reference).total_seconds())
        # A real short Retry-After is seconds too. Expanding ETA's one-second
        # throttle into a minute pauses every invoice in the company.
        return max(1, min(MAX_RETRY_SECONDS, seconds + 1)) if seconds >= 0 else 60
    except (ValueError, TypeError, OverflowError):
        return 60


class EtaError(Exception):
    def __init__(self, message, status=0, retry_after=60, code=None, retry_at=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after
        self.code = code
        # A local cooldown is the original deadline, not a new HTTP response.
        self.retry_at = retry_at


class EtaCataloguePending(EtaError):
    """An ordinary catalogue family gap, not an HTTP/validation failure."""
    def __init__(self, wait, phase):
        super().__init__('Automatic product-code verification is waiting for its request window.',
                         retry_after=max(1, int(math.ceil(wait))))
        self.phase = phase


class EtaPrePostAbort(EtaError):
    """Raised only after the durable marker and before entering document POST."""

    def __init__(self, binding, before, reason, after=None):
        super().__init__('The pre-send safety check stopped before document transmission. '
                         'Receipt verification will run before any retry.')
        self.prepost_abort = dict(binding, before=before, after=after, reason=reason)


class EtaClient:
    def __init__(self, company):
        if company.config_type not in ('prod', 'uat'):
            raise EtaError('Select an ETA environment on the company.')
        self.company = company
        self.session = requests.Session()
        self.token = None
        self.token_until = 0
        self.last_get = 0
        self.api = ('https://api.invoicing.eta.gov.eg' if company.config_type == 'prod'
                    else 'https://api.preprod.invoicing.eta.gov.eg')
        self.identity = ('https://id.eta.gov.eg' if company.config_type == 'prod'
                         else 'https://id.preprod.eta.gov.eg')

    def _authorize(self):
        check_processing_window(self.company.env)
        if self.token and time.monotonic() < self.token_until:
            return
        if not self.company.client_id or not self.company.client_secret:
            raise EtaError('Configure ETA credentials on the invoice company.')
        key = (self.identity, self.company.client_id,
               hashlib.sha256(self.company.client_secret.encode()).hexdigest())
        cached = _TOKENS.get(key)
        if cached and cached[1] > time.monotonic():
            self.token, self.token_until = cached
            return
        if (self.company.generated_token and self.company.last_generated_token
                and hashlib.sha256(self.company.generated_token.encode()).hexdigest() not in _REJECTED_TOKENS
                and 0 <= (datetime.utcnow() - self.company.last_generated_token).total_seconds() < 3000):
            self.token = self.company.generated_token
            self.token_until = time.monotonic() + 60
            _TOKENS[key] = (self.token, self.token_until)
            return
        check_processing_window(self.company.env)
        result = self.session.post(self.identity + '/connect/token', data={
            'grant_type': 'client_credentials', 'scope': 'InvoicingAPI',
            'client_id': self.company.client_id, 'client_secret': self.company.client_secret,
        }, timeout=(5, 25))
        if not result.ok:
            raise EtaError('ETA authentication failed (HTTP %s).' % result.status_code,
                           result.status_code, retry_after_seconds(result))
        try:
            body = result.json()
        except ValueError as exc:
            raise EtaError('ETA authentication returned an unreadable response.') from exc
        if not isinstance(body, dict) or not isinstance(body.get('access_token'), str) or not body['access_token'].strip():
            raise EtaError('ETA authentication returned no access token.')
        try:
            lifetime = int(body.get('expires_in', 3600))
            if isinstance(body.get('expires_in'), bool) or lifetime <= 0:
                raise ValueError()
        except (TypeError, ValueError, OverflowError) as exc:
            raise EtaError('ETA authentication returned an invalid token lifetime.') from exc
        self.token = body['access_token']
        self.token_until = time.monotonic() + max(1, min(lifetime, 3600) - 120)
        _TOKENS[key] = (self.token, self.token_until)

    def request(self, method, path, **kwargs):
        deadline = getattr(self.company, 'eta_authority_retry_at', False)
        if isinstance(deadline, datetime) and deadline > datetime.utcnow():
            raise EtaError('ETA asked this company to wait before another request.', status=429,
                           retry_after=max(1, int(math.ceil((deadline - datetime.utcnow()).total_seconds()))),
                           retry_at=deadline)
        self._authorize()
        if method == 'GET':
            gap = 2.1 if path.endswith('/search') else 1.1
            # Each bounded callback creates a client. Its first GET can follow
            # the previous lock owner's last GET immediately, so pace it too.
            elapsed = time.monotonic() - self.last_get if self.last_get else 0
            time.sleep(max(0, gap - elapsed))
            self.last_get = time.monotonic()
        check_processing_window(self.company.env)
        response = self.session.request(method, self.api + path, headers={
            'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json',
            'Content-Type': 'application/json',
        }, timeout=(5, 25), **kwargs)
        if method == 'PUT' and path.endswith('/decline/rejection') and response.status_code == 200:
            # ETA returns an empty 200. Only a subsequent details read proves the outcome.
            return {}
        if not response.ok or 300 <= response.status_code < 400:
            try:
                body = response.json()
                error = body.get('error', body) if isinstance(body, dict) else None
                code = error.get('code') if isinstance(error, dict) else None
            except (ValueError, AttributeError):
                code = None
            retry = retry_after_seconds(response)
            if response.status_code == 401:
                _REJECTED_TOKENS.add(hashlib.sha256(self.token.encode()).hexdigest())
                self.token = None
                self.token_until = 0
                _TOKENS.clear()
            raise EtaError('ETA returned HTTP %s.' % response.status_code, response.status_code, retry, code=code)
        try:
            body = response.json()
        except ValueError as exc:
            raise EtaError('ETA returned an unreadable response.') from exc
        if not isinstance(body, dict):
            raise EtaError('ETA returned an unexpected response.')
        return body

    def close(self):
        self.session.close()
