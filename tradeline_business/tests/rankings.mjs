import assert from "node:assert/strict";
import { prepare, rank, attachPrior, priorKey } from "../static/src/rankings.js";

const customers = {};
const docs = [];
function sale(id, industry, rep, family, qty, net, source = "Odoo") {
    customers[id] = {name: id, industry, aliases: [], saved: industry};
    docs.push({number:"INV"+docs.length,id: docs.length + 1, date: source === "Odoo" ? "2026-02-01" : "2025-12-31",
        source, customer: id, rep, repId: rep === "A" ? 1 : 2, refund: qty < 0, net,
        items: [{family, product: family, qty, net}]});
}
sale("phone", "Education", "A", "iPhone", 3, 30.01);
sale("phone", "Education", "A", "iPhone", -1, -10.01);
sale("mixed", "Health", "A", "iPhone", 1, 10);
sale("mixed", "Health", "B", "Mac", 1, 20, "Archive");
sale("bundle", "Health", "B", "iPhone", 1, 10);
docs.at(-1).items.push({family:"Accessories / services",product:"Case",qty:1,net:2});
sale("returned", "Education", "B", "iPhone", 1, 10);
sale("returned", "Education", "B", "iPhone", -1, -10);
sale("unclear", "Unclassified", "", "iPhone", 1, 10);
docs.at(-1).mismatch = true;
const data = {customers, docs, digits: 2};
const profiles = prepare(data);
const run = opts => rank(data, profiles, {dimension:"company", metric:"net", pins:{}, query:"", ...opts});
assert.deepEqual(run({segment:"only"}).rows.map(r => r.key), ["phone"]);
assert.deepEqual(run({segment:"mac",source:"Odoo"}).rows.map(r => r.key), ["phone","bundle"]);
assert.equal(run({segment:"check"}).rows[0].key, "unclear");
assert.equal(run({}).total.net, 72);
assert.equal(run({}).total.count, 6);
assert.equal(run({}).total.credits, 2);
assert.equal(run({}).total.lines, 9);
assert.equal(run({dimension:"invoice",query:"Case"}).total.lines, 1);
assert.equal(run({dimension:"company",pins:{company:"bundle"}}).total.lines, 2);
assert.equal(run({dimension:"invoice",pins:{company:"returned"}}).total.lines, 2);
assert.equal(run({}).total.breadth, 2);
assert.equal(run({pins:{industry:"Health",family:"iPhone"}}).total.net,20);
const legend={industry:{include:true,keys:["Health"]},family:{include:false,keys:["iPhone"]}};
const filtered=run({legend});
assert.equal(filtered.total.net,22);
assert.equal(filtered.total.units,2);
assert.equal(filtered.total.lines,2);
assert.equal(filtered.sectors.get("Health"),2200);
assert.equal(filtered.total.mix.has("iPhone"),false);
assert.equal(filtered.trend.get("2026-02"),200);
assert.equal(filtered.choices.industry.has("Education"),true);
assert.equal(filtered.choices.family.has("iPhone"),true);
const hidden=run({legend:{family:{include:true,keys:[]}}});
assert.equal(hidden.total.units,0);
assert.equal(hidden.total.lines,0);
assert.equal(hidden.choices.family.size,3);
assert.equal(run({legend,source:"Odoo"}).total.net,2);
assert.equal(run({legend,source:"Archive"}).total.net,20);
const reps = run({dimension:"rep",metric:"breadth"});
assert.equal(reps.rows[0].breadth,2);
assert.equal(reps.rows.at(-1).rank,"—");
assert.equal(run({dimension:"invoice",query:"Case"}).rows[0].net,2);
for (const dimension of ["company","rep","month","invoice","industry","family","branch","product","category"]) {
    assert.equal(run({dimension}).rows.reduce((n,r)=>n+r.cents,0),7200);
    assert.equal(run({dimension}).rows.reduce((n,r)=>n+r.lines,0),9);
}
console.log("Ranking, scope, credit and cross-sell checks passed");
assert.equal(run({dimension:"company",segment:"only"}).rows[0].leadingRep, "A · Odoo 1");
const incomplete = prepare({...data, incomplete:true});
assert.equal(incomplete.get("phone").mac, false);
assert.equal(incomplete.get("phone").only, false);

const chartReport = run({segment:"only"});
assert.equal(chartReport.segments.only,1);
assert.equal(chartReport.segments.mixed,1);
assert.equal(chartReport.segments.check,1);
assert.equal(chartReport.rows[0].phones,2);
assert.equal(chartReport.rows[0].orders,1);
assert.equal(chartReport.trend.get("2026-02"),2000);
assert.equal(chartReport.sectors.get("Education"),2000);
const {visuals} = await import("../static/src/insights.js");
const charts = visuals(run({}),["2025-12-01","2026-02-28"],2,"");
assert.deepEqual(charts.periods.map(m=>m.value),[20,0,52]);
assert.equal(charts.slices.reduce((a,r)=>a+r.percent,0).toFixed(1),"100.0");
assert.equal(charts.industries.reduce((a,r)=>a+r.value,0),72);
customers.phone.status = "Verified";
customers.unclear.status = "Unknown";
assert.equal(run({}).total.verified.size,1);
assert.equal(run({}).total.unknown.size,1);
assert.deepEqual(run({flag:"Verified"}).rows.map(r=>r.key),["phone"]);
assert.deepEqual(run({differences:true}).rows.map(r=>r.key),["unclear"]);
assert.equal(run({differences:true,dimension:"invoice"}).rows[0].net,10);
customers.phone.typeConflict = true;
customers.phone.comparison = "Different";
docs[0].business = false;
docs[1].business = true;
const mixedTypes = prepare(data);
assert.equal(run({flag:"Different"}).total.net,20);
assert.equal(mixedTypes.get("phone").only,true);
assert.equal(mixedTypes.get("phone").mac,true);
customers.mixed.supplier = true;
const clean = rank(data, mixedTypes, {dimension:"company", pins:{}, query:"", metric:"net", excludeSuppliers:true}, true);
assert.equal(clean.total.net, 42);
assert.equal(clean.total.accounts, 4);
assert.equal(clean.segments.mac, 2);
assert.equal(clean.trend.get("2026-02"),4200);
assert.equal(clean.trend.has("2025-12"),false);
for (const rows of [clean.rows, clean.boards.rep, clean.boards.industry]) {
    assert.equal(rows.reduce((sum,r)=>sum+r.share,0).toFixed(4),"100.0000");
}
assert.equal(run({query:"returned"}).rows[0].share,null);
assert.equal(run({dimension:"invoice", query:"INV1"}).rows[0].share,null);
assert.ok(run({dimension:"invoice"}).rows.some(r => r.share < 0));

const {orderRows} = await import("../static/src/rankings.js");
customers.phone.reference = "https://example.org";
for (const scope of [{}, {source:"Archive"}, {flag:"source"}, {pins:{family:"iPhone"}}, {query:"mixed"}, {excludeSuppliers:true}]) {
    const f = {dimension:"company", metric:"net", pins:{}, query:"", ...scope};
    const result = rank(data, mixedTypes, f, true);
    for (const dimension of ["rep","industry"]) {
        for (const metric of ["net", "breadth", "last", "accounts"]) {
            const panel = orderRows(result.boards[dimension],dimension,metric);
            const standalone = rank(data,mixedTypes,{...f,dimension,metric});
            const values = rows => rows.map(r => [r.rank,r.key,r.cents,r.count,r.credits,r.breadth,r.accounts,r.top,r.leadingRep]);
            assert.deepEqual(values(panel),values(standalone.rows));
            assert.equal(panel.reduce((n,r)=>n+r.cents,0),result.total.cents);
        }
    }
}
console.log("Independent ranking tables reconcile with standalone reports.");

Object.assign(customers.unclear, {status:"Tentative", industry:"Biotechnology", hints:"Biotechnology", review:true});
customers.mixed.status = "Proposed";
const reviewed = prepare(data);
const selection = flag => rank(data, reviewed, {dimension:"company", pins:{}, query:"", metric:"net", flag});
assert.equal(selection("").total.tentative.size, 1);
assert.equal(selection("").total.proposed.size, 1);
assert.equal(selection("").total.breadth, 3);
assert.equal(selection("Tentative").total.breadth, 1);
assert.equal(selection("Tentative").total.net, 10);
assert.equal(selection("research").rows.length, 0);
assert.deepEqual(selection("Proposed").rows.map(r=>r.key), ["mixed"]);
assert.ok(!selection("auto").rows.some(r=>["mixed","unclear"].includes(r.key)));
assert.equal(selection("").total.net, 72);
console.log("Tentative sales reconcile and count toward industry reach.");

const chartData = visuals({
    trend: new Map([["2026-02", -100], ["2026-03", 200]]),
    sectors: new Map(), total: {mix: new Map()},
}, ["2026-01-02", "2026-04-15"], 2, "Odoo");
assert.deepEqual(chartData.periods.map(m => m.complete), [false, true, true, false]);
assert.equal(chartData.low, -1);
assert.equal(chartData.high, 2);
assert.ok(chartData.periods[1].y > chartData.zero && chartData.periods[2].y < chartData.zero);

const variants = structuredClone(data);
variants.docs[0].items[0].sku = "A1";
variants.docs[1].items[0].sku = "A1";
variants.docs[2].items[0].sku = "B2";
const variantProfiles = prepare(variants);
const view = (dimension, pins) => rank(variants, variantProfiles, {dimension, pins, query:"", metric:"net"});
const phones = view("family", {}).rows.find(r=>r.key==="iPhone");
const models = view("product", {family:"iPhone"}).rows;
assert.equal(phones.products.size, 3);
assert.equal(models.reduce((sum,r)=>sum+r.net,0), phones.net);
const first = models.find(r=>r.sku==="A1");
assert.equal(first.net,20);
assert.equal(first.units,2);
assert.deepEqual(view("company", {product:first.key}).rows.map(r=>r.key), ["phone"]);
assert.equal(view("invoice", {product:first.key}).rows.length, 2);
console.log("Family, SKU, customer and credit drill-downs reconcile.");

const current = run({dimension:"day", pins:{month:"2026-02"}});
const feb = visuals(current, ["2025-01-01","2026-12-15"], 2, "", {month:"2026-02"});
assert.equal(feb.periodKey, "day");
assert.equal(feb.periods.length, 28);
assert.equal(feb.periods[0].value, current.total.net);
assert.equal(feb.periods[1].value, 0);
assert.equal(run({dimension:"invoice", pins:{day:"2026-02-01"}}).total.net, feb.periods[0].value);
const two = visuals(run({}),["2025-12-01","2026-01-31"],2,"",{},"2026-01-31");
assert.equal(two.periods.length,62);
assert.equal(two.periods[30].value,20);
assert.equal(two.periods.at(-1).complete,false);
assert.equal(visuals(run({}),["2025-12-01","2026-02-01"],2,"").periodKey,"month");
const one = visuals(run({}),["2026-02-01","2026-02-01"],2,"");
assert.equal(one.periods[0].x,250);
assert.equal(one.ticks.length,1);
const bounds = ["2026-02-01", "2026-02-03"], priorBounds = ["2025-01-05", "2025-01-06"];
const paired = visuals(run({}),bounds,2,"",{},"",{
    dates:priorBounds, report:{daily:new Map([["2025-01-05",9100],["2025-01-06",-950]])},
    match:(dim,key)=>priorKey(dim,key,bounds,priorBounds),
});
assert.deepEqual(paired.periods.map(m=>m.prior),[91,-9.5,undefined]);
assert.deepEqual(paired.ticks.map(m=>m.key),["2026-02-01","2026-02-02","2026-02-03"]);
assert.equal(paired.high,91);
assert.equal(paired.low,-9.5);
assert.equal(paired.priorPoints,"8,10 250,117");
assert.equal(paired.previous[1].priorLabel,"2025-01-06");
const {trendWindow} = await import("../static/src/insights.js");
const original = structuredClone(paired.periods);
const zoomed = trendWindow(paired.periods, {start:1,count:2});
assert.deepEqual(zoomed.periods.map(m=>m.x),[8,492]);
assert.equal(zoomed.previous.length,1);
assert.equal(zoomed.high,0);
assert.equal(trendWindow(paired.periods, null, "current").high,52);
assert.equal(trendWindow(paired.periods, null, "current").previous.length,0);
assert.equal(trendWindow(paired.periods, null, "prior").peak.prior,91);
assert.deepEqual(paired.periods,original);
console.log("Day drill-down, zero days, month scope, partial day and cross-year periods passed.");


const grouped = opts => rank(variants, variantProfiles, {dimension:"product", pins:{}, query:"", metric:"net", groupBy:"family", ...opts});
const familyView = grouped({});
assert.equal(familyView.subtotals[0].key, "iPhone");
assert.equal(familyView.subtotals[0].productCount,3);
assert.equal(familyView.subtotals[0].credits,2);
assert.equal(familyView.subtotals[0].net,phones.net);
for (const groupBy of ["family","rep","industry","category","branch"]) {
    const {subtotals,rows,total} = grouped({groupBy,groupMetric:"label",groupAsc:true});
    assert.equal(subtotals.reduce((sum,r)=>sum+r.cents,0),total.cents);
    assert.equal(rows.reduce((sum,r)=>sum+r.cents,0),total.cents);
    for (const parent of subtotals) {
        const children = rows.filter(row=>row.group === parent);
        assert.equal(children.length,parent.productCount);
        assert.equal(children.reduce((sum,r)=>sum+r.cents,0),parent.cents);
        assert.ok(children.every(row=>row.groupKey === parent.key));
    }
}
const latest = run({metric:"last",asc:true,secondary:"label",secondaryAsc:true});
assert.deepEqual(latest.rows.map(r=>r.key),["bundle","mixed","phone","returned","unclear"]);
assert.equal(run({dimension:"invoice",metric:"last",asc:true}).rows[0].doc.date,"2025-12-31");
assert.equal(run({dimension:"company",metric:"net",asc:true}).rows.at(-1).width,100);
const compare = attachPrior(grouped({}),grouped({source:"Odoo"}),"product");
assert.equal(compare.total.prior,52);
assert.equal(compare.subtotals.find(r=>r.key==="Mac").change,null);
assert.equal(compare.rows.find(r=>r.sku==="A1").change,0);
const currentDates = ["2026-01-01","2026-03-30"], priorDates = ["2025-10-01","2025-12-28"];
assert.equal(priorKey("month","2026-03",currentDates,priorDates),"2025-12");
assert.equal(priorKey("day","2026-02-01",currentDates,priorDates),"2025-11-01");
console.log("Supplier filter, shares, subtotals, comparisons and multi-column sorting passed.");
