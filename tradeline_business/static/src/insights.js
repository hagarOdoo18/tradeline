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
export function visuals(report, dates, digits, source, pins = {}, today = "") {
    const factor = 10 ** digits;
    const periods = [];
    let [from, to] = dates;
    if (pins.month) {
        const end = new Date(pins.month + "-01T00:00:00Z");
        end.setUTCMonth(end.getUTCMonth() + 1, 0);
        from = from > pins.month + "-01" ? from : pins.month + "-01";
        to = to < end.toISOString().slice(0,10) ? to : end.toISOString().slice(0,10);
    }
    if (pins.day) from = to = pins.day;
    const daily = Date.parse(to) - Date.parse(from) < 62 * 86400000;
    const cursor = new Date(from + "T00:00:00Z");
    if (!daily) cursor.setUTCDate(1);
    const format = new Intl.DateTimeFormat("en-GB", {month:"short", timeZone:"UTC",
        ...(daily ? {day:"numeric"} : {year:"2-digit"})});
    while (cursor.toISOString().slice(0, 10) <= to) {
        const key = cursor.toISOString().slice(0, daily ? 10 : 7);
        if (!source || (source === "Archive") === key.startsWith("2025")) {
            const lastDay = new Date(Date.UTC(cursor.getUTCFullYear(), cursor.getUTCMonth() + 1, 0));
            const complete = daily ? key !== today :
                from <= key + "-01" && to >= lastDay.toISOString().slice(0, 10) && lastDay.toISOString().slice(0, 10) !== today;
            periods.push({key, complete, label:format.format(cursor),
                value: ((daily ? report.daily : report.trend).get(key) || 0) / factor});
        }
        if (daily) cursor.setUTCDate(cursor.getUTCDate() + 1);
        else cursor.setUTCMonth(cursor.getUTCMonth() + 1);
    }
    const low = Math.min(0, ...periods.map(m => m.value));
    const high = Math.max(0, ...periods.map(m => m.value));
    const y = v => 117 - 107 * (v - low) / (high - low || 1);
    periods.forEach((m, i) => {
        m.x = periods.length === 1 ? 250 : 8 + i * 484 / (periods.length - 1);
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
    return {daily, periodKey:daily ? "day" : "month", periods, industries, families, slices, high, low, zero:y(0),
        fill: stops.length ? "conic-gradient(" + stops.join(",") + ")" : "#eef1ef",
        points:periods.map(m => m.x + "," + m.y).join(" ")};
}
