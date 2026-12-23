/** @odoo-module **/
import { Component, onMounted, onWillUnmount, useRef, onPatched, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { WeeklyReview } from "./weekly_review";
import { WeeklyCharts } from "./weekly_charts";
import { prepareRows, summarize } from "./weekly_data";

const unique = (rows, key) => [...new Set(rows.map(r => r[key]))];
const model = "tradeline.weekly.allocation";
const defaults = () => ({
    sort:"", sku:"", from:"", to:"", mode:"", grouped:true, account:"", classification:"", dateError:"",
    calendar:"apple", year:"", quarter:"", month:"", week:"", compare:"", segment:"", group:"",
    type:"", family:"", query:"", view:"start", page:0, metric:"amount", status:"", industry:"", company:"", product:"", branch:"",
});
const money = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});

export class Weekly extends Component {
    static components = { WeeklyCharts, WeeklyReview };
    static template = "tradeline_business.Weekly";
    setup() {
        this.s = useState(defaults());
        this.sync = useState({revision:0, offline:false});
        this.views = {start:"Weeks", segment:"Segments", group:"Customer mix", type:"ASIR types",
            company:"Companies", classification:"Classifications", industry:"Industries", family:"Families", product:"Products", sku:"SKUs", branch:"Branches", line:"Source lines"};
        this.orm = useService("orm");
        this.history = useState([]);
        this.main = useRef("main");
        this.grid = useRef("grid");
        onPatched(() => {
            if (this.restore) {
                if (this.grid.el) this.grid.el.scrollTop = this.restore.grid;
                this.main.el.scrollTop = this.restore.top;
                this.restore = null;
            }
        });
        onWillStart(async () => {
            this.data = await this.orm.call(model, "weekly_dashboard", []);
            this.prepare();
            this.sync.revision = this.data.revision;
            this.reset();
        });
        const refresh = () => this.refreshReview();
        let timer;
        onMounted(() => {
            timer = setInterval(refresh, 5000);
            document.addEventListener("visibilitychange", refresh);
        });
        onWillUnmount(() => {
            clearInterval(timer);
            document.removeEventListener("visibilitychange", refresh);
        });
    }
    prepare() {
        const {rows, aliases, config} = this.data;
        const groups = new Map();
        for (const group of aliases) {
            const sorted = [...group].sort((a,b) => a.length-b.length);
            for (const name of sorted) groups.set(name, sorted[0]);
        }
        this.unclassified = Object.values(config.assignments).filter(v => !v).length;
        this.config = config;
        const enrich = (r, calendarView) => {
            const classification = config.assignments[r.company] || "";
            const industry = config.classifications[classification] || "Unclassified";
            if (industry !== r.industry || (classification && classification !== industry)) {
                r.evidence = "Reviewed in Apple Reporting · " + (classification || "Unassigned");
                r.status = classification ? "Reviewed" : "Unclassified";
            }
            return {...r, industry, classification:classification || "Unclassified", calendarView, groupName:groups.get(r.company) || r.company,
                label:calendarView ? "Week of " + r.start : r.label};
        };
        this.rows = prepareRows(rows, false).map(r => enrich(r,true));
        this.appleRows = prepareRows(rows).map(r => enrich(r,false));
        this.min = this.rows[0]?.day;
        this.max = this.rows.at(-1)?.day;
    }
    applySnapshot(data) {
        this.data = data;
        this.prepare();
        this.sync.revision = data.revision;
        this.sync.offline = false;
        // Keep active filters unless a classification or industry was renamed.
        const valid = state => {
            if (state.industry && state.industry !== "Unclassified" && !data.config.industries.includes(state.industry)) state.industry = "";
            if (state.classification && state.classification !== "Unclassified" && !Object.hasOwn(data.config.classifications, state.classification)) state.classification = "";
            state.page = 0;
        };
        valid(this.s);
        for (const item of this.history) valid(item.state);
    }
    async refreshReview() {
        if (this.polling || this.saving || document.hidden) return;
        this.polling = true;
        try {
            const revision = await this.orm.call(model, "weekly_revision", []);
            if (!this.saving && revision > this.data.revision) {
                const data = await this.orm.call(model, "weekly_dashboard", []);
                // Never install a stale response after a concurrent local save.
                if (!this.saving && data.revision > this.data.revision) this.applySnapshot(data);
            }
            this.sync.offline = false;
        } catch {
            this.sync.offline = true;
        } finally {
            this.polling = false;
        }
    }
    async saveReview(config, baseRevision) {
        if (this.saving || baseRevision !== this.data.revision) {
            throw new Error("The report changed. Review the latest classifications and try again.");
        }
        this.saving = true;
        try {
            const revision = await this.orm.call(model, "save_weekly_review", [config,baseRevision]);
            this.applySnapshot({...this.data, config, revision});
            return revision;
        } finally {
            this.saving = false;
        }
    }
    remember() {
        if (this.history.length >= 40) this.history.shift();
        this.history.push({state:{...this.s},top:this.main.el.scrollTop,grid:this.grid.el?.scrollTop || 0});
    }
    back() {
        const item = this.history.pop();
        if (!item) return;
        this.restore = item;
        Object.assign(this.s,item.state);
    }
    setRange() {
        const s = this.s;
        if (!s.from || !s.to || s.from < this.min || s.to > this.max || s.from > s.to) {
            s.dateError = "Use dates within the available range, with From on or before To.";
            return;
        }
        this.remember();
        Object.assign(s,{custom:true,year:"",quarter:"",month:"",week:"",compare:"",page:0,dateError:"",
            appliedFrom:s.from,appliedTo:s.to});
    }
    reset() {
        this.history.length = 0;
        Object.assign(this.s,{custom:false, appliedFrom:"", appliedTo:""});
        Object.assign(this.s, defaults(), {year:String(this.rows.at(-1)?.fy || ""), from:this.appleRows.find(r => r.fy === this.rows.at(-1)?.fy)?.day || this.min,to:this.max});
    }
    change(key, value, record = true) {
        if (record && !["query","metric"].includes(key)) this.remember();
        const s = this.s;
        if (["calendar","year","quarter","month"].includes(key)) {
            Object.assign(s,{custom:false,from:this.min,to:this.max,dateError:""});
        }
        if (key === "grouped") s.account = "";
        if (key === "view") s.sort = "";
        s[key] = value;
        s.page = 0;
        if (key === "calendar") s.year = String(this.rows.at(-1)?.[value === "apple" ? "fy" : "year"] || "");
        if (["calendar","year"].includes(key)) s.quarter = "";
        if (["calendar","year","quarter"].includes(key)) s.month = "";
        if (["calendar","year","quarter","month"].includes(key)) s.week = "";
        if (["calendar","year","quarter","month","week"].includes(key)) s.compare = "";
        if (["calendar","year","quarter","month","week"].includes(key) && !s.custom) {
            const apple = s.calendar === "apple";
            const days = (apple ? this.appleRows : this.rows).filter(r =>
                (!s.year || String(apple ? r.fy : r.year) === s.year) &&
                (!s.quarter || String(apple ? r.q : r.quarter) === s.quarter) &&
                (!s.month || String(apple ? r.p : r.month) === s.month) &&
                (!s.week || r.start === s.week)).map(r => r.day).sort();
            s.from = days[0] || this.min;
            s.to = days.at(-1) || this.max;
        }
        if (key === "segment") s.group = "";
        if (key === "segment" || key === "group") s.type = "";
    }
    drill(name) {
        this.remember();
        this.restore = {top:this.main.el.scrollTop,grid:0};
        const key = this.s.view;
        if (key === "start") this.change("week", name, false);
        else this.change(key === "company" ? "account" : key, name, false);
        const next = {family:"product", product:"sku", sku:"branch", branch:"line",
            segment:"group", group:"type", type:"company", start:"company",
            industry:"classification", classification:"company"};
        this.change("view", next[key] || "line", false);
    }
    num(n) { return n.toLocaleString("en-US"); }
    egp(n) { return money.format(n / 100); }
    exportRows() {
        const {rows} = this.report;
        const cells = [["Source basis","Grouping","FY","Excel week","Invoice week","Invoice date",
            "Allocated company","Reporting group","Classification","ASIR","Industry","Industry status","Industry source","Product family","SKU","Product",
            "Branch","Reference","Net units","Allocated EGP","Workbook","Row"]];
        for (const r of rows) {
            cells.push(["Excel allocation, actual buyer unverified", this.s.calendar === "apple" ? "Excel week" : "Invoice date",
                r.fy,r.sourceWeek,r.dateWeek,r.day,r.company,r.account,r.classification,r.code,r.industry,r.status,r.evidence,r.family,r.sku,
                r.product,r.branch,r.invoice,r.units,Number((r.amount/100).toFixed(2)),r.file,r.line]);
        }
        const quote = v => {
            const prefix = typeof v === "string" && /^[\s]*[=+@-]/.test(v) ? "'" : "";
            return '"' + prefix + String(v).replaceAll('"','""') + '"';
        };
        const body = cells.map(row => row.map(quote).join(",")).join("\r\n");
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob(["\uFEFF",body], {type:"text/csv;charset=utf-8"}));
        link.download = "Apple-Reporting-Excel-allocations.csv";
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
    }
    get report() {
        const s = this.s, apple = s.calendar === "apple";
        const options = {};
        let rows = apple ? this.appleRows : this.rows;
        rows = rows.map(r => ({...r,account:s.grouped ? r.groupName : r.company}));
        let source = rows;
        for (const [filter,key] of [["year",apple?"fy":"year"],["quarter",apple?"q":"quarter"],
            ["month",apple?"p":"month"],["week","start"],["segment","segment"],["group","group"],
            ["type","type"],["family","family"]]) {
            options[filter] = unique(rows,key);
            if (s[filter] && !options[filter].some(v => String(v) === s[filter])
                    && !["week","year"].includes(filter) && s[filter] !== "@core") {
                options[filter].push(s[filter]);
            }
            if (filter === "week") {
                if (s.custom) rows = rows.filter(r => r.day >= s.appliedFrom && r.day <= s.appliedTo);
                source = rows;
                options.week = summarize(rows,"start").map(g => g.first);
            }
            if (s[filter]) rows = rows.filter(r => filter === "family" && s.family === "@core"
                ? ["Mac","iPhone","iPad"].includes(r.family) : String(r[key]) === s[filter]);
        }
        options.branch = unique(this.rows,"branch").sort();
        options.industry = unique(this.rows,"industry").sort();
        const query = s.query.trim().toLowerCase();
        const matches = r => ["account","product","sku","branch","industry","status","classification"].every(k => !s[k] || r[k] === s[k])
            && (!query || [r.company,r.account,r.classification,r.invoice,r.sku,r.product,r.code].some(v => v.toLowerCase().includes(query)));
        rows = rows.filter(matches);
        const compareWeeks = s.week ? summarize(source,"start").filter(g => g.name !== s.week).map(g => g.first) : [];
        const other = s.compare ? source.filter(r => r.start === s.compare && matches(r)
            && ["segment","group","type","family"].every(k => !s[k] || (k === "family" && s.family === "@core"
                ? ["Mac","iPhone","iPad"].includes(r.family) : r[k] === s[k]))) : [];
        const prior = summarize(other,"all")[0];
        const total = summarize(rows,"all")[0];
        const detail = s.view === "line";
        const groups = detail ? [...rows] : summarize(rows,s.view === "company" ? "account" : s.view);
        if (s.view === "sku") {
            const bySku = new Map(groups.map(g => [g.name,g]));
            for (const g of groups) g.products = new Set();
            for (const row of rows) bySku.get(row.sku).products.add(row.product);
        }
        if (s.view === "company") {
            const byAccount = new Map(groups.map(g => [g.name,g]));
            for (const g of groups) { g.names = new Set(); g.sectors = new Set(); }
            for (const row of rows) {
                const g = byAccount.get(row.account);
                g.names.add(row.company);
                g.sectors.add(row.industry);
            }
        }
        if (s.sort) {
            const [field, direction] = s.sort.split("-");
            const value = g => field === "names" ? g.companies.size : g[field];
            const sign = direction === "asc" ? 1 : -1;
            groups.sort((a,b) => sign * (typeof value(a) === "string"
                ? value(a).localeCompare(value(b), undefined, {numeric:true})
                : value(a) - value(b)));
        } else if (!detail && s.view !== "start") groups.sort((a,b) => b[s.metric]-a[s.metric]);
        const max = groups.reduce((n,g) => Math.max(n,Math.abs(g[s.metric])),1);
        const size = 60;
        const estimates = new Set(rows.filter(r => r.status === "Estimate").map(r => r.company)).size;
        return { rows, estimates, compareWeeks, prior, exceptions:rows.filter(r => r.dateWeek !== r.sourceWeek).length, options, total, detail, max, count:groups.length, pages:Math.ceil(groups.length/size),
            items:groups.slice(s.page*size,(s.page+1)*size), mix:summarize(rows,"segment"),
            from:rows.reduce((v,r) => v < r.day ? v : r.day,rows[0]?.day), to:rows.reduce((v,r) => v > r.day ? v : r.day,rows[0]?.day) };
    }
}
registry.category("actions").add("tradeline_business.weekly", Weekly);
