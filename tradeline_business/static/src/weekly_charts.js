/** @odoo-module **/
import { Component, useState } from "@odoo/owl";
import { summarize } from "./weekly_data";

const colors = ["#007c48", "#54c992", "#506c9b", "#ecad50", "#9673c0", "#b8c2ca"];
const compact = new Intl.NumberFormat("en-US", {notation:"compact", maximumFractionDigits:1});
const money = new Intl.NumberFormat("en-US", {minimumFractionDigits:2, maximumFractionDigits:2});

export class WeeklyCharts extends Component {
    static template = "tradeline_business.WeeklyCharts";
    static props = {rows:Array, metric:String, onFilter:{type:Function, optional:true}};

    setup() {
        this.s = useState({dimension:"family", point:"", slice:0, expanded:"", zoom:null, drag:null});
    }

    format(value, short = false) {
        const egp = this.props.metric === "amount";
        if (short) return compact.format(egp ? value/100 : value);
        return egp ? money.format(value/100) + " EGP" : value.toLocaleString("en-US") + " units";
    }

    select(key, value) {
        this.s.point = "";
        this.s.slice = 0;
        this.props.onFilter?.(key, value);
    }

    expand(key) {
        this.s.expanded = this.s.expanded === key ? "" : key;
    }

    navigate(event, point, daily) {
        const key = event.key;
        if (key === "Enter" || key === " ") {
            event.preventDefault();
            if (!daily) this.select("week", point.name);
            return;
        }
        const group = event.currentTarget;
        const target = {
            ArrowLeft:group.previousElementSibling, ArrowRight:group.nextElementSibling,
            Home:group.parentNode.querySelector("g"), End:group.parentNode.lastElementChild,
        }[key];
        if (target && target.localName === "g") {
            event.preventDefault();
            target.focus();
        }
    }

    get trend() {
        const {rows, metric} = this.props;
        const data = summarize(rows, "start").sort((a,b) => a.name.localeCompare(b.name));
        const single = data.length === 1;
        const series = single ? summarize(rows, "day").sort((a,b) => a.name.localeCompare(b.name)) : data;
        // Keep chart navigation independent of the report totals and its active filters.
        const key = [single, rows[0].calendarView, ...series.map(g => g.name)].join("|");
        const total = series.length;
        const {start, count} = this.s.zoom?.key === key ? this.s.zoom : {start:0, count:total};
        const groups = series.slice(start, start + count);
        const high = Math.max(0, ...groups.map(g => g[metric]));
        const low = Math.min(0, ...groups.map(g => g[metric]));
        const y = value => 117 - 107*(value-low)/(high-low || 1);
        const step = 484 / Math.max(1, groups.length - 1);
        const points = groups.map((g,i) => ({
            name:g.name, value:g[metric], x:groups.length === 1 ? 250 : 8 + step*i, y:y(g[metric]),
            label:single ? g.name : g.first.label,
            range:single ? "" : g.first.start + " – " + g.first.end,
            tick:single ? g.name.slice(5) : g.first.calendarView ? g.name.slice(5) : "W" + g.first.week,
        }));
        const ticks = points.filter((p,i) => i === points.length-1 || i % Math.ceil(points.length/5) === 0
            && points.length-1-i >= Math.max(1, points.length/9));
        const peak = points.reduce((a,b) => !a || a.value < b.value ? b : a, null);
        return {key,total,start,count,high,low,step,points,ticks,peak,single,zero:y(0),line:points.map(p => p.x + "," + p.y).join(" ")};
    }

    adjustTrend(action) {
        const {key, total, start, count} = this.trend;
        const size = action === "reset" ? total : action === "in" ? Math.max(2, Math.ceil(count / 2)) :
            action === "out" ? Math.min(total, count * 2) : count;
        const step = Math.max(1, Math.floor(count / 2));
        const delta = action === "earlier" ? -step : action === "later" ? step : Math.floor((count - size) / 2);
        this.s.point = "";
        this.s.zoom = size >= total ? null : {key, start:Math.max(0, Math.min(total - size, start + delta)), count:size};
    }

    startTrendDrag(event) {
        if (!event.isPrimary || event.button !== 0) return;
        const {key, start, count} = this.trend;
        if (count <= 2) return;
        this.pointer = {id:event.pointerId, x:event.clientX, rect:event.currentTarget.getBoundingClientRect(), key, start, count};
    }

    moveTrendDrag(event) {
        const p = this.pointer;
        if (!p || p.id !== event.pointerId || !(event.buttons & 1)) return;
        // Delay capture so ordinary taps still open the selected week.
        if (!this.s.drag) {
            if (Math.abs(event.clientX - p.x) < 7) return;
            event.currentTarget.setPointerCapture(p.id);
        }
        const step = 484 / (p.count - 1);
        const index = x => Math.max(0, Math.min(p.count - 1, Math.round(((x - p.rect.left) * 500 / p.rect.width - 8) / step)));
        const a = index(p.x), b = index(event.clientX);
        const first = Math.min(a,b), width = Math.abs(b-a);
        this.s.drag = {start:p.start + first, count:width + 1, x:8 + first * step, width:width * step};
    }

    endTrendDrag(event) {
        const p = this.pointer;
        if (!p || p.id !== event.pointerId) return;
        // Touch transfers implicit capture from a child hit area to the chart.
        if (event.type === "lostpointercapture" && event.target !== event.currentTarget) return;
        const drag = this.s.drag;
        if (drag && drag.count > 1 && event.type === "pointerup" && p.key === this.trend.key) {
            this.s.zoom = {key:p.key, start:drag.start, count:drag.count};
            this.s.point = "";
        }
        this.pointer = this.s.drag = null;
    }

    rank(key) {
        const {metric, rows} = this.props;
        return summarize(rows,key).sort((a,b) => b[metric]-a[metric])
            .map(g => ({name:g.name, value:g[metric]}));
    }

    get distribution() {
        const groups = this.rank(this.s.dimension);
        const positive = groups.filter(g => g.value > 0);
        const total = positive.reduce((n,g) => n+g.value,0);
        const slices = positive.slice(0,6);
        if (positive.length > 6) {
            slices[5] = {name:"Remaining", other:true, value:positive.slice(5).reduce((n,g) => n+g.value,0)};
        }
        let end = 0;
        const stops = slices.map((g,i) => {
            const start = end;
            g.color = colors[i];
            g.share = (100*g.value/total).toFixed(1) + "%";
            end += 100*g.value/total;
            g.end = end;
            return g.color + " " + start + "% " + end + "%";
        });
        return {slices, fill:"conic-gradient(" + stops.join(",") + ")", excluded:groups.some(g => g.value < 0)};
    }

    pick(event, slices) {
        const group = slices[this.sliceAt(event, slices)];
        if (!group.other) this.select(this.s.dimension, group.name);
    }

    sliceAt(event, slices) {
        const box = event.currentTarget.getBoundingClientRect();
        const angle = Math.atan2(event.clientX-box.left-box.width/2, box.top+box.height/2-event.clientY);
        const share = (angle/(2*Math.PI)+1)%1*100;
        return Math.max(0,slices.findIndex(g => share < g.end));
    }
}
