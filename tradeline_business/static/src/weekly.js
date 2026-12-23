/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { prepareRows, summarize } from "./weekly_data";

const unique = (rows, key) => [...new Set(rows.map(r => r[key]))];
const defaults = () => ({
    calendar:"apple", year:"", quarter:"", month:"", week:"", segment:"", group:"",
    type:"", family:"", query:"", view:"start", page:0, metric:"amount", company:"", product:"", branch:"",
});
const money = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});

export class Weekly extends Component {
    static template = "tradeline_business.Weekly";
    setup() {
        this.s = useState(defaults());
        this.views = {start:"Weeks", segment:"Segments", group:"Enterprise & SMB mix", type:"ASIR types",
            company:"Companies", family:"Categories", product:"Products", branch:"Branches", line:"Source lines"};
        const orm = useService("orm");
        onWillStart(async () => {
            this.rows = prepareRows(await orm.call("tradeline.weekly.allocation", "weekly_rows", []));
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
        if (key === "segment") s.group = "";
        if (key === "segment" || key === "group") s.type = "";
    }
    drill(name) {
        const key = this.s.view;
        if (key === "start") this.change("week", name);
        else this.change(key, name);
        this.change("view", ["start","segment","group","type","family"].includes(key) ? "company" : "line");
    }
    num(n) { return n.toLocaleString("en-US"); }
    egp(n) { return money.format(n / 100); }
    get report() {
        const s = this.s, apple = s.calendar === "apple";
        const options = {};
        let rows = this.rows;
        for (const [filter,key] of [["year",apple?"fy":"year"],["quarter",apple?"q":"quarter"],
            ["month",apple?"p":"month"],["week","start"],["segment","segment"],["group","group"],
            ["type","type"],["family","family"]]) {
            options[filter] = unique(rows,key);
            if (filter === "week") options.week = summarize(rows,"start").map(g => g.first);
            if (s[filter]) rows = rows.filter(r => filter === "family" && s.family === "@core"
                ? ["Mac","iPhone","iPad"].includes(r.family) : String(r[key]) === s[filter]);
        }
        const query = s.query.trim().toLowerCase();
        rows = rows.filter(r => ["company","product","branch"].every(k => !s[k] || r[k] === s[k])
            && (!query || [r.company,r.invoice,r.sku,r.product,r.code].some(v => v.toLowerCase().includes(query))));
        const total = summarize(rows,"all")[0];
        const detail = s.view === "line";
        const groups = detail ? rows : summarize(rows,s.view);
        if (!detail && s.view !== "start") groups.sort((a,b) => b[s.metric]-a[s.metric]);
        const max = groups.reduce((n,g) => Math.max(n,Math.abs(g[s.metric])),1);
        const size = 60;
        return { options, total, detail, max, count:groups.length, pages:Math.ceil(groups.length/size),
            items:groups.slice(s.page*size,(s.page+1)*size), mix:summarize(rows,"segment"),
            from:rows[0]?.day, to:rows.at(-1)?.day };
    }
}
registry.category("actions").add("tradeline_business.weekly", Weekly);
