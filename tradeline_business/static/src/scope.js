/** @odoo-module **/

// Search aliases only. They never merge accounts or change classification.
export function comparisonName(name) {
    let text = name.toLowerCase();
    if (text.includes("تو بي لتكنولوجيا المعلومات")) text += " 2b";
    if (text.includes("دريم تيلكوم")) text += " dream telecom";
    return text;
}

// Resolve each source line once, before profiles, ranking, comparisons and exports.
// Boolean decisions apply to whole records. A positive integer is the absolute
// quantity retained on one source line, including on a credit.
function allocation(item, value, factor) {
    if (value === false) return null;
    if (!Number.isSafeInteger(value) || value <= 0 || value >= Math.abs(item.qty)) return item;
    const qty = Math.sign(item.qty) * value;
    const net = Math.sign(item.net) * Math.round(Math.abs(item.net) * factor * value / Math.abs(item.qty)) / factor;
    return {...item, qty, net};
}

export function resolveScope(data, suppliers, rules, inspect = false) {
    const factor = 10 ** data.digits;
    const docs = [], companies = new Map(), invoices = [], lines = [];
    const totals = {units:0, core:0, cents:0, excluded:0, partial:0};
    const matched = new Set();
    function entry(key, title, subtitle, parent, reason) {
        return {key, title, subtitle, parent, reason, units:0, kept:0, cents:0, yes:0, no:0};
    }
    function add(row, item, included) {
        row.units += item.qty;
        if (included) {
            row.yes++;
            row.kept += included.qty;
            row.cents += Math.round(included.net * factor);
        }
        if (included !== item) row.no++;
    }
    for (const doc of data.docs) {
        const customer = data.customers[doc.customer];
        const ck = "c:" + doc.customer, dk = "d:" + doc.source + ":" + doc.id;
        const company = rules[ck], invoice = rules[dk];
        const supplier = Boolean(customer.supplier && suppliers);
        const keep = invoice?.value ?? company?.value ?? !supplier;
        const why = company ? "Company decision" : supplier ? "Supplier tag" : "Default";
        let group, bill;
        if (inspect) {
            if (company) matched.add(ck);
            if (invoice) matched.add(dk);
            group = companies.get(ck);
            if (!group) {
                const tags = [...(customer.tags || []), ...(customer.supplierLinks || []).map(x => x.name)];
                group = entry(ck, customer.name, [customer.industry, customer.supplier ? "Supplier" : "", ...tags].filter(Boolean).join(" · "), "", why);
                group.search = comparisonName([customer.name, ...(customer.aliases || []), group.subtitle].join(" "));
                companies.set(ck, group);
            }
            bill = entry(dk, doc.number, [customer.name, doc.date, doc.source, doc.refund ? "Credit" : "", doc.excludedLines ? doc.excludedLines + " non-ABM lines outside scope" : ""].filter(Boolean).join(" · "), ck,
                invoice ? "Invoice decision" : why);
            bill.search = [doc.number, group.search, doc.date, doc.branch].join(" ").toLowerCase();
            invoices.push(bill);
        }
        const items = [];
        for (const item of doc.items) {
            const lk = dk + ":" + (item.line ?? 0);
            const rule = rules[lk];
            // Stale partial quantities revert to their inherited decision.
            const valid = rule && (typeof rule.value === "boolean" ||
                (rule.original === item.qty && Number.isSafeInteger(rule.value) && rule.value > 0 && rule.value < Math.abs(item.qty)));
            const included = allocation(item, valid ? rule.value : keep, factor);
            if (included) {
                items.push(included);
                totals.units += included.qty;
                if (["iPhone", "iPad", "Mac"].includes(item.family)) totals.core += included.qty;
                totals.cents += Math.round(included.net * factor);
            }
            if (inspect) {
                if (valid) matched.add(lk);
                const line = entry(lk, item.product, [doc.number, customer.name, item.family, item.itemCode || item.sku, doc.date].filter(Boolean).join(" · "),
                    dk, valid ? "Line decision" : bill.reason);
                line.company = ck;
                line.search = [bill.search, item.product, item.itemCode, item.sku, item.family].join(" ").toLowerCase();
                line.canSplit = Boolean(item.line && Number.isSafeInteger(item.qty) && Math.abs(item.qty) > 1);
                lines.push(line);
                for (const row of [group, bill, line]) add(row, item, included);
            }
        }
        if (!items.length) totals.excluded++;
        else {
            const full = items.length === doc.items.length && items.every((item, i) => item === doc.items[i]);
            if (!full) totals.partial++;
            docs.push(full ? doc : {...doc, items});
        }
    }
    return {data:{...data, docs}, totals, company:[...companies.values()], invoice:invoices, line:lines, matched};
}

export const scopeControls = {
    loadDecisions(data) {
        const key = "tlb.decisions.v1." + JSON.stringify([this.scopeDatabase, data.scope]);
        if (this.decisionKey === key) return;
        this.decisionKey = key;
        this.rules = {};
        this.undoDecision = null;
        try {
            const saved = JSON.parse(localStorage.getItem(key));
            if (saved && saved.rules && typeof saved.rules === "object") {
                this.rules = saved.rules;
                this.s.f.excludeSuppliers = saved.suppliers === true;
            }
        } catch {
            this.s.storageWarning = true;
        }
    },

    saveDecisions() {
        try {
            localStorage.setItem(this.decisionKey, JSON.stringify({rules:this.rules, suppliers:this.s.f.excludeSuppliers}));
            this.s.storageWarning = false;
        } catch {
            this.s.storageWarning = true;
        }
    },

    supplierChanged(ev) {
        this.s.f.excludeSuppliers = ev.target.checked;
        this.saveDecisions();
        this.changed();
    },

    reportFilters: "Vendor = ABM · Customer Type = Company",

    scopeLabel(includeFilters = true) {
        const count = Object.keys(this.rules).length;
        return (includeFilters ? this.reportFilters + " · " : "") +
            (this.s.f.excludeSuppliers ? "Suppliers excluded by default" : "Suppliers included by default") +
            (count ? " · " + count + " manual decisions" : "");
    },

    openScope(kind = "company", key = "") {
        const m = this.meeting;
        this.draftRules = {...this.rules};
        this.scopeHistory = [];
        Object.assign(m, {active:true, prior:false, kind, status:"all", query:"", parent:key, page:0, clear:false, edit:"", error:""});
        this.refreshScope();
        this.scopeDialog.el.showModal();
    },

    refreshScope() {
        const m = this.meeting;
        const raw = m.prior ? this.prior : this.data;
        this.preview = resolveScope(raw, this.s.f.excludeSuppliers, this.draftRules, true);
        const all = new Set([...Object.keys(this.rules), ...Object.keys(this.draftRules)]);
        m.pending = [...all].filter(k => JSON.stringify(this.rules[k]) !== JSON.stringify(this.draftRules[k])).length;
        m.unseen = Object.keys(this.draftRules).filter(k => !this.preview.matched.has(k)).length;
        m.version++;
        m.edit = m.error = "";
        m.clear = false;
        this.filterScope();
    },

    filterScope(reset = false) {
        const m = this.meeting;
        if (reset) {
            m.page = 0;
            m.edit = m.error = "";
        }
        const term = m.query.trim().toLowerCase();
        // A search for the reseller 2B must not match every Supplier (B2B) tag.
        const matches = text => term === "2b" ? /\b2b\b/.test(text) : text.includes(term);
        const rows = this.preview[m.kind].filter(row => (!m.parent || row.parent === m.parent || row.key === m.parent) &&
            (!term || matches(row.search)));
        const counts = {all:rows.length, out:0, in:0, manual:0};
        this.scopeRows = rows.filter(row => {
            const out = row.no > 0, inside = row.yes > 0, manual = Boolean(this.draftRules[row.key]);
            if (out) counts.out++;
            if (inside) counts.in++;
            if (manual) counts.manual++;
            return m.status === "all" || (m.status === "out" ? out : m.status === "in" ? inside : manual);
        }).sort((a,b) => Math.abs(b.units) - Math.abs(a.units) || a.title.localeCompare(b.title));
        m.counts = counts;
        m.pages = Math.max(1, Math.ceil(this.scopeRows.length / 30));
        this.scopePage(Math.min(m.page, m.pages - 1), !reset);
    },

    scopePage(page, preserve = false) {
        this.meeting.page = page;
        this.meeting.edit = this.meeting.error = "";
        this.meeting.rows = this.scopeRows.slice(page * 30, page * 30 + 30);
        if (this.scopeList.el && !preserve) this.scopeList.el.scrollTop = 0;
    },

    scopeLevel(kind, parent = "") {
        Object.assign(this.meeting, {kind, parent, query:"", page:0, status:"all"});
        this.filterScope(true);
    },

    scopeChange(row, value) {
        const next = {...this.draftRules};
        if (!row) {
            this.scopeHistory.push(this.draftRules);
            this.draftRules = {};
        } else {
            if (value === null) delete next[row.key];
            else {
                // A whole-account or whole-invoice action replaces narrower decisions.
                for (const [k, rule] of Object.entries(next)) {
                    if (rule.parent === row.key || rule.company === row.key) delete next[k];
                }
                next[row.key] = {value, parent:row.parent, company:row.company, original:typeof value === "number" ? row.units : undefined};
            }
            this.scopeHistory.push(this.draftRules);
            this.draftRules = next;
        }
        this.refreshScope();
    },

    scopeQuantity(row) {
        const qty = Number(this.meeting.qty);
        if (!String(this.meeting.qty).trim() || !Number.isSafeInteger(qty) || qty < 0 || qty > Math.abs(row.units)) {
            this.meeting.error = "Enter a whole number from 0 to " + Math.abs(row.units) + ".";
            return;
        }
        this.scopeChange(row, qty === 0 ? false : qty === Math.abs(row.units) ? true : qty);
    },

    undoScopeEdit() {
        this.draftRules = this.scopeHistory.pop();
        this.refreshScope();
    },

    closeScope(apply = false) {
        if (apply && this.meeting.pending) {
            this.undoDecision = this.rules;
            this.commitScope(this.draftRules);
        }
        this.scopeDialog.el.close();
        this.meeting.active = false;
        this.preview = this.scopeRows = this.scopeHistory = this.draftRules = null;
        this.meeting.rows = [];
    },

    commitScope(rules) {
        this.rules = rules;
        this.saveDecisions();
        this.s.revision++;
        this.changed();
    },

    undoScope() {
        const rules = this.undoDecision;
        this.undoDecision = null;
        this.commitScope(rules);
    },
};
