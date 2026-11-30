from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if version:
        env = api.Environment(cr, SUPERUSER_ID, {})
        env['tradeline.eta.job']._reclassify_eta_verification_backlog()
