/** @odoo-module **/
import { Component, onMounted, onWillUnmount, onWillDestroy, useState, useRef } from "@odoo/owl";
import { contactControls } from "./contact_tags";
import { session } from "@web/session";
import { resolveScope, scopeControls, comparisonName } from "./scope";
import { router, routerBus } from "@web/core/browser/router";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { download } from "@web/core/network/download";
import { visuals, groups, opportunity, trendWindow } from "./insights";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { periodControls, periodState, comparisonDates } from "./periods";
import { dimensions, prepare, rank, orderRows, attachPrior, priorKey } from "./rankings";

const defaults = () => ({
    legend: {family:null, industry:null},
    asc: false, secondary: "", secondaryAsc: false, groupBy: "", groupMetric: "net", groupAsc: false,
    dimension: "company", metric: "net", pins: {}, source: "", query: "",
    excludeSuppliers: false, flag: "", segment: "", differences: false,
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

// The tag checks can overlap. Only unclassified accounts belong to the headline count.
const reviewFilters = [
    ["research", "Unclassified", "unknown", "Check the billing identity and invoice evidence before assigning a TradeLine industry."],
    ["Missing in Odoo", "Missing industry tag", "missing", "Odoo has no recognized industry tag. Confirm the classification before updating a linked contact."],
    ["Tag conflict", "Conflicting tags", "tagIssues", "Multiple industries appear in the Odoo tags. Check each billing record before changing a tag."],
    ["Different", "Different", "conflicts", "The Odoo industry and TradeLine classification disagree. Review the evidence and correct the appropriate side."],
    ["Tagged", "Tag only", "tagged", "These accounts already have a classification from Odoo tags. Confirm the business activity independently."],
    ["Verified", "Reviewed", "verified", "These companies have a saved TradeLine decision. Open Review to see who made it and when."],
];
const unclassifiedFilters = ["research", "Identity needed", "More evidence"];

class Business extends Component {
    static template = "tradeline_business.Business";
    static props = ["*"];

    setup() {
        this.root = useRef("root");
        this.scopeDatabase = session.db;
        this.scopeDialog = useRef("scopeDialog");
        this.scopeList = useRef("scopeList");
        this.meeting = useState({active:false, version:0, rows:[]});
        this.scopeLevels = [["company","Companies"],["invoice","Invoices"],["line","Product lines"]];
        this.scopeStates = [["all","All"],["out","Excluded"],["in","Included"],["manual","Manual"]];
        this.rules = {};
        // Owl evaluates t-set in a child context. Populate the shared report
        // cache on the component so handlers operate on the rendered series.
        this.renderReport = () => this.report;
        this.renderSplit = () => this.sideBySide;
        this.reviewStats = () => this.reviewScope;
        this.canvasRef = useRef("canvas");
        this.canvas = useState({key:"", full:false, scale:100, error:""});
        this.columnTip = useRef("columnTip");
        this.guide = useState({index:-1, steps:[]});
        this.contactWindow = useRef("contactWindow");
        this.tagBatch = useState({active:false});
        this.industryWindow = useRef("industryWindow");
        this.manager = useState({});
        this.tagWindow = useRef("tagWindow");
        this.tagGuide = useState({active:false, search:""});
        this.splitSorts = [["net","Highest current"],["prior","Highest prior"],["delta","Biggest change"],["up","Largest increase"],["down","Largest decrease"]];
        this.splitStatuses = [["all","All"],["current","Current only"],["prior","Prior only"],["up","Increased"],["down","Decreased"],["same","Unchanged"]];
        this.splitWindow = useRef("splitWindow");
        this.splitKeys = ["family", "company", "product", "industry", "rep", "branch", "category"];
        this.split = useState({active:false, by:"family", sort:"net", search:"", page:0});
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
        this.primaryTabs = ["company", "rep", "industry", "family", "product", "invoice"];
        this.productGroups = {family:"Family", category:"Category", rep:"Sales rep", industry:"Industry", branch:"Branch"};
        this.panelKeys = ["rep", "industry"];
        this.panelNames = dimensions;
        this.metrics = {net: "Untaxed Amount", units: "Product Quantity", lines: "Count",
            breadth: "Industries reached", accounts: "Accounts", count: "Invoices",
            credits: "Credits", last: "Last sale", label: "Name", share: "Market share"};
        this.s = useState({...periodState(this.today), opportunities: false, member: 0, busy: true, failure: false, input: "", f: defaults(),
            trendZoom: null, trendSeries: "both", trendDrag: null,
            editor: "", choices: [], selection: "", saving: false,
            history: [], stacked: true, sorts: {rep: "breadth", industry: "net"}, limits: {rep: 8, industry: 8},
            charts: true, slice: 0, checks: false, filters: false, exporting: false, page: 0, pageSize: 25, collapsed: [], advanced: false, expanded: "", help: false, revision: 0});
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
            if (this.canvas.key) this.closeChart();
            this.closeColumnTip();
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
        const {f, page, pageSize, collapsed, advanced, stacked, sorts, limits, charts, filters, checks, expanded, history, opportunities, calendar, year, quarter, compare, compareFrom, compareTo} = this.s;
        lastDrill = {
            trail: this.trail, step: this.step, trailId: this.trailId,
            data: this.data, dates: this.dates, prior: this.prior, priorDates: this.priorDates, loaded: this.loaded,
            scope: this.scope, scroll: this.root.el.scrollTop,
            view: JSON.parse(JSON.stringify({f, page, pageSize, collapsed, advanced, stacked, sorts, limits, charts, filters, checks, expanded, history, opportunities, calendar, year, quarter, compare, compareFrom, compareTo})),
        };
        clearTimeout(expiry);
        expiry = setTimeout(() => { lastDrill = null; }, Math.max(0, this.loaded + (this.data.asOf ? 900000 : 300000) - Date.now()));
    }

    industryIcon(key) {
        return "fa fa-" + (industries[key] || "building-o");
    }

    // Keep the compact card guide and desktop headers in the same order as the cells.
    tableColumns(dim, summary, exploring) {
        const {f} = this.s;
        const grouped = dim === "product" && f.groupBy;
        const inv = dim === "invoice", co = dim === "company";
        const unit = this.data.currency;
        const labels = {invoice: "Document", company: "Company", product: "Product", family: "Family",
            industry: "Industry", rep: "Sales rep", month: "Month", day: "Day", branch: "Branch", category: "Category"};
        const subject = labels[dim];
        const amount = this.cached.total.net;
        const share = grouped
            ? "Each product and each " + this.productGroups[f.groupBy].toLowerCase() + " subtotal uses the same denominator. Products contribute to their subtotal, so count only one level."
            : "Each " + subject.toLowerCase() + " contributes its own Untaxed Amount.";
        const columns = [];
        const add = (label, text, css = "", sort = "") => columns.push({label, text, css, sort});
        add("#", "");
        add(subject, ({
            company: "Matching usable tax IDs combine billing records for reporting. Open the company for its purchases.",
            invoice: "A sales invoice or customer credit. A product filter can limit the lines included in its totals.",
            product: "Products are identified by invoice product name and SKU. Select a product to see its invoices.",
            rep: "The invoice sales rep takes priority. Linked orders can fill gaps. Conflicting or missing evidence stays unassigned.",
            industry: "Companies are grouped by TradeLine classification, including tentative suggestions.",
            family: "Product family, category and name identify the device group. Accessories and services are separate.",
            month: "Calendar month of the invoice or credit, limited to the selected dates.",
            day: "Invoice or credit date within the selected period.",
            category: "Product category recorded on the matching lines.",
            branch: "Branch on the document, or the source team for an archived invoice.",
        })[dim]);
        add(this.metrics.net, "Amount before tax in " + unit + " for matching ABM lines, less credits.", "numeric", summary ? "" : "net");
        add("Market share", share + " Divide the row’s Untaxed Amount by " + this.money(amount) + " " + unit +
            ", the total across all pages after dates, filters and search. Credits can make shares negative. A dash means the total is zero or negative.", "numeric");
        if (this.comparing && !inv) {
            add("Prior Untaxed Amount", "Untaxed Amount for the same row and filters from " + this.priorDates.join(" to ") +
                ". Days and months align by position in each period. Rows with no match show zero.", "numeric");
            add("Change", "Change in Untaxed Amount divided by the prior amount. A dash means the prior amount was zero or negative.", "numeric");
        }
        const accounts = () => add(summary ? "Companies" : "Accounts", "Distinct companies contributing invoices or credits. Records grouped under a shared tax ID count once.", "numeric");
        const reach = () => add("Industries", "Distinct classified industries reached on invoices, including suggestions. Credits and unclassified companies do not add reach.");
        const leader = () => add("Leading rep", "The rep with the highest Untaxed Amount for this row after filters. Unassigned sales can lead.");
        const family = () => add("Top family", "The product family with the highest Untaxed Amount for this row after credits.");
        const docs = () => add("Invoices / credits", "Number of distinct invoices and credit notes. Each document counts once per row, even when several lines match.", "numeric");
        const industry = () => add("TradeLine classification", "Industry used for dashboard rankings. A classification can come from a review, a suggestion or a recognized Odoo tag. Correct TradeLine updates this classification only.", "companyClass");
        if (summary) {
            accounts();
            if (dim === "rep") reach();
            else leader();
            family();
        } else if (co) {
            industry();
            add("Odoo tags", "Active contact tags across linked billing records. Exclude suppliers removes the whole account if any member carries a supplier or reseller tag, including a child tag.", "companyTags");
        }
        add(this.metrics.units, "Quantity sold less credits in the product’s unit of measure. The 2025 archive uses invoice units.", "numeric", summary ? "" : "units");
        add(this.metrics.lines, "Number of matching invoice and credit lines. One document can contribute several lines.", "numeric", summary ? "" : "lines");
        if (summary) docs();
        add(inv ? "Date" : "Last sale", inv ? "Date of this invoice or credit." : "Latest matching invoice date. Credits do not move this date. A dash means only credits matched.", "numeric", summary ? "" : "last");
        if (summary) return columns;
        if (co && f.segment) {
            add("Next step", "Suggested follow-up based on the company’s purchases in the loaded period.");
            add("Net iPhones / orders", "Net iPhone units and distinct invoices with iPhone purchases across all reps for the full loaded period.");
        }
        if (inv && (!f.pins.industry || this.s.checks)) industry();
        if (co) {
            add("Tag comparison", "Checks the TradeLine classification against recognized Odoo industry tags. Open a difference to review the evidence and choose which side to correct.");
            if (!f.pins.rep) leader();
        }
        if (inv) add("Company / rep", "Billing account and the sales rep attributed to this document, with the source of that attribution.");
        if (!grouped) {
            if (dim === "product") add("Untaxed Amount / unit", "Untaxed Amount divided by Product Quantity. Shown only when quantity is positive.", "numeric");
            if (!inv) docs();
            if (!inv && !co) accounts();
            if (dim === "rep" && !exploring) reach();
            if (dim !== "family") family();
            add("Details", inv ? "Inspect the matching lines or open the original invoice or credit." : "Explore the matching records behind this row.");
        }
        return columns;
    }

    showColumnTip(event, column) {
        const button = event.currentTarget;
        const clicked = event.type === "click";
        if (this.tipButton === button && this.tipPinned) {
            if (clicked) this.closeColumnTip();
            return;
        }
        this.closeColumnTip();
        const tip = this.columnTip.el;
        this.tipButton = button;
        this.tipPinned = clicked;
        tip.textContent = column.text;
        tip.hidden = false;
        // The top layer escapes both sticky columns and horizontal scrolling.
        tip.showPopover?.();
        const box = button.getBoundingClientRect();
        const left = box.left + box.width / 2 - tip.offsetWidth / 2;
        const below = box.bottom + 8;
        const top = below + tip.offsetHeight < window.innerHeight ? below : box.top - tip.offsetHeight - 8;
        tip.style.left = Math.max(8, Math.min(left, window.innerWidth - tip.offsetWidth - 8)) + "px";
        tip.style.top = Math.max(8, top) + "px";
        this.tipEvents = new AbortController();
        const options = {capture: true, signal: this.tipEvents.signal};
        const close = () => this.closeColumnTip();
        window.addEventListener("scroll", close, options);
        window.addEventListener("resize", close, options);
        window.addEventListener("pointerdown", ev => { if (!button.contains(ev.target)) close(); }, options);
        window.addEventListener("keydown", ev => { if (ev.key === "Escape") close(); }, options);
    }

    closeColumnTip(event) {
        if (!this.tipButton || (event && event.currentTarget !== this.tipButton)) return;
        if (event?.type === "mouseleave" && this.tipPinned) return;
        this.tipEvents.abort();
        this.tipButton = null;
        this.columnTip.el.hidePopover?.();
        this.columnTip.el.hidden = true;
    }

    async startReport(previous, route) {
        this.scope = JSON.stringify([this.company.currentCompany.id, this.company.activeCompanyIds, this.today]);
        if (previous?.scope === this.scope) {
            Object.assign(this.s, previous.view, {input: previous.view.f.query,
                start: previous.dates[0], end: previous.dates[1]});
            if (Date.now() - previous.loaded < (previous.data.asOf ? 900000 : 300000)) {
                try {
                    const signatures = [previous.data.reportSignature, previous.prior?.reportSignature].filter(Boolean);
                    if (await this.orm.call("tradeline.business.dashboard", "can_resume",
                        [previous.data.scope, previous.data.mappingRevision || 0, signatures])) {
                        this.applyData(previous.data, previous.dates, previous.loaded, previous.prior, previous.priorDates);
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

    applyData(data, dates, loaded, prior = null, priorDates = null) {
        this.prior = prior;
        this.priorDates = priorDates;
        this.loadDecisions(data);
        if (prior) {
            // The supplier flag belongs to the whole tax identity in both periods.
            for (const [key, customer] of Object.entries(data.customers)) {
                const previous = prior.customers[key];
                if (previous && (previous.supplier || customer.supplier)) {
                    // Preserve provenance when the other period supplies the only matching tag.
                    if (!customer.supplier) customer.supplierFromPrior = true;
                    previous.supplier = customer.supplier = true;
                }
            }
        }
        this.scopeSignature = null;
        this.data = data;
        this.dates = dates;
        this.loaded = loaded;
        this.asOf = luxon.DateTime.fromMillis(loaded).toFormat("HH:mm");
        this.format = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});
        this.s.revision++;
    }

    get comparing() {
        return Boolean(this.prior && !this.prior.incomplete && !this.data.incomplete);
    }

    comparisonText(current, prior, count = false) {
        const diff = current - prior;
        const sign = diff > 0 ? "+" : "";
        const percent = prior > 0 ? sign + (100 * diff / prior).toFixed(1) + "% · " : "";
        return percent + sign + (count ? this.whole(diff) : this.money(diff)) + " vs prior";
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
        const priorDates = comparisonDates(s, this.today);
        if (s.busy || (s.compare && !priorDates)) return;
        s.busy = true;
        s.failure = false;
        try {
            const dates = [s.start, s.end];
            if (priorDates) opening = false;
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
            const prior = priorDates && await this.orm.call("tradeline.business.dashboard", "report", priorDates);
            if (prior && (JSON.stringify(prior.scope) !== JSON.stringify(data.scope) ||
                          prior.mappingRevision !== data.mappingRevision || prior.currency !== data.currency || prior.digits !== data.digits)) {
                throw new Error("Company access changed between periods");
            }
            if (this.dates && this.dates.join() !== dates.join()) {
                delete s.f.pins.month;
                delete s.f.pins.day;
            }
            this.applyData(data, dates, loaded, prior, priorDates);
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

    prepareScope() {
        const suppliers = this.s.f.excludeSuppliers;
        const signature = this.s.revision + "/" + suppliers;
        if (signature === this.scopeSignature) return;
        this.currentScope = resolveScope(this.data, suppliers, this.rules);
        this.profiles = prepare(this.currentScope.data);
        this.previousScope = this.prior && resolveScope(this.prior, suppliers, this.rules);
        this.priorProfiles = this.previousScope && prepare(this.previousScope.data);
        this.scopeSignature = signature;
    }

    rankSelection(filters, stacked = false) {
        this.prepareScope();
        // Supplier exceptions already resolved before computing purchase profiles.
        filters = {...filters, excludeSuppliers:false};
        const current = rank(this.currentScope.data, this.profiles, filters, stacked);
        let baseline = null;
        if (this.comparing) {
            const pins = {...filters.pins};
            for (const dim of ["day", "month"]) {
                if (pins[dim]) pins[dim] = priorKey(dim, pins[dim], this.dates, this.priorDates);
            }
            baseline = rank(this.previousScope.data, this.priorProfiles, {...filters, pins}, stacked);
            attachPrior(current, baseline, filters.dimension, this.dates, this.priorDates);
        }
        return {current, baseline};
    }

    get report() {
        const signature = JSON.stringify([this.s.revision, this.s.f, this.s.stacked]);
        if (signature !== this.signature) {
            const result = this.rankSelection(this.s.f, this.s.stacked);
            this.cached = result.current;
            this.baseline = result.baseline;
            this.panelSorts = {};
            this.s.highlight = null;
            this.s.trendZoom = this.s.trendDrag = null;
            this.s.trendSeries = "both";
            this.s.slice = 0;
            const comparison = this.baseline && {
                report: this.baseline, dates: this.priorDates,
                match: (dim, key) => priorKey(dim, key, this.dates, this.priorDates),
            };
            this.chart = visuals(this.cached, this.dates, this.data.digits, this.s.f.source, this.s.f.pins, this.today, comparison);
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

    toggleHelp() {
        if (this.guide.index >= 0) this.guideStep(-1);
        this.s.help = !this.s.help;
    }

    async openIndustries() {
        const m = this.manager;
        Object.assign(m, {busy:"Loading contact tags…", error:"", catalog:null, edit:null, preview:null, search:""});
        this.industryWindow.el.showModal();
        try {
            const catalog = await this.orm.call("tradeline.business.dashboard", "industry_manager", []);
            if (catalog.revision !== this.data.mappingRevision || catalog.company !== this.data.scope[1] ||
                this.data.incomplete || this.data.asOf || this.s.resumed) {
                await this.refresh();
            }
            if (this.s.failure || this.data.incomplete || catalog.revision !== this.data.mappingRevision ||
                catalog.company !== this.data.scope[1]) throw new Error();
            const tags = new Map(catalog.industries.map(i => [i.key, []]));
            for (const t of catalog.tags) tags.get(t.owner)?.push(t.label);
            for (const i of catalog.industries) i.tags = tags.get(i.key);
            m.catalog = catalog;
        } catch {
            m.error = "Refresh the dashboard and try again. If archive data is incomplete, select a complete 2026 period first.";
        } finally {
            m.busy = "";
        }
    }

    startIndustryDraft(row) {
        const m = this.manager;
        m.edit = row ? {key:row.key, label:row.label, original:row.label,
            selected:m.catalog.tags.filter(t => t.owner === row.key).map(t => t.key)} :
            {key:"", label:"", original:"", selected:[]};
        Object.assign(m, {search:"", error:"", filter:"all", preview:null});
    }

    industryRows() {
        const {catalog, edit, search, filter} = this.manager;
        const query = search.trim().toLowerCase();
        if (!edit) return catalog.industries.filter(i => [i.label,...i.tags].some(v => v.toLowerCase().includes(query)));
        const names = new Map(catalog.industries.map(i => [i.key,i.label]));
        const selected = new Set(edit.selected);
        return catalog.tags.map(t => ({...t, checked:selected.has(t.key), from:names.get(t.owner)}))
            .filter(t => (filter === "all" || (filter === "selected" ? t.checked : !t.owner)) &&
                [t.label,t.from || ""].some(v => v.toLowerCase().includes(query)))
            .sort((a,b) => Number(b.owner === edit.key && !!edit.key) - Number(a.owner === edit.key && !!edit.key));
    }

    backIndustry() {
        const m = this.manager;
        if (m.preview) m.preview = null;
        else Object.assign(m, {edit:null, search:""});
        m.error = "";
    }

    toggleIndustryTag(tag) {
        const e = this.manager.edit;
        e.selected = tag.checked ? e.selected.filter(k => k !== tag.key) : [...e.selected, tag.key];
    }

    async submitIndustry() {
        const m = this.manager;
        if (m.busy) return;
        const {key, label, selected} = m.edit;
        const draft = {key, label, selected:[...selected], revision:m.catalog.revision, company:m.catalog.company};
        const save = !!m.preview;
        m.busy = save ? "Saving and refreshing the dashboard…" : "Checking invoices and company classifications…";
        m.error = "";
        try {
            const model = "tradeline.business.dashboard";
            if (save) {
                await this.orm.call(model, "save_industry", [draft, m.preview.token]);
                delete this.s.f.pins.industry;
                await this.refresh();
                this.industryWindow.el.close();
                this.notify.add(this.s.failure ? "Saved. Refresh the dashboard to load your changes." :
                    "Industry saved for " + this.data.company, {type:this.s.failure ? "warning" : "success"});
                return;
            }
            const result = await this.orm.call(model, "preview_industry", [draft, ...this.dates]);
            const before = this.data.customers, after = result.customers;
            const totals = new Map();
            for (const d of this.data.docs) {
                const sum = totals.get(d.customer) || {net:0,units:0};
                for (const item of d.items) { sum.net += item.net; sum.units += item.qty; }
                totals.set(d.customer, sum);
            }
            const rows = [];
            let delta = 0, units = 0;
            for (const id of new Set([...Object.keys(before), ...Object.keys(after)])) {
                const a = before[id], b = after[id], old = totals.get(id);
                const diff = (b?.net || 0) - (old?.net || 0);
                const qty = (b?.units || 0) - (old?.units || 0);
                if (a && b && a.industry === b.industry && a.saved === b.saved && !qty && Math.abs(diff) < 0.005) continue;
                delta += diff;
                units += qty;
                rows.push({id, name:(b || a).name, prior:a?.industry, next:b?.industry,
                    oldTag:a?.saved, newTag:b?.saved, net:b?.net ?? old?.net ?? 0});
            }
            rows.sort((a,b) => Math.abs(b.net) - Math.abs(a.net));
            m.preview = {rows, delta, units, moves:result.moves, token:result.token, limit:50};
        } catch (err) {
            m.error = err.data?.message || "Could not confirm the change. Refresh and try again.";
        } finally {
            m.busy = "";
        }
    }

    openGuide() {
        if (this.guide.index >= 0) this.guideStep(-1);
        this.tagGuide.search = "";
        this.tagGuide.active = true;
        this.tagWindow.el.showModal();
        this.tagWindow.el.querySelector("input").focus();
    }

    get tagGroups() {
        const groups = this.data.tagGuide || [];
        const needle = this.tagGuide.search.trim().toLowerCase();
        if (!needle) return groups;
        return groups.filter(g => [g.sector || "No industry mapping", ...g.tags]
            .some(label => label.toLowerCase().includes(needle)));
    }

    splitCancel() {
        if (this.split.detail) this.splitBack();
        else this.splitWindow.el.close();
    }

    startGuide() {
        const steps = [
            [".periodBar > .dateFields", "Choose your dates", "Edit From and To and select Apply. For a quick range, choose a calendar or Apple fiscal year and a quarter."],
            [".supplierFilter", "Check who counts", "Exclude suppliers removes accounts tagged as suppliers or resellers, including billing records with a shared tax ID. A retail or technology tag alone keeps the account visible."],
            [".comparisonOptions", "Compare two periods", "Choose Last year, Previous period or Custom dates. Open Side by side to compare Untaxed Amount, Product Quantity and Count. Select a name to see its invoices and credits."],
            [".metrics", "Read the totals", "Vendor = ABM and Customer Type = Company apply to every line. Credits reduce Untaxed Amount and Product Quantity. Count includes both invoice and credit lines."],
            [".graphs", "Explore a change", "Select a date on the line to inspect invoices, a slice to explore a product family or an industry to see its companies."],
            [".board", "Check a company", "Open Companies to compare TradeLine classification with Odoo tags. Expand the company to see which billing record supplied a tag."],
            [".filters", "Find the right rows", "Use search and filters to narrow the report. In Products, group by family for subtotals. Use the question marks for definitions."],
        ];
        this.guide.steps = steps.filter(([selector]) => this.root.el.querySelector(selector));
        this.s.help = false;
        this.guideStep(0);
    }

    guideStep(index) {
        const root = this.root.el;
        root.querySelector(".tourFocus")?.classList.remove("tourFocus");
        const step = this.guide.steps[index];
        if (!step) {
            this.guide.index = -1;
            root.querySelector(".helpToggle")?.focus();
            return;
        }
        this.guide.index = index;
        // Wait for Owl to mount the guide before moving focus.
        requestAnimationFrame(() => requestAnimationFrame(() => {
            if (!this.root.el || this.guide.index !== index) return;
            const target = root.querySelector(step[0]);
            const card = root.querySelector(".businessGuide");
            if (!target || !card) return;
            target.classList.add("tourFocus");
            target.scrollIntoView({block:"start", inline:"nearest"});
            const box = target.getBoundingClientRect();
            card.classList.toggle("above", box.top > window.innerHeight / 2);
            card.querySelector(".primary").focus({preventScroll:true});
        }));
    }

    expandChart(key, ev) {
        this.chartReturn = ev.currentTarget;
        this.originalChart = {
            data: this.data, dates: this.dates, prior: this.prior, priorDates: this.priorDates,
            legend: JSON.parse(JSON.stringify(this.s.f.legend)), scroll: this.root.el.scrollTop,
        };
        Object.assign(this.canvas, {key, scale:100, full:false, error:""});
        this.canvasChanged = () => {
            this.canvas.full = document.fullscreenElement === this.canvasRef.el;
        };
        document.addEventListener("fullscreenchange", this.canvasChanged);
        requestAnimationFrame(() => requestAnimationFrame(() => {
            this.canvasRef.el?.querySelector(".canvasClose")?.focus();
        }));
    }

    async fullChart() {
        const panel = this.canvasRef.el;
        try {
            if (document.fullscreenElement === panel) await document.exitFullscreen();
            else await panel.requestFullscreen();
        } catch {
            this.canvas.error = "Browser full screen is unavailable. The expanded chart is still active.";
        }
    }

    chartBounds(dates) {
        const {day, month} = this.s.f.pins;
        if (day) return [day, day];
        if (!month) return dates;
        const last = luxon.DateTime.fromISO(month + "-01").endOf("month").toISODate();
        return [dates[0] > month + "-01" ? dates[0] : month + "-01", dates[1] < last ? dates[1] : last];
    }

    chartDays(days) {
        const [lo, hi] = this.chartBounds(this.originalChart.dates);
        const start = luxon.DateTime.fromISO(hi).minus({days:days - 1}).toISODate();
        this.previewRange(start > lo ? start : lo, hi);
    }

    previewRange(from, to) {
        const base = this.originalChart;
        const [lo, hi] = this.chartBounds(base.dates);
        if (!from || !to || from < lo || to > hi || from > to) {
            this.canvas.error = "Choose dates in the loaded range, with From on or before To.";
            return;
        }
        this.canvas.error = "";
        const dates = [from, to];
        const limit = (data, bounds) => ({...data,
            docs: data.docs.filter(doc => doc.date >= bounds[0] && doc.date <= bounds[1])});
        let prior = base.prior, priorDates = base.priorDates;
        if (prior && (from !== base.dates[0] || to !== base.dates[1])) {
            // Compare like day offsets. Never count unloaded dates as zero sales.
            const [a,b] = dates.map(date => priorKey("day", date, base.dates, base.priorDates));
            if (b <= base.priorDates[1]) {
                priorDates = [a,b];
                prior = limit(prior, priorDates);
            } else {
                prior = priorDates = null;
                this.canvas.error = "The selected dates extend beyond the loaded comparison. Showing current sales only.";
            }
        }
        this.applyData(limit(base.data, dates), dates, this.loaded, prior, priorDates);
        this.s.highlight = this.s.trendZoom = null;
        this.s.trendSeries = "both";
    }

    resetChart() {
        const base = this.originalChart;
        this.s.f.legend = JSON.parse(JSON.stringify(base.legend));
        this.applyData(base.data, base.dates, this.loaded, base.prior, base.priorDates);
        this.canvas.scale = 100;
        this.canvas.error = "";
        this.s.highlight = this.s.trendZoom = null;
        this.s.trendSeries = "both";
    }

    closeChart(keep = false) {
        if (!this.canvas.key) return;
        document.removeEventListener("fullscreenchange", this.canvasChanged);
        if (document.fullscreenElement === this.canvasRef.el) document.exitFullscreen().catch(() => {});
        const base = this.originalChart;
        if (!keep) {
            this.resetChart();
        } else if (base.dates.join() !== this.dates.join()) {
            Object.assign(this.s, {quarter:"custom", start:this.dates[0], end:this.dates[1]});
            // Preserve a matching date preset so later period changes still track it.
            if (!this.prior) this.s.compare = "";
            else if (comparisonDates(this.s, this.today)?.join() !== this.priorDates.join()) {
                Object.assign(this.s, {compare:"custom", compareFrom:this.priorDates[0], compareTo:this.priorDates[1]});
            }
            this.s.history = [];
            this.trail = [];
            this.step = 0;
            this.trailId = crypto.randomUUID();
            this.changed();
        }
        this.canvas.key = "";
        this.originalChart = null;
        if (keep) requestAnimationFrame(() => this.chartReturn?.focus({preventScroll:true}));
        if (!keep) requestAnimationFrame(() => {
            if (!this.root.el) return;
            this.root.el.scrollTop = base.scroll;
            this.chartReturn?.focus({preventScroll:true});
        });
    }

    chartKeys(ev) {
        if (this.canvas.key && ev.key === "Escape" && !this.canvas.full) {
            ev.preventDefault();
            this.closeChart();
        }
    }

    comparisonRange(bounds) {
        const fmt = new Intl.DateTimeFormat("en-GB", {day:"numeric", month:"short", year:"numeric", timeZone:"UTC"});
        return fmt.formatRange(...bounds.map(day => new Date(day + "T00:00:00Z")));
    }

    openSplit() {
        const key = this.s.f.dimension;
        Object.assign(this.split, {
            by: !this.s.stacked && this.splitKeys.includes(key) ? key : "family",
            page:0, search:"", sort:"net", active:true, measure:"net", status:"all", detail:null,
        });
        this.splitWindow.el.showModal();
    }

    splitEntry(key, label, now, then) {
        const delta = ((now?.cents || 0) - (then?.cents || 0)) / (10 ** this.data.digits);
        const units = (now?.units || 0) - (then?.units || 0);
        const lines = (now?.lines || 0) - (then?.lines || 0);
        const value = {net:delta, units, lines}[this.split.measure];
        const prior = then?.[this.split.measure];
        const percent = prior > 0 ? value / prior * 100 : null;
        const status = !then ? "current" : !now ? "prior" : value > 0 ? "up" : value < 0 ? "down" : "same";
        return {key, label, now, then, delta, units, lines, value, percent, status};
    }

    get sideBySide() {
        const {by, search, sort, page, measure, status} = this.split;
        const signature = JSON.stringify([this.signature, by, measure]);
        if (this.splitSignature !== signature) {
            const {current, baseline} = this.rankSelection({...this.s.f, dimension: by,
                groupBy: "", metric: "net", secondary: "", asc: false});
            const entries = new Map();
            for (const [side, report] of [["now", current], ["then", baseline]]) {
                for (const row of report.rows) {
                    if (!entries.has(row.key)) entries.set(row.key, {key: row.key, label: row.label});
                    entries.get(row.key)[side] = row;
                }
            }
            this.splitRows = Array.from(entries.values(), r => this.splitEntry(r.key, r.label, r.now, r.then));
            this.splitTotal = this.splitEntry("", "Report total", current.total, baseline.total);
            this.splitSignature = signature;
        }
        const needle = search.trim().toLowerCase();
        const counts = {all:0,current:0,prior:0,up:0,down:0,same:0};
        const matches = name => {
            if (!name) return false;
            const text = by === "company" ? comparisonName(name) : name.toLowerCase();
            return by === "company" && needle === "2b" ? /\b2b\b/.test(text) : text.includes(needle);
        };
        const rows = this.splitRows.filter(r => {
            if (needle && ![r.label, r.then?.label,
                ...(by === "company" ? [...(r.now?.customer.aliases || []), ...(r.then?.customer.aliases || [])] : [])
            ].some(matches)) return false;
            counts.all++;
            counts[r.status]++;
            return status === "all" || r.status === status;
        });
        const score = r => sort === "net" ? r.now?.[measure] || 0 : sort === "prior" ? r.then?.[measure] || 0 :
            sort === "up" ? r.value : sort === "down" ? -r.value : Math.abs(r.value);
        rows.sort((a, b) => score(b) - score(a) || a.label.localeCompare(b.label));
        const sum = side => {
            const cents = rows.reduce((n,r) => n + (r[side]?.cents || 0), 0);
            const units = rows.reduce((n,r) => n + (r[side]?.units || 0), 0);
            const lines = rows.reduce((n,r) => n + (r[side]?.lines || 0), 0);
            const base = this.splitTotal[side].cents;
            return {cents, units, lines, net:cents / (10 ** this.data.digits), share:base > 0 ? cents / base * 100 : null};
        };
        const total = needle || status !== "all" ?
            this.splitEntry("", "Matching total", sum("now"), sum("then")) : this.splitTotal;
        return {total, counts, matches:rows, rows:rows.slice(page * 25, (page + 1) * 25),
            maximum:rows.reduce((v,r) => Math.max(v,Math.abs(r.value)),0),
            count:rows.length, pages:Math.max(1, Math.ceil(rows.length / 25))};
    }

    updateSplit(key, value) {
        this.split[key] = value;
        if (key !== "page") this.split.page = 0;
        if (key === "by") Object.assign(this.split, {status:"all",search:""});
        this.splitWindow.el.querySelector(".splitScroll").scrollTop = 0;
    }

    splitInvoices(row) {
        const pins = {...this.s.f.pins, [this.split.by]:row.key};
        const {current, baseline} = this.rankSelection({...this.s.f, pins, dimension:"invoice",
            metric:"last", groupBy:"", asc:false, secondary:""});
        this.splitScrollTop = this.splitWindow.el.querySelector(".splitScroll").scrollTop;
        this.splitFocus = [...this.splitWindow.el.querySelectorAll(".splitDrill")].indexOf(document.activeElement);
        this.split.detail = {label:row.label, page:0, now:current.rows, then:baseline.rows,
            pages: Math.max(1,Math.ceil(Math.max(current.rows.length,baseline.rows.length)/15))};
        requestAnimationFrame(() => requestAnimationFrame(() =>
            this.splitWindow.el?.querySelector(".splitTrail button")?.focus({preventScroll:true})));
    }

    splitBack() {
        this.split.detail = null;
        requestAnimationFrame(() => requestAnimationFrame(() => {
            const scroll = this.splitWindow.el?.querySelector(".splitScroll");
            if (scroll) {
                scroll.scrollTop = this.splitScrollTop;
                scroll.querySelectorAll(".splitDrill")[this.splitFocus]?.focus({preventScroll:true});
            }
        }));
    }

    exportSplit() {
        const view = this.sideBySide;
        const currency = this.data.currency;
        const records = [[dimensions[this.split.by], "Prior label", "Period presence", "Current Untaxed Amount " + currency,
            "Prior Untaxed Amount " + currency, "Untaxed Amount change " + currency,
            "Current Product Quantity", "Prior Product Quantity", "Product Quantity change",
            "Current Count", "Prior Count", "Count change",
            "Current sales share (%)", "Prior sales share (%)", "Current from", "Current to",
            "Prior from", "Prior to", "Inclusion rules"]];
        for (const r of view.matches) {
            records.push([r.label,r.then?.label,!r.now ? "Prior only" : !r.then ? "Current only" : "Both",
                r.now?.net,r.then?.net,r.delta,r.now?.units,r.then?.units,r.units,
                r.now?.lines,r.then?.lines,r.lines,r.now?.share,r.then?.share,
                ...this.dates,...this.priorDates,this.scopeLabel()]);
        }
        this.saveCsv(records, "comparison-" + this.split.by);
    }

    get trendPlot() {
        return trendWindow(this.chart.periods, this.s.trendZoom, this.s.trendSeries);
    }

    toggleTrend(series) {
        const other = series === "current" ? "prior" : "current";
        this.s.highlight = null;
        this.s.trendSeries = this.s.trendSeries === "both" ? other : "both";
    }

    adjustTrend(action) {
        const {start, count} = this.trendPlot;
        const total = this.chart.periods.length;
        this.s.highlight = null;
        if (action === "reset") {
            this.s.trendZoom = null;
            return;
        }
        const size = action === "in" ? Math.max(2, Math.ceil(count / 2)) :
            action === "out" ? Math.min(total, count * 2) : count;
        const step = Math.max(1, Math.floor(count / 2));
        const delta = action === "earlier" ? -step : action === "later" ? step : Math.floor((count - size) / 2);
        this.s.trendZoom = size >= total ? null : {start: Math.max(0, Math.min(total - size, start + delta)), count: size};
    }

    startTrendDrag(ev) {
        if (ev.button !== 0 || !ev.isPrimary) return;
        const {count, start} = this.trendPlot;
        if (count <= 2) return;
        const rect = ev.currentTarget.getBoundingClientRect();
        this.trendPointer = {id:ev.pointerId, x:ev.clientX, rect, start, count};
    }

    moveTrendDrag(ev) {
        const p = this.trendPointer;
        if (!p || ev.pointerId !== p.id || !(ev.buttons & 1)) return;
        if (!this.s.trendDrag && Math.abs(ev.clientX - p.x) < 7) return;
        // Only capture after crossing the threshold, so a click still reaches
        // the individual invoice point. A drag finishes on the SVG itself.
        if (!this.s.trendDrag) ev.currentTarget.setPointerCapture(p.id);
        const index = x => Math.max(0, Math.min(p.count - 1,
            Math.round(((x - p.rect.left) * 500 / p.rect.width - 8) * (p.count - 1) / 484)));
        const a = index(p.x), b = index(ev.clientX);
        const first = Math.min(a,b), last = Math.max(a,b);
        this.s.trendDrag = {start:p.start + first, count:last - first + 1,
            x:8 + first * 484 / (p.count - 1), width:(last - first) * 484 / (p.count - 1)};
    }

    endTrendDrag(ev) {
        if (ev.pointerId !== this.trendPointer?.id) return;
        const drag = this.s.trendDrag;
        if (drag && drag.count > 1 && ev.type === "pointerup") {
            this.s.trendZoom = {start:drag.start, count:drag.count};
            this.s.highlight = null;
        }
        this.s.trendDrag = this.trendPointer = null;
    }

    get dayAverage() {
        if (this.data.incomplete || !this.chart.daily) return null;
        const days = this.trendPlot.periods.filter(day => day.complete);
        if (!days.length) return null;
        return this.money(days.reduce((total, day) => total + day.value, 0) / days.length);
    }

    get movement() {
        if (this.data.incomplete) return null;
        const complete = this.trendPlot.periods.filter(m => m.complete);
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
        this.s.f = {...defaults(), excludeSuppliers:this.s.f.excludeSuppliers};
        this.s.stacked = true;
        this.s.sorts = {rep: "breadth", industry: "net"};
        this.s.charts = true;
        this.s.filters = this.s.checks = this.s.advanced = this.s.opportunities = false;
        this.changed();
    }

    changed() {
        this.s.limits = {rep: 8, industry: 8};
        this.s.editor = "";
        this.s.page = 0;
        this.s.collapsed = [];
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

    trendKey(event, point) {
        if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            if (this.s.trendSeries !== "prior") this.focus(this.chart.periodKey, point.key);
        } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
            event.preventDefault();
            const target = event.currentTarget;
            const next = event.key === "ArrowLeft" ? target.previousElementSibling : target.nextElementSibling;
            if (next?.matches("g")) next.focus();
        }
    }

    sliceAt(event) {
        const box = event.currentTarget.getBoundingClientRect();
        const dx = event.clientX - box.left - box.width / 2;
        const dy = event.clientY - box.top - box.height / 2;
        if (Math.hypot(dx, dy) < box.width * 0.34) return this.s.slice;
        const angle = (Math.atan2(dx, -dy) / (2 * Math.PI) + 1) % 1;
        let end = 0;
        for (const [i, slice] of this.chart.slices.entries()) {
            end += slice.percent;
            if (angle * 100 < end) return i;
        }
        return 0;
    }

    pickSlice(event) {
        const slice = this.chart.slices[this.sliceAt(event)];
        if (slice) return slice.other ? this.switchView("family") : this.focus("family", slice.key);
    }

    get viewTitle() {
        return this.inQueue ? this.reviewFilter[1] : this.s.stacked ? "All rankings" : dimensions[this.s.f.dimension];
    }

    captureView() {
        const {f, page, pageSize, collapsed, advanced, stacked, sorts, limits, charts, filters, checks, expanded} = this.s;
        const root = this.root.el;
        const pins = this.pins;
        const label = pins.length ? pins[pins.length - 1].label : "";
        const title = (label ? label.slice(0, 32) + (label.length > 32 ? "…" : "") + " · " : "") +
            this.viewTitle + (page ? " · " + (page + 1) : "");
        return {title, view: JSON.parse(JSON.stringify({
            f, page, pageSize, collapsed, advanced, stacked, sorts, limits, charts, filters, checks, expanded,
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
        const suppliers = this.s.f.excludeSuppliers;
        Object.assign(this.s, JSON.parse(JSON.stringify(view)), {
            input: view.f.query, editor: "", history: this.trail.slice(0, this.step).map(({title}) => ({title})),
        });
        this.s.f.excludeSuppliers = suppliers;
        this.s.page = Math.min(view.page, this.tablePage.pages - 1);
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
        if (this.canvas.key) this.closeChart(true);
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

    get sortMetrics() {
        const options = {...this.metrics};
        const dim = this.s.f.dimension;
        if (dim === "company") Object.assign(options, {phones:"Net iPhones", orders:"iPhone orders"});
        if (dim === "company" || dim === "invoice") delete options.accounts;
        if (dim === "invoice") options.last = "Date";
        if (dim !== "rep") delete options.breadth;
        return options;
    }

    sortBy(field) {
        const f = this.s.f;
        f.asc = f.metric === field ? !f.asc : field === "label";
        f.metric = field;
        if (f.secondary === field) f.secondary = "";
        this.changed();
    }

    get tablePage() {
        const {page, pageSize, collapsed} = this.s;
        const report = this.report;
        let entries = report.rows;
        // A collapsed group occupies one slot. Repeat subtotals across pages
        // without including them in product counts or invoice reconciliation.
        if (collapsed.length) {
            const hidden = new Set(collapsed);
            entries = [];
            for (const row of report.rows) {
                if (!hidden.has(row.groupKey)) entries.push(row);
                else if (entries.at(-1) !== row.group) entries.push(row.group);
            }
        }
        const pages = Math.max(1, Math.ceil(entries.length / pageSize));
        const start = Math.min(page, pages - 1) * pageSize;
        const rows = [];
        let last;
        for (const row of entries.slice(start, start + pageSize)) {
            if (row.group && row.group !== last) rows.push(row.group);
            last = row.group;
            rows.push(row);
        }
        return {rows, pages};
    }

    toggleSubtotal(key) {
        const hidden = this.s.collapsed;
        if (hidden.includes(key)) hidden.splice(hidden.indexOf(key), 1);
        else hidden.push(key);
        this.s.page = Math.min(this.s.page, this.tablePage.pages - 1);
    }

    percent(value, signed = false) {
        if (value == null) return "—";
        const text = Math.abs(value) > 0 && Math.abs(value) < 0.05 ? "<0.1" : Math.abs(value).toFixed(1);
        return (value < 0 ? "−" : signed && value > 0 ? "+" : "") + text + "%";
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
        if (this.canvas.key) this.closeChart(true);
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
        this.s.f = {...defaults(), excludeSuppliers: this.s.f.excludeSuppliers};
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

    legendChoices(dim) {
        const keys = new Set([...this.cached.choices[dim], ...(this.baseline?.choices[dim] || []),
            ...(this.s.f.legend[dim]?.keys || [])]);
        return [...keys].sort((a, b) => a.localeCompare(b));
    }

    legendLabel(dim) {
        const rule = this.s.f.legend[dim];
        if (!rule) return "";
        const name = dim === "family" ? "families" : "industries";
        if (!rule.keys.length) return "No " + name;
        return (rule.include ? "Only " : "Excluding ") +
            (rule.keys.length > 2 ? rule.keys.length + " " + name : rule.keys.join(", "));
    }

    legendChecked(dim, key) {
        const rule = this.s.f.legend[dim];
        return !rule || rule.keys.includes(key) === rule.include;
    }

    toggleLegend(dim, keys) {
        const rule = this.s.f.legend[dim];
        const include = Boolean(rule?.include);
        const selected = new Set(rule?.keys);
        for (const key of keys) {
            if (selected.has(key)) selected.delete(key);
            else selected.add(key);
        }
        this.s.f.legend[dim] = !include && !selected.size ? null : {include, keys:[...selected]};
        this.changed();
    }

    onlyLegend(dim, key) {
        this.s.f.legend[dim] = {include:true, keys:[key]};
        this.changed();
    }

    resetLegend(dim) {
        if (dim) this.s.f.legend[dim] = null;
        else this.s.f.legend = {family:null, industry:null};
        this.changed();
    }

    get reviewFilter() {
        const {flag} = this.s.f;
        return unclassifiedFilters.includes(flag) ? reviewFilters[0] : reviewFilters.find(row => row[0] === flag);
    }

    get inQueue() {
        return !this.s.stacked && this.s.f.dimension === "company" && Boolean(this.reviewFilter);
    }

    get reviewScope() {
        // Count the same customers as the ranking, independent of the current review tab.
        const filters = {...this.s.f, flag: ""};
        const signature = JSON.stringify([this.s.revision, filters]);
        if (signature !== this.reviewSignature) {
            this.prepareScope();
            const {total} = rank(this.currentScope.data, this.profiles, {...filters, excludeSuppliers:false});
            this.reviewCounts = reviewFilters.map(([key, label, field]) => ({key, label, count:total[field].size}));
            this.reviewSignature = signature;
        }
        return this.reviewCounts;
    }

    reviewBy(flag) {
        if (this.inQueue && flag === this.s.f.flag) return;
        this.saveView();
        this.s.f.flag = flag;
        this.tab("company");
    }

    navigate(key) {
        if (key === "queue") return this.reviewBy("research");
        if (!this.inQueue && key === (this.s.stacked ? "overview" : this.s.f.dimension)) return;
        this.saveView();
        if (this.inQueue || unclassifiedFilters.includes(this.s.f.flag)) this.s.f.flag = "";
        this.tab(key);
        if (key === "product" && !this.s.f.pins.family) this.s.f.groupBy = "family";
    }

    tab(key) {
        this.s.stacked = key === "overview";
        if (this.s.stacked) key = "company";
        requestAnimationFrame(() => {
            const el = this.board.el;
            if (el) el.scrollIntoView({block:"start"});
            el?.querySelectorAll(".scroll").forEach(table => table.scrollTo(0, 0));
            const steps = el?.querySelector(".steps");
            if (steps) steps.scrollLeft = steps.scrollWidth;
        });
        Object.assign(this.s.f, {
            dimension:key, metric:this.s.sorts[key] || (key === "invoice" ? "last" : "net"),
            asc:false, secondary:"", secondaryAsc:false, groupBy:"", groupMetric:"net", groupAsc:false,
        });
        this.s.advanced = false;
        this.changed();
    }

    drill(row, next) {
        const dim = this.s.f.dimension;
        if (dim === "invoice") return this.open(row.doc);
        this.saveView();
        if (row.group) this.s.f.pins[this.s.f.groupBy] = row.groupKey;
        this.s.f.pins[row.subtotal ? this.s.f.groupBy : dim] = row.key;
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
        s.member = 0;
        s.expanded = s.expanded === row.key ? "" : row.key;
    }

    warning(c) {
        return c.comparison === "Missing in Odoo" ? "No industry tag" : c.comparison;
    }

    supplierRecords(row) {
        const c = row.customer;
        if (!c.supplier) return [];
        const source = c.supplierFromPrior ? this.prior?.customers[row.key] : c;
        return source?.supplierLinks || (source ? (source.members || [source]).filter(member => member.supplier) : []);
    }

    reviewTarget(row) {
        return row.customer.members?.[this.s.member] || row.customer.members?.[0] || row.customer;
    }

    async editIndustry(row, quick = false) {
        const s = this.s;
        if (s.expanded !== row.key) s.member = 0;
        const c = this.reviewTarget(row);
        const revision = s.revision;
        s.expanded = row.key;
        s.editor = "";
        const options = await this.orm.call("tradeline.business.dashboard", "review_choices", [c.partner]);
        if (s.expanded !== row.key || s.revision !== revision || this.reviewTarget(row) !== c) return;
        s.choices = options;
        const target = c.status === "Tentative" ? c.hints : c.industry;
        const proposed = options.find(o => o.name.toLowerCase() === target.toLowerCase());
        s.selection = c.industry === "Unclassified" ? "" : String(proposed?.id || "");
        s.editor = row.key;
        if (quick && proposed && !["Tagged", "Tentative"].includes(c.status)) this.confirmIndustry(row, true);
    }

    confirmIndustry(row, sync = false) {
        const s = this.s;
        const c = this.reviewTarget(row);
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
            body: (sync ? "Update tags for " + c.name + ". Tradeline classification stays independent. " : "Rank " + c.name + " under " + selected.name + " across all periods. ") +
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
                    if (sync || this.prior || row.customer.members || !update?.audit || !this.data.customers[row.key]) {
                        await this.refresh();
                        this.notify.add(s.failure ? "Saved. Refresh to reload the report." :
                            c.name + (sync ? " · Odoo tags updated" : " · Tradeline classification saved"),
                            {type: s.failure ? "warning" : "success"});
                        return;
                    }
                    const current = this.data.customers[row.key];
                    const oldIndustry = current.industry;
                    Object.assign(current, update, {research: ""});
                    for (const doc of this.data.docs) {
                        if (doc.keys && doc.customer === row.key) doc.keys.industry = update.industry;
                    }
                    s.revision++;
                    s.editor = s.expanded = "";
                    s.page = Math.min(s.page, this.tablePage.pages - 1);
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

    money(n) {
        return this.format.format(n);
    }

    whole(n) {
        return n.toLocaleString("en-US");
    }

    async excel() {
        const s = this.s;
        if (s.exporting) return;
        s.exporting = true;
        try {
            const f = s.f;
            const report = this.report;
            const rows = dimension => dimension === f.dimension ? report.rows : report.boards[dimension] ||
                this.rankSelection({...f, dimension, metric: dimension === "rep" ? "breadth" : "net",
                    asc:false, secondary:"", groupBy:""}).current.rows;
            const performance = r => [r.share, r.prior ?? null, r.change ?? null];
            const summary = r => [r.rank, r.label, r.net, r.count, r.credits, r.units, r.accounts,
                r.breadth, r.top, r.last || "", r.leadingRep, ...performance(r)];
            const chart = this.chart;
            const scope = [dimensions[f.dimension], this.metrics[f.metric] || (f.metric === "orders" ? "iPhone orders" : "Net iPhones"),
                this.segmentLabel || "All purchases",
                this.scopeLabel(), this.currentScope.totals.partial && "Partial invoices · split amounts prorated" || "",
                ...["family", "industry"].filter(dim => f.legend[dim]).map(dim =>
                    this.panelNames[dim] + (f.legend[dim].include ? " included " : " excluded ") + f.legend[dim].keys.join(", ")),
                f.groupBy && "Grouped by " + this.productGroups[f.groupBy],
                this.comparing && "Prior Untaxed Amount " + this.priorDates.join(" to "),
                f.source, f.flag, f.query, f.differences ? "Reconciliation differences" : "",
                ...this.pins.map(p => dimensions[p.key] + " / " + p.label)].filter(Boolean).join(" · ");
            const payload = {
                version:2, company:this.data.company, currency:this.data.currency, digits:this.data.digits,
                period:this.dates.join(" to "), scope, notes:[...this.data.notes, this.data.asOf ? "Snapshot " + this.data.asOf + " UTC" : ""].join(" ").trim(),
                metrics:[report.total.net, report.total.accounts, report.total.count,
                    report.total.credits, this.data.incomplete ? "Paused" : report.leads, report.reviews],
                ranking:report.rows.map(r => [...summary(r), r.phones ?? "", r.orders ?? "", r.groupKey ?? "", r.group?.net ?? ""]),
                reps:rows("rep").map(summary),
                months:chart.periods.map(m => [m.key, m.value]),
                families:chart.families.map(r => [r.key, r.value]),
                mix:chart.slices.map(r => [r.key, r.value]),
                sectors:chart.industries.map(r => [r.key, r.value]),
                customers:rows("company").map(r => {
                    const c = r.customer, p = this.profiles.get(r.key);
                    return [r.label, c.industry, r.net, r.leadingRep, opportunity(p),
                        p.qty.iPhone || 0, p.phoneOrders.size, p.lastPhone, [...p.bought].join(", "),
                        c.saved, c.hints, c.status, c.evidence, r.key,
                        c.audit?.by || "", c.audit?.date || "", c.audit?.previous || "", c.audit?.chosen || "", c.origin, c.comparison, c.reference || "", c.confidence || "", (c.tags || []).join(" | "), ...performance(r)];
                }),
                lines:rows("invoice").flatMap(r => r.items.map(i => [
                    r.doc.date, r.label, r.doc.source, r.doc.refund ? "Credit" : "Invoice",
                    r.customer.name, r.customer.industry, r.doc.keys.rep, r.doc.branch,
                    i.product, i.itemCode || i.sku, i.family, i.raw, i.category, i.basis, i.qty, i.net,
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
        const records = [["Rank", dimensions[dim], "Untaxed Amount", "Currency", "Product Quantity", "Count",
            "Invoices", "Credits", "Accounts", "Industries", "Leading family", "Latest purchase",
            "Odoo industry (tags)", "Suggested industry", "Status", "Customer ID",
            "Invoice source", "Invoice ID", "Leading rep by Untaxed Amount", "Start", "End", "Tradeline industry", "Classified by", "Tag comparison", "Public source", "Confidence", "Evidence", "Odoo tags",
            "Market share (%)", "Group", "Group Untaxed Amount", "Inclusion rules"]];
        if (this.comparing && dim !== "invoice") records[0].push("Prior Untaxed Amount", "Change (%)", "Prior start", "Prior end");
        if (dim === "invoice") records[0].push("Rep source", "Unverified archive salesperson");
        if (dim === "product") records[0].push("SKU", "Categories", "Untaxed Amount per unit");
        for (const r of this.report.rows) {
            const c = ["company", "invoice"].includes(dim) ? r.customer : null;
            const doc = dim === "invoice" ? r.doc : null;
            records.push([r.rank, r.label, r.net, this.data.currency, r.units, r.lines, r.count, r.credits, r.accounts, r.breadth,
                r.top, r.last, c?.saved, c?.hints, c?.status,
                c && r.doc.customer, doc?.source, doc?.id, doc?.keys.rep || r.leadingRep, ...this.dates, c?.industry, c?.origin, c?.comparison, c?.reference, c?.confidence, c?.evidence, c?.tags?.join(" | "),
                r.share, r.groupKey, r.group?.net, this.scopeLabel()]);
            if (this.comparing && !doc) records.at(-1).push(r.prior, r.change, ...this.priorDates);
            if (doc) records[records.length - 1].push(doc.repSource, doc.repHint);
            if (dim === "product") records[records.length - 1].push(r.sku, [...r.categories].join(" | "),
                r.units > 0 ? (r.net / r.units).toFixed(this.data.digits) : "");
        }
        this.saveCsv(records, dim);
    }

    saveCsv(records, dim) {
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
Object.assign(Business.prototype, periodControls, scopeControls, contactControls);
registry.category("actions").add("tradeline_business.dashboard", Business);
