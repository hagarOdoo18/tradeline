// Run with ODOO_ROOT pointing at the Odoo 18 checkout.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const lib = process.env.ODOO_ROOT + "/addons/web/static/lib/luxon/luxon.js";
globalThis.luxon = vm.runInNewContext(fs.readFileSync(lib, "utf8") + "\nluxon");
const src = new URL("../static/src/", import.meta.url);
const data = fs.readFileSync(new URL("weekly_data.js",src),"utf8")
    .replace('"./periods"', JSON.stringify(new URL("periods.js",src).href));
const {weekInfo, prepareRows, summarize, industryStatus} = await import("data:text/javascript," + encodeURIComponent(data));
const start = luxon.DateTime.utc(2026,9,27);
for (let i=0; i<364; i++) {
    const week = weekInfo(start.plus({days:i}).toISODate());
    assert.equal(week.fy,2027);
    assert.equal(week.week,Math.floor(i/7)+1);
    assert.equal(week.q,Math.floor(i/91)+1);
    assert.equal(week.p,1+[35,63,91,126,154,182,217,245,273,308,336].filter(n=>n<=i).length);
}
assert.equal(weekInfo("2026-09-26").fy,2026);
assert.equal(weekInfo("2027-09-26").fy,2028);
assert.equal(weekInfo("2026-12-12").start,"2026-12-06");
const rows = prepareRows(["21","SMB","VO","1R","M8","QW","2L"].map((code,i)=>
    ["2026-12-12",code,"Example","INV","SKU","Product","Mac","Store",i?-1:2,i?-100:200,i+2,"example.xlsx"]));
assert.deepEqual(summarize(rows,"segment").map(g=>[g.name,g.units,g.amount]),
    [["SMB",1,100],["Enterprise",-5,-500]]);
assert.equal(summarize(rows,"group").find(g=>g.name==="Education").count,3);
const mismatch = [["2026-10-12","2L","Example","INV","SKU","Product","Mac","Store",1,100,2,"test.xlsx",2,"Technology","Test","Mac"]];
assert.equal(prepareRows(mismatch,true)[0].week,2);
assert.equal(prepareRows(mismatch,false)[0].week,3);
assert.equal(prepareRows(mismatch,true)[0].dateWeek,3);
assert.equal(industryStatus("", "Unresolved"), "Unclassified");
assert.equal(industryStatus("Technology", "Estimate · ambiguous"), "Estimate");
assert.equal(industryStatus("Technology", "Likely name match"), "Estimate");
assert.equal(industryStatus("Retail", "Workbook · activity stated in company name"), "Name-based");
assert.equal(industryStatus("Manufacturing", "User assigned · March"), "User assigned");
assert.equal(industryStatus("Manufacturing", "TradeLine Business · saved industry"), "Other sources");
