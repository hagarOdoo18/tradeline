/** @odoo-module **/

export const dimensions = {
    industry: "Industries", company: "Companies", rep: "Sales reps", family: "Families",
    product: "Products", category: "Categories", branch: "Branches", month: "Months", day: "Days",
    invoice: "Invoices",
};

export function prepare(data) {
    const profiles = new Map();
    const byCode = new Map();
    for (const doc of data.docs) {
        if (doc.code && doc.repId) {
            if (!byCode.has(doc.code)) byCode.set(doc.code, new Map());
            const groups = byCode.get(doc.code);
            if (!groups.has(doc.source)) groups.set(doc.source, new Set());
            groups.get(doc.source).add(doc.repId);
        }
    }
    for (const doc of data.docs) {
        const customer = data.customers[doc.customer];
        if (!profiles.has(doc.customer)) {
            profiles.set(doc.customer, {bought: new Set(), phoneOrders: new Set(), lastPhone: "", qty: Object.create(null), uncertain: Boolean(data.incomplete)});
        }
        const profile = profiles.get(doc.customer);
        const unique = doc.code && byCode.has(doc.code) &&
            [...byCode.get(doc.code).values()].every(ids => ids.size === 1);
        const repKey = unique && doc.repId ? "#" + doc.code :
            doc.repId ? doc.source + " " + doc.repId : "";
        const rep = doc.rep ? doc.rep + " · " + (repKey || doc.source) : "Unassigned";
        doc.keys = {
            company: doc.customer, industry: customer.industry, rep,
            invoice: doc.source + "-" + doc.id, branch: doc.branch || "Unassigned",
            month: doc.date.slice(0, 7), day: doc.date,
        };
        profile.uncertain ||= Boolean(doc.mismatch || customer.partial || customer.typeConflict);
        for (const item of doc.items) {
            const family = item.family;
            if (!doc.refund && (item.qty > 0 || item.net > 0)) profile.bought.add(family);
            if (family === "iPhone" && !doc.refund && item.qty > 0) {
                profile.phoneOrders.add(doc.keys.invoice);
                if (profile.lastPhone < doc.date) profile.lastPhone = doc.date;
            }
            if (family === "Unresolved") profile.uncertain = true;
            profile.qty[family] = (profile.qty[family] || 0) + item.qty;
            item.keys = {family, category: item.category || "Missing category",
                product: item.sku ? item.product + " · " + item.sku : item.product};
        }
    }
    for (const p of profiles.values()) {
        p.phone = p.bought.has("iPhone") && p.qty.iPhone > 0;
        p.only = p.phone && p.bought.size === 1 && !p.uncertain;
        p.mac = p.phone && !p.bought.has("Mac") && !p.uncertain;
        p.mixed = p.mac && !p.only;
        p.tablet = p.bought.has("iPad") && p.qty.iPad > 0 && !p.bought.has("Mac") && !p.phone && !p.uncertain;
        p.repeat = p.mac && p.phoneOrders.size > 1;
        p.check = p.phone && !p.bought.has("Mac") && p.uncertain;
    }
    return profiles;
}

function bucket(key, label, doc, customer) {
    return {key, label, doc, customer, cents: 0, units: 0, count: 0, credits: 0,
        proposed: new Set(), tentative: new Set(), tagged: new Set(), tagIssues: new Set(), approved: new Set(), sources: new Set(), matches: new Set(), missing: new Set(), typeIssues: new Set(), verified: new Set(), unknown: new Set(), saved: new Set(), suggested: new Set(), conflicts: new Set(),
        industries: new Set(), companies: new Set(), mix: new Map(), reps: new Map(), last: "", items: []};
}

function add(row, doc, item, factor, customer) {
    const amount = Math.round(item.net * factor);
    row.cents += amount;
    row.units += item.qty;
    row.reps.set(doc.keys.rep, (row.reps.get(doc.keys.rep) || 0) + amount);
    row.mix.set(item.family, (row.mix.get(item.family) || 0) + amount);
    if (row.previous !== doc) {
        row.previous = doc;
        if (row.repSources) {
            const source = doc.source + " · " + (doc.repSource || "Source unavailable");
            row.repSources.set(source, (row.repSources.get(source) || 0) + 1);
        }
        if (doc.refund) row.credits++;
        else {
            row.count++;
            if (doc.date > row.last) row.last = doc.date;
            if (doc.keys.industry !== "Unclassified") row.industries.add(doc.keys.industry);
        }
        row.companies.add(doc.customer);
        if (customer.status === "Verified") row.verified.add(doc.customer);
        if (customer.status === "Proposed") row.proposed.add(doc.customer);
        if (customer.status === "Tentative") row.tentative.add(doc.customer);
        if (customer.status === "Approved") row.approved.add(doc.customer);
        if (customer.reference) row.sources.add(doc.customer);
        if (customer.comparison === "Match") row.matches.add(doc.customer);
        if (customer.status === "Tagged") row.tagged.add(doc.customer);
        if (customer.comparison === "Tag conflict") row.tagIssues.add(doc.customer);
        if (customer.comparison === "Missing in Odoo") row.missing.add(doc.customer);
        if (customer.typeConflict) row.typeIssues.add(doc.customer);
        if (customer.industry === "Unclassified") row.unknown.add(doc.customer);
        if (customer.saved) row.saved.add(doc.customer);
        if (customer.industry !== "Unclassified" && !["Verified", "Approved", "Proposed", "Tentative", "Tagged"].includes(customer.status)) row.suggested.add(doc.customer);
        if (customer.comparison === "Different") row.conflicts.add(doc.customer);
    }
}

function finish(row, factor) {
    row.net = row.cents / factor;
    row.breadth = row.industries.size;
    row.accounts = row.companies.size;
    row.leadingRep = [...row.reps].sort((a, b) => b[1] - a[1])[0]?.[0] || "—";
    row.top = [...row.mix].sort((a, b) => b[1] - a[1])[0]?.[0] || "—";
    row.units = Math.round(row.units * 1000) / 1000;
    return row;
}

export function rank(data, profiles, filters, stacked = false) {
    const {dimension, pins, query, metric, segment, origin, source, flag, differences} = filters;
    const factor = 10 ** data.digits;
    // Build all visible rankings during the same pass over filtered lines.
    const panels = stacked ? [["rep", new Map()], ["industry", new Map()]] : [];
    const groups = new Map();
    const total = bucket();
    total.attribution = {archive:0, current:0, linked:0};
    if (pins.rep) total.repSources = new Map();
    if (pins.industry || pins.rep) total.products = new Set();
    const reviews = new Set(), leads = new Set(), missing = new Set();
    const trend = new Map(), daily = new Map(), sectors = new Map(), patterns = new Map();
    const needle = query.toLowerCase().trim();
    const tests = Object.entries(pins);
    for (const doc of data.docs) {
        const c = data.customers[doc.customer];
        const profile = profiles.get(doc.customer);
        if (differences && !doc.mismatch) continue;
        const business = doc.business ?? !c.candidate;
        if ((origin === "confirmed" && !business) ||
            (origin === "possible" && business) ||
            (origin === "current" && (!business || doc.source !== "Odoo")) ||
            (origin === "archive" && (!business || doc.source !== "Archive")) ||
            (source && doc.source !== source)) continue;
        if (flag === "saved" ? !c.saved : flag === "review" ? !c.review : flag === "research" ? c.industry !== "Unclassified" :
            flag === "source" ? !c.reference : flag === "type" ? !c.typeConflict : flag === "auto" ? c.industry === "Unclassified" || ["Verified", "Approved", "Proposed", "Tentative", "Tagged"].includes(c.status) :
            flag && flag !== c.status && flag !== c.comparison && flag !== c.research) continue;

        if (tests.some(([key, value]) => key in doc.keys && doc.keys[key] !== value)) continue;
        const match = !needle || [c.name, ...c.aliases, c.industry, c.saved, ...(c.tags || []), c.hints, c.evidence, doc.keys.rep, doc.number, doc.branch]
            .join(" ").toLowerCase().includes(needle);
        for (const item of doc.items) {
            if (tests.some(([key, value]) => key in item.keys && item.keys[key] !== value)) continue;
            if (!match && ![item.product, item.sku, item.family, item.category]
                .join(" ").toLowerCase().includes(needle)) continue;
            if (!patterns.has(doc.customer)) patterns.set(doc.customer, profile);
            if (segment && !profile[segment]) continue;
            const cents = Math.round(item.net * factor);
            daily.set(doc.date, (daily.get(doc.date) || 0) + cents);
            trend.set(doc.keys.month, (trend.get(doc.keys.month) || 0) + cents);
            sectors.set(c.industry, (sectors.get(c.industry) || 0) + cents);
            const key = doc.keys[dimension] ?? item.keys[dimension];
            if (!groups.has(key)) {
                const label = dimension === "company" ? c.name : dimension === "invoice" ? doc.number : key;
                groups.set(key, bucket(key, label, doc, c));
            }
            const row = groups.get(key);
            if (dimension === "family") {
                (row.products ??= new Set()).add(item.keys.product);
            } else if (dimension === "product") {
                row.product = item.product;
                row.sku = item.sku || "";
                (row.categories ??= new Set()).add(item.keys.category);
            }
            add(row, doc, item, factor, c);
            total.products?.add(item.keys.product);
            if (total.previous !== doc) {
                if (!doc.rep) total.attribution[doc.source === "Archive" ? "archive" : "current"]++;
                else if (doc.repSource && doc.repSource !== "Invoice Sales Rep") total.attribution.linked++;
            }
            add(total, doc, item, factor, c);
            for (const [dim, map] of panels) {
                const id = doc.keys[dim];
                if (!map.has(id)) map.set(id, bucket(id, id, doc, c));
                add(map.get(id), doc, item, factor, c);
            }
            if (dimension === "invoice") row.items.push(item);
            if (profile.mac) leads.add(doc.customer);
            if (c.review) reviews.add(doc.customer);
            if (doc.mismatch) missing.add(doc.keys.invoice);
        }
    }
    const rows = [...groups.values()].map(row => {
        if (dimension === "company") {
            const p = profiles.get(row.key);
            row.phones = p.qty.iPhone || 0;
            row.orders = p.phoneOrders.size;
        }
        return finish(row, factor);
    });
    orderRows(rows, dimension, metric);
    const boards = {};
    for (const [dim, map] of panels) {
        boards[dim] = [...map.values()].map(row => finish(row, factor));
    }
    const segments = {};
    for (const key of ["only", "mixed", "tablet", "check", "repeat", "mac"]) {
        segments[key] = [...patterns.values()].filter(p => p[key]).length;
    }
    return {rows, boards, segments, trend, daily, sectors, total: finish(total, factor), reviews: reviews.size, leads: leads.size,
        missing: missing.size};
}

export function orderRows(rows, dimension, metric) {
    rows.sort((a, b) => {
        if (dimension === "rep" && (a.key === "Unassigned" || b.key === "Unassigned")) {
            return a.key === "Unassigned" ? 1 : -1;
        }
        return (metric === "last" ? (dimension === "invoice" ? b.doc.date.localeCompare(a.doc.date) : b.last.localeCompare(a.last)) : b[metric] - a[metric]) ||
            b.net - a.net || a.label.localeCompare(b.label);
    });
    const max = Math.max(1, rows[0]?.[metric] || 0);
    rows.forEach((row, index) => {
        row.rank = dimension === "rep" && row.key === "Unassigned" ? "—" : index + 1;
        row.width = metric === "last" ? 0 : Math.min(100, Math.max(0, row[metric] * 100 / max));
    });
    return rows;
}
