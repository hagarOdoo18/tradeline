from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    # Presentation only. Do not reset jobs, deadlines, requests or receipts.
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['tradeline.eta.job']._refresh_review_staff_labels()
