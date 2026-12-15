"""Correct the installed branch rule without reloading unrelated branch views."""
import ast

from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    # Existing noupdate jobs need the same authorization as new installations.
    job = env.ref("tradeline_business.cron_business_snapshot")
    if not job.groups_id:
        job.write({"groups_id": [(4, env.ref("base.group_system").id)]})
    rule = env.ref("branch.res_branch_user_rule", raise_if_not_found=False)
    if not rule:
        return
    expected = "[('id','=',user.branch_ids.ids),('company_id','in',company_ids)]"
    corrected = expected.replace("'='", "'in'")
    actual = ast.dump(ast.parse(rule.domain_force.strip(), mode="eval"))
    if rule.model_id.model != "res.branch" or actual not in {
        ast.dump(ast.parse(domain, mode="eval")) for domain in (expected, corrected)
    }:
        raise ValueError("Unexpected branch access rule. Review before changing its domain.")
    if actual == ast.dump(ast.parse(expected, mode="eval")):
        rule.write({"domain_force": corrected})
