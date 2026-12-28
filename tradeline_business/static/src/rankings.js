/** @odoo-module **/

export const dimensions = {
    company: "Companies", rep: "Sales reps", industry: "Industries", family: "Families",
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
        profile.uncertain ||= Boolean(doc.mismatch || customer.partial);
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
    return {key, label, doc, customer, cents: 0, units: 0, lines: 0, count: 0, credits: 0,
        proposed: new Set(), tentative: new Set(), tagged: new Set(), tagIssues: new Set(), approved: new Set(), sources: new Set(), matches: new Set(), missing: new Set(), verified: new Set(), unknown: new Set(), saved: new Set(), suggested: new Set(), conflicts: new Set(),
        industries: new Set(), companies: new Set(), mix: new Map(), reps: new Map(), last: "", items: []};
}

function add(row, doc, item, factor, customer) {
    const amount = Math.round(item.net * factor);
    row.cents += amount;
    row.units += item.qty;
    // Invoice Analysis counts source lines, including credits, independently of document counts.
    if (item.line !== 0) row.lines++;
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
        if (customer.industry === "Unclassified") row.unknown.add(doc.customer);
        if (customer.saved) row.saved.add(doc.customer);
        if (customer.industry !== "Unclassified" && !["Verified", "Approved", "Proposed", "Tentative", "Tagged"].includes(customer.status)) row.suggested.add(doc.customer);
        if (customer.comparison === "Different") row.conflicts.add(doc.customer);
    }
}

function finish(row, factor, denominator) {
    row.share = denominator > 0 ? row.cents * 100 / denominator : null;
    row.net = row.cents / factor;
    row.breadth = row.industries.size;
    row.accounts = row.companies.size;
    row.leadingRep = [...row.reps].sort((a, b) => b[1] - a[1])[0]?.[0] || "—";
    row.top = [...row.mix].sort((a, b) => b[1] - a[1])[0]?.[0] || "—";
    return row;
}

export function rank(data, profiles, filters, stacked = false) {
    const {dimension, pins, query, metric, segment, excludeSuppliers, source, flag, differences} = filters;
    const factor = 10 ** data.digits;
    // Build all visible rankings during the same pass over filtered lines.
    const panels = stacked ? [["rep", new Map()], ["industry", new Map()]] : [];
    const groupBy = dimension === "product" && filters.groupBy;
    const groups = new Map(), parents = new Map();
    const total = bucket();
    total.attribution = {archive:0, current:0, linked:0};
    if (pins.rep) total.repSources = new Map();
    if (pins.industry || pins.rep) total.products = new Set();
    const reviews = new Set(), leads = new Set(), missing = new Set();
    const trend = new Map(), daily = new Map(), sectors = new Map(), patterns = new Map();
    const choices = {industry:new Set(), family:new Set()};
    const legendTest = rule => {
        if (!rule) return () => true;
        const selected = new Set(rule.keys);
        return key => selected.has(key) === rule.include;
    };
    const activeIndustry = legendTest(filters.legend?.industry);
    const activeFamily = legendTest(filters.legend?.family);
    const needle = query.toLowerCase().trim();
    const tests = Object.entries(pins);
    for (const doc of data.docs) {
        const c = data.customers[doc.customer];
        const profile = profiles.get(doc.customer);
        if (differences && !doc.mismatch) continue;
        if ((excludeSuppliers && c.supplier) || (source && doc.source !== source)) continue;
        if (flag === "saved" ? !c.saved : flag === "review" ? !c.review : flag === "research" ? c.industry !== "Unclassified" :
            flag === "source" ? !c.reference : flag === "auto" ? c.industry === "Unclassified" || ["Verified", "Approved", "Proposed", "Tentative", "Tagged"].includes(c.status) :
            flag && flag !== c.status && flag !== c.comparison && flag !== c.research) continue;

        if (tests.some(([key, value]) => key in doc.keys && doc.keys[key] !== value)) continue;
        const match = !needle || [c.name, ...c.aliases, c.industry, c.saved, ...(c.tags || []), c.hints, c.evidence, doc.keys.rep, doc.number, doc.branch]
            .join(" ").toLowerCase().includes(needle);
        for (const item of doc.items) {
            if (tests.some(([key, value]) => key in item.keys && item.keys[key] !== value)) continue;
            if (!match && ![item.product, item.sku, item.family, item.category]
                .join(" ").toLowerCase().includes(needle)) continue;
            // Offer all matching categories, even when a legend hides the last result.
            const included = activeIndustry(c.industry) && activeFamily(item.family);
            if (included && !patterns.has(doc.customer)) patterns.set(doc.customer, profile);
            if (segment && !profile[segment]) continue;
            choices.industry.add(c.industry);
            choices.family.add(item.family);
            if (!included) continue;
            const cents = Math.round(item.net * factor);
            daily.set(doc.date, (daily.get(doc.date) || 0) + cents);
            trend.set(doc.keys.month, (trend.get(doc.keys.month) || 0) + cents);
            sectors.set(c.industry, (sectors.get(c.industry) || 0) + cents);
            const key = doc.keys[dimension] ?? item.keys[dimension];
            // A SKU can span several groups. Aggregate each group directly from lines
            // so distinct invoices and customers are counted once in the subtotal.
            let leaves = groups;
            if (groupBy) {
                const id = doc.keys[groupBy] ?? item.keys[groupBy];
                if (!parents.has(id)) {
                    parents.set(id, {...bucket(id, id, doc, c), subtotal:true, children:new Map()});
                }
                const parent = parents.get(id);
                add(parent, doc, item, factor, c);
                leaves = parent.children;
            }
            if (!leaves.has(key)) {
                const label = dimension === "company" ? c.name : dimension === "invoice" ? doc.number : key;
                leaves.set(key, bucket(key, label, doc, c));
            }
            const row = leaves.get(key);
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
    const complete = row => finish(row, factor, total.cents);
    const subtotals = [...parents.values()].map(complete);
    orderRows(subtotals, groupBy, filters.groupMetric || "net", {asc: filters.groupAsc});
    const rows = [...groups.values()].map(row => {
        if (dimension === "company") {
            const p = profiles.get(row.key);
            row.phones = p.qty.iPhone || 0;
            row.orders = p.phoneOrders.size;
        }
        return complete(row);
    });
    orderRows(rows, dimension, metric, filters);
    for (const parent of subtotals) {
        const products = [...parent.children.values()].map(complete);
        parent.productCount = products.length;
        delete parent.children;
        for (const row of orderRows(products, dimension, metric, filters)) {
            row.groupKey = parent.key;
            row.group = parent;
            rows.push(row);
        }
    }
    const boards = {};
    for (const [dim, map] of panels) {
        boards[dim] = [...map.values()].map(complete);
    }
    const segments = {};
    for (const key of ["only", "mixed", "tablet", "check", "repeat", "mac"]) {
        segments[key] = [...patterns.values()].filter(p => p[key]).length;
    }
    return {rows, subtotals, boards, segments, trend, daily, sectors, choices, total: complete(total), reviews: reviews.size, leads: leads.size,
        missing: missing.size};
}

const names = new Intl.Collator("en", {numeric: true, sensitivity: "base"});

export function orderRows(rows, dimension, metric, {asc, secondary, secondaryAsc} = {}) {
    const value = (row, field) => field === "last" && dimension === "invoice" ? row.doc.date : row[field];
    const compare = (a, b, field, ascending) => {
        const x = value(a, field), y = value(b, field);
        if (x === y) return 0;
        // Missing sales and unavailable shares belong at the end in either direction.
        if (x == null || x === "") return 1;
        if (y == null || y === "") return -1;
        const delta = typeof x === "string" ? names.compare(x, y) : x - y;
        return ascending ? delta : -delta;
    };
    rows.sort((a, b) => {
        if (dimension === "rep" && (a.key === "Unassigned" || b.key === "Unassigned")) {
            return a.key === "Unassigned" ? 1 : -1;
        }
        return compare(a, b, metric, asc) ||
            (secondary && compare(a, b, secondary, secondaryAsc)) ||
            b.net - a.net || names.compare(a.label, b.label) || a.key.localeCompare(b.key);
    });
    const numeric = !["last", "label"].includes(metric);
    const max = numeric ? rows.reduce((n, r) => Math.max(n, r[metric] || 0), 1) : 1;
    rows.forEach((row, index) => {
        row.rank = dimension === "rep" && row.key === "Unassigned" ? "—" : index + 1;
        row.width = numeric ? Math.max(0, (row[metric] || 0) * 100 / max) : 0;
    });
    return rows;
}

export function priorKey(dimension, key, dates, priorDates) {
    if (dimension === "day") {
        return new Date(Date.parse(priorDates[0]) + (Date.parse(key) - Date.parse(dates[0]))).toISOString().slice(0,10);
    }
    if (dimension === "month") {
        const index = date => Number(date.slice(0,4)) * 12 + Number(date.slice(5,7)) - 1;
        const month = index(priorDates[0]) + index(key) - index(dates[0]);
        return Math.floor(month / 12) + "-" + String(month % 12 + 1).padStart(2, "0");
    }
    return key;
}

export function attachPrior(report, prior, dimension, dates, priorDates) {
    const apply = (row, previous) => {
        row.prior = previous?.net ?? 0;
        row.change = row.prior > 0 ? (row.net - row.prior) * 100 / row.prior : null;
    };
    const match = (rows, previous, dim) => {
        const id = (row, key) => row.group ? JSON.stringify([row.groupKey, key]) : key;
        const byId = new Map(previous.map(r => [id(r, r.key), r]));
        for (const row of rows) {
            apply(row, byId.get(id(row, priorKey(dim, row.key, dates, priorDates))));
        }
    };
    apply(report.total, prior.total);
    if (dimension !== "invoice") match(report.rows, prior.rows, dimension);
    match(report.subtotals, prior.subtotals);
    for (const dim of Object.keys(report.boards)) match(report.boards[dim], prior.boards[dim], dim);
    return report;
}
