"""Wake the existing ETA worker when an invoice correction is committed."""
import logging
from functools import partial

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

MOVE_SOURCE_FIELDS = {'name', 'invoice_date', 'date', 'journal_id', 'partner_id',
                      'partner_shipping_id', 'currency_id', 'fiscal_position_id',
                      'invoice_line_ids', 'line_ids', 'e_invoice_credit_src'}
LINE_SOURCE_FIELDS = {'name', 'product_id', 'product_uom_id', 'quantity', 'price_unit',
                      'discount', 'tax_ids'}
PARTNER_SOURCE_FIELDS = {'name', 'parent_id', 'company_type', 'is_company', 'vat', 'country_id',
                         'state_id', 'city', 'street', 'street2', 'zip', 'floor', 'room',
                         'landmark', 'additional_info', 'mobile_type'}
PRODUCT_SOURCE_FIELDS = {'name', 'barcode', 'default_code', 'code_type', 'e_invoicing_code',
                         'eta_catalogue_product_id', 'hs_code', 'uom_id'}


def dispatch_correction_after_commit(registry, uid, source_edit):
    try:
        with registry.cursor() as cr:
            env = api.Environment(cr, uid, {'eta_queue_cron': True})
            Job = env['tradeline.eta.job'].sudo()
            if not Job._immediate_dispatch_enabled():
                return
            if env['ir.config_parameter'].sudo().get_param(
                    'tradeline_eta_reliability.historical_recovery_database') != cr.dbname:
                return
            jobs = Job._requeue_changed_historical(source_edit=source_edit)
            if not jobs:
                return
            now = fields.Datetime.now()
            due_at = min(max(filter(None, (now, job.next_attempt, job.authority_retry_at,
                                          job.company_id.eta_authority_retry_at)))
                         for job in jobs)
            env.ref('tradeline_eta_reliability.cron_eta_queue').sudo()._trigger(at=due_at)
            # Make the change durable before the ordinary isolated job worker
            # inspects it. No ETA request runs in the invoice save transaction.
            cr.commit()
            jobs._dispatch_immediately(correction=True)
    except Exception as exc:
        _logger.warning('ETA correction dispatch deferred (%s); scheduled recovery remains active',
                        type(exc).__name__)


class EtaCorrectionDispatch(models.Model):
    _inherit = 'tradeline.eta.job'

    @api.model
    def _schedule_source_correction(self, source):
        if source and not self.env.context.get('eta_queue_cron'):
            edit = (source._name, source.ids, self.env.cr.now())
            self.env.cr.postcommit.add(partial(dispatch_correction_after_commit,
                                              self.env.registry, self.env.uid, edit))


class EtaCorrectionMove(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        posted = super()._post(soft=soft)
        corrections = posted.filtered(lambda move: any(
            job.state in ('blocked', 'invalid', 'review', 'unknown') for job in move.sudo().eta_job_ids))
        self.env['tradeline.eta.job']._schedule_source_correction(corrections)
        return posted

    def write(self, vals):
        result = super().write(vals)
        if MOVE_SOURCE_FIELDS.intersection(vals):
            self.env['tradeline.eta.job']._schedule_source_correction(self.filtered(
                lambda move: move.state == 'posted' and move.move_type in ('out_invoice', 'out_refund')))
        return result


class EtaCorrectionLine(models.Model):
    _inherit = 'account.move.line'

    def write(self, vals):
        result = super().write(vals)
        if LINE_SOURCE_FIELDS.intersection(vals):
            self.env['tradeline.eta.job']._schedule_source_correction(self.filtered(
                lambda line: line.display_type == 'product' and line.move_id.state == 'posted'
                and line.move_id.move_type in ('out_invoice', 'out_refund')))
        return result


class EtaCorrectionPartner(models.Model):
    _inherit = 'res.partner'

    def write(self, vals):
        result = super().write(vals)
        if PARTNER_SOURCE_FIELDS.intersection(vals):
            self.env['tradeline.eta.job']._schedule_source_correction(self)
        return result


class EtaCorrectionProduct(models.Model):
    _inherit = 'product.product'

    def write(self, vals):
        result = super().write(vals)
        if PRODUCT_SOURCE_FIELDS.intersection(vals):
            self.env['tradeline.eta.job']._schedule_source_correction(self)
        return result


class EtaCorrectionTemplate(models.Model):
    _inherit = 'product.template'

    def write(self, vals):
        result = super().write(vals)
        if PRODUCT_SOURCE_FIELDS.intersection(vals):
            self.env['tradeline.eta.job']._schedule_source_correction(self)
        return result
