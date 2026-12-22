import assert from "node:assert/strict";
import { resolveScope, scopeControls } from "../static/src/scope.js";
import { prepare, rank } from "../static/src/rankings.js";

const data = {digits:2, customers:{a:{name:"Atlas", industry:"Technology", supplier:true, aliases:[]}},
    docs:[{customer:"a", id:5, source:"Odoo", number:"INV-1", date:"2026-02-01",
        items:[{line:13, family:"iPhone", product:"Phone", qty:300, net:1000},
            {line:14, family:"Mac", product:"Laptop", qty:50, net:500}]},
    {customer:"a", id:5, source:"Archive", number:"INV-1", date:"2025-02-01", refund:true,
        items:[{line:13, family:"iPhone", product:"Phone", qty:-3, net:-10}]}]};
const original = structuredClone(data);
const company = {"c:a":{value:true}};
const invoice = {"d:Odoo:5":{value:false}};
const partial = {"d:Odoo:5:13":{value:25, original:300}};
assert.equal(resolveScope(data,true,{}).data.docs.length,0);
assert.equal(resolveScope(data,false,{"c:a":{value:false}}).data.docs.length,0);
assert.equal(resolveScope(data,true,company).totals.units,347);
assert.equal(resolveScope(data,true,{...company,...invoice}).totals.units,-3);
const result = resolveScope(data,true,{...invoice,...partial},true);
assert.deepEqual(result.totals,{units:25,core:25,cents:8333,excluded:1,partial:1});
assert.equal(result.company[0].kept,25);
assert.equal(result.invoice[0].units,350);
assert.equal(result.invoice[0].no,2);
assert.equal(result.line[0].kept,25);
assert.deepEqual(data,original);
const profiles = prepare(result.data);
assert.equal(profiles.get("a").only,true);
const report = rank(result.data,profiles,{dimension:"invoice",pins:{},query:"",metric:"net"});
assert.equal(report.rows[0].items.length,1);
assert.equal(report.rows[0].share,100);
assert.equal(report.total.net,83.33);
assert.equal(report.total.units,25);
assert.equal(resolveScope(data,true,{"d:Archive:5:13":{value:2,original:-3}}).totals.cents,-667);
assert.equal(resolveScope(data,true,{"d:Odoo:5:13":{value:2,original:200}}).totals.units,0);
const example = structuredClone(original);
example.customers.a.name = "تو بي لتكنولوجيا المعلومات ونظم المعلومات";
example.customers.b = {...example.customers.a,name:"Example",tags:["Supplier (B2B)"]};
example.docs[1].customer = "b";
const panel = {...scopeControls,preview:resolveScope(example,true,{},true),draftRules:{},
    meeting:{query:"2B",kind:"company",status:"all",page:0},scopeList:{}};
panel.filterScope();
assert.deepEqual(panel.meeting.rows.map(row=>row.key),["c:a"]);
console.log("Supplier exceptions, nested overrides, source isolation, credits, partial sales and profiles passed");
