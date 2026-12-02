"""Repoint the foreign->local remediation cron from tradeline.eta.job to
account.move.

The cron record lives in a noupdate block, so a normal upgrade will not change
its model_id; its callable (`_cron_retry_foreign_as_local`) moved to
account.move, so the stale record raises AttributeError when it fires. Repoint
it in place here, which keeps whatever active flag / next-run the admin set.
"""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    cron = env.ref(
        'tradeline_eta_reliability.cron_eta_foreign_to_local',
        raise_if_not_found=False)
    if not cron:
        return
    move_model = env['ir.model'].search([('model', '=', 'account.move')], limit=1)
    if move_model and cron.model_id != move_model:
        cron.write({'model_id': move_model.id})
