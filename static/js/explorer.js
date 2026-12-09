/* ── XYZ Longitudinal Organoid Explorer Frontend ────────────────────
 * 4 synchronized longitudinal scales:
 *   1. 6-Well Plate    (Tier 2 well mosaics in 2x3 physical layout)
 *   2. Entire Well     (Tier 2 11x11 mosaic + SVG grid/heatmap/pin overlay)
 *   3. Single Coord    (Tier 2 instant scrub -> Tier 3 1024px settle + A/B compare)
 *   4. Multi-Select    (Tier 2 atlas-cropped scrubbing -> Tier 3 settle in lockstep)
 */

(function () {
  "use strict";

  const state = {
    manifest: null,
    mode: "plate",          // "plate" | "well" | "single" | "multi"
    scanIdx: 0,
    selectedWell: "top_middle",
    selectedCoord: null,    // { well, x, y, gr, gc, coord_key }
    pinned: [],             // [{ well, x, y, gr, gc, coord_key }]
    clickMode: "inspect",   // "inspect" | "pin"
    showHeatmap: true,
    showGrid: true,
    wellZoom: 1.0,
    multiCols: 3,
    playing: false,
    fps: 2,
    playTimer: null,
    compareActive: false,
    compareRefIdx: 0,
    compareSplitPct: 50,
    settleTimer: null,
  };

  // Client-side decoded Image cache for Tier 2 well atlases: key = `${scan_id}|${well}`
  const wellAtlasCache = new Map();
  // Quick lookup: cellMap[well][coord_key] -> cell object
  const cellMap = {};

  // ── DOM Shortcuts ─────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);

  function wellUrl(scanId, well) {
    const scan = state.manifest.scans.find(s => s.scan_id === scanId);
    return `/api/explorer/well/${encodeURIComponent(scanId)}/${encodeURIComponent(well)}?v=${scan.revision}`;
  }

  function tileUrl(scanId, well, x, y) {
    return `/api/explorer/tile/${encodeURIComponent(scanId)}/${encodeURIComponent(well)}/${x}/${y}`;
  }

  function currentScan() {
    if (!state.manifest || !state.manifest.scans.length) return null;
    return state.manifest.scans[state.scanIdx] || state.manifest.scans[0];
  }

  function loadWellAtlas(scanId, well) {
    const key = `${scanId}|${well}`;
    if (wellAtlasCache.has(key)) {
      return Promise.resolve(wellAtlasCache.get(key));
    }
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => {
        wellAtlasCache.set(key, img);
        resolve(img);
      };
      img.onerror = () => resolve(null);
      img.src = wellUrl(scanId, well);
    });
  }

  // Sliding-window prefetch of upcoming timepoints so scrubbing & playback never stutter
  function prefetchWindow() {
    if (!state.manifest || !state.manifest.scans.length) return;
    const scans = state.manifest.scans;
    const wellsToWarm = new Set();

    if (state.mode === "plate") {
      state.manifest.geometry.plate_order.forEach((w) => wellsToWarm.add(w));
    } else if (state.mode === "well") {
      wellsToWarm.add(state.selectedWell);
    } else if (state.mode === "single" && state.selectedCoord) {
      wellsToWarm.add(state.selectedCoord.well);
    } else if (state.mode === "multi") {
      state.pinned.forEach((p) => wellsToWarm.add(p.well));
    }

    for (let offset = 1; offset <= 4; offset++) {
      const idx = (state.scanIdx + offset) % scans.length;
      if (scans[idx].archived) continue;
      const scanId = scans[idx].scan_id;
      wellsToWarm.forEach((w) => {
        loadWellAtlas(scanId, w);
      });
    }
  }

  function getCell(well, coordKey) {
    return cellMap[well] ? cellMap[well][coordKey] : null;
  }

  function getActivityScore(well, coordKey) {
    if (!state.manifest || !state.manifest.activity_scores) return 0;
    return state.manifest.activity_scores[`${well}|${coordKey}`] || 0;
  }

  function heatColor(score, alpha) {
    if (score <= 0.12) return "transparent";
    // Warm amber -> magenta ramp for high-growth organoids
    const clamped = Math.min(1, Math.max(0, score));
    const r = 245;
    const g = Math.round(200 - clamped * 160);
    const b = Math.round(40 + clamped * 130);
    return `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  function isPinned(well, coordKey) {
    return state.pinned.some((p) => p.well === well && p.coord_key === coordKey);
  }

  function togglePin(well, coordKey) {
    const idx = state.pinned.findIndex((p) => p.well === well && p.coord_key === coordKey);
    if (idx >= 0) {
      state.pinned.splice(idx, 1);
    } else {
      const cell = getCell(well, coordKey);
      if (!cell || cell.status !== "captured") return;
      state.pinned.push({
        well,
        x: cell.x,
        y: cell.y,
        gr: cell.gr,
        gc: cell.gc,
        coord_key: coordKey,
      });
    }
    updatePinBadge();
    if (state.mode === "well") renderWellOverlay();
    if (state.mode === "single") updateSinglePinButton();
    if (state.mode === "multi") renderMultiGrid();
  }

  function pinTopActive(limit = 6) {
    if (!state.manifest || !state.manifest.top_active) return;
    state.pinned = [];
    for (const item of state.manifest.top_active) {
      if (state.pinned.length >= limit) break;
      const cell = getCell(item.well, item.coord_key);
      if (!cell || cell.status !== "captured") continue;
      state.pinned.push({
        well: item.well,
        x: cell.x,
        y: cell.y,
        gr: cell.gr,
        gc: cell.gc,
        coord_key: item.coord_key,
      });
    }
    updatePinBadge();
    setMode("multi");
  }

  function updatePinBadge() {
    $("pin-count-badge").textContent = String(state.pinned.length);
  }

  // ── Mode Switching ────────────────────────────────────────────
  function setMode(newMode) {
    state.mode = newMode;
    document.querySelectorAll(".mode-tab").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.mode === newMode);
    });
    ["plate", "well", "single", "multi"].forEach((m) => {
      $(`view-${m}`).classList.toggle("hidden", m !== newMode);
    });

    if (newMode === "single" && !state.selectedCoord && state.manifest) {
      // Pick top active coordinate or center of selected well
      const top = state.manifest.top_active && state.manifest.top_active[0];
      if (top) {
        selectCoordinate(top.well, top.coord_key, false);
      } else {
        const w = state.manifest.geometry.wells[state.selectedWell];
        const firstCap = w.cells.find((c) => c.status === "captured");
        if (firstCap) selectCoordinate(state.selectedWell, firstCap.coord_key, false);
      }
    }

    renderCurrentView(true);
    prefetchWindow();
  }

  function selectWell(well) {
    state.selectedWell = well;
    document.querySelectorAll(".well-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.well === well);
    });
    renderWellTopList();
    renderWellView();
  }

  function selectCoordinate(well, coordKey, switchTab = true) {
    const cell = getCell(well, coordKey);
    if (!cell || cell.status !== "captured") return;
    state.selectedWell = well;
    state.selectedCoord = {
      well,
      x: cell.x,
      y: cell.y,
      gr: cell.gr,
      gc: cell.gc,
      coord_key: coordKey,
    };
    if (switchTab) {
      setMode("single");
    } else {
      renderSingleView(true);
    }
  }

  // ── VIEW 1: 6-Well Plate ──────────────────────────────────────
  function initPlateGrid() {
    const grid = $("plate-grid");
    grid.innerHTML = "";
    const geom = state.manifest.geometry;
    $("plate-geom-summary").textContent =
      `${geom.total_captured} captured · ${geom.total_clipped} clipped · ${geom.grid_rows}×${geom.grid_cols} circular grid`;

    for (const well of geom.plate_order) {
      const winfo = geom.wells[well];
      const card = document.createElement("div");
      card.className = "well-card";
      card.dataset.well = well;

      // Compute max activity in this well
      let maxAct = 0;
      for (const cell of winfo.cells) {
        const s = getActivityScore(well, cell.coord_key);
        if (s > maxAct) maxAct = s;
      }

      card.innerHTML = `
        <div class="well-card-head">
          <span class="well-card-title">${winfo.label}</span>
          <span class="well-card-stats">${winfo.captured_count} tiles · ${winfo.clipped_count} clipped</span>
        </div>
        <div class="well-card-img-wrap">
          <img id="plate-well-img-${well}" alt="${winfo.label}" loading="eager">
          <span class="well-heat-badge" id="plate-heat-${well}">Max Activity: ${(maxAct * 100).toFixed(0)}%</span>
        </div>
      `;
      card.addEventListener("click", () => {
        state.selectedWell = well;
        setMode("well");
      });
      grid.appendChild(card);
    }
  }

  function renderPlateView() {
    const scan = currentScan();
    if (!scan) return;
    for (const well of state.manifest.geometry.plate_order) {
      const img = $(`plate-well-img-${well}`);
      if (img) img.src = wellUrl(scan.scan_id, well);
      const badge = $(`plate-heat-${well}`);
      if (badge) badge.classList.toggle("hidden", !state.showHeatmap);
    }
  }

  // ── VIEW 2: Entire Well ───────────────────────────────────────
  function initWellSwitcher() {
    const sw = $("well-switcher");
    sw.innerHTML = "";
    for (const well of state.manifest.geometry.plate_order) {
      const winfo = state.manifest.geometry.wells[well];
      const btn = document.createElement("button");
      btn.className = "well-pill" + (well === state.selectedWell ? " active" : "");
      btn.dataset.well = well;
      btn.textContent = `${winfo.short_id.toUpperCase()} · ${winfo.label}`;
      btn.addEventListener("click", () => selectWell(well));
      sw.appendChild(btn);
    }
  }

  function renderWellOverlay() {
    const svg = $("well-overlay-svg");
    const geom = state.manifest.geometry;
    const winfo = geom.wells[state.selectedWell];
    const tpx = geom.atlas_tile_px;
    svg.setAttribute("viewBox", `0 0 ${geom.atlas_width} ${geom.atlas_height}`);
    svg.innerHTML = "";

    const ns = "http://www.w3.org/2000/svg";
    for (const cell of winfo.cells) {
      const rect = document.createElementNS(ns, "rect");
      rect.setAttribute("x", String(cell.gc * tpx));
      rect.setAttribute("y", String(cell.gr * tpx));
      rect.setAttribute("width", String(tpx));
      rect.setAttribute("height", String(tpx));

      const score = getActivityScore(state.selectedWell, cell.coord_key);
      const pinned = isPinned(state.selectedWell, cell.coord_key);

      let cls = "grid-cell";
      if (!state.showGrid) cls += " no-grid";
      if (cell.status === "clipped") cls += " clipped";
      if (pinned) cls += " pinned";
      rect.setAttribute("class", cls);

      if (state.showHeatmap && cell.status === "captured" && score > 0.12) {
        rect.style.fill = heatColor(score, 0.28);
      }

      rect.addEventListener("mouseenter", () => {
        $("hv-well").textContent = winfo.label;
        $("hv-xy").textContent = `(${cell.x}, ${cell.y})`;
        $("hv-rc").textContent = `r${cell.gr}, c${cell.gc}`;
        $("hv-status").textContent = cell.status === "captured" ? "Captured" : "Clipped (soft limit)";
        $("hv-score").textContent = cell.status === "captured" ? `${(score * 100).toFixed(0)}%` : "—";
      });

      rect.addEventListener("click", (ev) => {
        if (cell.status !== "captured") return;
        if (ev.shiftKey || state.clickMode === "pin") {
          togglePin(state.selectedWell, cell.coord_key);
        } else {
          selectCoordinate(state.selectedWell, cell.coord_key, true);
        }
      });

      svg.appendChild(rect);
    }
  }

  function renderWellTopList() {
    const list = $("well-top-list");
    list.innerHTML = "";
    const winfo = state.manifest.geometry.wells[state.selectedWell];
    const ranked = winfo.cells
      .filter((c) => c.status === "captured")
      .map((c) => ({ cell: c, score: getActivityScore(state.selectedWell, c.coord_key) }))
      .sort((a, b) => b.score - a.score)
      .slice(0, 8);

    for (const { cell, score } of ranked) {
      const row = document.createElement("div");
      row.className = "top-item";
      row.innerHTML = `
        <span>(${cell.x}, ${cell.y})</span>
        <span class="top-score">${(score * 100).toFixed(0)}%</span>
      `;
      row.title = "Click to inspect · Shift+Click to pin";
      row.addEventListener("click", (ev) => {
        if (ev.shiftKey) {
          togglePin(state.selectedWell, cell.coord_key);
        } else {
          selectCoordinate(state.selectedWell, cell.coord_key, true);
        }
      });
      list.appendChild(row);
    }
  }

  function renderWellView() {
    const scan = currentScan();
    if (!scan) return;
    $("well-mosaic-img").src = wellUrl(scan.scan_id, state.selectedWell);
    document.querySelectorAll(".well-pill").forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.well === state.selectedWell);
    });
    applyWellZoom();
    renderWellOverlay();
  }

  function applyWellZoom() {
    const basePx = 680;
    const size = Math.round(basePx * state.wellZoom);
    $("well-mosaic-img").style.width = `${size}px`;
    $("well-mosaic-img").style.height = `${size}px`;
    $("well-zoom-label").textContent = `${Math.round(state.wellZoom * 100)}%`;
  }

  // ── VIEW 3: Single Coordinate ─────────────────────────────────
  function drawAtlasTileToCanvas(canvas, atlasImg, cell) {
    if (!atlasImg || !cell) return;
    const tpx = state.manifest.geometry.atlas_tile_px;
    if (canvas.width !== tpx || canvas.height !== tpx) {
      canvas.width = tpx;
      canvas.height = tpx;
    }
    const ctx = canvas.getContext("2d");
    ctx.drawImage(atlasImg, cell.gc * tpx, cell.gr * tpx, tpx, tpx, 0, 0, tpx, tpx);
  }

  function updateSinglePinButton() {
    if (!state.selectedCoord) return;
    const pinned = isPinned(state.selectedCoord.well, state.selectedCoord.coord_key);
    $("btn-single-pin").classList.toggle("active", pinned);
    $("btn-single-pin").textContent = pinned ? "📌 Pinned" : "📌 Pin to Multi-Select";
  }

  function populateCompareRefSelect() {
    const sel = $("compare-ref-select");
    sel.innerHTML = "";
    state.manifest.scans.forEach((s, i) => {
      const opt = document.createElement("option");
      opt.value = String(i);
      opt.textContent = `${s.label} (T+${s.elapsed_hours}h)`;
      sel.appendChild(opt);
    });
    sel.value = String(state.compareRefIdx);
  }

  function renderSingleFilmstrip() {
    const strip = $("single-filmstrip");
    strip.innerHTML = "";
    if (!state.selectedCoord) return;
    const scans = state.manifest.scans;
    // Sample up to 24 evenly spaced frames for the filmstrip
    const step = Math.max(1, Math.floor(scans.length / 24));
    const indices = [];
    for (let i = 0; i < scans.length; i += step) indices.push(i);
    if (indices[indices.length - 1] !== scans.length - 1) indices.push(scans.length - 1);

    $("filmstrip-count").textContent = `${scans.length} total timepoints`;

    for (const idx of indices) {
      const s = scans[idx];
      const item = document.createElement("div");
      item.className = "film-item" + (idx === state.scanIdx ? " active" : "");
      item.dataset.idx = String(idx);
      const c = document.createElement("canvas");
      const lbl = document.createElement("span");
      lbl.textContent = `T+${s.elapsed_hours}h`;
      item.appendChild(c);
      item.appendChild(lbl);
      item.addEventListener("click", () => setScanIndex(idx, true));
      strip.appendChild(item);

      loadWellAtlas(s.scan_id, state.selectedCoord.well).then((atlas) => {
        drawAtlasTileToCanvas(c, atlas, state.selectedCoord);
      });
    }
  }

  function renderSingleView(upgradeFullRes = false) {
    const scan = currentScan();
    const coord = state.selectedCoord;
    if (!scan || !coord) return;

    const winfo = state.manifest.geometry.wells[coord.well];
    $("single-title").textContent = `${winfo.label} · (${coord.x}, ${coord.y}) · r${coord.gr}, c${coord.gc}`;
    updateSinglePinButton();

    const fullUrl = tileUrl(scan.scan_id, coord.well, coord.x, coord.y);
    $("btn-single-download").href = fullUrl;
    $("btn-single-download").download = `${winfo.short_id}_${coord.x}_${coord.y}_${scan.scan_id}.jpg`;

    // 1. Instant Tier 2 atlas crop
    const atlasCanvas = $("single-atlas-canvas");
    const fullImg = $("single-full-img");
    $("single-tier-badge").textContent = "Tier 2 · Atlas Scrub";
    fullImg.classList.add("hidden");

    loadWellAtlas(scan.scan_id, coord.well).then((atlas) => {
      drawAtlasTileToCanvas(atlasCanvas, atlas, coord);
    });

    // 2. Progressive Tier 3 full-res upgrade when settled
    if (upgradeFullRes) {
      const targetScanId = scan.scan_id;
      const targetKey = `${coord.well}|${coord.coord_key}`;
      const loader = new Image();
      loader.onload = () => {
        if (!currentScan() || currentScan().scan_id !== targetScanId) return;
        if (!state.selectedCoord || `${state.selectedCoord.well}|${state.selectedCoord.coord_key}` !== targetKey) return;
        fullImg.src = loader.src;
        fullImg.classList.remove("hidden");
        $("single-tier-badge").textContent = "Tier 3 · Full-Res";
      };
      loader.src = fullUrl;
    }

    // 3. A/B Compare layer
    const refScan = state.manifest.scans[state.compareRefIdx] || scan;
    $("compare-layer").classList.toggle("hidden", !state.compareActive);
    $("compare-divider").classList.toggle("hidden", !state.compareActive);
    $("compare-tag-right").classList.toggle("hidden", !state.compareActive);
    $("compare-ref-wrap").classList.toggle("hidden", !state.compareActive);
    if (state.compareActive) {
      $("compare-ref-img").src = tileUrl(refScan.scan_id, coord.well, coord.x, coord.y);
      $("compare-tag-left").textContent = `Ref: T+${refScan.elapsed_hours}h`;
      $("compare-tag-right").textContent = `Current: T+${scan.elapsed_hours}h`;
      applyCompareSplit();
    }

    // Highlight active filmstrip frame
    document.querySelectorAll(".film-item").forEach((el) => {
      el.classList.toggle("active", Number(el.dataset.idx) === state.scanIdx);
    });
  }

  function applyCompareSplit() {
    const pct = Math.min(98, Math.max(2, state.compareSplitPct));
    $("compare-layer").style.clipPath = `inset(0 ${100 - pct}% 0 0)`;
    $("compare-divider").style.left = `${pct}%`;
  }

  // ── VIEW 4: Multi-Select Synchronized Grid ────────────────────
  function renderMultiGrid() {
    const grid = $("multi-grid");
    grid.className = `multi-grid cols-${state.multiCols}`;
    grid.innerHTML = "";

    const hasPins = state.pinned.length > 0;
    $("multi-empty").classList.toggle("hidden", hasPins);
    grid.classList.toggle("hidden", !hasPins);
    if (!hasPins) return;

    for (const pin of state.pinned) {
      const winfo = state.manifest.geometry.wells[pin.well];
      const card = document.createElement("div");
      card.className = "multi-card";
      card.dataset.pinKey = `${pin.well}|${pin.coord_key}`;
      card.innerHTML = `
        <div class="multi-card-head">
          <div>
            <span class="multi-card-title">${winfo.label}</span>
            <span class="multi-card-coords">(${pin.x}, ${pin.y})</span>
          </div>
          <div class="multi-card-btns">
            <button class="mini-btn btn-inspect-pin" title="Open in Single Coordinate view">Inspect</button>
            <button class="mini-btn btn-remove-pin" title="Unpin">✕</button>
          </div>
        </div>
        <div class="multi-media-wrap">
          <canvas class="multi-atlas-canvas"></canvas>
          <img class="multi-full-img hidden" alt="${winfo.label} (${pin.x}, ${pin.y})">
        </div>
      `;
      card.querySelector(".btn-inspect-pin").addEventListener("click", () => {
        selectCoordinate(pin.well, pin.coord_key, true);
      });
      card.querySelector(".btn-remove-pin").addEventListener("click", () => {
        togglePin(pin.well, pin.coord_key);
      });
      grid.appendChild(card);
    }

    updateMultiFrames(true);
  }

  function updateMultiFrames(upgradeFullRes = false) {
    const scan = currentScan();
    if (!scan || !state.pinned.length) return;

    $("multi-tier-badge").textContent = upgradeFullRes
      ? "Tier 3 · Full-Res Settled"
      : "Tier 2 · Zero-Latency Atlas Scrub";

    const cards = $("multi-grid").querySelectorAll(".multi-card");
    cards.forEach((card, i) => {
      const pin = state.pinned[i];
      if (!pin) return;
      const canvas = card.querySelector(".multi-atlas-canvas");
      const fullImg = card.querySelector(".multi-full-img");
      fullImg.classList.add("hidden");

      // Instant Tier 2 atlas crop
      loadWellAtlas(scan.scan_id, pin.well).then((atlas) => {
        drawAtlasTileToCanvas(canvas, atlas, pin);
      });

      if (upgradeFullRes) {
        const targetScanId = scan.scan_id;
        const loader = new Image();
        loader.onload = () => {
          if (!currentScan() || currentScan().scan_id !== targetScanId) return;
          fullImg.src = loader.src;
          fullImg.classList.remove("hidden");
        };
        loader.src = tileUrl(scan.scan_id, pin.well, pin.x, pin.y);
      }
    });
  }

  // ── Master Render & Timeline Control ──────────────────────────
  function renderCurrentView(upgradeFullRes = false) {
    const scan = currentScan();
    if (!scan) return;

    $("time-slider").value = String(state.scanIdx);
    $("time-label").textContent = scan.label;
    $("time-elapsed").textContent = `T+${scan.elapsed_hours}h`;
    $("time-index").textContent = `${state.scanIdx + 1} / ${state.manifest.scans.length}`;

    if (state.mode === "plate") {
      renderPlateView();
    } else if (state.mode === "well") {
      renderWellView();
    } else if (state.mode === "single") {
      renderSingleView(upgradeFullRes);
      if (upgradeFullRes) renderSingleFilmstrip();
    } else if (state.mode === "multi") {
      if ($("multi-grid").children.length !== state.pinned.length) {
        renderMultiGrid();
      } else {
        updateMultiFrames(upgradeFullRes);
      }
    }
  }

  function setScanIndex(idx, immediateFullRes = false) {
    if (!state.manifest || !state.manifest.scans.length) return;
    const maxIdx = state.manifest.scans.length - 1;
    state.scanIdx = Math.max(0, Math.min(maxIdx, idx));

    renderCurrentView(immediateFullRes);
    prefetchWindow();

    clearTimeout(state.settleTimer);
    if (!immediateFullRes && !state.playing) {
      state.settleTimer = setTimeout(() => {
        renderCurrentView(true);
      }, 140);
    }
  }

  function setPlaying(play) {
    state.playing = play;
    $("btn-play").textContent = play ? "⏸ Pause" : "▶ Play";
    clearInterval(state.playTimer);
    if (play && state.manifest && state.manifest.scans.length > 1) {
      const intervalMs = Math.max(80, Math.round(1000 / state.fps));
      state.playTimer = setInterval(() => {
        const nextIdx = (state.scanIdx + 1) % state.manifest.scans.length;
        setScanIndex(nextIdx, false);
      }, intervalMs);
    } else if (!play) {
      renderCurrentView(true);
    }
  }

  // ── Bootstrap & Event Wiring ──────────────────────────────────
  async function loadManifest() {
    $("dataset-badge").textContent = "Indexing…";
    const resp = await fetch("/api/explorer/manifest");
    const data = await resp.json();
    state.manifest = data;
    wellAtlasCache.clear();

    // Build cellMap
    for (const [well, winfo] of Object.entries(data.geometry.wells)) {
      cellMap[well] = {};
      for (const c of winfo.cells) {
        cellMap[well][c.coord_key] = c;
      }
    }

    $("dataset-badge").textContent = `${data.scan_count} timepoints · ${data.total_images.toLocaleString()} images`;

    if (data.archive_unavailable) $("dataset-badge").textContent += " · Drive unavailable";
    if (!data.scans.length) {
      $("empty-dir-path").textContent = data.image_dir;
      $("empty-state").classList.remove("hidden");
      ["plate", "well", "single", "multi"].forEach((m) => $(`view-${m}`).classList.add("hidden"));
      return;
    }

    $("empty-state").classList.add("hidden");
    $("time-slider").max = String(Math.max(0, data.scans.length - 1));
    state.scanIdx = Math.min(state.scanIdx, data.scans.length - 1);
    state.compareRefIdx = 0;

    initPlateGrid();
    initWellSwitcher();
    renderWellTopList();
    populateCompareRefSelect();
    setMode(state.mode);
  }

  async function rebuildIndex() {
    $("btn-rebuild").disabled = true;
    $("btn-rebuild").textContent = "↻ Indexing…";
    try {
      await fetch("/api/explorer/rebuild", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: false }),
      });
      wellAtlasCache.clear();
      await loadManifest();
    } finally {
      $("btn-rebuild").disabled = false;
      $("btn-rebuild").textContent = "↻ Re-index";
    }
  }

  function wireEvents() {
    // Mode tabs
    document.querySelectorAll(".mode-tab").forEach((btn) => {
      btn.addEventListener("click", () => setMode(btn.dataset.mode));
    });

    // Global toggles
    $("btn-toggle-heatmap").addEventListener("click", () => {
      state.showHeatmap = !state.showHeatmap;
      $("btn-toggle-heatmap").classList.toggle("active", state.showHeatmap);
      renderCurrentView(false);
    });
    $("btn-toggle-grid").addEventListener("click", () => {
      state.showGrid = !state.showGrid;
      $("btn-toggle-grid").classList.toggle("active", state.showGrid);
      if (state.mode === "well") renderWellOverlay();
    });
    $("btn-rebuild").addEventListener("click", rebuildIndex);
    $("btn-empty-rebuild").addEventListener("click", rebuildIndex);

    // Plate & Multi top-6 shortcuts
    $("btn-plate-top6").addEventListener("click", () => pinTopActive(6));
    $("btn-multi-top6").addEventListener("click", () => pinTopActive(6));
    $("btn-multi-clear").addEventListener("click", () => {
      state.pinned = [];
      updatePinBadge();
      renderMultiGrid();
    });

    // Multi column buttons
    document.querySelectorAll(".multi-col-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.multiCols = Number(btn.dataset.cols);
        document.querySelectorAll(".multi-col-btn").forEach((b) =>
          b.classList.toggle("active", b === btn)
        );
        $("multi-grid").className = `multi-grid cols-${state.multiCols}`;
      });
    });

    // Well click mode & zoom
    $("btn-click-inspect").addEventListener("click", () => {
      state.clickMode = "inspect";
      $("btn-click-inspect").classList.add("active");
      $("btn-click-pin").classList.remove("active");
    });
    $("btn-click-pin").addEventListener("click", () => {
      state.clickMode = "pin";
      $("btn-click-pin").classList.add("active");
      $("btn-click-inspect").classList.remove("active");
    });
    $("btn-well-zoom-in").addEventListener("click", () => {
      state.wellZoom = Math.min(2.5, +(state.wellZoom + 0.25).toFixed(2));
      applyWellZoom();
    });
    $("btn-well-zoom-out").addEventListener("click", () => {
      state.wellZoom = Math.max(0.5, +(state.wellZoom - 0.25).toFixed(2));
      applyWellZoom();
    });
    $("btn-well-zoom-fit").addEventListener("click", () => {
      state.wellZoom = 1.0;
      applyWellZoom();
    });

    // Single coordinate controls
    $("btn-single-back").addEventListener("click", () => setMode("well"));
    $("btn-single-pin").addEventListener("click", () => {
      if (state.selectedCoord) togglePin(state.selectedCoord.well, state.selectedCoord.coord_key);
    });
    $("btn-single-compare").addEventListener("click", () => {
      state.compareActive = !state.compareActive;
      $("btn-single-compare").classList.toggle("active", state.compareActive);
      renderSingleView(true);
    });
    $("compare-ref-select").addEventListener("change", (ev) => {
      state.compareRefIdx = Number(ev.target.value);
      renderSingleView(true);
    });

    // Draggable A/B divider
    let draggingCompare = false;
    $("compare-divider").addEventListener("mousedown", (ev) => {
      draggingCompare = true;
      ev.preventDefault();
    });
    window.addEventListener("mousemove", (ev) => {
      if (!draggingCompare) return;
      const box = $("single-frame-box").getBoundingClientRect();
      state.compareSplitPct = ((ev.clientX - box.left) / box.width) * 100;
      applyCompareSplit();
    });
    window.addEventListener("mouseup", () => { draggingCompare = false; });

    // Timeline controls
    $("time-slider").addEventListener("input", (ev) => {
      setPlaying(false);
      setScanIndex(Number(ev.target.value), false);
    });
    $("btn-play").addEventListener("click", () => setPlaying(!state.playing));
    $("btn-prev").addEventListener("click", () => {
      setPlaying(false);
      setScanIndex(state.scanIdx - 1, true);
    });
    $("btn-next").addEventListener("click", () => {
      setPlaying(false);
      setScanIndex(state.scanIdx + 1, true);
    });
    $("speed-select").addEventListener("change", (ev) => {
      state.fps = Number(ev.target.value);
      if (state.playing) setPlaying(true);
    });

    // Keyboard shortcuts
    window.addEventListener("keydown", (ev) => {
      if (ev.target && ["INPUT", "SELECT", "TEXTAREA"].includes(ev.target.tagName)) return;
      if (ev.code === "Space") {
        ev.preventDefault();
        setPlaying(!state.playing);
      } else if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        setPlaying(false);
        setScanIndex(state.scanIdx - 1, true);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        setPlaying(false);
        setScanIndex(state.scanIdx + 1, true);
      }
    });
  }

  wireEvents();
  loadManifest();
})();
