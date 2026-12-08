(() => {
"use strict";
const el = id => document.getElementById("dl-"+id);
const wells = ["top_left","top_middle","top_right","bottom_left","bottom_middle","bottom_right"];
const wellName = w => w ? w.replace("_"," ").replace(/\b\w/g,c=>c.toUpperCase()) : "Unassigned";
for (const w of wells) el("well").add(new Option(wellName(w),w));
const pad = n => String(n).padStart(2,"0");
const format = (day,options) => new Date(day+"T12:00:00Z").toLocaleDateString("en-US",{...options,timeZone:"UTC"});
const node = (tag,parent,text,cls) => {
    const n=document.createElement(tag);
    if (text!==undefined) n.textContent=text;
    if (cls) n.className=cls;
    parent.append(n);
    return n;
};
let today="",day="",month="",kind="",well="",days=[],version=0,seq=0,opened=false;
let cache=new Map(),pending=new Map(),failed=new Set(),shown=[],selected=new Set(),current=0;
const types=[...el("types").children];
const status = msg => {el("status").textContent=msg;};
async function api(path,options) {
    const response=await fetch("/drive-library/"+path,options);
    if (!response.ok) throw Error((await response.json().catch(()=>({}))).error || "Drive request failed. Refresh or log in again.");
    return response;
}
function load(d) {
    if (cache.has(d)) return Promise.resolve(cache.get(d));
    if (!days.includes(d)) return Promise.resolve([]);
    if (!pending.has(d)) {
        const v=version;
        pending.set(d,api("day/"+d).then(r=>r.json()).then(rows=>{
            if (v===version) {cache.set(d,rows);failed.delete(d);}
            return rows;
        }).catch(e=>{if(v===version) failed.add(d);throw e;})
          .finally(()=>{if(v===version)pending.delete(d);}));
    }
    return pending.get(d);
}
const matches=(p,k=kind,w=well)=>(!k||p.kind===k)&&(!w||p.well===w);
function calendar() {
    el("month").textContent=format(month+"-01",{month:"long",year:"numeric"});
    const grid=el("calendar");
    grid.replaceChildren();
    for(const n of ["Su","Mo","Tu","We","Th","Fr","Sa"]) node("span",grid,n);
    const first=new Date(month+"-01T12:00:00Z");
    for(let i=0;i<first.getUTCDay();i++) node("span",grid);
    for(let i=1;i<=31;i++){
        const d=month+"-"+pad(i);
        if(new Date(d+"T12:00:00Z").getUTCMonth()!==first.getUTCMonth()) break;
        const b=node("button",grid,i), dots=node("div",b);
        const rows=(cache.get(d)||[]).filter(p=>matches(p));
        const m=rows.filter(p=>p.kind==="manual").length,a=rows.length-m;
        b.title="Manual: "+m+" · Auto Scan: "+a;
        if(failed.has(d)){dots.textContent="!";b.title="Drive unavailable · Click to retry";}
        else if(days.includes(d)&&!cache.has(d)){dots.textContent="…";b.title="Loading photos";}
        else {
            if(m)node("i",dots,"","manual");
            if(a)node("i",dots,"","auto");
        }
        b.setAttribute("aria-label",d+" · "+b.title);
        b.classList.toggle("today",d===today);
        b.classList.toggle("available",rows.length>0);
        b.classList.toggle("picked",d===day);
        b.onclick=()=>choose(d);
    }
}
async function fillMonth(){
    const v=version, target=month;
    for(const d of days.filter(d=>d.startsWith(target))){
        if(v!==version||month!==target||document.getElementById("dl").hidden) return;
        if(cache.has(d)||failed.has(d)) continue;
        try {await load(d);} catch { /* A failed day stays marked with ! */ }
        if(v===version&&month===target) calendar();
    }
}
function moveMonth(n){
    const dt=new Date(month+"-01T12:00:00Z");
    dt.setUTCMonth(dt.getUTCMonth()+n);
    month=dt.toISOString().slice(0,7);
    calendar();fillMonth();
}
const url=p=>"/drive-library/image/"+day+"/"+encodeURIComponent(p.id);
function preview(i){
    if(!shown.length)return;
    current=(shown.length+i)%shown.length;
    const p=shown[current];
    el("full").src=url(p);
    el("full").alt="Original unavailable · Refresh to retry";
    el("title").textContent=wellName(p.well)+" · "+day+" "+p.time;
    el("name").textContent=p.name;
    el("download").href=url(p)+"?download=1";
    if(!el("view").open)el("view").showModal();
}
function count(){
    el("count").textContent=selected.size+" selected";
    el("save").disabled=!selected.size;
    el("all").disabled=!shown.length;
    el("clear").disabled=!selected.size;
}
function render(){
    const all=cache.get(day)||[];
    const rows=all.filter(p=>matches(p)).sort((a,b)=>b.time.localeCompare(a.time));
    types.forEach((b,i)=>{
        const k=b.dataset.kind;
        b.textContent=["All photos","Manual","Auto Scan"][i]+"  "+all.filter(p=>matches(p,k)).length;
        b.setAttribute("aria-pressed",String(k===kind));
    });
    el("date").textContent=format(day,{weekday:"short",month:"short",day:"numeric",year:"numeric"});
    const gallery=el("gallery");
    gallery.replaceChildren();
    shown=[]; selected.clear();
    const groups=[];
    for(const k of ["manual","auto"]){
        let group;
        for(const p of rows.filter(p=>p.kind===k)){
            const [h,m,s]=p.time.split(":").map(Number), t=h*3600+m*60+s;
            if(!group||(k==="manual"?Math.floor(group.last/60)!==Math.floor(t/60):group.last-t>600)){
                group={kind:k,time:p.time,photos:[]};groups.push(group);
            }
            group.photos.push(p);group.last=t;
        }
    }
    groups.sort((a,b)=>b.time.localeCompare(a.time));
    for(const group of groups){
        const manual=group.kind==="manual";
        const title=node("h4",gallery,group.time.slice(0,5));
        node("i",title,"",group.kind);
        node("span",title,manual?"Manual":"Auto Scan");
        node("small",title,group.photos.length+" photos");
        const grid=node("div",gallery,"","dl-grid");
        if(!manual)group.photos.sort((a,b)=>wells.indexOf(a.well)-wells.indexOf(b.well));
        for(const p of group.photos){
            const i=shown.push(p)-1;
            const card=node("article",grid),btn=node("button",card);
            btn.title=p.name; btn.onclick=()=>preview(i);
            const img=node("img",btn);
            img.loading="lazy";img.alt="Preview unavailable";img.src=url(p)+"?thumb=1&v="+encodeURIComponent(p.version);
            node("span",btn,wellName(p.well)+" · "+p.time+(p.estimated?" (upload)":""));
            const check=node("input",card);check.type="checkbox";
            check.setAttribute("aria-label","Select "+p.name);
            check.onchange=()=>{if(check.checked)selected.add(p.id);else selected.delete(p.id);count();};
        }
    }
    gallery.scrollTop=0;
    count();calendar();
    status(rows.length?"":"No matching photos on this date.");
}
async function choose(d){
    const token=++seq;
    day=d;month=d.slice(0,7);
    render();status("Loading Drive photos…");
    try {await load(d);if(token===seq)render();}
    catch(e){if(token===seq){calendar();status(e.message);}}
    if(token===seq)fillMonth();
}
async function seek(direction){
    if(!today)return;
    const token=++seq;
    status("Finding photos…");
    const candidates=direction>0?[...days].reverse():days;
    try{
        for(const d of candidates){
            if(direction&&!(direction>0?d>day:d<day))continue;
            const rows=await load(d);
            if(token!==seq)return;
            if(rows.some(p=>matches(p)))return choose(d);
        }
        if(!direction)await choose(today);
        else status("No more matching dates.");
    }catch(e){if(token===seq){calendar();status(e.message);}}
}
async function refresh(force){
    const v=++version;seq++;
    cache=new Map();pending=new Map();failed=new Set();
    status("Connecting to Google Drive…");
    try{
        const result=await (await api("dates"+(force?"?refresh=1":""))).json();
        if(v!==version)return;
        days=result.days;today=result.today;
        if(!el("from").value)el("from").value=(days[0]||today)+"T00:00";
        if(!el("to").value)el("to").value=(days[0]||today)+"T23:59";
        if(day)await choose(day);
        else {month=today.slice(0,7);day=today;calendar();await seek(0);}
        opened=true;
    }catch(e){status(e.message);}
}
async function save(range){
    const btn=el(range?"range":"save");
    btn.disabled=true;
    const k=kind,w=well;
    try{
        let pairs=[...selected].map(id=>[day,id]);
        if(range){
            const a=el("from").value,b=el("to").value;
            if(!a||!b||a>b)throw Error("Enter a valid time range.");
            pairs=[];
            for(const d of days.filter(d=>d>=a.slice(0,10)&&d<=b.slice(0,10))){
                status("Checking "+d+"…");
                for(const p of await load(d)){
                    const stamp=d+"T"+p.time.slice(0,5);
                    if(matches(p,k,w)&&stamp>=a&&stamp<=b)pairs.push([d,p.id]);
                }
                if(pairs.length>500)break;
            }
        }
        if(!pairs.length||pairs.length>500)throw Error("Choose 1–500 photos per download.");
        status("Preparing "+pairs.length+" photos…");
        const r=await api("zip",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(pairs)});
        const link=document.createElement("a");
        link.href=URL.createObjectURL(await r.blob());link.download="Drive-photos.zip";link.click();
        setTimeout(()=>URL.revokeObjectURL(link.href),60000);status("Download started.");
    }catch(e){status(e.message);}finally{btn.disabled=false;count();}
}
for(const b of types)b.onclick=()=>{kind=b.dataset.kind;if(day)choose(day);};
el("well").onchange=()=>{well=el("well").value;if(day)choose(day);};
el("prev-month").onclick=()=>{if(month)moveMonth(-1);};
el("next-month").onclick=()=>{if(month)moveMonth(1);};
el("prev").onclick=()=>seek(-1);el("next").onclick=()=>seek(1);
el("latest").onclick=()=>{if(today)seek(0);};
el("refresh").onclick=()=>refresh(true);
el("older").onclick=()=>preview(current-1);el("newer").onclick=()=>preview(current+1);
el("close").onclick=()=>el("view").close();
el("view").onkeydown=e=>{if(e.key==="ArrowLeft")preview(current-1);if(e.key==="ArrowRight")preview(current+1);};
for(const name of ["all","clear"])el(name).onclick=()=>{
    el("gallery").querySelectorAll("input").forEach(c=>{c.checked=name==="all";c.onchange();});
};
el("range").onclick=()=>save(true);el("save").onclick=()=>save(false);
count();
document.querySelector('[data-tab="library"]').addEventListener("click",()=>{
    if(!opened)refresh(false); else if(month)setTimeout(fillMonth,0);
});
})();
