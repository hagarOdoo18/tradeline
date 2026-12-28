/** @odoo-module **/

const firstReportDay = "2025-01-01";
const firstInvoiceDay = "2026-01-01";
const reportDay = value => luxon.DateTime.fromISO(value, {zone: "utc"});

function invoicePeriod(today) {
    const year = Number(today.slice(0, 4));
    return {
        calendar: "calendar", year, quarter: year === 2026 ? 0 : "live",
        start: firstInvoiceDay, end: today,
    };
}

export function periodState(today) {
    return {
        ...invoicePeriod(today),
        compare: "", compareFrom: "", compareTo: "",
    };
}

function appleYearEnd(year) {
    const september = reportDay(year + "-09-30");
    return september.minus({days: (september.weekday + 1) % 7});
}

// Apple closes on the last Saturday in September. Count Q2–Q4 backwards
// so any 53rd week belongs to Q1. Year numbers always refer to the close.
export function fiscalBounds(calendar, year, quarter) {
    if (calendar === "apple") {
        const close = appleYearEnd(year);
        const start = quarter > 1 ? close.minus({weeks: 13 * (5 - quarter)}).plus({days: 1})
            : appleYearEnd(year - 1).plus({days: 1});
        const end = quarter ? close.minus({weeks: 13 * (4 - quarter)}) : close;
        return [start, end];
    }
    const start = reportDay(year + "-01-01").plus({months: quarter ? (quarter - 1) * 3 : 0});
    return [start, start.plus({months: quarter ? 3 : 12}).minus({days: 1})];
}

function availablePeriod(calendar, year, quarter, today) {
    const [start, end] = fiscalBounds(calendar, year, quarter).map(d => d.toISODate());
    // Never silently clip a fiscal year or quarter to the archive boundary.
    if (start < firstReportDay || start > today) return null;
    return [start, end > today ? today : end];
}

function validDates(start, end, today) {
    return start >= firstReportDay && start <= end && end <= today &&
        reportDay(start).isValid && reportDay(end).isValid;
}

function previousDates(s) {
    const start = reportDay(s.start), end = reportDay(s.end);
    const lastYear = s.compare === "year";
    if (Number.isInteger(s.quarter)) {
        const [first, last] = fiscalBounds(s.calendar, s.year, s.quarter);
        const quarter = lastYear || !s.quarter ? s.quarter : s.quarter - 1 || 4;
        const year = lastYear || s.quarter <= 1 ? s.year - 1 : s.year;
        const [from, to] = fiscalBounds(s.calendar, year, quarter);
        if (end.equals(last)) return [from, to];
        // Match elapsed fiscal days for an open Apple period. Calendar
        // comparisons keep the day of month and clamp at month end.
        const through = s.calendar === "apple"
            ? from.plus({days: end.diff(first, "days").days})
            : end.minus({months: lastYear || !s.quarter ? 12 : 3});
        return [from, through > to ? to : through];
    }
    if (lastYear) return [start.minus({years: 1}), end.minus({years: 1})];
    if (s.quarter.startsWith("month")) {
        const months = Number(s.quarter.slice(-1));
        const through = end.day === end.daysInMonth ? start.minus({days: 1}) : end.minus({months});
        return [start.minus({months}), through];
    }
    // Arbitrary ranges use the same inclusive day count immediately before.
    return [start.minus({days: end.diff(start, "days").days + 1}), start.minus({days: 1})];
}

export function comparisonDates(s, today) {
    if (!s.compare || !validDates(s.start, s.end, today)) return null;
    const [start, end] = s.compare === "custom" ? [s.compareFrom, s.compareTo]
        : previousDates(s).map(d => d.toISODate());
    return validDates(start, end, today) ? [start, end] : null;
}

export const periodControls = {
    periodOptions() {
        const {s, today} = this;
        const current = reportDay(today).year;
        const latest = current + Number(s.calendar === "apple" && today > appleYearEnd(current).toISODate());
        const years = Array.from({length: latest - 2024}, (_, index) => latest - index);
        const quarters = [0, 1, 2, 3, 4].map(q => {
            const dates = availablePeriod(s.calendar, s.year, q, today);
            return {q, title: dates ? dates.join(" – ") : "Outside available dates",
                label: q ? "Q" + q : dates && dates[1] < fiscalBounds(s.calendar, s.year, q)[1].toISODate()
                    ? "Year to date" : "Full year", disabled: !dates};
        });
        const prior = comparisonDates(s, today);
        const rangeValid = validDates(s.start, s.end, today);
        return {years, quarters, fiscal: Number.isInteger(s.quarter), rangeValid,
            valid: rangeValid && (!s.compare || !!prior),
            pending: s.start !== this.dates[0] || s.end !== this.dates[1] ||
                prior?.join() !== this.priorDates?.join()};
    },

    pickFiscal(calendar, year, quarter) {
        const s = this.s;
        if (calendar !== s.calendar) {
            // Switching calendars opens the fiscal year containing the selected end date.
            const anchor = validDates(s.start, s.end, this.today) ? s.end : this.today;
            year = reportDay(anchor).year;
            if (calendar === "apple" && anchor > appleYearEnd(year).toISODate()) year++;
        }
        const options = Number.isInteger(quarter) ? [quarter, 0, 1, 2, 3, 4] : [0, 1, 2, 3, 4];
        for (const q of options) {
            const dates = availablePeriod(calendar, year, q, this.today);
            if (!dates) continue;
            Object.assign(s, {calendar, year, quarter: q, start: dates[0], end: dates[1]});
            return this.applyPeriod();
        }
    },

    pickRange(value) {
        const s = this.s;
        if (value === "live") {
            Object.assign(s, invoicePeriod(this.today));
            return this.applyPeriod(true);
        }
        s.quarter = value;
        if (value === "custom") return;
        const months = value === "all" ? 0 : Number(value.slice(-1));
        const start = months ? reportDay(this.today).startOf("month").minus({months: months - 1}).toISODate()
            : firstReportDay;
        s.start = start < firstReportDay ? firstReportDay : start;
        s.end = this.today;
        return this.applyPeriod(!months);
    },

    chooseComparison(mode) {
        const s = this.s;
        if (mode === "custom" && !s.compareFrom) {
            [s.compareFrom, s.compareTo] = comparisonDates(s, this.today) ||
                comparisonDates({...s, compare: "previous"}, this.today) || ["", ""];
        }
        s.compare = mode;
        if (mode !== "custom") return this.applyPeriod();
    },

    applyPeriod(opening = false) {
        if (this.periodOptions().valid) return this.refresh(opening === true && !this.s.compare);
    },
};
