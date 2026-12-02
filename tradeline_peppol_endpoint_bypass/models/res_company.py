# -*- coding: utf-8 -*-
from odoo import models

# EAS schemes whose built-in Peppol endpoint format check should be skipped.
# 0235 = UAE Tax Identification Number (first 10 digits of the 15-digit TRN).
BYPASS_EAS = {"0235"}


class ResCompany(models.Model):
    _inherit = "res.company"


    def _check_peppol_endpoint_number(self, warning=False):
        # For the listed schemes, treat any entered endpoint as valid so the
        # @api.constrains in account_peppol stops raising the ValidationError.
        # Other schemes keep Odoo's standard validation.
        if self.peppol_eas in BYPASS_EAS:
            return True
        return super()._check_peppol_endpoint_number(warning=warning)
