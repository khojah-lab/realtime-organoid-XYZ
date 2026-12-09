(() => {
"use strict";
const el = id => document.getElementById("dl-"+id);
const wells = ["top_left","top_middle","top_right","bottom_left","bottom_middle","bottom_right"];
const wellName = w => w ? w.replace("_"," ").replace(/\b\w/g,c=>c.toUpperCase()) : "Manual";
const photoLabel = p => {
    if (p.well) return wellName(p.well);
    const m = /_x(-?\d+)_y(-?\d+)_z(-?\d+)\.jpe?g$/i.exec(p.name || "");
    return m ? `Manual (${m[1]}, ${m[2]}, ${m[3]})` : "Manual";
};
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
let today="",day="",month="",kind="",well="",days=[],version=0,seq=0,initialized=false,syncTimer=null;
let cache=new Map(),pending=new Map(),failed=new Set(),shown=[],selected=new Set(),current=0;
const types=[...el("types").children];
const status = msg => {el("status").textContent=msg;};
async function api(path,options) {
    const response=await fetch("/drive-library/"+path,options);
    if (!response.ok) throw Error((await response.json().catch(()=>({}))).error || "Drive request failed. Refresh or log in again.");
    return response;
}
function localToRow(c) {
    const time = (c.time_display || c.timestamp || "").slice(11, 19) || "00:00:00";
    return {
        id: "local:" + c.name,
        name: c.name,
        kind: "manual",
        well: c.well || "",
        time,
        estimated: false,
        size: c.bytes || 0,
        version: "local",
        local: true,
        localUrl: c.url,
        localThumbUrl: c.thumb_url || (c.url + "?thumb=1"),
    };
}
function mergeLocalCaptures(driveRows, localCaptures) {
    const localByName = new Map();
    for (const c of localCaptures || []) {
        if (c && c.name) localByName.set(c.name, c);
    }
    const merged = [];
    const seenNames = new Set();
    for (const r of driveRows || []) {
        seenNames.add(r.name);
        const lc = localByName.get(r.name);
        if (lc) {
            merged.push({
                ...r,
                local: false,
                localUrl: lc.url,
                localThumbUrl: lc.thumb_url || (lc.url + "?thumb=1"),
            });
        } else {
            merged.push(r);
        }
    }
    for (const c of localCaptures || []) {
        if (c && c.name && !seenNames.has(c.name)) {
            merged.push(localToRow(c));
        }
    }
    return merged;
}
async function fetchLocalDay(d) {
    try {
        const r = await fetch("/manual_captures?date=" + encodeURIComponent(d), { cache: "no-store" });
        if (!r.ok) return [];
        const data = await r.json();
        return Array.isArray(data.captures) ? data.captures : [];
    } catch {
        return [];
    }
}
function load(d, forceDrive = false) {
    if (!forceDrive && cache.has(d)) return Promise.resolve(cache.get(d));
    const checkLocal = d === today;
    if (!days.includes(d) && !checkLocal) return Promise.resolve([]);
    const cacheKey = forceDrive ? d + ":refresh" : d;
    if (!pending.has(cacheKey)) {
        const v=version;
        const drivePromise = days.includes(d)
            ? api("day/" + d + (forceDrive ? "?refresh=1" : "")).then(r => r.json())
            : Promise.resolve([]);
        const localPromise = checkLocal ? fetchLocalDay(d) : Promise.resolve([]);
        pending.set(cacheKey, Promise.all([drivePromise, localPromise]).then(([rows, localRows]) => {
            const merged = checkLocal ? mergeLocalCaptures(rows, localRows) : rows;
            if (v===version) {
                if (checkLocal && localRows.length > 0 && !days.includes(d)) {
                    days = [d, ...days].sort().reverse();
                }
                cache.set(d, merged);
                failed.delete(d);
            }
            return merged;
        }).catch(e=>{if(v===version) failed.add(d);throw e;})
          .finally(()=>{if(v===version)pending.delete(cacheKey);}));
    }
    return pending.get(cacheKey);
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
    await new Promise(r => setTimeout(r, 150));
    const todo = days.filter(d => d.startsWith(target) && !cache.has(d) && !failed.has(d));
    for (let i = 0; i < todo.length; i += 3) {
        if (v !== version || month !== target || document.getElementById("dl").hidden) return;
        const batch = todo.slice(i, i + 3);
        await Promise.allSettled(batch.map(d => load(d)));
        if (v === version && month === target) calendar();
    }
}
function moveMonth(n){
    const dt=new Date(month+"-01T12:00:00Z");
    dt.setUTCMonth(dt.getUTCMonth()+n);
    month=dt.toISOString().slice(0,7);
    calendar();fillMonth();
}
const url=p=>p.local ? p.localUrl : ("/drive-library/image/"+day+"/"+encodeURIComponent(p.id));
const thumbUrl=p=>p.localThumbUrl || (url(p)+"?thumb=1&v="+encodeURIComponent(p.version));
function preview(i){
    if(!shown.length)return;
    current=(shown.length+i)%shown.length;
    const p=shown[current];
    const fullSrc = p.local ? (window.xyzLoggedIn ? p.localUrl : p.localThumbUrl) : url(p);
    el("full").src=fullSrc;
    el("full").alt="Original unavailable · Refresh to retry";
    el("title").textContent=photoLabel(p)+" · "+day+" "+p.time;
    el("name").textContent=p.name;
    el("download").href=(p.local ? (window.xyzLoggedIn ? p.localUrl : url(p)) : url(p))+"?download=1";
    el("download").hidden = !!(p.local && !window.xyzLoggedIn);
    if(!el("view").open)el("view").showModal();
}
function count(){
    el("count").textContent=selected.size+" selected";
    el("save").disabled=!selected.size;
    el("all").disabled=!shown.length;
    el("clear").disabled=!selected.size;
}
function render(preserveSelection = false){
    const all=cache.get(day)||[];
    const rows=all.filter(p=>matches(p)).sort((a,b)=>b.time.localeCompare(a.time));
    types.forEach((b,i)=>{
        const k=b.dataset.kind;
        b.textContent=["All photos","Manual","Auto Scan"][i]+"  "+all.filter(p=>matches(p,k)).length;
        b.setAttribute("aria-pressed",String(k===kind));
    });
    el("date").textContent=format(day,{weekday:"short",month:"short",day:"numeric",year:"numeric"});
    const prevSelected = preserveSelection ? new Set(selected) : new Set();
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
            img.loading="lazy";img.alt="Preview unavailable";img.src=thumbUrl(p);
            node("span",btn,photoLabel(p)+" · "+p.time+(p.local?" (uploading)":p.estimated?" (upload)":""));
            const check=node("input",card);check.type="checkbox";
            check.setAttribute("aria-label","Select "+p.name);
            if(preserveSelection && (prevSelected.has(p.id) || prevSelected.has("local:"+p.name))){
                check.checked=true;
                selected.add(p.id);
            }
            check.onchange=()=>{if(check.checked)selected.add(p.id);else selected.delete(p.id);count();};
        }
    }
    if(!preserveSelection) gallery.scrollTop=0;
    count();calendar();
    status(rows.length ? "" : well ? "No matches. Choose All wells to include manual photos." : "No matching photos on this date.");
}
async function choose(d){
    const token=++seq;
    day=d;month=d.slice(0,7);
    const cached=cache.has(d);
    render();
    if(!cached){
        status("Loading Drive photos…");
        try {await load(d);if(token===seq)render();}
        catch(e){if(token===seq){calendar();status(e.message);}}
    }
    if(token===seq)fillMonth();
}
async function seek(direction){
    if(!today)return;
    const token=++seq;
    status("Finding photos…");
    let candidates=direction>0?[...days].reverse():days;
    if(!direction && today && !candidates.includes(today)) candidates=[today, ...candidates];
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
function scheduleDaySync(targetDay, attempt = 0, expectedVersion = version){
    if(syncTimer) clearTimeout(syncTimer);
    syncTimer = setTimeout(async () => {
        if(attempt > 15 || expectedVersion !== version) return;
        try {
            const prev = cache.get(targetDay) || [];
            const rows = await load(targetDay, true);
            if(expectedVersion !== version) return;
            const stillLocal = rows.some(r => r.local);
            const changed = rows.length !== prev.length || rows.some((r, idx) => !prev[idx] || r.id !== prev[idx].id);
            if(changed && day === targetDay && !document.getElementById("dl").hidden) {
                render(true);
            } else if(changed && targetDay.startsWith(month) && !document.getElementById("dl").hidden) {
                calendar();
            }
            if(stillLocal) scheduleDaySync(targetDay, attempt + 1, expectedVersion);
        } catch {
            scheduleDaySync(targetDay, attempt + 1, expectedVersion);
        }
    }, attempt === 0 ? 2500 : 4000);
}
async function refresh(latest=false, hard=false){
    const v=++version;seq++;
    pending=new Map();failed=new Set();
    status(initialized && !hard ? "Refreshing latest photos…" : "Connecting to Google Drive…");
    try{
        const query = "dates?refresh=1" + (hard ? "&all=1" : (day ? "&day=" + encodeURIComponent(day) : ""));
        const result=await (await api(query,{cache:"no-store"})).json();
        if(v!==version)return;
        if(hard || !initialized) cache=new Map();
        else {
            cache.delete(result.today);
            if(day) cache.delete(day);
        }
        initialized=true;
        days=result.days;today=result.today;
        if(!el("from").value)el("from").value=(days[0]||today)+"T00:00";
        if(!el("to").value)el("to").value=(days[0]||today)+"T23:59";
        if(day&&!latest)await choose(day);
        else {month=today.slice(0,7);day=today;calendar();await seek(0);}
        if((cache.get(today)||[]).some(r=>r.local)) scheduleDaySync(today, 0);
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
        if(pairs.some(([,id])=>id.startsWith("local:"))){
            const affectedDays=[...new Set(pairs.filter(([,id])=>id.startsWith("local:")).map(([d])=>d))];
            const oldNameById=new Map();
            for(const d of affectedDays){
                for(const r of (cache.get(d)||[])) oldNameById.set(r.id, r.name);
                await load(d, true);
            }
            pairs=pairs.map(([d,id])=>{
                if(!id.startsWith("local:")) return [d,id];
                const name=oldNameById.get(id)||id.slice(6);
                const updated=(cache.get(d)||[]).find(r=>r.name===name && !r.local);
                return updated ? [d, updated.id] : [d, id];
            });
            if(pairs.some(([,id])=>id.startsWith("local:"))){
                throw Error("Selected photo is still uploading to Google Drive. Try again in a few seconds.");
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
for(const b of types)b.onclick=()=>{
    kind=b.dataset.kind;
    if(kind==="manual"){
        well="";
        el("well").value="";
        refresh(true, false);
    } else if(day) choose(day);
};
el("well").onchange=()=>{well=el("well").value;if(day)choose(day);};
el("prev-month").onclick=()=>{if(month)moveMonth(-1);};
el("next-month").onclick=()=>{if(month)moveMonth(1);};
el("prev").onclick=()=>seek(-1);el("next").onclick=()=>seek(1);
el("latest").onclick=()=>refresh(true, false);
el("refresh").onclick=()=>refresh(false, true);
el("older").onclick=()=>preview(current-1);el("newer").onclick=()=>preview(current+1);
el("close").onclick=()=>el("view").close();
el("view").onkeydown=e=>{if(e.key==="ArrowLeft")preview(current-1);if(e.key==="ArrowRight")preview(current+1);};
for(const name of ["all","clear"])el(name).onclick=()=>{
    el("gallery").querySelectorAll("input").forEach(c=>{c.checked=name==="all";c.onchange();});
};
el("range").onclick=()=>save(true);el("save").onclick=()=>save(false);
count();
if(window.socket){
    window.socket.on("manual_capture_taken", msg => {
        const c = msg && msg.capture;
        if(!c || !c.name) return;
        const d = (c.time_display || c.timestamp || "").slice(0, 10);
        if(!d) return;
        if(!today) today = d;
        if(!days.includes(d)) days = [d, ...days].sort().reverse();
        const item = localToRow(c);
        const existing = cache.get(d);
        if(existing){
            if(!existing.some(r => r.name === item.name)){
                cache.set(d, [item, ...existing]);
            }
        } else {
            cache.set(d, [item]);
        }
        if(!document.getElementById("dl").hidden){
            if(day === d) render(true);
            else if(d.startsWith(month)) calendar();
        }
        scheduleDaySync(d, 0);
    });
}
document.querySelector('[data-tab="library"]').addEventListener("click",()=>{
    // The dashboard toggles the panel in its own click listener.
    setTimeout(()=>{
        if(!document.getElementById("dl").hidden)refresh(false, false);
    },0);
});
})();
