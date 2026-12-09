(() => {
    const date = document.querySelector("#bead-date");
    const status = document.querySelector("#bead-status");
    const charts = document.querySelector("#bead-charts");
    const palette = {tl:"#0878ad", tm:"#c95708", tr:"#00846a", bl:"#a44792", bm:"#897000", br:"#465571"};
    const labels = {tl:"Top left", tm:"Top middle", tr:"Top right", bl:"Bottom left", bm:"Bottom middle", br:"Bottom right"};
    const metrics = [["count","Bead count"], ["size","Mean bead diameter (px)"], ["seconds","Image analysis time (s)"]];
    let rows = [], revision = 0, activeController = null;
    function resetController() {
        if (activeController) {
            activeController.abort();
            activeController = null;
        }
    }
    const clock = new Intl.DateTimeFormat("en-GB", {hour:"2-digit", minute:"2-digit", timeZone:"America/Los_Angeles"});
    for (const [well, color] of Object.entries(palette)) {
        const label = document.createElement("span");
        label.style.borderColor = color;
        label.textContent = labels[well];
        document.querySelector("#bead-legend").append(label);
    }
    function svgNode(parent, name, attrs, text) {
        const el = document.createElementNS("http://www.w3.org/2000/svg",name);
        for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
        if (text !== undefined) el.textContent = text;
        parent.append(el);
        return el;
    }
    function render() {
        charts.replaceChildren();
        if (!rows.length) return;
        const width = Math.max(270, charts.clientWidth);
        const times = rows.map(row => Date.parse(row.time));
        const first = Math.min(...times), last = Math.max(...times);
        const x = time => last === first ? (width+26)/2 : 46+(width-76)*(time-first)/(last-first);
        for (const [metric, caption] of metrics) {
            const figure = document.createElement("figure");
            const heading = document.createElement("figcaption");
            heading.textContent = caption;
            const tooltip = document.createElement("div");
            tooltip.className = "bead-tooltip";
            tooltip.hidden = true;
            figure.append(heading, tooltip);
            charts.append(figure);
            const svg = svgNode(figure,"svg",{viewBox:"0 0 "+width+" 170",role:"img","aria-label":caption+" by scan time"});
            const values = rows.flatMap(row => Object.values(row.data).map(v => v[metric])).filter(Number.isFinite);
            const peak = Math.max(1,...values);
            const y = value => 134-116*value/peak;
            for (let k=0;k<=4;k++) {
                const value = peak*k/4;
                svgNode(svg,"line",{x1:46,x2:width-30,y1:y(value),y2:y(value),stroke:"#dae1e7"});
                svgNode(svg,"text",{x:40,y:y(value)+4,"text-anchor":"end"},Number(value.toPrecision(3)));
            }
            const ticks = first===last ? 1 : Math.min(5, Math.max(2,Math.floor(width/110)),Math.max(2,Math.floor((last-first)/60000)+1));
            for(let k=0;k<ticks;k++) {
                const t = first+(last-first)*k/Math.max(1,ticks-1);
                svgNode(svg,"text",{x:x(t),y:154,"text-anchor":"middle"},clock.format(t));
            }
            for(const [well,color] of Object.entries(palette)) {
                let previous = null;
                for(const row of rows) {
                    const m = row.data[well];
                    if(!m || !Number.isFinite(m[metric])) { previous=null; continue; }
                    const point = {x:x(Date.parse(row.time)), y:y(m[metric])};
                    if(previous) svgNode(svg,"line",{x1:previous.x,y1:previous.y,x2:point.x,y2:point.y,stroke:color,"stroke-width":2});
                    const mark = svgNode(svg, "circle", {cx:point.x, cy:point.y, r:4, fill:color,
                        stroke:"transparent", "stroke-width":10, tabindex:0});
                    const unit = {count:" beads", size:" px", seconds:" s"}[metric];
                    const tip = [row.time.slice(11,19), ...Object.keys(palette)
                        .filter(key => row.data[key]?.[metric] === m[metric])
                        .map(key => labels[key] + " · " + m[metric] + unit)].join("\n");
                    mark.setAttribute("aria-label", caption + " · " + tip.replaceAll("\n", " · "));
                    function showTip() {
                        tooltip.textContent = tip;
                        tooltip.hidden = false;
                        const box = mark.getBoundingClientRect();
                        const frame = figure.getBoundingClientRect();
                        const left = box.left + box.width / 2 - frame.left - tooltip.offsetWidth / 2;
                        tooltip.style.left = Math.max(0, Math.min(left, frame.width - tooltip.offsetWidth)) + "px";
                        const above = box.top - frame.top - tooltip.offsetHeight - 6;
                        tooltip.style.top = (above >= 0 ? above : box.bottom - frame.top + 6) + "px";
                    }
                    mark.addEventListener("pointerenter", showTip);
                    mark.addEventListener("focus", showTip);
                    mark.addEventListener("pointerleave", () => { tooltip.hidden = true; });
                    mark.addEventListener("blur", () => { tooltip.hidden = true; });
                    previous=point;
                }
            }
        }
    }
    async function json(url, signal) {
        const res=await fetch(url,{cache:"no-store", signal});
        if(!res.ok) throw Error("Could not load measurements ("+res.status+").");
        return res.json();
    }
    async function loadDay() {
        resetController();
        const controller = new AbortController();
        activeController = controller;
        const id=++revision;
        const url="/api/bead-plot/day/"+encodeURIComponent(date.value);
        rows=[]; render(); status.textContent="Loading scans…";
        try {
            const scans=await json(url, controller.signal);
            if(id!==revision) return;
            rows=scans.map(row=>({...row,data:{}}));
            let missing=0;
            for(const row of rows) {
                for(const [well, expected] of Object.entries(row.expected)) {
                    if (!row.wells.includes(well)) missing += expected;
                }
                for(const well of row.wells) {
                    status.textContent="Analyzing "+row.time.slice(11,16)+" · "+labels[well]+"…";
                    const result=await json(url+"?"+new URLSearchParams({scan:row.scan,well}), controller.signal);
                    if(id!==revision) return;
                    const expected = row.expected[well] || result.total;
                    if (result.analyzed < expected) {
                        result.count = result.size = result.seconds = null;
                    }
                    row.data[well]=result;
                    missing+=Math.max(result.total,expected)-result.analyzed;
                    render();
                }
            }
            status.textContent=rows.length+" scans"+(missing?" · "+missing+" tiles missing; affected points omitted.":"");
        } catch(e) { if(id===revision && e.name !== "AbortError") status.textContent=e.message; }
    }
    date.addEventListener("change",loadDay);
    window.addEventListener("resize",()=>{if(charts.clientWidth) render();});
    window.BeadPlot = async function() {
        resetController();
        const controller = new AbortController();
        activeController = controller;
        const id=++revision;
        status.textContent="Loading scan dates…";
        try {
            const dates=await json("/api/bead-plot/dates", controller.signal);
            if(id!==revision) return;
            const last=date.value;
            date.replaceChildren(...dates.map(day=>new Option(day,day)));
            if(dates.includes(last)) date.value=last;
            if(dates.length) await loadDay();
            else { rows=[]; render(); status.textContent="No completed tile scans available."; }
        } catch(e) { if(id===revision && e.name !== "AbortError") status.textContent=e.message; }
    };
    window.closeBeadPlot=()=>{revision++; resetController();};
})();
