// Use Odoo's own Luxon build. Run with ODOO_ROOT set to the Odoo 18 checkout.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { comparisonDates, fiscalBounds, periodControls, periodState } from "../static/src/periods.js";

const lib = process.env.ODOO_ROOT + "/addons/web/static/lib/luxon/luxon.js";
globalThis.luxon = vm.runInNewContext(fs.readFileSync(lib, "utf8") + "\nluxon");

function dashboard(today) {
    const s = periodState(today);
    return {
        ...periodControls, today, dates: [s.start, s.end], s,
        refresh(opening) {
            this.opening = opening;
            this.dates = [this.s.start, this.s.end];
            this.priorDates = comparisonDates(this.s, today);
        },
    };
}

function bounds(...args) {
    return fiscalBounds(...args).map(day => day.toISODate());
}

assert.deepEqual(bounds("apple", 2026, 0), ["2025-09-28", "2026-09-26"]);
assert.deepEqual(bounds("apple", 2026, 1), ["2025-09-28", "2025-12-27"]);
assert.deepEqual(bounds("apple", 2026, 4), ["2026-06-28", "2026-09-26"]);
assert.deepEqual(bounds("apple", 2028, 1), ["2027-09-26", "2028-01-01"]); // 14 weeks
assert.deepEqual(bounds("apple", 2028, 2), ["2028-01-02", "2028-04-01"]);
assert.deepEqual(bounds("calendar", 2028, 1), ["2028-01-01", "2028-03-31"]);
for (const calendar of ["apple", "calendar"]) {
    for (let year = 2025; year < 2040; year++) {
        const [start, end] = fiscalBounds(calendar, year, 0);
        let next = start;
        for (let q = 1; q <= 4; q++) {
            const [from, to] = fiscalBounds(calendar, year, q);
            assert.ok(from.equals(next));
            next = to.plus({days: 1});
        }
        assert.ok(next.equals(end.plus({days: 1})));
        assert.ok(next.equals(fiscalBounds(calendar, year + 1, 0)[0]));
    }
}

const app = dashboard("2026-12-19");
assert.deepEqual(app.dates, ["2026-01-01", "2026-12-19"]);
assert.equal(app.s.quarter, 0);
assert.equal(app.periodOptions().fiscal, true);
assert.equal(app.periodOptions().quarters[0].label, "Year to date");
app.chooseComparison("year");
assert.deepEqual(app.priorDates, ["2025-01-01", "2025-12-19"]);
app.pickRange("all");
assert.equal(app.periodOptions().valid, false); // archive boundary
app.pickFiscal("calendar", 2026, 0);
assert.deepEqual(app.dates, ["2026-01-01", "2026-12-19"]);
assert.deepEqual(app.priorDates, ["2025-01-01", "2025-12-19"]);
app.pickFiscal("calendar", 2026, 2);
app.chooseComparison("previous");
assert.deepEqual(app.priorDates, ["2026-01-01", "2026-03-31"]);
app.pickFiscal("calendar", 2026, 1);
assert.deepEqual(app.priorDates, ["2025-10-01", "2025-12-31"]);
app.pickFiscal("calendar", 2026, 4);
assert.deepEqual(app.priorDates, ["2026-07-01", "2026-09-19"]);
app.pickFiscal("apple", 2026, 0); // switch around an existing range ending in December
assert.equal(app.s.year, 2027);
assert.deepEqual(app.dates, ["2026-09-27", "2026-12-19"]);
assert.deepEqual(app.priorDates, ["2025-09-28", "2025-12-20"]);
assert.equal(app.periodOptions().quarters[2].disabled, true);
app.pickFiscal("apple", 2027, 1);
assert.deepEqual(app.priorDates, ["2026-06-28", "2026-09-19"]);
app.pickFiscal("apple", 2026, 3);
assert.deepEqual(app.dates, ["2026-03-29", "2026-06-27"]);
assert.deepEqual(app.priorDates, ["2025-12-28", "2026-03-28"]);
app.pickFiscal("apple", 2025, 3);
assert.equal(app.periodOptions().quarters[2].disabled, true);
assert.equal(app.periodOptions().valid, false);
app.chooseComparison("");
app.pickRange("month2");
app.chooseComparison("previous");
assert.deepEqual(app.dates, ["2026-11-01", "2026-12-19"]);
assert.deepEqual(app.priorDates, ["2026-09-01", "2026-10-19"]);
app.pickRange("custom");
Object.assign(app.s, {start: "2026-02-25", end: "2026-03-02"});
assert.equal(app.periodOptions().pending, true);
app.applyPeriod();
assert.deepEqual(app.priorDates, ["2026-02-19", "2026-02-24"]);
app.chooseComparison("custom");
Object.assign(app.s, {compareFrom: "2025-09-01", compareTo: "2025-09-30"});
app.applyPeriod();
assert.deepEqual(app.priorDates, ["2025-09-01", "2025-09-30"]);
assert.equal(app.periodOptions().pending, false);
for (const invalid of ["", "2025-08-31", "2025-09-31", "2026-12-20"]) {
    app.s.compareTo = invalid;
    assert.equal(app.periodOptions().valid, false);
}
app.chooseComparison("");
app.pickRange("all");
assert.equal(app.opening, true);
assert.equal(app.priorDates, null);
assert.deepEqual(app.dates, ["2025-01-01", "2026-12-19"]);
app.pickRange("live");
assert.deepEqual(app.dates, ["2026-01-01", "2026-12-19"]);
assert.equal(app.s.quarter, 0);
assert.equal(app.s.calendar, "calendar");
const leap = dashboard("2028-02-29");
assert.deepEqual(leap.dates, ["2026-01-01", "2028-02-29"]);
assert.equal(leap.s.quarter, "live");
assert.equal(leap.periodOptions().fiscal, false);
leap.pickRange("all");
leap.pickRange("live");
assert.deepEqual(leap.dates, ["2026-01-01", "2028-02-29"]);
leap.pickFiscal("calendar", 2028, 1);
leap.chooseComparison("year");
assert.deepEqual(leap.priorDates, ["2027-01-01", "2027-02-28"]);
leap.pickRange("month1");
leap.chooseComparison("previous");
assert.deepEqual(leap.priorDates, ["2028-01-01", "2028-01-31"]);
console.log("Calendar, Apple fiscal weeks, date limits, presets and comparisons passed.");
