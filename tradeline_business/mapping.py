"""Company-specific dashboard mappings. Contact categories remain untouched."""
import hashlib
import json

from odoo import api, models, _
from odoo.exceptions import ValidationError

from .industry import CANONICAL, SECTORS, normalize, supplier_tag, tag_sector


class Industries:
    def __init__(self, settings):
        self.settings = settings
        self.names = {key: key for key in SECTORS}
        self.names.update(settings["names"])
        self.revision = settings["revision"]

    def owner(self, name):
        return self.settings["tags"].get(normalize(name), tag_sector(name)) or ""

    def resolve(self, name):
        return self.names.get(self.owner(name))

    def key(self, label):
        return next(k for k, v in self.names.items() if v == label)


class IndustryManager(models.AbstractModel):
    _inherit = "tradeline.business.dashboard"

    def _mapping_key(self):
        return "tradeline_business.industries.%s" % self.env.company.id

    def _industries(self):
        # Read the current transaction's value, including on a concurrent save retry.
        raw = self.env["ir.config_parameter"].sudo().search([("key", "=", self._mapping_key())], limit=1).value
        return Industries(json.loads(raw) if raw else dict(names={}, tags={}, revision=0))

    def _catalog(self, rules):
        labels, protected = {}, set()
        for tag in self.env["res.partner.category"].with_context(lang="en_US", active_test=True).search([], order="name,id"):
            key = normalize(tag.name)
            parent = tag
            while parent and parent.active:
                if supplier_tag(parent.name):
                    protected.add(key)
                    break
                parent = parent.parent_id
            if key:
                labels.setdefault(key, tag.name)
        return [dict(key=k, label=v, owner=rules.owner(v)) for k, v in labels.items() if k not in protected]

    @api.model
    def industry_manager(self):
        self._check_reviewer()
        rules = self._industries()
        return dict(revision=rules.revision, company=self.env.company.id,
                    industries=sorted([dict(key=k, label=v) for k, v in rules.names.items()],
                                      key=lambda x: x["label"].casefold()),
                    tags=self._catalog(rules))

    def _draft_industry(self, draft):
        rules = self._industries()
        if draft["revision"] != rules.revision or draft["company"] != self.env.company.id:
            raise ValidationError(_("Industries changed. Refresh the dashboard and try again."))
        key = draft["key"]
        label = " ".join(draft["label"].split())
        name = normalize(label)
        if (not name or len(label) > 80 or "|" in label or name == normalize("Unclassified")
                or (key and key not in rules.names) or supplier_tag(label)):
            raise ValidationError(_("Enter a valid industry name of up to 80 characters. Supplier labels are reserved."))
        if (any(k != key and name in (normalize(k), normalize(v)) for k, v in rules.names.items())
                or (name in CANONICAL and CANONICAL[name] != key)):
            raise ValidationError(_("This industry name or alias is already in use."))
        selected = set(draft["selected"])
        catalog = self._catalog(rules)
        if selected - {row["key"] for row in catalog}:
            raise ValidationError(_("Contact tags changed. Reopen the manager."))
        settings = rules.settings
        moves = []
        target = key or label
        for row in catalog:
            owner = row["owner"]
            after = target if row["key"] in selected else ("" if owner == target else owner)
            if after != owner:
                settings["tags"][row["key"]] = after
                moves.append(dict(label=row["label"], before=rules.names.get(owner), after=label if after else None))
        if not moves and rules.names.get(key) == label:
            raise ValidationError(_("Change the name or select different tags first."))
        settings["names"][target] = label
        settings["revision"] += 1
        token = hashlib.sha256(json.dumps([self.env.company.id, settings, catalog], sort_keys=True).encode()).hexdigest()
        return Industries(settings), moves, token

    @api.model
    def preview_industry(self, draft, start, end):
        self._check_reviewer()
        rules, moves, token = self._draft_industry(draft)
        report = self._build_report(start, end, rules)
        if report["incomplete"]:
            raise ValidationError(_("Incomplete invoice data. Choose a complete reporting period."))
        customers = report["customers"]
        impact = {k: dict(name=c["name"], industry=c["industry"], saved=c["saved"], net=0, units=0)
                  for k, c in customers.items()}
        for doc in report["docs"]:
            row = impact[doc["customer"]]
            for item in doc["items"]:
                row["net"] += item["net"]
                row["units"] += item["qty"]
        return dict(token=token, moves=moves, customers=impact)

    @api.model
    def save_industry(self, draft, token):
        self._check_reviewer()
        rules, moves, expected = self._draft_industry(draft)
        if token != expected:
            raise ValidationError(_("Please preview these changes again before saving."))
        self.env["ir.config_parameter"].sudo().set_param(self._mapping_key(), json.dumps(rules.settings))
        return rules.revision
