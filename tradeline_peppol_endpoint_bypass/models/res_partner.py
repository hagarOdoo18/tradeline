# -*- coding: utf-8 -*-
from odoo import models

# UAE Peppol scheme (Tax Identification Number = first 10 digits of the
# 15-digit TRN). Bypass is limited to this scheme so every other country keeps
# Odoo's standard Peppol validation.
UAE_EAS = "0235"


class ResPartner(models.Model):
    _inherit = "res.partner"

    def _build_error_peppol_endpoint(self, eas, endpoint):
        # Portal form (account_peppol/controllers/portal.py): any truthy return
        # becomes the endpoint-format error shown to the user. Suppress it for
        # the UAE scheme; defer to standard behaviour for all others.
        if eas == UAE_EAS:
            return False
        return super()._build_error_peppol_endpoint(eas, endpoint)

    def _get_peppol_verification_state(self, peppol_endpoint, peppol_eas, invoice_edi_format):
        # The portal also blocks when this is not 'valid'. Treat a filled UAE
        # endpoint as valid so the form submits; other schemes keep the real
        # network verification.
        if peppol_eas == UAE_EAS and peppol_endpoint:
            return "valid"
        return super()._get_peppol_verification_state(
            peppol_endpoint, peppol_eas, invoice_edi_format)
