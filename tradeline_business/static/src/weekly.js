/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { WeeklyCharts } from "./weekly_charts";
import { prepareRows, summarize } from "./weekly_data";

const unique = (rows, key) => [...new Set(rows.map(r => r[key]))];
const defaults = () => ({
    calendar:"apple", year:"", quarter:"", month:"", week:"", compare:"", segment:"", group:"",
    type:"", family:"", query:"", view:"start", page:0, metric:"amount", status:"", industry:"", company:"", product:"", branch:"",
});
const money = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});

export class Weekly extends Component {
    static components = { WeeklyCharts };
    static template = "tradeline_business.Weekly";
    setup() {
        this.s = useState(defaults());
        this.views = {start:"Weeks", segment:"Segments", group:"Customer mix", type:"ASIR types",
            company:"Companies", industry:"Industries", family:"Families", product:"Products", branch:"Branches", line:"Source lines"};
        const orm = useService("orm");
        onWillStart(async () => {
            const data = await orm.call("tradeline.weekly.allocation", "weekly_rows", []);
            this.rows = prepareRows(data, false);
            this.appleRows = prepareRows(data);
            this.reset();
        });
    }
    reset() {
        Object.assign(this.s, defaults(), {year:String(this.rows.at(-1)?.fy || "")});
    }
    change(key, value) {
        const s = this.s;
        s[key] = value;
        s.page = 0;
        if (key === "calendar") s.year = String(this.rows.at(-1)?.[value === "apple" ? "fy" : "year"] || "");
        if (["calendar","year"].includes(key)) s.quarter = "";
        if (["calendar","year","quarter"].includes(key)) s.month = "";
        if (["calendar","year","quarter","month"].includes(key)) s.week = "";
        if (["calendar","year","quarter","month","week"].includes(key)) s.compare = "";
        if (key === "segment") s.group = "";
        if (key === "segment" || key === "group") s.type = "";
    }
    drill(name) {
        const key = this.s.view;
        if (key === "start") this.change("week", name);
        else this.change(key, name);
        this.change("view", ["start","segment","group","type","industry","family"].includes(key) ? "company" : "line");
    }
    num(n) { return n.toLocaleString("en-US"); }
    egp(n) { return money.format(n / 100); }
    exportRows() {
        const {rows} = this.report;
        const cells = [["Source basis","Grouping","FY","Excel week","Invoice week","Invoice date",
            "Allocated company","ASIR","Industry","Industry status","Industry source","Product family","SKU","Product",
            "Branch","Reference","Net units","Allocated EGP","Workbook","Row"]];
        for (const r of rows) {
            cells.push(["Excel allocation, actual buyer unverified", this.s.calendar === "apple" ? "Excel week" : "Invoice date",
                r.fy,r.sourceWeek,r.dateWeek,r.day,r.company,r.code,r.industry,r.status,r.evidence,r.family,r.sku,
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
                source = rows;
                options.week = summarize(rows,"start").map(g => g.first);
            }
            if (s[filter]) rows = rows.filter(r => filter === "family" && s.family === "@core"
                ? ["Mac","iPhone","iPad"].includes(r.family) : String(r[key]) === s[filter]);
        }
        options.industry = unique(this.rows,"industry").sort();
        const query = s.query.trim().toLowerCase();
        const matches = r => ["company","product","branch","industry","status"].every(k => !s[k] || r[k] === s[k])
            && (!query || [r.company,r.invoice,r.sku,r.product,r.code].some(v => v.toLowerCase().includes(query)));
        rows = rows.filter(matches);
        const compareWeeks = s.week ? summarize(source,"start").filter(g => g.name !== s.week).map(g => g.first) : [];
        const other = s.compare ? source.filter(r => r.start === s.compare && matches(r)
            && ["segment","group","type","family"].every(k => !s[k] || (k === "family" && s.family === "@core"
                ? ["Mac","iPhone","iPad"].includes(r.family) : r[k] === s[k]))) : [];
        const prior = summarize(other,"all")[0];
        const total = summarize(rows,"all")[0];
        const detail = s.view === "line";
        const groups = detail ? rows : summarize(rows,s.view);
        if (!detail && s.view !== "start") groups.sort((a,b) => b[s.metric]-a[s.metric]);
        const max = groups.reduce((n,g) => Math.max(n,Math.abs(g[s.metric])),1);
        const size = 60;
        const estimates = new Set(rows.filter(r => r.status === "Estimate").map(r => r.company)).size;
        return { rows, estimates, compareWeeks, prior, exceptions:rows.filter(r => r.dateWeek !== r.sourceWeek).length, options, total, detail, max, count:groups.length, pages:Math.ceil(groups.length/size),
            items:groups.slice(s.page*size,(s.page+1)*size), mix:summarize(rows,"segment"),
            from:apple ? rows[0]?.start : rows[0]?.day, to:apple ? rows.at(-1)?.end : rows.at(-1)?.day };
    }
}
registry.category("actions").add("tradeline_business.weekly", Weekly);
