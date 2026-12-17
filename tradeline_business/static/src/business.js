/** @odoo-module **/
import { Component, onMounted, onWillUnmount, onWillDestroy, useState, useRef } from "@odoo/owl";
import { router, routerBus } from "@web/core/browser/router";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { download } from "@web/core/network/download";
import { visuals, groups, opportunity } from "./insights";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { dimensions, prepare, rank, orderRows } from "./rankings";

const defaults = () => ({
    dimension: "company", metric: "net", pins: {}, source: "", query: "",
    origin: "confirmed", flag: "", segment: "", differences: false,
});

// Keep one short-lived snapshot for invoice drill-downs in this tab.
// Never serialize invoices into browser storage, URLs or the action state.
let lastDrill;
let activeDashboard;
let expiry;
// Keep the opaque step in the fragment as well. The web client can replace
// history.state when an action updates its own controller state.
function currentStep() {
    const match = /^#tb=([a-f0-9-]+)\.(\d+)$/.exec(window.location.hash);
    return match ? {id: match[1], step: Number(match[2])} : window.history.state?.tlBusiness;
}

const industries = {
    Agriculture:"leaf", Automotive:"car", Biotechnology:"flask", "Business services":"briefcase",
    Chemicals:"flask", Construction:"building", "Consumer goods":"shopping-cart",
    Education:"graduation-cap", Energy:"bolt", Engineering:"cogs",
    "Entertainment & sports":"futbol-o", "Facilities management":"wrench",
    "Fashion & textiles":"scissors", "Financial services":"bank", "Food & beverage":"cutlery",
    Healthcare:"heartbeat", "Holdings & investment":"line-chart", Hospitality:"bed",
    "Legal services":"balance-scale", Logistics:"truck", Manufacturing:"industry",
    Media:"bullhorn", Mining:"diamond", Nonprofit:"heart", "Printing & packaging":"print",
    "Professional services":"briefcase", "Public sector":"university", "Real estate":"home",
    Retail:"shopping-bag", Security:"shield", Technology:"laptop", "Trade & distribution":"cubes",
    "Travel & tourism":"plane", "Utilities & environment":"tint", Unclassified:"question-circle",
};

class Business extends Component {
    static template = "tradeline_business.Business";
    static props = ["*"];

    setup() {
        this.root = useRef("root");
        this.company = useService("company");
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
        this.panelKeys = ["rep", "industry"];
        this.panelNames = dimensions;
        this.metrics = {net: "Net sales", breadth: "Industries reached", accounts: "Accounts",
            count: "Invoices", units: "Net quantity", credits: "Credits", last: "Latest purchase"};
        this.s = useState({start: "2025-01-01", end: this.today, busy: true, failure: false, input: "", f: defaults(),
            editor: "", choices: [], selection: "", saving: false,
            history: [], stacked: true, sorts: {rep: "breadth", industry: "net"}, limits: {rep: 8, industry: 8},
            charts: true, checks: false, filters: false, exporting: false, page: 0, expanded: "", help: false, revision: 0});
        // Odoo may set up the next client action before unmounting the old one.
        if (activeDashboard && currentStep()?.id === activeDashboard.trailId) {
            activeDashboard.rememberDrill();
        }
        const previous = lastDrill;
        const route = currentStep();
        clearTimeout(expiry);
        lastDrill = null;
        this.trail = [];
        this.step = 0;
        this.trailId = crypto.randomUUID();
        const navigateHistory = () => {
            const marker = currentStep();
            if (marker?.id !== this.trailId || !this.data || !this.trail[marker.step]) return;
            // This hook runs inside Odoo's popstate handler. The router clears
            // skipLoad after this event, so unrelated forms still navigate normally.
            router.skipLoad = true;
            if (marker.step === this.step) return;
            this.trail[this.step] = this.captureView();
            this.step = marker.step;
            this.restoreView();
        };
        onMounted(() => {
            activeDashboard = this;
            routerBus.addEventListener("BEFORE_ROUTE_CHANGE", navigateHistory);
            this.startReport(previous, route);
        });
        onWillUnmount(() => {
            routerBus.removeEventListener("BEFORE_ROUTE_CHANGE", navigateHistory);
            if (activeDashboard === this) {
                activeDashboard = null;
                if (this.data && !this.leavingForContact) this.rememberDrill();
            }
        });
        onWillDestroy(() => clearTimeout(this.searchTimer));
    }

    rememberDrill() {
        if (this.s.saving || this.s.busy || this.s.failure || !this.root.el) return;
        const {f, page, stacked, sorts, limits, charts, filters, checks, expanded, history} = this.s;
        lastDrill = {
            trail: this.trail, step: this.step, trailId: this.trailId,
            data: this.data, dates: this.dates, loaded: this.loaded,
            scope: this.scope, scroll: this.root.el.scrollTop,
            view: JSON.parse(JSON.stringify({f, page, stacked, sorts, limits, charts, filters, checks, expanded, history})),
        };
        clearTimeout(expiry);
        expiry = setTimeout(() => { lastDrill = null; }, Math.max(0, this.loaded + (this.data.asOf ? 900000 : 300000) - Date.now()));
    }

    industryIcon(key) {
        return "fa fa-" + (industries[key] || "building-o");
    }

    async startReport(previous, route) {
        this.scope = JSON.stringify([this.company.currentCompany.id, this.company.activeCompanyIds, this.today]);
        if (previous?.scope === this.scope) {
            Object.assign(this.s, previous.view, {input: previous.view.f.query,
                start: previous.dates[0], end: previous.dates[1]});
            if (Date.now() - previous.loaded < (previous.data.asOf ? 900000 : 300000)) {
                try {
                    if (await this.orm.call("tradeline.business.dashboard", "can_resume", [previous.data.scope])) {
                        this.applyData(previous.data, previous.dates, previous.loaded);
                        if (route?.id === previous.trailId || (!route && previous.trail.length)) {
                            this.trail = previous.trail;
                            this.step = previous.step;
                            this.trailId = previous.trailId;
                            const target = route?.step ?? previous.step;
                            if (target !== this.step && this.trail[target]) {
                                this.trail[this.step] = {...this.captureView(), scroll:previous.scroll};
                                this.step = target;
                                this.restoreView();
                            }
                        } else {
                            this.s.history = [];
                        }
                        this.s.resumed = true;
                        this.s.busy = false;
                        requestAnimationFrame(() => {
                            if (this.root.el) this.root.el.scrollTop = previous.scroll;
                        });
                        return;
                    }
                } catch {
                    this.s.busy = false;
                    this.s.failure = true;
                    return;
                }
            }
        }
        this.s.busy = false;
        await this.refresh(true);
    }

    applyData(data, dates, loaded) {
        this.profiles = prepare(data);
        this.data = data;
        this.dates = dates;
        this.loaded = loaded;
        this.asOf = luxon.DateTime.fromMillis(loaded).toFormat("HH:mm");
        this.format = new Intl.NumberFormat("en-US", {maximumFractionDigits: data.digits});
        this.s.revision++;
    }

    selectedPeriod(months) {
        const now = luxon.DateTime.fromISO(this.today);
        const start = months ? now.startOf("month").minus({months: months - 1}).toISODate() : "2025-01-01";
        return this.dates[0] === start && this.dates[1] === this.today;
    }

    period(months) {
        const now = luxon.DateTime.fromISO(this.today);
        this.s.start = months ? now.startOf("month").minus({months: months - 1}).toISODate() : "2025-01-01";
        this.s.end = this.today;
        return this.refresh(months === 0);
    }

    search(ev) {
        this.s.input = ev.target.value;
        clearTimeout(this.searchTimer);
        this.searchTimer = setTimeout(() => {
            this.s.f.query = this.s.input;
            this.changed();
        }, 220);
    }

    async refresh(opening = false) {
        const s = this.s;
        if (s.busy) return;
        s.busy = true;
        s.failure = false;
        try {
            const dates = [s.start, s.end];
            const method = opening === true ? "open_report" : "report";
            const packed = opening === true && typeof DecompressionStream === "function";
            let data = await this.orm.call("tradeline.business.dashboard", method,
                packed ? [...dates, true] : dates);
            if (data.deflate) {
                // Keep the scheduled payload compressed through the RPC boundary.
                const bytes = atob(data.deflate);
                const buffer = new Uint8Array(bytes.length);
                for (let i = 0; i < bytes.length; i++) buffer[i] = bytes.charCodeAt(i);
                const stream = new Blob([buffer]).stream().pipeThrough(new DecompressionStream("deflate"));
                const raw = await new Response(stream).json();
                raw.asOf = data.asOf;
                data = raw;
            }
            const loaded = data.asOf ? luxon.DateTime.fromSQL(data.asOf, {zone:"utc"}).toMillis() : Date.now();
            if (this.dates && this.dates.join() !== dates.join()) {
                delete s.f.pins.month;
                delete s.f.pins.day;
            }
            this.applyData(data, dates, loaded);
            s.resumed = Boolean(data.asOf);
            this.trailId = crypto.randomUUID();
            this.step = 0;
            this.trail = [];
            s.history = [];
            this.changed();
        } catch {
            s.failure = true;
        } finally {
            s.busy = false;
        }
    }

    get report() {
        const signature = JSON.stringify([this.s.revision, this.s.f, this.s.stacked]);
        if (signature !== this.signature) {
            this.cached = rank(this.data, this.profiles, this.s.f, this.s.stacked);
            this.panelSorts = {};
            this.s.highlight = null;
            this.chart = visuals(this.cached, this.dates, this.data.digits, this.s.f.source, this.s.f.pins, this.today);
            this.signature = signature;
        }
        for (const dim of Object.keys(this.cached.boards)) {
            const metric = this.s.sorts[dim];
            if (this.panelSorts[dim] !== metric) {
                orderRows(this.cached.boards[dim], dim, metric);
                this.panelSorts[dim] = metric;
            }
        }
        return this.cached;
    }

    get peak() {
        return this.chart.periods.reduce((a,b) => !a || b.value > a.value ? b : a, null);
    }

    get dayAverage() {
        if (this.data.incomplete || !this.chart.daily) return null;
        const days = this.chart.periods.filter(day => day.complete);
        if (!days.length) return null;
        return this.money(days.reduce((total, day) => total + day.value, 0) / days.length);
    }

    get movement() {
        if (this.data.incomplete) return null;
        const complete = this.chart.periods.filter(m => m.complete);
        if (complete.length < 2) return null;
        const [prev, current] = complete.slice(-2);
        if (prev.value <= 0) return null;
        const change = (current.value / prev.value - 1) * 100;
        return {label: current.label + " vs " + prev.label,
            amount: (change > 0 ? "+" : "") + change.toFixed(1) + "%", down: change < 0,
            key: current.key};
    }

    get segmentLabel() {
        const key = this.s.f.segment;
        return groups.find(g => g[0] === key)?.[1] ||
            ({phone:"All iPhone buyers", mac:"iPhone without Mac", repeat:"Repeat iPhone buyers without Mac"})[key];
    }

    get pins() {
        return Object.entries(this.s.f.pins).map(([key, value]) => ({
            key, label: key === "company" ? this.data.customers[value]?.name || "Account outside period" : value,
        }));
    }

    reset() {
        clearTimeout(this.searchTimer);
        this.saveView();
        this.s.input = "";
        this.s.f = defaults();
        this.s.stacked = true;
        this.s.sorts = {rep: "breadth", industry: "net"};
        this.s.charts = true;
        this.s.filters = this.s.checks = false;
        this.changed();
    }

    changed() {
        this.s.limits = {rep: 8, industry: 8};
        this.s.editor = "";
        this.s.page = 0;
        this.s.expanded = "";
    }

    selectGroup(key) {
        this.saveView();
        const f = this.s.f;
        f.segment = f.segment === key ? "" : key;
        this.tab("company");
        if (["mixed", "only", "mac", "repeat", "phone"].includes(f.segment)) f.metric = "phones";
    }

    chooseMonth(event) {
        if (event.target.value) this.focus(this.chart.periodKey, event.target.value);
        event.target.value = "";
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
                return slice.other ? this.switchView("family") : this.focus("family", slice.key);
            }
        }
    }

    get viewTitle() {
        return this.inQueue ? "Unclassified" : this.s.stacked ? "All rankings" : dimensions[this.s.f.dimension];
    }

    captureView() {
        const {f, page, stacked, sorts, limits, charts, filters, checks, expanded} = this.s;
        const root = this.root.el;
        const pins = this.pins;
        const label = pins.length ? pins[pins.length - 1].label : "";
        const title = (label ? label.slice(0, 32) + (label.length > 32 ? "…" : "") + " · " : "") +
            this.viewTitle + (page ? " · " + (page + 1) : "");
        return {title, view: JSON.parse(JSON.stringify({
            f, page, stacked, sorts, limits, charts, filters, checks, expanded,
        })), scroll: root.scrollTop, tables: [...root.querySelectorAll(".scroll")].map(el => [el.scrollLeft, el.scrollTop])};
    }

    saveView() {
        const history = window.history;
        this.trail[this.step] = this.captureView();
        this.trail.length = this.step + 1;
        // Never put searches, invoice data or customer identifiers in history or URLs.
        const state = step => ({...history.state, nextState: router.current, tlBusiness: {id: this.trailId, step}});
        const url = index => "#tb=" + this.trailId + "." + index;
        history.replaceState(state(this.step), "", url(this.step));
        history.pushState(state(this.step + 1), "", url(this.step + 1));
        this.step++;
        this.s.history = this.trail.map(({title}) => ({title}));
    }

    restoreView() {
        clearTimeout(this.searchTimer);
        const {view, scroll, tables} = this.trail[this.step];
        Object.assign(this.s, JSON.parse(JSON.stringify(view)), {
            input: view.f.query, editor: "", history: this.trail.slice(0, this.step).map(({title}) => ({title})),
        });
        this.s.page = Math.min(view.page, Math.max(0, Math.ceil(this.report.rows.length / 30) - 1));
        requestAnimationFrame(() => requestAnimationFrame(() => {
            this.root.el?.scrollTo(0, scroll);
            this.root.el?.querySelectorAll(".scroll").forEach((el, i) => el.scrollTo(...(tables[i] || [0, 0])));
        }));
    }

    goBack() {
        this.goToStep(this.step - 1);
    }

    goToStep(index) {
        if (index < 0 || index >= this.step) return;
        const delta = index - this.step;
        const linked = currentStep()?.id === this.trailId;
        this.trail[this.step] = this.captureView();
        this.step = index;
        this.restoreView();
        if (linked) window.history.go(delta);
    }

    removePin(key) {
        this.saveView();
        delete this.s.f.pins[key];
        this.changed();
    }

    switchView(key) {
        if (!this.s.stacked && this.s.f.dimension === key) {
            this.board.el.scrollIntoView({block: "start"});
            return;
        }
        this.saveView();
        this.tab(key);
    }

    showDifferences() {
        this.saveView();
        this.s.f.differences = !this.s.f.differences;
        this.tab("invoice");
    }

    changePage(delta) {
        this.saveView();
        this.s.page += delta;
        this.s.expanded = "";
        this.s.editor = "";
        requestAnimationFrame(() => {
            this.jumpTo("company");
            this.board.el?.querySelectorAll(".scroll").forEach(el => el.scrollTo(0, 0));
        });
    }

    focus(key, value) {
        this.saveView();
        if (key === "industry") delete this.s.f.pins.company;
        if (value) this.s.f.pins[key] = value;
        this.tab(key === "family" ? "product" : ["month", "day"].includes(key) ? "invoice" : "company");
    }

    jumpTo(key) {
        this.board.el?.querySelector('[data-board="' + key + '"]')?.scrollIntoView({block:"start"});
    }

    follow(dim, row, next) {
        this.saveView();
        this.s.f.pins[dim] = row.key;
        this.tab(next);
    }

    async toggleDigest() {
        if (this.s.digest) {
            this.s.digest = null;
            return;
        }
        this.s.digest = await this.orm.call("tradeline.business.dashboard", "digest_settings", []);
    }

    async saveDigest() {
        const config = this.s.digest;
        this.s.digest = await this.orm.call("tradeline.business.dashboard", "save_digest_settings",
            [config.recipients, config.enabled]);
        this.notify.add(this.s.digest.enabled ? "Daily and MTD delivery enabled" : "Delivery disabled", {type:"success"});
    }

    openUnassigned() {
        this.saveView();
        this.s.f.pins.rep = "Unassigned";
        this.tab("invoice");
    }

    get repSources() {
        return [...this.report.total.repSources].map(([source, count]) => source + " (" + count + ")").join(" · ");
    }

    get explorerViews() {
        const t = this.report.total;
        const rep = this.s.f.pins.rep;
        return [
            ...(rep ? [{key:"industry", icon:"industry", count:this.report.sectors.size}] : []),
            {key:"company", icon:"building-o", count:t.accounts},
            {key:"product", icon:"cube", count:t.products.size},
            {key:"family", icon:"cubes", count:t.mix.size},
            ...(!rep ? [{key:"rep", icon:"users", count:t.reps.size}] : []),
            {key:"invoice", icon:"file-text-o", count:t.count + t.credits},
        ];
    }

    resetExplorer(all = false) {
        this.saveView();
        const key = this.s.f.pins.rep ? "rep" : "industry";
        const anchor = this.s.f.pins[key];
        clearTimeout(this.searchTimer);
        this.s.input = "";
        this.s.f = defaults();
        if (!all) this.s.f.pins[key] = anchor;
        this.tab(all ? key : key === "rep" ? "industry" : "company");
    }

    exploreBy(key) {
        if (!key) return;
        if (!this.s.f.pins[key]) return this.switchView(key);
        this.saveView();
        delete this.s.f.pins[key];
        this.tab(key);
    }

    get inQueue() {
        return !this.s.stacked && this.s.f.dimension === "company" && ["research", "Identity needed", "More evidence"].includes(this.s.f.flag);
    }

    navigate(key) {
        if (key === (this.inQueue ? "queue" : this.s.stacked ? "overview" : this.s.f.dimension)) return;
        this.saveView();
        if (key === "queue") {
            this.s.f.flag = "research";
            this.tab("company");
        } else {
            if (["research", "Identity needed", "More evidence"].includes(this.s.f.flag)) this.s.f.flag = "";
            this.tab(key);
        }
    }

    tab(key) {
        this.s.stacked = key === "overview";
        if (this.s.stacked) key = "company";
        if (this.s.stacked) this.s.charts = true;
        requestAnimationFrame(() => {
            const el = this.board.el;
            if (el) el.scrollIntoView({block:"start"});
            el?.querySelectorAll(".scroll").forEach(table => table.scrollTo(0, 0));
            const steps = el?.querySelector(".steps");
            if (steps) steps.scrollLeft = steps.scrollWidth;
        });
        this.s.f.dimension = key;
        this.s.f.metric = this.s.sorts[key] || (key === "invoice" ? "last" : "net");
        this.changed();
    }

    drill(row, next) {
        const dim = this.s.f.dimension;
        if (dim === "invoice") return this.open(row.doc);
        this.saveView();
        this.s.f.pins[dim] = row.key;
        this.tab(next || (["family", "category", "company"].includes(dim) ? "product" :
            ["product", "day"].includes(dim) ? "invoice" : dim === "month" ? "day" : dim === "rep" ? "industry" : dim === "industry" ? "company" : "family"));
    }

    audit(flag) {
        this.saveView();
        this.s.f.flag = this.s.f.flag === flag ? "" : flag;
        this.tab("company");
    }

    expand(row) {
        const s = this.s;
        s.editor = "";
        s.expanded = s.expanded === row.key ? "" : row.key;
    }

    warning(c) {
        return c.comparison;
    }

    async editIndustry(row, quick = false) {
        const s = this.s;
        const c = row.customer;
        const revision = s.revision;
        s.expanded = row.key;
        s.editor = "";
        const options = await this.orm.call("tradeline.business.dashboard", "review_choices", [c.partner]);
        if (s.expanded !== row.key || s.revision !== revision) return;
        s.choices = options;
        const target = c.status === "Tentative" ? c.hints : c.industry;
        const proposed = options.find(o => o.name.toLowerCase() === target.toLowerCase());
        s.selection = c.industry === "Unclassified" ? "" : String(proposed?.id || "");
        s.editor = row.key;
        if (quick && proposed && !["Tagged", "Tentative"].includes(c.status)) this.confirmIndustry(row, true);
    }

    confirmIndustry(row, sync = false) {
        const s = this.s;
        const c = row.customer;
        const selected = s.choices.find(choice => String(choice.id) === String(s.selection));
        if (!selected || s.saving || s.busy || (sync && !c.partner)) return;
        const tags = c.industryTags || [];
        const remove = tags.filter(t => t.sector !== selected.name).map(t => t.name);
        const keep = tags.some(t => t.sector === selected.name);
        const create = sync && !keep && selected.local;
        const changes = [
            remove.length ? "Remove industry tags “" + remove.join("”, “") + "”. " : "",
            keep ? "Keep matching tags. " : (create ? "Create and add" : "Add") + " the contact tag “" + selected.name + "”. ",
        ].join("");
        this.dialog.add(ConfirmationDialog, {
            title: !sync ? "Save Tradeline classification?" : create ? "Create a contact tag and update Odoo?" : "Confirm Odoo industry tags?",
            body: "Rank " + c.name + " under " + selected.name + " across all periods. " +
                (sync ? changes + "Other tags, the legacy Industry field and invoices stay unchanged." : "The Odoo customer record stays unchanged."),
            confirmLabel: create ? "Create and update" : sync ? "Confirm tags" : "Save for Tradeline",
            confirm: async () => {
                s.saving = true;
                try {
                    const update = c.partner
                        ? await this.orm.call("tradeline.business.dashboard", "review_industry",
                            [c.partner, selected.id, c.tagSnapshot, c.decision, c.name, sync, Boolean(create)])
                        : await this.orm.call("tradeline.business.dashboard", "review_archive",
                            [c.archiveInvoice, selected.id, c.decision, c.name]);
                    if (!update?.audit || !this.data.customers[row.key]) {
                        await this.refresh();
                        return;
                    }
                    const current = this.data.customers[row.key];
                    const oldIndustry = current.industry;
                    const candidate = !current.types.includes("Business") && update.candidate;
                    Object.assign(current, update, {research: "", candidate, company: !update.candidate, review: candidate || current.typeConflict || Boolean(c.partner && update.comparison !== "Match")});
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

    originals(source) {
        const rows = this.report.rows.filter(r => r.doc.source === source);
        if (!rows.length) return;
        if (rows.length === 1) return this.open(rows[0].doc);
        return this.action.doAction({
            type: "ir.actions.act_window", name: source + " invoices and credits · full documents",
            res_model: source === "Odoo" ? "account.move" : "legacy.invoice",
            domain: [["id", "in", rows.map(r => r.doc.id)]],
            views: [[false, "list"], [false, "form"]], context: {create: false},
        });
    }

    open(doc) {
        return this.action.doAction({type: "ir.actions.act_window", name: doc.number,
            res_model: doc.source === "Odoo" ? "account.move" : "legacy.invoice",
            res_id: doc.id, views: [[false, "form"]]});
    }

    contact(c) {
        this.leavingForContact = true;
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
            const rows = dimension => dimension === f.dimension ? report.rows : report.boards[dimension] ||
                rank(this.data, this.profiles, {...f, dimension, metric: dimension === "rep" ? "breadth" : "net"}).rows;
            const summary = r => [r.rank, r.label, r.net, r.count, r.credits, r.units, r.accounts,
                r.breadth, r.top, r.last || "", r.leadingRep];
            const chart = this.chart;
            const scope = [dimensions[f.dimension], this.metrics[f.metric] || (f.metric === "orders" ? "iPhone orders" : "Net iPhones"),
                this.segmentLabel || "All purchases",
                ({confirmed:"Business invoices with company fallback for missing types",possible:"Possible businesses",current:"Odoo companies",archive:"Archive companies",all:"Including possible businesses"})[f.origin],
                f.source, f.flag, f.query, f.differences ? "Reconciliation differences" : "",
                ...this.pins.map(p => dimensions[p.key] + " / " + p.label)].filter(Boolean).join(" · ");
            const payload = {
                company:this.data.company, currency:this.data.currency, digits:this.data.digits,
                period:this.dates.join(" to "), scope, notes:[...this.data.notes, this.data.asOf ? "Snapshot " + this.data.asOf + " UTC" : ""].join(" ").trim(),
                metrics:[report.total.net, report.total.accounts, report.total.count,
                    report.total.credits, this.data.incomplete ? "Paused" : report.leads, report.reviews],
                ranking:report.rows.map(r => [...summary(r), r.phones ?? "", r.orders ?? ""]),
                reps:rows("rep").map(summary),
                months:chart.periods.map(m => [m.key, m.value]),
                families:chart.families.map(r => [r.key, r.value]),
                mix:chart.slices.map(r => [r.key, r.value]),
                sectors:chart.industries.map(r => [r.key, r.value]),
                customers:rows("company").map(r => {
                    const c = r.customer, p = this.profiles.get(r.key);
                    return [r.label, c.industry, r.net, r.leadingRep, opportunity(p),
                        p.qty.iPhone || 0, p.phoneOrders.size, p.lastPhone, [...p.bought].join(", "),
                        this.companySource(c), c.saved, c.hints, c.status, c.evidence, r.key,
                        c.audit?.by || "", c.audit?.date || "", c.audit?.previous || "", c.audit?.chosen || "", c.origin, c.comparison, c.types.join(", "), c.typeConflict ? "Review" : "", c.reference || "", c.confidence || "", (c.tags || []).join(" | ")];
                }),
                lines:rows("invoice").flatMap(r => r.items.map(i => [
                    r.doc.date, r.label, r.doc.source, r.doc.refund ? "Credit" : "Invoice",
                    r.customer.name, r.customer.industry, r.doc.keys.rep, r.doc.branch,
                    i.product, i.sku, i.family, i.raw, i.category, i.basis, i.qty, i.net,
                    r.doc.id, i.line, r.doc.customer, r.doc.customerType])),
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
            "Company flag", "Odoo industry (tags)", "Suggested industry", "Status", "Customer ID",
            "Invoice source", "Invoice ID", "Leading rep by net sales", "Start", "End", "Tradeline industry", "Classified by", "Comparison", "Invoice customer type", "Public source", "Confidence", "Evidence", "Odoo tags"]];
        if (dim === "invoice") records[0].push("Rep source", "Unverified archive salesperson");
        if (dim === "product") records[0].push("SKU", "Categories", "Net sales per net unit");
        for (const r of this.report.rows) {
            const c = ["company", "invoice"].includes(dim) ? r.customer : null;
            const doc = dim === "invoice" ? r.doc : null;
            records.push([r.rank, r.label, r.net, r.count, r.credits, r.units, r.accounts, r.breadth,
                r.top, r.last, c && this.companySource(c), c?.saved, c?.hints, c?.status,
                c && r.doc.customer, doc?.source, doc?.id, doc?.keys.rep || r.leadingRep, ...this.dates, c?.industry, c?.origin, c?.comparison, doc?.customerType || c?.types.join(", "), c?.reference, c?.confidence, c?.evidence, c?.tags?.join(" | ")]);
            if (doc) records[records.length - 1].push(doc.repSource, doc.repHint);
            if (dim === "product") records[records.length - 1].push(r.sku, [...r.categories].join(" | "),
                r.units > 0 ? (r.net / r.units).toFixed(this.data.digits) : "");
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
