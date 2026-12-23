/** @odoo-module **/
import { fiscalBounds } from "./periods";

export const types = {
    "21": "Small business", SMB: "Small business", "2L": "Medium / large business",
    QW: "Government", VO: "Pre-K–12", "1R": "Higher / further education",
    M8: "Educational institution",
};

const cache = new Map();
export function weekInfo(day) {
    if (cache.has(day)) return cache.get(day);
    const d = luxon.DateTime.fromISO(day, { zone: "utc" });
    let fy = d.year;
    if (d > fiscalBounds("apple", fy, 0)[1]) fy++;
    const [start, end] = fiscalBounds("apple", fy, 0);
    const week = 1 + Math.floor(d.diff(start, "days").days / 7);
    const sunday = start.plus({ weeks: week - 1 });
    const normal = Math.max(1, week - (end.diff(start, "days").days === 370 ? 1 : 0));
    const q = Math.ceil(normal / 13);
    const w = (normal - 1) % 13;
    const p = 3 * (q - 1) + (w < 5 ? 1 : w < 9 ? 2 : 3);
    const result = {
        fy, week, q, p, start: sunday.toISODate(), end: sunday.plus({days:6}).toISODate(),
        label: "FY" + fy + " · W" + String(week).padStart(2,"0") + " · P" + p,
        year: d.year, month: d.month, quarter: d.quarter,
    };
    cache.set(day, result);
    return result;
}

export function industryStatus(industry, evidence = "") {
    if (!industry || industry === "Unclassified") return "Unclassified";
    if (/^Reviewed/.test(evidence)) return "Reviewed";
    if (/^(Estimate|Likely)|inferred|likely /i.test(evidence)) return "Estimate";
    if (/^User assigned/i.test(evidence)) return "User assigned";
    if (/activity (stated in |in )?company name/i.test(evidence)) return "Name-based";
    return "Other sources";
}

export function prepareRows(rows, apple = true) {
    return rows.map(([day, code, company, invoice, sku, product, category, branch, units, amount, line, file,
        sourceWeek, industry, evidence, family]) => {
        const calendar = weekInfo(day);
        const week = sourceWeek || calendar.week;
        const reporting = apple && week !== calendar.week
            ? weekInfo(luxon.DateTime.fromISO(calendar.start, {zone:"utc"})
                .plus({weeks:week-calendar.week}).toISODate()) : calendar;
        return {
            status: industryStatus(industry, evidence),
            industry: industry || "Unclassified", evidence, category, sourceWeek:week, dateWeek:calendar.week,
            day, code, company, invoice, sku, product, family:family || category, branch, units, amount, line, file,
            ...reporting, year:calendar.year, month:calendar.month, quarter:calendar.quarter, type: types[code], segment: ["21","SMB"].includes(code) ? "SMB" : "Enterprise",
            group: ["VO","1R","M8"].includes(code) ? "Education" : types[code],
        };
    }).sort((a,b) => a.start.localeCompare(b.start) || a.day.localeCompare(b.day));
}

export function summarize(rows, key) {
    const map = new Map();
    for (const r of rows) {
        const name = r[key];
        if (!map.has(name)) map.set(name, {name, first:r, amount:0, units:0, companies:new Set(), count:0});
        const g = map.get(name);
        g.amount += r.amount;
        g.units += r.units;
        g.companies.add(r.account ?? r.company);
        g.count++;
    }
    return [...map.values()];
}
