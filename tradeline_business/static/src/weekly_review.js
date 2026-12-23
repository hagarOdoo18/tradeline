/** @odoo-module **/
import { Component, onMounted, onWillUpdateProps, useRef, useState } from "@odoo/owl";

const reserved = new Set(["unclassified", "__proto__", "constructor", "prototype"]);
const sortNames = (a, b) => a.localeCompare(b, undefined, {sensitivity:"base"});
const money = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});

export class WeeklyReview extends Component {
    static template = "tradeline_business.WeeklyReview";
    static props = {rows:Array, config:Object, mode:String, revision:Number, onSave:Function, onClose:Function};

    setup() {
        const {mode} = this.props;
        this.dialog = useRef("review");
        this.list = useRef("list");
        this.s = useState({
            selected:new Set(), target:"", search:"", limit:75,
            tab:mode === "unclassified" ? mode : ["new","edit"].includes(mode) ? "classes" : "all",
            edit:null, busy:false, error:"", status:"",
        });
        this.load(this.props);
        if (mode === "new") this.start("classification");
        onMounted(() => this.dialog.el.showModal());
        onWillUpdateProps(next => {
            if (next.revision === this.props.revision) return;
            this.load(next);
            if (this.s.busy || next.revision === this.savedRevision) return;
            this.s.status = "Updated by another viewer";
            if (this.s.selected.size) {
                this.s.selected.clear();
                this.s.target = "";
                this.s.status = "The report changed. Review and select companies again.";
            }
        });
    }

    load({config, rows}) {
        this.s.industries = [...config.industries];
        this.s.classes = new Map(Object.entries(config.classifications));
        this.s.assignments = new Map(Object.entries(config.assignments));
        this.companies = new Map();
        for (const {company, evidence, status, amount, units} of rows) {
            if (!this.companies.has(company)) {
                this.companies.set(company, {company, evidence, status, amount:0, units:0});
            }
            const item = this.companies.get(company);
            item.amount += amount;
            item.units += units;
        }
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
                matches.push({...row, key, industry, url:/^https?:\/\//i.test(row.evidence) ? row.evidence : ""});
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
        if (s.busy || !s.selected.size) return;
        const assignments = new Map(s.assignments);
        for (const company of s.selected) assignments.set(company, target);
        return this.save(s.industries, s.classes, assignments, this.props.revision);
    }

    start(kind, old = "") {
        this.s.error = "";
        this.s.edit = {revision:this.props.revision, kind, old, name:old, industry:kind === "classification" ? this.s.classes.get(old) || "" : "", newIndustry:""};
    }

    back() {
        this.s.edit = null;
        this.s.error = "";
    }

    applyEdit() {
        const s = this.s;
        if (s.busy || !s.edit || s.edit.revision !== this.props.revision) return;
        const {kind, old, name, industry, newIndustry, revision} = s.edit;
        const industries = [...s.industries];
        const classes = new Map(s.classes);
        const assignments = new Map(s.assignments);
        const isClass = kind === "classification";
        const value = name.trim();
        const invalid = (v, list, previous) => !v || v.length > 160 || reserved.has(v.toLowerCase()) ||
            list.some(item => item !== previous && item.toLowerCase() === v.toLowerCase());
        if (invalid(value, isClass ? this.names : industries, old)) {
            s.error = "Choose a unique name. Unclassified is reserved.";
            return;
        }
        if (isClass) {
            const group = industry || newIndustry.trim();
            if (!industry && invalid(group, industries)) {
                s.error = "Select an industry or enter a unique industry name.";
                return;
            }
            if (!industry) industries.push(group);
            if (old && old !== value) {
                classes.delete(old);
                for (const [company, key] of assignments) {
                    if (key === old) assignments.set(company, value);
                }
            }
            classes.set(value, group);
            if (!old) for (const company of s.selected) assignments.set(company, value);
        } else {
            if (old) {
                industries.splice(industries.indexOf(old), 1);
                for (const [key, group] of classes) {
                    if (group === old) classes.set(key, value);
                }
            }
            industries.push(value);
        }
        return this.save(industries, classes, assignments, revision);
    }

    close() {
        const s = this.s;
        if (s.busy) return;
        if (s.edit) return this.back();
        this.props.onClose();
    }

    async save(industries, classes, assignments, revision) {
        const s = this.s;
        if (s.busy) return;
        s.busy = true;
        s.error = "";
        s.status = "";
        try {
            this.savedRevision = await this.props.onSave({
                industries:[...industries],
                classifications:Object.fromEntries(classes),
                assignments:Object.fromEntries(assignments),
            }, revision);
            if (s.edit) s.search = "";
            s.edit = null;
            s.selected.clear();
            s.target = "";
            s.status = "Saved for everyone";
            this.resetList();
        } catch (error) {
            s.error = error.data?.message || error.message || "Unable to save. Please try again.";
        } finally {
            s.busy = false;
        }
    }
}
