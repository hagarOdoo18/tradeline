"""One administrator-initiated, receipt-only review of the December closing list."""
import hashlib
import json
import logging
import time
from datetime import datetime, timedelta
from decimal import Decimal

import psycopg2
import requests

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError

from .client import EtaError
from .processing_window import check_processing_window, EtaStopped
from .staff_workflow import StatusClient

_logger = logging.getLogger(__name__)
PREFIX = 'Existing Valid receipt differs from posted source:'
# Sorted company|invoice pairs from the audited worklist. No customer data.
SCOPE = 'c51545f8c6293c8f914d5dd941b0628923a67cd63b370f4cd56065f934bdd443'
HELD_SCOPE = '001d2eda6e38325558c41b2c1d395c08bb7a290e5950aceca348d520b364e4e7'
LINE_SCOPE = '76bf2506471524ddf1bb9ab0c68da6fe7c6fb50bff1b8cc769115ef90341cee5'
MODULE = 'tradeline_eta_reliability.'
UNPROVEN = 'One valid receipt. Identity, line or amount differences remain unproven.'


class ExistingReceiptReview(models.Model):
    _inherit = 'tradeline.eta.job'

    receipt_audit_state = fields.Selection([
        ('pending', 'Checking receipts'), ('linked', 'Verified and linked'),
        ('held', 'Needs review'), ('unavailable', 'Evidence unavailable')],
        string='Receipt review', readonly=True, copy=False, index='btree_not_null', groups='base.group_system')
    receipt_audit_note = fields.Char('Receipt evidence', readonly=True, copy=False, groups='base.group_system')
    receipt_audit_time = fields.Datetime('Reviewed', readonly=True, copy=False, groups='base.group_system')
    receipt_audit_due = fields.Datetime('Next lookup', readonly=True, copy=False, groups='base.group_system')
    receipt_audit_failures = fields.Integer(readonly=True, copy=False, groups='base.group_system')
    receipt_audit_prior = fields.Char('Prior receipt check', readonly=True, copy=False, groups='base.group_system')
    receipt_audit_baseline = fields.Text('Initial comparison', readonly=True, copy=False, groups='base.group_system')
    receipt_audit_uuids = fields.Char('Valid ETA UUIDs', readonly=True, copy=False, groups='base.group_system')
    receipt_audit_line_baseline = fields.Text('Prior UUID and comparison', readonly=True, copy=False, groups='base.group_system')

    def write(self, vals):
        if not self.env.su and any(k.startswith('receipt_audit_') for k in vals):
            raise AccessError(_('Only the receipt verification worker can change review evidence.'))
        return super().write(vals)

    def _receipt_scope(self):
        keys = sorted(j.company_id.name.strip() + '|' + j.move_id.name.strip() for j in self)
        return len(keys) == 426 and hashlib.sha256('\n'.join(keys).encode()).hexdigest() == SCOPE

    def action_receipt_review(self):
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only administrators can open the receipt review.'))
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Existing receipts — reconciliation only'),
                'res_model': self._name, 'views': [(self.env.ref(MODULE + 'eta_receipt_audit_list').id, 'list')],
                'domain': [('receipt_audit_state', '!=', False)],
                'context': {'create': False, 'group_by': 'receipt_audit_state'}}

    def action_start_receipt_review(self):
        action = self.action_receipt_review()
        self.env['res.users']._eta_check_workspace_access()
        if not self._immediate_dispatch_enabled():
            raise UserError(_('The enabled production database and processing window are required.'))
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741189, 1)')
        if not self.env.cr.fetchone()[0]:
            raise UserError(_('Another receipt review is starting.'))
        if self.sudo().search_count([('receipt_audit_state', '!=', False)]):
            return action
        jobs = self.search([('state', '=', 'blocked'), ('last_error', '=like', PREFIX + '%')])
        jobs.check_access('write')
        jobs.move_id.check_access('read')
        if not jobs._receipt_scope():
            raise UserError(_('The audited 426 company and invoice identifiers changed. No records were scheduled.'))
        jobs.sudo().write({'receipt_audit_state': 'pending', 'receipt_audit_due': fields.Datetime.now()})
        self.env.ref(MODULE + 'cron_receipt_verification').sudo()._trigger()
        return action

    def action_review_signed_addresses(self):
        """One supplementary lookup for address holds with locally archived evidence."""
        action = self.action_receipt_review()
        self.env['res.users']._eta_check_workspace_access()
        if not self._immediate_dispatch_enabled():
            raise UserError(_('The enabled production database and processing window are required.'))
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741189, 1)')
        if not self.env.cr.fetchone()[0]:
            raise UserError(_('Another receipt check is running.'))
        scope = self.search([('receipt_audit_state', '!=', False)])
        if not scope._receipt_scope():
            raise UserError(_('The original 426 invoices are required. No new lookup was scheduled.'))
        jobs = scope.filtered(lambda j: j.receipt_audit_state == 'held' and j.state == 'blocked'
            and j.receipt_audit_note == UNPROVEN and not j.receipt_audit_prior and not j.receipt_audit_baseline
            and j.move_id.move_type == 'out_invoice' and j.move_id.e_invoice_json
            and not j.move_id.l10n_eg_uuid and not j.move_id.l10n_eg_eta_json_doc_id
            and (not j.move_id.e_invoice_uuid or (j.move_id.e_invoice_status == 'Invalid'
                 and 'DS301' in (j.move_id.e_invoice_issue or '')))
            and (j.last_error or '').startswith(PREFIX)
            and all(p.strip().startswith(('receiver.address.', 'issuer.address.'))
                    and not p.strip().endswith(('.country', '.branchID'))
                    for p in j.last_error[len(PREFIX):].split('. Reconcile')[0].split(';')))
        if not jobs:
            return action
        jobs.check_access('write')
        jobs.move_id.check_access('read')
        due = fields.Datetime.now()
        for job in jobs.sudo():
            job.write({'receipt_audit_prior': '%s UTC | %s' % (job.receipt_audit_time, job.receipt_audit_note),
                       'receipt_audit_state': 'pending', 'receipt_audit_due': due})
        self.env.ref(MODULE + 'cron_receipt_verification').sudo()._trigger()
        return action

    def action_verify_held_receipts(self):
        """One recheck of the exact held subset. Leave earlier proven links alone."""
        action = self.action_receipt_review()
        self.env['res.users']._eta_check_workspace_access()
        if not self._immediate_dispatch_enabled():
            raise UserError(_('The enabled production database and processing window are required.'))
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741189, 1)')
        if not self.env.cr.fetchone()[0]:
            raise UserError(_('Another receipt check is running.'))
        scope = self.search([('receipt_audit_state', '!=', False)])
        if not scope._receipt_scope():
            raise UserError(_('The original 426 records are required.'))
        if any(j.receipt_audit_baseline for j in scope):
            return action
        jobs = scope.filtered(lambda j: j.receipt_audit_state == 'held' and j.state == 'blocked'
                              and (j.last_error or '').startswith(PREFIX))
        keys = sorted(j.company_id.name.strip() + '|' + j.move_id.name.strip() for j in jobs)
        if len(keys) != 424 or hashlib.sha256('\n'.join(keys).encode()).hexdigest() != HELD_SCOPE:
            raise UserError(_('The 424 original holds have changed. No new checks were started.'))
        jobs.check_access('write')
        jobs.move_id.check_access('read')
        now = fields.Datetime.now()
        for job in jobs.sudo():
            previous = json.dumps({'state': job.receipt_audit_state, 'evidence': job.receipt_audit_note,
                'time_utc': str(job.receipt_audit_time), 'failures': job.receipt_audit_failures,
                'previous': job.receipt_audit_prior}, ensure_ascii=False)
            note = job.receipt_audit_note or ''
            priority = (3 if note.startswith('An earlier transmission') else
                        2 if note.startswith('Valid receipts found:') else 1 if note == UNPROVEN else 0)
            job.write({'receipt_audit_baseline': previous, 'receipt_audit_state': 'pending',
                       'receipt_audit_note': False, 'receipt_audit_time': False, 'receipt_audit_failures': 0,
                       'receipt_audit_due': now - timedelta(seconds=priority)})
        self.env.ref(MODULE + 'cron_receipt_verification').sudo()._trigger()
        return action

    def action_verify_inclusive_lines(self):
        """One receipt-only pass for single-original, rejected duplicate sales."""
        action = self.action_receipt_review()
        self.env['res.users']._eta_check_workspace_access()
        if not self._immediate_dispatch_enabled():
            raise UserError(_('The enabled production database and processing window are required.'))
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(741189, 1)')
        if not self.env.cr.fetchone()[0]:
            raise UserError(_('Another receipt check is running.'))
        scope = self.search([('receipt_audit_state', '!=', False)])
        if not scope._receipt_scope():
            raise UserError(_('The original 426 records are required.'))
        if any(j.receipt_audit_line_baseline for j in scope):
            return action
        holds = scope.filtered(lambda j: j.receipt_audit_state == 'held' and j.state == 'blocked'
                               and j.receipt_audit_baseline and (j.last_error or '').startswith(PREFIX))
        keys = sorted('|'.join((j.company_id.name.strip(), j.move_id.name.strip(), str(j.move_id.id),
                                j.receipt_audit_uuids or '')) for j in holds)
        if len(keys) != 424 or hashlib.sha256('\n'.join(keys).encode()).hexdigest() != LINE_SCOPE:
            raise UserError(_('The original holds or their receipt identifiers changed. No checks were started.'))
        jobs = holds.filtered(lambda j: j._eligible_for_inclusive_lines())
        if not jobs:
            raise UserError(_('No eligible signed duplicate sales remain. No document was sent.'))
        jobs.check_access('write')
        jobs.move_id.check_access('read')
        due = fields.Datetime.now()
        for job in jobs.sudo():
            note = job.receipt_audit_note
            previous = json.dumps({'uuid': job.receipt_audit_uuids, 'evidence': note,
                                   'time_utc': str(job.receipt_audit_time), 'failures': job.receipt_audit_failures})
            priority = 2 if note.startswith('One valid receipt. Check invoice lines') else int('buyer' not in note)
            job.write({'receipt_audit_line_baseline': previous, 'receipt_audit_state': 'pending',
                       'receipt_audit_time': False, 'receipt_audit_note': False, 'receipt_audit_failures': 0,
                       'receipt_audit_due': due - timedelta(seconds=priority)})
        self.env.ref(MODULE + 'cron_receipt_verification').sudo()._trigger()
        return action

    def _eligible_for_inclusive_lines(self):
        self.ensure_one()
        move, note = self.move_id, self.receipt_audit_note or ''
        issue = move.e_invoice_issue or ''
        uuid = self.receipt_audit_uuids or ''
        if (move.state != 'posted' or move.move_type != 'out_invoice' or move.reversal_move_ids
                or move.eta_submission_pending or move.e_invoice_status != 'Invalid'
                or not move.e_invoice_json or not move.e_invoice_uuid or not move.invoice_origin
                or self.attempted_at or self.attempts or self.receipt_reconciliation_required
                or self.receipt_recheck_pending or self.historical_review or getattr(self, 'cancel_resend_approved', False)
                or len(uuid) != 26 or 'DS301' not in issue or uuid not in issue
                or 'buyer' in note.replace('buyer address', '')
                or not note.startswith(('One valid receipt. Check ', 'One valid receipt. ETA net / total '))):
            return False
        return True

    def _reconcile_verified_receipt(self, client):
        """Called only in a locked savepoint with a GET-only client. No fallback to dispatch."""
        self.ensure_one()
        move = self.move_id
        if (not isinstance(client, StatusClient) or client.company != self.company_id
                or self.state != 'blocked' or not (self.last_error or '').startswith(PREFIX)
                or move.state != 'posted' or move.move_type not in ('out_invoice', 'out_refund')
                or not move.invoice_date or self.receipt_reconciliation_required or self.receipt_recheck_pending
                or self.duplicate_retry_at or self.duplicate_payload_hash or self.historical_review
                or getattr(self, 'cancel_resend_approved', False)):
            return 'held', 'The source or delivery hold changed. Check it manually.'
        self._assert_eta_number_unique()
        before = self._historical_financial_fingerprint()
        if not self.historical_fingerprint or self.historical_fingerprint != before:
            return 'held', 'Original posted accounting fingerprint unavailable or changed.'
        proof = self._history_snapshot()
        if not proof or datetime.combine(move.invoice_date, datetime.min.time()) < proof['from']:
            return 'unavailable', 'Complete invoice history is unavailable.'
        receipts = self._history_candidates(client, proof)
        followup = bool(getattr(self, 'receipt_audit_baseline', False))
        if followup:
            # _history_candidates verifies the UUID, taxpayer and internal ID of
            # every GET. This evidence is distinct from accounting approval.
            ids = sorted(r['uuid'] for r in receipts if r.get('status') == 'Valid')
            self.write({'receipt_audit_uuids': ', '.join(ids) or False})
        if any(r.get('status') not in ('Valid', 'Invalid', 'Rejected', 'Cancelled') for r in receipts):
            return 'held', 'Pending or unrecognized receipt in the authority history.'
        valid = [r for r in receipts if r['status'] == 'Valid']
        if len(valid) != 1:
            return 'held', 'Valid receipts found: %s. Unique match required.' % len(valid)
        line_pass = getattr(self, 'receipt_audit_line_baseline', False)
        if line_pass and (not followup or valid[0]['uuid'] != json.loads(line_pass)['uuid']):
            return 'held', 'Valid receipt changed since the previous review. Reconcile the receipt history.'
        raw = valid[0]
        uuid = raw['uuid']
        known = {u for u in (move.e_invoice_uuid, move.l10n_eg_uuid) if u}
        if not uuid or raw['internalId'] != move.name or not known.issubset({r['uuid'] for r in receipts}):
            return 'held', 'Recorded and authoritative receipt identifiers could not be reconciled.'
        if any(r['status'] in ('Rejected', 'Cancelled') and r['uuid'] in known for r in receipts):
            return 'held', 'Review the recorded cancellation or rejection and its replacement.'
        if (self.attempted_at or self.attempts) and not self.safe_to_retry and not any(
                r.get('submissionUUID') and r['submissionUUID'] == self.submission_uuid for r in receipts):
            return 'held', 'An earlier transmission could not be attributed to a receipt.'
        if self.env['account.move'].sudo().search_count([('id', '!=', move.id), '|',
                ('e_invoice_uuid', '=', uuid), ('l10n_eg_uuid', '=', uuid)]):
            return 'held', 'Another Odoo document already uses the valid UUID.'
        current = self._historical_source()
        document = raw['document']
        if isinstance(document, str):
            document = json.loads(document)
        self._assert_eta_document_issuer(document)
        self._assert_eta_document_issuer(current)
        net, total = move._eta_posted_amounts()
        line_match = False
        if line_pass:
            gaps = []
            line_match = self._receipt_line_proof(raw, document, current, receipts, gaps)
            if not line_match:
                return 'held', ' '.join(gaps + [json.loads(line_pass)['evidence']])
        for doc in (document, current):
            if (doc.get('documentType') != ('I' if move.move_type == 'out_invoice' else 'C')
                    or not doc.get('invoiceLines')
                    or any(abs(Decimal(str(doc[key])) - Decimal(str(amount))) >= Decimal('0.005')
                        for key, amount in (('netAmount', net), ('totalAmount', total))
                        if not (line_match and doc is document and key == 'netAmount'))):
                if followup:
                    if doc.get('documentType') != ('I' if move.move_type == 'out_invoice' else 'C'):
                        return 'held', 'One valid receipt. Document type conflicts with the posted move.'
                    if not doc.get('invoiceLines'):
                        return 'held', 'One valid receipt. Missing invoice lines.'
                    origin = 'ETA' if doc is document else 'Odoo preview'
                    return 'held', ('One valid receipt. %s net / total %s / %s vs posted %s / %s EGP.'
                                    % (origin, doc['netAmount'], doc['totalAmount'], net, total))
                return 'held', 'Document type or amounts do not match the posted invoice.'
        match = line_match or self._verified_existing_match(raw, current, receipts)
        if not match and followup and len(receipts) == 1:
            # Alternative proofs never supersede conflicting attempts or receipts.
            if self._receipt_product_proof(raw, current) and self._receipt_stock_archive_consistent(raw, document):
                match = 'Verified inventory identifiers on posted lines'
            else:
                confirmation = self._corroborate_receiver(client, raw, current)
                if confirmation:
                    # Keep the independently verifiable reference and fingerprint.
                    # Do not copy the partner's other invoice into this one.
                    proof['verified_receiver_evidence'] = {
                        'uuid': confirmation['uuid'], 'internal_id': confirmation['internalId'],
                        'document_sha256': hashlib.sha256(json.dumps(
                            confirmation['document'], sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
                    }
                    match = 'Buyer corroborated by independent Valid invoice'
        if not match:
            if followup:
                return 'held', self._receipt_difference_reason(document, current)
            return 'held', UNPROVEN
        signature = next((s.get('value') for s in document.get('signatures', [])
                          if s.get('signatureType') == 'I'), None)
        if not signature:
            return 'held', 'Signed issuer document missing.'
        self._historical_archive(proof, receipts, 'Link only: ' + str(match), current_source=current)
        payload = json.dumps({'documents': [document]}, ensure_ascii=False, separators=(',', ':'))
        # Preserve the old attachment through the archive. Only the ordinary
        # authority applicator can set the approved state or install a new one.
        move.write({'e_invoice_uuid': False, 'e_invoice_long_id': False, 'e_invoice_date': False,
                    'l10n_eg_eta_json_doc_id': False, 'e_invoice_issue': False, 'e_invoice_json': repr(document),
                    'e_invoice_canonical': False, 'static_signature': signature, 'invoice_signed': True})
        self.write({'payload': payload, 'payload_hash': hashlib.sha256(payload.encode()).hexdigest(),
                    'submission_uuid': False, 'historical_reviewed_at': fields.Datetime.now(),
                    'historical_submission_verified': False})
        self._apply_remote(raw)
        if (self.state != 'valid' or move.e_invoice_uuid != uuid or move.e_invoice_status != 'Valid'
                or self._historical_financial_fingerprint() != before):
            raise UserError(_('Receipt verification failed after linking. Rolled back.'))
        return 'linked', '%s · %s' % (uuid, match)

    @api.model
    def _cron_receipt_review(self):
        """Separate cursor boundary per job, short resumable batches, no sender."""
        jobs = self.sudo().with_context(eta_queue_cron=True)
        cr = jobs.env.cr
        if not jobs.search_count([('receipt_audit_state', '=', 'pending')]):
            return
        if not jobs._immediate_dispatch_enabled():
            return
        scope = jobs.search([('receipt_audit_state', '!=', False)])
        if not scope._receipt_scope():
            _logger.error('Receipt review paused: enrolled invoices changed')
            return
        deadline = time.monotonic() + 42
        done = 0
        clients = {}
        try:
            while time.monotonic() < deadline and jobs._immediate_dispatch_enabled():
                # Do not compete with another reviewer or the ordinary workers.
                cr.execute('SELECT pg_try_advisory_xact_lock(741189, 1)')
                if not cr.fetchone()[0]:
                    break
                job = jobs.search([('receipt_audit_state', '=', 'pending'),
                    ('receipt_audit_due', '<=', fields.Datetime.now())],
                    order='receipt_audit_due, id desc', limit=1)
                if not job:
                    break
                job = job.with_company(job.company_id)
                company = job.company_id
                cr.execute('SELECT pg_try_advisory_xact_lock(741180, %s)', [job.id])
                if not cr.fetchone()[0]:
                    break
                wait = max(filter(None, (fields.Datetime.now(), company.eta_authority_retry_at,
                                         job.authority_retry_at)))
                if wait > fields.Datetime.now():
                    job.receipt_audit_due = wait
                    cr.commit()
                    continue
                if company.id not in clients:
                    clients[company.id] = StatusClient(company)
                client = clients[company.id]
                client.company = company
                try:
                    with cr.savepoint():
                        cr.execute('SELECT id FROM account_move WHERE id=%s FOR UPDATE NOWAIT', [job.move_id.id])
                        state, note = job._reconcile_verified_receipt(client)
                        check_processing_window(job.env, drain_seconds=0)
                except UserError as exc:
                    state, note = 'held', str(exc)[:230]
                except (EtaError, requests.RequestException) as exc:
                    attempts = job.receipt_audit_failures + 1
                    code = getattr(exc, 'status', 0)
                    due = getattr(exc, 'retry_at', None) or fields.Datetime.now() + timedelta(
                        seconds=max(1, getattr(exc, 'retry_after', 60) or 60))
                    if code == 429:
                        company.eta_authority_retry_at = max(due, company.eta_authority_retry_at or due)
                    note = 'Receipt lookup incomplete (%s). No document sent.' % (code or type(exc).__name__)
                    state = 'unavailable' if attempts >= 3 else 'pending'
                    job.write({'receipt_audit_due': due, 'receipt_audit_failures': attempts})
                except (ValueError, KeyError, TypeError, ArithmeticError, AttributeError) as exc:
                    _logger.warning('Incomplete receipt data on job %s (%s)', job.id, type(exc).__name__)
                    state, note = 'unavailable', 'Could not verify the source or receipt format.'
                values = {'receipt_audit_state': state, 'receipt_audit_note': note,
                          'receipt_audit_time': fields.Datetime.now()}
                if state != 'pending':
                    values['receipt_audit_due'] = False
                job.write(values)
                cr.commit()
                done += 1
                if state == 'pending':
                    break
        except (EtaStopped, psycopg2.errors.LockNotAvailable, psycopg2.errors.SerializationFailure,
                psycopg2.errors.DeadlockDetected):
            cr.rollback()
            return
        finally:
            for client in clients.values():
                client.close()
        if done and self.env.context.get('ir_cron_progress_id'):
            self.env['ir.cron']._notify_progress(done=done, remaining=jobs.search_count([
                ('receipt_audit_state', '=', 'pending'), ('receipt_audit_due', '<=', fields.Datetime.now())]))
