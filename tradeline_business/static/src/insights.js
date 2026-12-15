/** @odoo-module **/

export const groups = [
    ["only", "iPhone only", "Introduce Mac"],
    ["mixed", "iPhone + other products", "No Mac purchased"],
    ["tablet", "iPad without Mac", "No active iPhone purchases"],
    ["check", "Verify first", "Incomplete iPhone history"],
];

export function opportunity(p) {
    if (p.check) return "Verify purchase history";
    if (p.repeat) return "Repeat iPhone orders · discuss a Mac pilot";
    if (p.only) return "iPhone only · introduce Mac";
    if (p.mixed) return "No Mac · discuss desktop needs";
    if (p.tablet) return "iPad buyer · discuss Mac workflows";
    return "";
}

const colors = ["#007c48", "#54c992", "#506c9b", "#ecad50", "#9673c0", "#b8c2ca"];
export function visuals(report, dates, digits, source) {
    const factor = 10 ** digits;
    const months = [];
    const start = new Date(dates[0] + "T00:00:00Z");
    start.setUTCDate(1);
    while (start.toISOString().slice(0, 7) <= dates[1].slice(0, 7)) {
        const key = start.toISOString().slice(0, 7);
        if (!source || (source === "Archive") === key.startsWith("2025")) {
            const lastDay = new Date(Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0));
            const complete = dates[0] <= key + "-01" && dates[1] >= lastDay.toISOString().slice(0, 10);
            months.push({key, complete, label: start.toLocaleString("en-US", {month:"short", year:"2-digit", timeZone:"UTC"}),
                value: (report.trend.get(key) || 0) / factor});
        }
        start.setUTCMonth(start.getUTCMonth() + 1);
    }
    const low = Math.min(0, ...months.map(m => m.value));
    const high = Math.max(0, ...months.map(m => m.value));
    const y = v => 117 - 107 * (v - low) / (high - low || 1);
    months.forEach((m, i) => {
        m.x = months.length === 1 ? 250 : 8 + i * 484 / (months.length - 1);
        m.y = y(m.value);
    });
    const series = map => [...map].sort((a,b) => b[1] - a[1])
        .map(([key, cents]) => ({key, value: cents / factor}));
    const industries = series(report.sectors);
    const max = Math.max(1, ...industries.map(r => Math.abs(r.value)));
    for (const r of industries) r.width = 100 * Math.abs(r.value) / max;
    const families = series(report.total.mix);
    const positive = families.filter(r => r.value > 0);
    const sum = positive.reduce((n,r) => n + r.value, 0);
    const slices = positive.slice(0,5);
    if (positive.length > 5) slices.push({key:"Remaining families", other:true,
        value:positive.slice(5).reduce((n,r) => n+r.value,0)});
    let end = 0;
    const stops = slices.map((r,i) => {
        const from = end;
        r.color = colors[i];
        r.percent = r.value * 100 / sum;
        end += r.percent;
        return r.color + " " + from + "% " + end + "%";
    });
    return {months, industries, families, slices, high, low, zero:y(0),
        fill: stops.length ? "conic-gradient(" + stops.join(",") + ")" : "#eef1ef",
        points:months.map(m => m.x + "," + m.y).join(" ")};
}
