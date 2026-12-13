/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { dimensions, prepare, rank } from "./rankings";

const defaults = () => ({
    dimension: "industry", metric: "net", pins: {}, source: "", query: "",
    origin: "confirmed", flag: "", segment: "",
});

class Business extends Component {
    static template = "tradeline_business.Business";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.today = luxon.DateTime.local().toISODate();
        this.tabs = Object.entries(dimensions);
        this.metrics = {net: "Net sales", breadth: "Industries reached", accounts: "Accounts",
            count: "Invoices", units: "Net quantity", credits: "Credits", last: "Latest purchase"};
        this.s = useState({start: "2025-01-01", end: this.today, busy: false, f: defaults(),
            page: 0, expanded: "", help: false, revision: 0});
        onWillStart(() => this.refresh());
    }

    async refresh() {
        const s = this.s;
        if (s.busy) return;
        s.busy = true;
        try {
            const dates = [s.start, s.end];
            const data = await this.orm.call("tradeline.business.dashboard", "report", dates);
            this.profiles = prepare(data);
            this.data = data;
            this.dates = dates;
            this.format = new Intl.NumberFormat("en-US", {maximumFractionDigits: data.digits});
            s.revision++;
            this.reset();
        } finally {
            s.busy = false;
        }
    }

    get report() {
        const signature = JSON.stringify([this.s.revision, this.s.f]);
        if (signature !== this.signature) {
            this.cached = rank(this.data, this.profiles, this.s.f);
            this.signature = signature;
        }
        return this.cached;
    }

    get pins() {
        return Object.entries(this.s.f.pins).map(([key, value]) => ({
            key, label: key === "company" ? this.data.customers[value].name : value,
        }));
    }

    reset() {
        this.s.f = defaults();
        this.changed();
    }

    changed() {
        this.s.page = 0;
        this.s.expanded = "";
    }

    tab(key) {
        this.s.f.dimension = key;
        this.s.f.metric = key === "rep" ? "breadth" : key === "invoice" ? "last" : "net";
        this.changed();
    }

    drill(row, next) {
        const dim = this.s.f.dimension;
        if (dim === "invoice") return this.open(row.doc);
        this.s.f.pins[dim] = row.key;
        this.tab(next || (["family", "category", "company"].includes(dim) ? "product" :
            dim === "product" ? "invoice" : dim === "rep" ? "industry" : "family"));
    }

    audit(flag) {
        this.s.f.flag = this.s.f.flag === flag ? "" : flag;
        this.tab("company");
    }

    open(doc) {
        return this.action.doAction({type: "ir.actions.act_window", name: doc.number,
            res_model: doc.source === "Odoo" ? "account.move" : "legacy.invoice",
            res_id: doc.id, views: [[false, "form"]]});
    }

    contact(c) {
        return this.action.doAction({type: "ir.actions.act_window", name: c.name,
            res_model: "res.partner", res_id: c.partner, views: [[false, "form"]]});
    }

    companySource(c) {
        if (c.company) return c.archived ? "Odoo + archive" : "Odoo company";
        if (c.archived) return "Archive company";
        return c.saved ? "Individual with industry" : "Name only";
    }

    money(n) {
        return this.format.format(n);
    }

    exportRows() {
        const dim = this.s.f.dimension;
        const records = [["Rank", dimensions[dim], "Net " + this.data.currency, "Invoices",
            "Credits", "Net quantity", "Accounts", "Industries", "Leading family", "Latest purchase",
            "Company flag", "Odoo industry", "Name suggests", "Status", "Customer ID",
            "Invoice source", "Invoice ID", "Leading rep by net sales", "Start", "End"]];
        for (const r of this.report.rows) {
            const c = ["company", "invoice"].includes(dim) ? r.customer : null;
            const doc = dim === "invoice" ? r.doc : null;
            records.push([r.rank, r.label, r.net, r.count, r.credits, r.units, r.accounts, r.breadth,
                r.top, r.last, c && this.companySource(c), c?.saved, c?.hints, c?.status,
                c && r.doc.customer, doc?.source, doc?.id, doc?.keys.rep || r.leadingRep, ...this.dates]);
        }
        const cell = v => {
            const text = String(v ?? "");
            const guard = typeof v === "string" && /^\s*[=+@-]/.test(text) ? "'" : "";
            return '"' + guard + text.replaceAll('"', '""') + '"';
        };
        const csv = records.map(row => row.map(cell).join(",")).join("\r\n");
        const a = document.createElement("a");
        a.href = URL.createObjectURL(new Blob(["\uFEFF", csv], {type: "text/csv;charset=utf-8"}));
        a.download = "Tradeline-" + dim + "-" + this.dates.join("-") + ".csv";
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }
}
registry.category("actions").add("tradeline_business.dashboard", Business);
