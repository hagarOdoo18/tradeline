/** @odoo-module **/

const tagModel = "tradeline.business.dashboard";
const tagMatches = (values, query) => values.join(" ").toLowerCase().includes(query.trim().toLowerCase());

export const contactControls = {
    async openContactTags() {
        const m = this.tagBatch;
        Object.assign(m, {active:true, busy:"Loading Odoo contacts and tags…", error:"", step:1,
            query:"", search:"", filter:"empty", chosen:[], tags:[], contacts:[], options:[],
            onlySelected:false, limit:50, industry:"", plan:null, acknowledged:false});
        this.contactWindow.el.showModal();
        try {
            const catalog = await this.orm.call(tagModel, "contact_tag_options", []);
            if (this.s.resumed || this.data.asOf || this.data.mappingRevision !== catalog.revision) await this.refresh();
            if (this.s.failure || catalog.company !== this.data.scope[1] || catalog.revision !== this.data.mappingRevision) {
                throw new Error();
            }
            this.prepareScope();
            const totals = new Map();
            for (const doc of this.currentScope.data.docs) {
                totals.set(doc.customer, (totals.get(doc.customer) || 0) + doc.items.reduce((v,i) => v + i.net, 0));
            }
            const rows = new Map();
            let archive = 0;
            for (const [key,net] of [...totals].sort((a,b) => b[1]-a[1])) {
                const group = this.data.customers[key];
                for (const c of group.members || [group]) {
                    if (!c.partner) { archive++; continue; }
                    rows.set(c.partner, {id:c.partner, name:c.name, snapshot:c.tagSnapshot, tags:c.tags,
                        industry:c.industry, status:c.status, saved:c.saved, merged:!!group.members, net,
                        alias:group.name, hints:c.hints || ""});
                }
            }
            m.contacts = [...rows.values()];
            m.archive = archive;
            m.options = catalog.tags;
            m.company = catalog.company;
            m.revision = catalog.revision;
            if (!m.contacts.some(c => !c.tags.length)) m.filter = "all";
        } catch {
            m.error = "Could not load current contacts. Refresh the dashboard and try again.";
        } finally {
            m.busy = "";
        }
    },

    contactView() {
        const m = this.tagBatch;
        const ids = new Set(m.chosen);
        const selected = m.contacts.filter(c => ids.has(c.id));
        const matches = m.contacts.filter(c => {
            if (m.onlySelected) return ids.has(c.id);
            if (m.filter === "empty" && c.tags.length) return false;
            if (m.filter === "ready" && (c.tags.length || c.industry === "Unclassified")) return false;
            if (m.filter === "missing" && c.saved) return false;
            return (!m.industry || m.industry === c.industry) &&
                tagMatches([c.name,c.alias,c.id,c.industry,...c.tags], m.query);
        });
        const industries = [...new Set(m.contacts.map(c => c.industry))].sort();
        const visible = matches.slice(0,m.limit);
        const selectedTags = m.options.filter(t => m.tags.includes(t.id));
        const options = m.step === 2 ? m.options.map(t => {
            const available = selected.filter(c => !c.snapshot.some(([id]) => id === t.id));
            const score = t.industry && !t.supplier ? available.filter(c => c.industry === t.industry &&
                (!c.saved || c.saved === t.industry) && c.status !== "Tagged").length : 0;
            return {...t, score, available:available.length};
        }).filter(t => tagMatches([t.path,t.industry,t.id],m.search))
            .sort((a,b) => b.score-a.score || Number(a.supplier)-Number(b.supplier)) : [];
        const changed = m.plan?.rows.filter(r => r.add.length) || [];
        return {visible, selected, industries, selectedTags, options, changed, total:matches.length,
            all:visible.length > 0 && visible.every(c => ids.has(c.id)),
            exceedsLimit:new Set([...ids,...visible.map(c => c.id)]).size > 100,
            warning:changed.some(r => r.supplier || r.conflict)};
    },

    pickContacts(rows, checked) {
        const m = this.tagBatch, ids = new Set(m.chosen);
        for (const row of rows) checked ? ids.add(row.id) : ids.delete(row.id);
        if (ids.size > 100) {
            m.error = "Select up to 100 contacts per batch. Narrow the list or choose fewer rows.";
            return;
        }
        m.error = "";
        m.chosen = [...ids];
    },

    toggleBatchTag(id) {
        const m = this.tagBatch;
        m.tags = m.tags.includes(id) ? m.tags.filter(k => k !== id) : [...m.tags, id];
    },

    tagStep(step) {
        if (step === 1) this.tagBatch.tags = [];
        Object.assign(this.tagBatch, {step, error:"", search:"", acknowledged:false, plan:null});
    },

    async submitContactTags() {
        const m = this.tagBatch;
        if (m.busy) return;
        const save = m.step === 3;
        const draft = {company:m.company, revision:m.revision, tags:[...m.tags],
            contacts:this.contactView().selected.map(({id,name,snapshot}) => ({id,name,snapshot}))};
        m.error = "";
        m.busy = save ? "Saving tags in Odoo…" : "Checking every contact against Odoo…";
        try {
            if (!save) {
                m.plan = await this.orm.call(tagModel, "preview_contact_tags", [draft]);
                m.step = 3;
                return;
            }
            const count = await this.orm.call(tagModel, "apply_contact_tags", [draft,m.plan.token,m.acknowledged]);
            m.busy = "Refreshing the dashboard…";
            await this.refresh();
            this.contactWindow.el.close();
            this.notify.add("Odoo tags updated for " + count + (count === 1 ? " contact." : " contacts.") +
                (this.s.failure ? " Refresh to see the changes." : ""), {type:this.s.failure ? "warning" : "success"});
        } catch (err) {
            m.error = err.data?.message || "Unable to confirm changes. Refresh the dashboard to check the current tags.";
        } finally {
            m.busy = "";
        }
    },
};
