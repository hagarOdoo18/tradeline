// Run with Node 22+, jsdom 25 and ODOO_ROOT set to the Odoo 18 source checkout.
// Compile the actual template to catch Owl handler errors missed by XML parsing.
const fs=require("fs"), {JSDOM}=require("jsdom"),assert=require("node:assert/strict");
const {window:w}=new JSDOM("",{pretendToBeVisual:true,runScripts:"outside-only",url:"https://example.org/odoo/action-1"});
const read=f=>fs.readFileSync(f,"utf8");
for(const lib of ["owl/owl","luxon/luxon"])w.eval(read(process.env.ODOO_ROOT+"/addons/web/static/lib/"+lib+".js"));
const path=__dirname+"/../static/src/";
w.HTMLElement.prototype.scrollTo=w.HTMLElement.prototype.scrollIntoView=()=>{};
w.data={company:"Demo",currency:"EGP",digits:2,notes:[],customers:{a:{name:"Demo School",industry:"Education",aliases:[],tags:[],types:[],status:"Proposed",comparison:"Match"}},docs:[{business:true,id:1,date:"2026-02-01",number:"INV1",source:"Odoo",rep:"Test",customer:"a",net:5,items:[{family:"Mac",product:"Air",category:"Laptop",sku:"A1",net:5,qty:1}]}]};
w.eval("const routerBus=new EventTarget(),router={current:{action:1}};window.addEventListener('popstate',()=>{routerBus.dispatchEvent(new Event('BEFORE_ROUTE_CHANGE'));router.skipLoad=false;});"+
"const {Component,onMounted,onWillUnmount,onWillDestroy,useState,useRef}=owl;const useService=name=>name==='orm'?{call:async()=>data}:{currentCompany:{id:1},activeCompanyIds:[1]};"+
["rankings","insights","business"].map(name=>read(path+name+".js").replace(/^import .*$/gm,"").replace(/^export /gm,"").replace(/^registry.category.*$/m,"window.B=Business;")).join("\n"));
const settle=()=>new Promise(r=>w.requestAnimationFrame(()=>w.requestAnimationFrame(()=>w.requestAnimationFrame(r))));
const find=(s)=>{const el=w.document.querySelector(s);assert.ok(el,s);return el};
const click=async s=>{find(s).dispatchEvent(new w.MouseEvent("click",{bubbles:true}));await settle()};
(async()=>{
const app=new w.owl.App(w.B,{templates:read(path+"business.xml")});
const vm=await app.mount(w.document.body);await settle();
await click(".resultTable td.title .shortcuts button");
assert.equal(vm.s.f.dimension,"product");
await click(".contextTabs button:nth-child(3)");
assert.equal(vm.s.f.dimension,"invoice");
await click(".chips button");
assert.deepEqual(Object.keys(vm.s.f.pins),[]);
assert.ok(!JSON.stringify(w.history.state).includes("School"));
w.history.back();await settle();assert.equal(vm.s.f.pins.company,"a");
w.history.back();await settle();assert.equal(vm.s.f.dimension,"product");
w.history.forward();await settle();assert.equal(vm.s.f.dimension,"invoice");
await click(".steps button");assert.ok(vm.s.stacked);
console.log("Owl clicks, pin removal, Back twice, Forward and breadcrumb passed");
for(const entry of [".sector",'.league table[aria-label="Industries"] td.title button']) {
    await click(entry);
    assert.equal(vm.s.f.pins.industry,"Education");
    assert.equal(vm.s.f.dimension,"company");
    assert.equal(find(".industryHeading h2").textContent, "Education");
    assert.equal(find(".industryChoices button:nth-child(2) b").textContent,"1");
    await click(".industryChoices button:nth-child(2)");
    assert.equal(vm.s.f.dimension, "product");
    assert.equal(vm.report.total.net, 5);
    await click(".resultTable td.title .shortcuts button");
    assert.equal(vm.s.f.dimension,"company");
    assert.ok(vm.s.f.pins.product);
    await click(".industryTools button");
    assert.deepEqual(Object.keys(vm.s.f.pins),["industry"]);
    await click(".resultTable td.title button");
    assert.equal(vm.s.f.pins.company, "a");
    assert.equal(vm.s.f.dimension, "product");
    await click(".industryChoices button:last-child");
    assert.equal(vm.s.f.dimension, "invoice");
    assert.equal(vm.report.rows.length, 1);
    await click(".industryHeading button");
    assert.deepEqual(Object.keys(vm.s.f.pins),[]);
    assert.equal(vm.s.f.dimension, "industry");
    await click(".resultTable td.title button");
    assert.equal(vm.s.f.dimension,"company");
    await click(".steps button");
    assert.ok(vm.s.stacked);
}
console.log("Industry chart, rankings, companies, products, invoices and industry reset passed.");
await click('.league table[aria-label="Sales reps"] td.title button');
assert.equal(vm.s.f.pins.rep,"Test · Odoo");
assert.equal(vm.s.f.dimension,"industry");
await click(".resultTable td.title button");
assert.equal(vm.s.f.dimension,"company");
await click(".resultTable td.title button");
assert.equal(vm.s.f.dimension,"product");
await click(".resultTable td.title button");
assert.equal(vm.s.f.dimension,"invoice");
assert.equal(vm.report.rows[0].doc.number,"INV1");
await click(".industryTools button");
assert.deepEqual(Object.keys(vm.s.f.pins),["rep"]);
await click(".industryHeading button");
assert.equal(vm.s.f.dimension,"rep");
await click(".steps button");
console.log("Sales rep to industry, customer, product, invoice and reset passed.");
vm.s.start="2026-02-01";vm.s.end="2026-02-28";
await vm.refresh();await settle();
assert.equal(find(".graphs h2").textContent,"Daily sales");
assert.equal(w.document.querySelectorAll(".trend g").length,28);
await click(".trend g");
assert.equal(vm.s.f.pins.day,"2026-02-01");
assert.equal(vm.s.f.dimension,"invoice");
await click(".trailBack");
assert.equal(vm.s.f.pins.day,undefined);
assert.equal(w.document.querySelectorAll(".trend g").length,28);
console.log("Daily chart, click to invoice and return passed");
w.close()
})().catch(e=>{console.error(e);w.close();process.exitCode=1});
