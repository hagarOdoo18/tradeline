/** @odoo-module **/
import { Component, onWillStart, useState, useRef } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { download } from "@web/core/network/download";
import { visuals, groups, opportunity } from "./insights";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { dimensions, prepare, rank } from "./rankings";

const defaults = () => ({
    dimension: "industry", metric: "net", pins: {}, source: "", query: "",
    origin: "confirmed", flag: "", segment: "", differences: false,
});

class Business extends Component {
    static template = "tradeline_business.Business";
    static props = ["*"];

    setup() {
        this.board = useRef("board");
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notify = useService("notification");
        this.today = luxon.DateTime.local().toISODate();
        this.groups = groups;
        this.opportunity = opportunity;
        this.compact = new Intl.NumberFormat("en", {notation:"compact", maximumFractionDigits:1});
        this.tabs = Object.entries(dimensions);
        this.metrics = {net: "Net sales", breadth: "Industries reached", accounts: "Accounts",
            count: "Invoices", units: "Net quantity", credits: "Credits", last: "Latest purchase"};
        this.s = useState({start: "2025-01-01", end: this.today, busy: false, f: defaults(),
            editor: "", choices: [], selection: "", saving: false,
            charts: true, filters: false, exporting: false, page: 0, expanded: "", help: false, revision: 0});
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
            this.changed();
        } finally {
            s.busy = false;
        }
    }

    get report() {
        const signature = JSON.stringify([this.s.revision, this.s.f]);
        if (signature !== this.signature) {
            this.cached = rank(this.data, this.profiles, this.s.f);
            this.chart = visuals(this.cached, this.dates, this.data.digits, this.s.f.source);
            this.signature = signature;
        }
        return this.cached;
    }

    get peak() {
        return this.chart.months.reduce((a,b) => !a || b.value > a.value ? b : a, null);
    }

    get segmentLabel() {
        const key = this.s.f.segment;
        return groups.find(g => g[0] === key)?.[1] ||
            ({phone:"All iPhone buyers", mac:"iPhone without Mac", repeat:"Repeat iPhone buyers without Mac"})[key];
    }

    get pins() {
        return Object.entries(this.s.f.pins).map(([key, value]) => ({
            key, label: key === "company" ? this.data.customers[value].name : value,
        }));
    }

    reset() {
        this.s.f = defaults();
        this.s.charts = true;
        this.s.filters = false;
        this.changed();
    }

    changed() {
        this.s.editor = "";
        this.s.page = 0;
        this.s.expanded = "";
    }

    selectGroup(key) {
        const f = this.s.f;
        f.segment = f.segment === key ? "" : key;
        this.tab("company");
        if (["mixed", "only", "mac", "repeat", "phone"].includes(f.segment)) f.metric = "phones";
    }

    pickSlice(event) {
        const box = event.currentTarget.getBoundingClientRect();
        const dx = event.clientX - box.left - box.width / 2;
        const dy = event.clientY - box.top - box.height / 2;
        const angle = (Math.atan2(dx, -dy) / (2 * Math.PI) + 1) % 1;
        let end = 0;
        for (const slice of this.chart.slices) {
            end += slice.percent;
            if (angle * 100 < end) {
                return slice.other ? this.tab("family") : this.focus("family", slice.key);
            }
        }
    }

    focus(key, value) {
        if (value) this.s.f.pins[key] = value;
        this.tab(key === "industry" ? "family" : key === "month" ? "invoice" : "company");
    }

    tab(key) {
        this.s.charts = false;
        requestAnimationFrame(() => {
            const el = this.board.el;
            if (el && window.innerWidth < 900) el.scrollIntoView({block:"start"});
            const table = el?.querySelector(".scroll");
            if (table) table.scrollTo(0, 0);
        });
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

    expand(row) {
        const s = this.s;
        s.editor = "";
        s.expanded = s.expanded === row.key ? "" : row.key;
    }

    warning(c) {
        if (c.status === "Check industry") return "Industry conflict";
        if (c.candidate) return "Check company type";
        return ({Unknown:"Missing industry", Suggested:"Name suggestion", Ambiguous:"Ambiguous name"})[c.status] || c.status;
    }

    async editIndustry(row) {
        const s = this.s;
        const c = row.customer;
        const options = await this.orm.call("tradeline.business.dashboard", "review_choices", [c.partner]);
        if (s.expanded !== row.key) return;
        s.choices = options;
        s.selection = c.industryId ? String(c.industryId) : "";
        s.editor = row.key;
    }

    confirmIndustry(row) {
        const s = this.s;
        const c = row.customer;
        const selected = s.choices.find(choice => choice.id === Number(s.selection));
        if (!selected || s.saving) return;
        const same = selected.id === c.industryId;
        this.dialog.add(ConfirmationDialog, {
            title: same ? "Verify saved industry?" : "Update customer industry?",
            body: same ? "Confirm " + selected.name + " for " + c.name + " and log your review." :
                "Change " + c.name + " from " + (c.saved || "no industry") + " to " + selected.name +
                " on the shared Odoo customer record? This changes historical dashboard groupings. Invoices stay unchanged.",
            confirmLabel: same ? "Verify industry" : "Save industry",
            confirm: async () => {
                s.saving = true;
                try {
                    const update = await this.orm.call("tradeline.business.dashboard", "review_industry",
                        [c.partner, selected.id, c.industryId, c.decision, c.name]);
                    if (!update?.audit || !this.data.customers[row.key]) {
                        await this.refresh();
                        return;
                    }
                    const current = this.data.customers[row.key];
                    const oldIndustry = current.industry;
                    const candidate = !current.archived && update.candidate;
                    Object.assign(current, update, {candidate, company: !update.candidate, review: candidate});
                    for (const doc of this.data.docs) {
                        if (doc.customer === row.key) doc.keys.industry = update.industry;
                    }
                    s.revision++;
                    s.editor = s.expanded = "";
                    s.page = Math.min(s.page, Math.max(0, Math.ceil(this.report.rows.length / 30) - 1));
                    const moved = oldIndustry !== update.industry && s.f.pins.industry === oldIndustry;
                    this.notify.add(c.name + " · " + update.industry + " verified" +
                        (moved ? ". Moved outside the selected industry." : ""), {type:"success"});
                } finally {
                    s.saving = false;
                }
            },
        });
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

    async excel() {
        const s = this.s;
        if (s.exporting) return;
        s.exporting = true;
        try {
            const f = s.f;
            const report = this.report;
            const rows = dimension => dimension === f.dimension ? report.rows :
                rank(this.data, this.profiles, {...f, dimension, metric: dimension === "rep" ? "breadth" : "net"}).rows;
            const summary = r => [r.rank, r.label, r.net, r.count, r.credits, r.units, r.accounts,
                r.breadth, r.top, r.last || "", r.leadingRep];
            const chart = this.chart;
            const scope = [dimensions[f.dimension], this.metrics[f.metric] || (f.metric === "orders" ? "iPhone orders" : "Net iPhones"),
                this.segmentLabel || "All purchases",
                ({confirmed:"Odoo or archive companies",possible:"Possible businesses",current:"Odoo companies",archive:"Archive companies",all:"Including possible businesses"})[f.origin],
                f.source, f.flag, f.query, f.differences ? "Reconciliation differences" : "",
                ...this.pins.map(p => dimensions[p.key] + " / " + p.label)].filter(Boolean).join(" · ");
            const payload = {
                company:this.data.company, currency:this.data.currency, digits:this.data.digits,
                period:this.dates.join(" to "), scope, notes:this.data.notes.join(" "),
                metrics:[report.total.net, report.total.accounts, report.total.count,
                    report.total.credits, this.data.incomplete ? "Paused" : report.leads, report.reviews],
                ranking:report.rows.map(r => [...summary(r), r.phones ?? "", r.orders ?? ""]),
                reps:rows("rep").map(summary),
                months:chart.months.map(m => [m.key, m.value]),
                families:chart.families.map(r => [r.key, r.value]),
                mix:chart.slices.map(r => [r.key, r.value]),
                sectors:chart.industries.map(r => [r.key, r.value]),
                customers:rows("company").map(r => {
                    const c = r.customer, p = this.profiles.get(r.key);
                    return [r.label, c.industry, r.net, r.leadingRep, opportunity(p),
                        p.qty.iPhone || 0, p.phoneOrders.size, p.lastPhone, [...p.bought].join(", "),
                        this.companySource(c), c.saved, c.hints, c.status, c.evidence, r.key,
                        c.audit?.by || "", c.audit?.date || "", c.audit?.previous || "", c.audit?.chosen || ""];
                }),
                lines:rows("invoice").flatMap(r => r.items.map(i => [
                    r.doc.date, r.label, r.doc.source, r.doc.refund ? "Credit" : "Invoice",
                    r.customer.name, r.customer.industry, r.doc.keys.rep, r.doc.branch,
                    i.product, i.sku, i.family, i.raw, i.category, i.basis, i.qty, i.net,
                    r.doc.id, i.line, r.doc.customer])),
            };
            await download({url:"/tradeline_business/excel",
                data:{snapshot:new Blob([JSON.stringify(payload)], {type:"application/json"})}});
        } finally {
            s.exporting = false;
        }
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
