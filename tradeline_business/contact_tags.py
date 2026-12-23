"""Preview and append existing tags to commercial billing contacts."""
import json
import secrets

from odoo import Command, api, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.misc import hmac

from .industry import supplier_tag, tag_industry


class ContactTags(models.AbstractModel):
    _inherit = "tradeline.business.dashboard"

    def _tag_option(self, tag, rules):
        path, supplier = [], False
        parent = tag
        while parent:
            if not parent.active:
                raise ValidationError(_("An Odoo tag is archived. Reopen Tag Manager."))
            path.append(parent.name)
            supplier |= supplier_tag(parent.name)
            parent = parent.parent_id
        return dict(id=tag.id, name=tag.name, path=" / ".join(reversed(path)),
                    industry=rules.resolve(tag.name) or "", supplier=supplier)

    @api.model
    def contact_tag_options(self):
        self._check_reviewer()
        rules = self._industries()
        tags = self.env["res.partner.category"].with_context(lang="en_US", active_test=True).search([], order="name,id")
        options = []
        for tag in tags:
            parent = tag.parent_id
            while parent and parent.active:
                parent = parent.parent_id
            if not parent:
                options.append(self._tag_option(tag, rules))
        return dict(company=self.env.company.id, revision=rules.revision, tags=options)

    def _contact_tag_plan(self, draft, lock=False):
        self._check_reviewer()
        rules = self._industries()
        if draft["company"] != self.env.company.id or draft["revision"] != rules.revision:
            raise ValidationError(_("Company or industry rules changed. Refresh before editing."))
        contacts, ids = draft["contacts"], draft["tags"]
        if not (1 <= len(contacts) <= 100 and 1 <= len(ids) <= 20):
            raise ValidationError(_("Choose 1–100 contacts and 1–20 tags."))
        expected = {row["id"]: row for row in contacts}
        if (any(type(n) is not int or n < 1 for n in [*expected, *ids])
                or len(expected) != len(contacts) or len(set(ids)) != len(ids)):
            raise ValidationError(_("Choose each record only once."))
        partners = self.env["res.partner"].with_context(lang="en_US", active_test=True).browse(sorted(expected)).exists()
        categories = self.env["res.partner.category"].with_context(lang="en_US", active_test=True).browse(sorted(ids)).exists()
        if len(partners) != len(expected) or len(categories) != len(ids):
            raise ValidationError(_("A contact or tag no longer exists. Refresh the dashboard."))
        partners.check_access("read")
        partners.check_access("write")
        categories.check_access("read")
        if lock:
            self.env.cr.execute("SELECT id FROM res_partner WHERE id IN %s ORDER BY id FOR UPDATE",
                                [tuple(partners.ids)])
        options = [self._tag_option(tag, rules) for tag in categories]
        rows = []
        for partner in partners:
            if not partner.active or partner.commercial_partner_id != partner:
                raise ValidationError(_("Select an active commercial contact."))
            if partner.company_id and partner.company_id != self.env.company:
                raise AccessError(_("This contact belongs to another company."))
            before = self._tag_snapshot(partner)
            old = expected[partner.id]
            if old["name"] != partner.name or old["snapshot"] != before:
                raise ValidationError(_("%s changed. Refresh the dashboard before continuing.", partner.name))
            existing = {tid for tid, name in before}
            add = [o for o in options if o["id"] not in existing]
            names = [name for tid, name in before]
            after = tag_industry(names + [o["name"] for o in add], rules.resolve)
            rows.append(dict(id=partner.id, name=partner.name, before=names, add=add,
                             shared=not partner.company_id, industry=after,
                             supplier=any(o["supplier"] for o in add),
                             conflict=bool(add and " | " in after)))
        payload = json.dumps([self._report_scope(), draft, rows], sort_keys=True)
        token = hmac(self.env(su=True), "tradeline.contact.tags", payload)
        return partners, dict(rows=rows, token=token)

    @api.model
    def preview_contact_tags(self, draft):
        return self._contact_tag_plan(draft)[1]

    @api.model
    def apply_contact_tags(self, draft, token, confirmed=False):
        partners, plan = self._contact_tag_plan(draft, lock=True)
        if not token or not secrets.compare_digest(token, plan["token"]):
            raise ValidationError(_("The selection changed. Preview it again."))
        if any(r["supplier"] or r["conflict"] for r in plan["rows"]) and confirmed is not True:
            raise ValidationError(_("Confirm the supplier or industry warnings before saving."))
        audit = []
        for partner, row in zip(partners, plan["rows"]):
            if not row["add"]:
                continue
            partner.write({"category_id": [Command.link(o["id"]) for o in row["add"]]})
            audit.append(dict(company_id=self.env.company.id, partner_id=partner.id, reviewer_id=self.env.uid,
                              customer_name=partner.name, previous=" | ".join(row["before"]),
                              chosen="Added: " + " | ".join(o["path"] for o in row["add"]), tags_only=True))
        if audit:
            self.env["tradeline.business.review"].sudo().create(audit)
        return len(audit)
