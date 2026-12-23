/** @odoo-module **/
import { Component, onMounted, useRef, useState } from "@odoo/owl";

const reserved = new Set(["unclassified", "__proto__", "constructor", "prototype"]);
const sortNames = (a, b) => a.localeCompare(b, undefined, {sensitivity:"base"});
const money = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});

export class WeeklyReview extends Component {
    static template = "tradeline_business.WeeklyReview";
    static props = {rows:Array, config:Object, mode:String, onSave:Function, onClose:Function};

    setup() {
        const {config, mode, rows} = this.props;
        this.dialog = useRef("review");
        this.list = useRef("list");
        this.companies = new Map();
        for (const {company, evidence, status, amount, units} of rows) {
            if (!this.companies.has(company)) {
                this.companies.set(company, {company, evidence, status, amount:0, units:0});
            }
            const item = this.companies.get(company);
            item.amount += amount;
            item.units += units;
        }
        this.s = useState({
            industries:[...config.industries],
            classes:new Map(Object.entries(config.classifications)),
            assignments:new Map(Object.entries(config.assignments)),
            selected:new Set(), target:"", search:"", limit:75,
            tab:mode === "unclassified" ? mode : ["new","edit"].includes(mode) ? "classes" : "all",
            edit:null, dirty:false, busy:false, error:"",
        });
        if (mode === "new") this.start("classification");
        onMounted(() => this.dialog.el.showModal());
    }

    get names() {
        return [...this.s.classes.keys()].sort(sortNames);
    }

    get view() {
        const s = this.s;
        const query = s.search.trim().toLowerCase();
        const counts = new Map();
        const matches = [];
        let unclassified = 0;
        for (const row of this.companies.values()) {
            const key = s.assignments.get(row.company) || "";
            const industry = s.classes.get(key) || "";
            if (!key) unclassified++;
            counts.set(key, (counts.get(key) || 0) + 1);
            if (s.tab === "unclassified" && key) continue;
            if ([row.company, key, industry, row.status].some(v => v?.toLowerCase().includes(query))) {
                const changed = key !== this.props.config.assignments[row.company] ||
                    (key && industry !== this.props.config.classifications[key]);
                matches.push({...row, key, industry, changed, url:/^https?:\/\//i.test(row.evidence) ? row.evidence : ""});
            }
        }
        matches.sort((a,b) => b.amount - a.amount);
        const catalog = this.names.map(name => ({
            name, industry:s.classes.get(name), count:counts.get(name) || 0,
        }));
        const groups = [...s.industries].sort(sortNames).map(name => {
            const items = catalog.filter(c => c.industry === name);
            return {name, items:items.map(c => c.name).join(", "), count:items.reduce((n,c) => n+c.count,0)};
        });
        const entries = (s.tab === "classes" ? catalog : groups).filter(item =>
            [item.name, item.industry, item.items].some(v => v?.toLowerCase().includes(query)));
        return {matches, entries, unclassified, companies:["all","unclassified"].includes(s.tab)};
    }

    amount(value) { return money.format(value / 100); }

    resetList() {
        this.s.limit = 75;
        if (this.list.el) this.list.el.scrollTop = 0;
    }

    switchTab(tab) {
        Object.assign(this.s, {tab, search:"", target:"", error:""});
        this.s.selected.clear();
        this.resetList();
    }

    selectMatches(rows) {
        for (const row of rows) this.s.selected.add(row.company);
    }

    toggle(name) {
        const selected = this.s.selected;
        if (selected.has(name)) selected.delete(name);
        else selected.add(name);
    }

    assign(target) {
        const s = this.s;
        for (const company of s.selected) s.assignments.set(company, target);
        s.selected.clear();
        s.dirty = true;
        s.target = "";
        this.resetList();
    }

    start(kind, old = "") {
        this.s.error = "";
        this.s.edit = {kind, old, name:old, industry:kind === "classification" ? this.s.classes.get(old) || "" : "", newIndustry:""};
    }

    back() {
        this.s.edit = null;
        this.s.error = "";
    }

    applyEdit() {
        const s = this.s;
        const {kind, old, name, industry, newIndustry} = s.edit;
        const isClass = kind === "classification";
        const value = name.trim();
        const invalid = (v, list, previous) => !v || v.length > 160 || reserved.has(v.toLowerCase()) ||
            list.some(item => item !== previous && item.toLowerCase() === v.toLowerCase());
        if (invalid(value, isClass ? this.names : s.industries, old)) {
            s.error = "Choose a unique name. Unclassified is reserved.";
            return;
        }
        if (isClass) {
            const group = industry || newIndustry.trim();
            if (!industry && invalid(group, s.industries)) {
                s.error = "Select an industry or enter a unique industry name.";
                return;
            }
            if (!industry) s.industries.push(group);
            if (old && old !== value) {
                s.classes.delete(old);
                for (const [company, key] of s.assignments) {
                    if (key === old) s.assignments.set(company, value);
                }
            }
            s.classes.set(value, group);
            if (!old && s.selected.size) this.assign(value);
        } else {
            if (old) {
                s.industries.splice(s.industries.indexOf(old), 1);
                for (const [key, group] of s.classes) {
                    if (group === old) s.classes.set(key, value);
                }
            }
            s.industries.push(value);
        }
        s.dirty = true;
        s.search = "";
        this.back();
        this.resetList();
    }

    close() {
        const s = this.s;
        if (s.busy) return;
        if (s.edit) return this.back();
        if (!s.dirty || window.confirm("Discard unsaved Apple Reporting changes?")) this.props.onClose();
    }

    async save() {
        const s = this.s;
        if (s.busy || !s.dirty || s.edit) return;
        s.busy = true;
        s.error = "";
        try {
            await this.props.onSave({
                industries:[...s.industries],
                classifications:Object.fromEntries(s.classes),
                assignments:Object.fromEntries(s.assignments),
            });
            this.props.onClose();
        } catch (error) {
            s.error = error.data?.message || error.message || "Unable to save. Please try again.";
        } finally {
            s.busy = false;
        }
    }
}
