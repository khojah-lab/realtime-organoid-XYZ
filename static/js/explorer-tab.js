// =========================
// MINIMAL ON-THEME EXPLORER TAB
// =========================
(function () {
    "use strict";

    var WELL_META = [
        { key: "top_left",      short: "TL" },
        { key: "top_middle",    short: "TM" },
        { key: "top_right",     short: "TR" },
        { key: "bottom_left",   short: "BL" },
        { key: "bottom_middle", short: "BM" },
        { key: "bottom_right",  short: "BR" },
    ];

    var state = {
        customFrom: false,
        customTo: false,
        loading: false,
        manifest: null,
        mode: "plate",          // "plate" | "well" | "coord"
        well: "bottom_left",
        coord: { x: 0, y: 0 },
        scans: [],              // filtered scans in [from, to]
        idx: 0,
        playing: false,
        playTimer: null,
    };

    function el(id) { return document.getElementById(id); }

    function wellShort(key) {
        for (var i = 0; i < WELL_META.length; i++) {
            if (WELL_META[i].key === key) return WELL_META[i].short;
        }
        return key;
    }

    function scanGeometry(scan) {
        scan = scan || state.scans[state.idx];
        return state.manifest && ((scan && state.manifest.geometries && state.manifest.geometries[scan.layout]) || state.manifest.geometry);
    }

    function getWellGeom(wellKey) {
        var geom = scanGeometry();
        return geom && geom.wells[wellKey];
    }

    function getCellsByGrid(wellKey) {
        var wg = getWellGeom(wellKey);
        if (!wg) return [];
        return wg.cells || [];
    }

    function populateCoordSelect() {
        var sel = el("exp-coord-select");
        if (!sel) return;
        var cells = getCellsByGrid(state.well).filter(function (c) { return c.status === "captured"; });
        sel.innerHTML = cells.map(function (c) {
            return '<option value="' + c.x + ',' + c.y + '">(' + c.x + ', ' + c.y + ')</option>';
        }).join("");

        var found = cells.some(function (c) { return c.x === state.coord.x && c.y === state.coord.y; });
        if (!found && cells.length) {
            var wg = getWellGeom(state.well);
            var center = (wg && Array.isArray(wg.center))
                ? cells.find(function (c) { return c.x === wg.center[0] && c.y === wg.center[1]; })
                : null;
            var pick = center || cells[0];
            state.coord = { x: pick.x, y: pick.y };
        }
        sel.value = state.coord.x + "," + state.coord.y;
    }

    function initDateRangeFromManifest() {
        var all = (state.manifest && state.manifest.scans) || [];
        var fInput = el("exp-from");
        var tInput = el("exp-to");
        if (!all.length || !fInput || !tInput) return;
        if (!state.customFrom) fInput.value = String(all[0].timestamp || "").slice(0, 10);
        if (!state.customTo) tInput.value = String(all[all.length - 1].timestamp || "").slice(0, 10);
        syncDateButtons();
    }

    // ---- Date-only range picker: days with scans are bold black, others greyed out ----

    var MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
        "August", "September", "October", "November", "December"];
    var picker = { el: null, target: null, year: 0, month: 0 };

    function pad2(n) { return (n < 10 ? "0" : "") + n; }

    function isoDate(y, m, d) { return y + "-" + pad2(m + 1) + "-" + pad2(d); }

    function scanDates() {
        var set = {};
        var all = (state.manifest && state.manifest.scans) || [];
        for (var i = 0; i < all.length; i++) {
            var d = String(all[i].timestamp || "").slice(0, 10);
            if (d) set[d] = true;
        }
        return set;
    }

    function syncDateButtons() {
        var btns = document.querySelectorAll(".exp-date-btn");
        for (var i = 0; i < btns.length; i++) {
            var input = el(btns[i].getAttribute("data-target"));
            var v = (input && input.value) || "";
            btns[i].textContent = v.length === 10
                ? v.slice(5, 7) + "/" + v.slice(8, 10) + "/" + v.slice(0, 4)
                : "mm/dd/yyyy";
        }
    }

    function closeDatePicker() {
        if (picker.el) picker.el.hidden = true;
        picker.target = null;
    }

    function renderDatePicker() {
        var p = picker.el;
        var has = scanDates();
        var first = new Date(picker.year, picker.month, 1);
        var startDow = first.getDay();
        var daysInMonth = new Date(picker.year, picker.month + 1, 0).getDate();
        var selected = (el(picker.target) && el(picker.target).value) || "";

        var html = '<div class="exp-dp-head">'
            + '<button type="button" class="exp-dp-nav" data-nav="-1" aria-label="Previous month">&#8249;</button>'
            + '<span class="exp-dp-title">' + MONTH_NAMES[picker.month] + " " + picker.year + "</span>"
            + '<button type="button" class="exp-dp-nav" data-nav="1" aria-label="Next month">&#8250;</button>'
            + "</div><div class=\"exp-dp-grid\">";
        ["Su", "Mo", "Tu", "We", "Th", "Fr", "Sa"].forEach(function (d) {
            html += '<span class="exp-dp-dow">' + d + "</span>";
        });
        for (var i = 0; i < startDow; i++) html += "<span></span>";
        for (var d = 1; d <= daysInMonth; d++) {
            var iso = isoDate(picker.year, picker.month, d);
            var cls = "exp-dp-day" + (has[iso] ? " has-scans" : "") + (iso === selected ? " selected" : "");
            html += '<button type="button" class="' + cls + '" data-date="' + iso + '"'
                + (has[iso] ? "" : " disabled") + ">" + d + "</button>";
        }
        html += "</div>";
        p.innerHTML = html;
    }

    function openDatePicker(btn) {
        var targetId = btn.getAttribute("data-target");
        if (picker.el && !picker.el.hidden && picker.target === targetId) {
            closeDatePicker();
            return;
        }
        if (!picker.el) {
            picker.el = document.createElement("div");
            picker.el.className = "exp-datepicker";
            picker.el.hidden = true;
            document.body.appendChild(picker.el);
            picker.el.addEventListener("click", function (ev) {
                ev.stopPropagation();
                var nav = ev.target.closest("[data-nav]");
                if (nav) {
                    picker.month += parseInt(nav.getAttribute("data-nav"), 10);
                    if (picker.month < 0) { picker.month = 11; picker.year -= 1; }
                    if (picker.month > 11) { picker.month = 0; picker.year += 1; }
                    renderDatePicker();
                    return;
                }
                var day = ev.target.closest("[data-date]");
                if (day && !day.disabled) pickDate(day.getAttribute("data-date"));
            });
        }
        picker.target = targetId;
        var input = el(targetId);
        var v = (input && input.value) || "";
        var base = v.length === 10 ? new Date(+v.slice(0, 4), +v.slice(5, 7) - 1, 1) : new Date();
        picker.year = base.getFullYear();
        picker.month = base.getMonth();
        renderDatePicker();

        picker.el.hidden = false;
        var r = btn.getBoundingClientRect();
        var w = picker.el.offsetWidth;
        var h = picker.el.offsetHeight;
        var left = Math.min(r.left, window.innerWidth - w - 8);
        var top = r.bottom + 4;
        if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 4);
        picker.el.style.left = Math.max(8, left) + "px";
        picker.el.style.top = top + "px";
    }

    function pickDate(iso) {
        var fInput = el("exp-from");
        var tInput = el("exp-to");
        if (picker.target === "exp-from") {
            fInput.value = iso;
            state.customFrom = true;
            if (tInput.value && tInput.value < iso) { tInput.value = iso; state.customTo = true; }
        } else {
            tInput.value = iso;
            state.customTo = true;
            if (fInput.value && fInput.value > iso) { fInput.value = iso; state.customFrom = true; }
        }
        closeDatePicker();
        syncDateButtons();
        applyDateFilter();
    }

    function applyDateFilter() {
        var all = (state.manifest && state.manifest.scans) || [];
        var lo = (el("exp-from") && el("exp-from").value) || "";
        var hi = (el("exp-to") && el("exp-to").value) || "";
        state.scans = all.filter(function (s) {
            var ts = String(s.timestamp || "").slice(0, 10);
            if (lo && ts < lo) return false;
            if (hi && ts > hi) return false;
            return true;
        });
        if (state.idx >= state.scans.length) {
            state.idx = Math.max(0, state.scans.length - 1);
        }
        var slider = el("exp-time-slider");
        if (slider) {
            slider.max = Math.max(0, state.scans.length - 1);
            slider.value = state.idx;
        }
        render();
    }

    function resolveAvailableCoord(scan, wellKey, targetX, targetY) {
        if (!scan || !scan.available) return null;
        var avail = scan.available[wellKey] || [];
        if (!avail.length) return null;

        var exactKey = targetX + "," + targetY;
        if (avail.indexOf(exactKey) !== -1) {
            return { x: targetX, y: targetY, exact: true };
        }

        // Fall back to nearest available tile within 1 tile step (handles shifted well centers on older scans)
        var geom = scanGeometry(scan);
        var maxDx = (geom && geom.step_x) || 300;
        var maxDy = (geom && geom.step_y) || 300;
        var best = null;
        var bestDist = Infinity;

        for (var i = 0; i < avail.length; i++) {
            var parts = avail[i].split(",");
            var ax = parseInt(parts[0], 10);
            var ay = parseInt(parts[1], 10);
            var dx = Math.abs(ax - targetX);
            var dy = Math.abs(ay - targetY);
            if (dx <= maxDx && dy <= maxDy) {
                var d2 = dx * dx + dy * dy;
                if (d2 < bestDist) {
                    bestDist = d2;
                    best = { x: ax, y: ay, exact: false };
                }
            }
        }
        return best;
    }

    function countTilesForDownload() {
        var total = 0;
        state.scans.forEach(function (scan) {
            if (state.mode === "plate") {
                total += Number(scan.tile_count || 0);
            } else if (state.mode === "well") {
                total += Number((scan.well_counts && scan.well_counts[state.well]) || 0);
            } else {
                if (resolveAvailableCoord(scan, state.well, state.coord.x, state.coord.y)) {
                    total += 1;
                }
            }
        });
        return total;
    }

    function updateDownloadButtons() {
        var btnDl = el("exp-download");
        var btnStitched = el("exp-export-stitched");
        var nScans = state.scans.length;
        var totalTiles = countTilesForDownload();
        var short = wellShort(state.well);

        var scopeLabel = "6-Well";
        if (state.mode === "well") scopeLabel = "1-Well " + short;
        if (state.mode === "coord") scopeLabel = "1-Coord " + short + " (" + state.coord.x + "," + state.coord.y + ")";

        if (btnDl) {
            btnDl.textContent = "⬇ Download " + scopeLabel + " (" + totalTiles.toLocaleString() + " " + (totalTiles === 1 ? "tile" : "tiles") + ")";
            btnDl.disabled = totalTiles === 0;
        }
        if (btnStitched) {
            btnStitched.hidden = state.mode === "coord";
            btnStitched.textContent = "⬇ Export Stitched (" + nScans + " " + (nScans === 1 ? "img" : "imgs") + ")";
            btnStitched.disabled = nScans === 0;
        }
    }

    function renderPlateMini(containerId) {
        var host = el(containerId);
        if (!host) return;
        host.innerHTML = "";
        WELL_META.forEach(function (w) {
            var btn = document.createElement("button");
            btn.type = "button";
            btn.className = "exp-plate-mini-btn" + (w.key === state.well ? " active" : "");
            btn.textContent = w.short;
            btn.title = "Switch to " + w.short + " (" + w.key + ")";
            btn.addEventListener("click", function () {
                state.well = w.key;
                if (el("exp-well-select")) el("exp-well-select").value = w.key;
                populateCoordSelect();
                render();
            });
            host.appendChild(btn);
        });
    }

    function renderCoordMini() {
        var host = el("exp-coord-tile-mini");
        var hoverLbl = el("exp-coord-mini-hover");
        if (!host) return;
        var activeStr = "(" + state.coord.x + ", " + state.coord.y + ")";
        if (hoverLbl) hoverLbl.textContent = activeStr;

        var geom = scanGeometry();
        var rows = (geom && geom.grid_rows) || 11;
        var cols = (geom && geom.grid_cols) || 11;
        var byRC = {};
        getCellsByGrid(state.well).forEach(function (c) {
            byRC[c.gr + "," + c.gc] = c;
        });

        host.innerHTML = "";
        host.style.gridTemplateColumns = "repeat(" + cols + ", 1fr)";
        for (var r = 0; r < rows; r++) {
            for (var c = 0; c < cols; c++) {
                var cell = byRC[r + "," + c];
                var btn = document.createElement("button");
                btn.type = "button";
                if (!cell) {
                    btn.className = "exp-mini-cell";
                    btn.disabled = true;
                } else if (cell.status !== "captured") {
                    btn.className = "exp-mini-cell clipped";
                    btn.disabled = true;
                    btn.title = "(" + cell.x + ", " + cell.y + ") clipped";
                } else {
                    var isAct = cell.x === state.coord.x && cell.y === state.coord.y;
                    btn.className = "exp-mini-cell captured" + (isAct ? " active" : "");
                    btn.title = "(" + cell.x + ", " + cell.y + ")";
                    (function (cx, cy) {
                        btn.addEventListener("mouseenter", function () {
                            if (hoverLbl) hoverLbl.textContent = "(" + cx + ", " + cy + ")";
                        });
                        btn.addEventListener("mouseleave", function () {
                            if (hoverLbl) hoverLbl.textContent = "(" + state.coord.x + ", " + state.coord.y + ")";
                        });
                        btn.addEventListener("click", function () {
                            state.coord = { x: cx, y: cy };
                            if (el("exp-coord-select")) el("exp-coord-select").value = cx + "," + cy;
                            render();
                        });
                    })(cell.x, cell.y);
                }
                host.appendChild(btn);
            }
        }
    }

    function renderPlateView(scan) {
        var grid = el("exp-plate-grid");
        if (!grid) return;
        grid.innerHTML = "";
        WELL_META.forEach(function (w) {
            var count = (scan.well_counts && scan.well_counts[w.key]) || 0;
            var card = document.createElement("div");
            card.className = "exp-well-card";
            card.innerHTML =
                '<div class="exp-well-head">' +
                    '<span>' + w.short + '</span>' +
                    '<span class="exp-well-sub">' + count + ' tiles</span>' +
                '</div>' +
                '<img class="exp-well-img" alt="' + w.short + ' mosaic" src="/api/explorer/well/' + encodeURIComponent(scan.scan_id) + '/' + encodeURIComponent(w.key) + "?v=" + scan.revision + '">';
            if (w.key === "bottom_right") card.querySelector("img").style.objectFit = "contain";
            card.addEventListener("click", function () {
                state.well = w.key;
                if (el("exp-well-select")) el("exp-well-select").value = w.key;
                setMode("well");
            });
            grid.appendChild(card);
        });
    }

    function positionGridBox(boxEl, row, col) {
        var geom = scanGeometry();
        var rows = (geom && geom.grid_rows) || 11;
        var cols = (geom && geom.grid_cols) || 11;
        boxEl.style.left = ((col / cols) * 100) + "%";
        boxEl.style.top = ((row / rows) * 100) + "%";
        boxEl.style.width = (100 / cols) + "%";
        boxEl.style.height = (100 / rows) + "%";
    }

    function renderWellView(scan) {
        var stage = el("exp-well-stage");
        var geom = scanGeometry(scan);
        if (stage) stage.style.aspectRatio = state.well === "bottom_right" && geom
            ? geom.atlas_width + " / " + geom.atlas_height : "";
        var short = wellShort(state.well);
        var count = (scan.well_counts && scan.well_counts[state.well]) || 0;
        var title = el("exp-well-title");
        if (title) title.innerHTML = "<b>" + short + "</b> (" + state.well + ") · " + count + " tiles";

        var img = el("exp-well-img");
        if (img) {
            img.src = "/api/explorer/well/" + encodeURIComponent(scan.scan_id) + "/" + encodeURIComponent(state.well) + "?v=" + scan.revision;
        }

        // Highlight currently selected coord on the well mosaic
        var selBox = el("exp-well-selected");
        var selCell = getCellsByGrid(state.well).find(function (c) {
            return c.status === "captured" && c.x === state.coord.x && c.y === state.coord.y;
        });
        if (selBox) {
            if (selCell) {
                selBox.hidden = false;
                positionGridBox(selBox, selCell.gr, selCell.gc);
            } else {
                selBox.hidden = true;
            }
        }
        renderPlateMini("exp-well-plate-mini");
    }

    function renderCoordView(scan) {
        var short = wellShort(state.well);
        var title = el("exp-coord-title");
        var img = el("exp-coord-img");
        var missing = el("exp-coord-missing");
        var resolved = resolveAvailableCoord(scan, state.well, state.coord.x, state.coord.y);

        if (title) {
            var label = short + " · (" + state.coord.x + ", " + state.coord.y + ")";
            if (resolved && !resolved.exact) {
                label += "  [matched: " + resolved.x + ", " + resolved.y + "]";
            }
            title.textContent = label;
        }

        if (img && missing) {
            if (resolved) {
                missing.hidden = true;
                img.src = "/api/explorer/tile/" + encodeURIComponent(scan.scan_id) + "/" +
                    encodeURIComponent(state.well) + "/" + resolved.x + "/" + resolved.y + "?v=" + scan.revision;
            } else {
                img.removeAttribute("src");
                missing.hidden = false;
            }
        }
        renderPlateMini("exp-coord-plate-mini");
        renderCoordMini();
    }

    function render() {
        var emptyEl = el("exp-empty-msg");
        var viewPlate = el("exp-view-plate");
        var viewWell = el("exp-view-well");
        var viewCoord = el("exp-view-coord");
        var wellSel = el("exp-well-select");
        var coordSel = el("exp-coord-select");
        var readout = el("exp-time-readout");
        var slider = el("exp-time-slider");

        document.querySelectorAll(".exp-mode-btn").forEach(function (b) {
            b.setAttribute("aria-pressed", String(b.dataset.mode === state.mode));
        });
        if (wellSel) wellSel.hidden = state.mode === "plate";
        if (coordSel) coordSel.hidden = state.mode !== "coord";

        updateDownloadButtons();

        if (!state.scans.length) {
            if (viewPlate) viewPlate.hidden = true;
            if (viewWell) viewWell.hidden = true;
            if (viewCoord) viewCoord.hidden = true;
            if (emptyEl) {
                emptyEl.hidden = false;
                emptyEl.textContent = (state.manifest && state.manifest.scan_count)
                    ? "No scans in the selected date/time range."
                    : (state.manifest && state.manifest.archive_unavailable
                        ? "No local scans. The Drive archive is unavailable."
                        : "No scan tiles found in " + (state.manifest.image_dir || "the capture directory") +
                          (state.manifest.archive_enabled ? " or the Drive archive." : ". Drive archive lookup is off."));
            }
            if (readout) readout.textContent = "0 / 0";
            return;
        }

        if (emptyEl) emptyEl.hidden = true;
        if (viewPlate) viewPlate.hidden = state.mode !== "plate";
        if (viewWell) viewWell.hidden = state.mode !== "well";
        if (viewCoord) viewCoord.hidden = state.mode !== "coord";

        var scan = state.scans[state.idx];
        if (slider) slider.value = state.idx;
        if (readout) {
            var tsText = String(scan.timestamp || "").replace("T", " ").slice(0, 16);
            readout.textContent = tsText + "  (" + (state.idx + 1) + "/" + state.scans.length + ")";
        }

        if (state.mode === "plate") renderPlateView(scan);
        if (state.mode === "well") renderWellView(scan);
        if (state.mode === "coord") { populateCoordSelect(); renderCoordView(scan); }
    }

    function setMode(mode) {
        state.mode = mode;
        if (mode === "coord") populateCoordSelect();
        render();
    }

    function triggerDownload(fmt) {
        var params = new URLSearchParams();
        params.set("scope", state.mode);
        params.set("format", fmt);
        if (state.mode === "well" || state.mode === "coord") {
            params.set("well", state.well);
        }
        if (state.mode === "coord") {
            params.set("x", String(state.coord.x));
            params.set("y", String(state.coord.y));
        }
        var lo = (el("exp-from") && el("exp-from").value) || "";
        var hi = (el("exp-to") && el("exp-to").value) || "";
        if (lo) params.set("from", lo);
        if (hi) params.set("to", hi);
        window.location.href = "/api/explorer/download?" + params.toString();
    }

    function loadManifest(force) {
        if (state.loading) return;
        state.loading = true;
        var emptyEl = el("exp-empty-msg");
        if (emptyEl) {
            emptyEl.hidden = false;
            emptyEl.textContent = "Loading scans…";
        }
        var url = force ? "/api/explorer/rebuild" : "/api/explorer/manifest";
        var opts = force
            ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ force: false }) }
            : { method: "GET" };

        fetch(url, opts)
            .then(function (r) {
                if (!r.ok) throw new Error("Failed to load explorer data");
                return force ? fetch("/api/explorer/manifest").then(function (m) { return m.json(); }) : r.json();
            })
            .then(function (manifest) {
                state.manifest = manifest;
                populateCoordSelect();
                initDateRangeFromManifest();
                applyDateFilter();
            })
            .catch(function (err) {
                if (emptyEl) {
                    emptyEl.hidden = false;
                    emptyEl.textContent = err.message || "Could not load explorer.";
                }
            })
            .finally(function () {
                state.loading = false;
            });
    }

    function bindEvents() {
        document.querySelectorAll(".exp-mode-btn").forEach(function (b) {
            b.addEventListener("click", function () { setMode(b.dataset.mode); });
        });

        var wellSel = el("exp-well-select");
        if (wellSel) {
            wellSel.addEventListener("change", function () {
                state.well = wellSel.value;
                populateCoordSelect();
                render();
            });
        }

        var coordSel = el("exp-coord-select");
        if (coordSel) {
            coordSel.addEventListener("change", function () {
                var parts = coordSel.value.split(",");
                state.coord = { x: parseInt(parts[0], 10) || 0, y: parseInt(parts[1], 10) || 0 };
                render();
            });
        }

        var backWell = el("exp-coord-back");
        if (backWell) backWell.addEventListener("click", function () { setMode("well"); });
        var backPlate1 = el("exp-well-back-plate");
        if (backPlate1) backPlate1.addEventListener("click", function () { setMode("plate"); });
        var backPlate2 = el("exp-coord-back-plate");
        if (backPlate2) backPlate2.addEventListener("click", function () { setMode("plate"); });

        // Neighbor tile nudge in 1-Coord mode
        document.querySelectorAll("[data-exp-nudge]").forEach(function (btn) {
            btn.addEventListener("click", function () {
                var geom = scanGeometry();
                // A well may have its own column and row step.
                var wellGeom = (geom && geom.wells && geom.wells[state.well]) || {};
                var sx = wellGeom.step_x || (geom && geom.step_x) || 300;
                var sy = wellGeom.step_y || (geom && geom.step_y) || 300;
                var parts = btn.dataset.expNudge.split(",");
                var nx = state.coord.x + parseInt(parts[0], 10) * sx;
                var ny = state.coord.y + parseInt(parts[1], 10) * sy;
                var cells = getCellsByGrid(state.well);
                var hit = cells.find(function (c) {
                    return c.status === "captured" && c.x === nx && c.y === ny;
                });
                if (!hit) {
                    // Rows of a well need not be evenly spaced: step by grid position.
                    var here = cells.find(function (c) { return c.x === state.coord.x && c.y === state.coord.y; });
                    hit = here && cells.find(function (c) {
                        return c.status === "captured" && c.gc === here.gc + parseInt(parts[0], 10) &&
                            c.gr === here.gr - parseInt(parts[1], 10);
                    });
                }
                if (hit) {
                    state.coord = { x: hit.x, y: hit.y };
                    if (coordSel) coordSel.value = hit.x + "," + hit.y;
                    render();
                }
            });
        });

        // Hover highlight & click-to-drill on 1-Well mosaic
        var wellStage = el("exp-well-stage");
        var wellTip = el("exp-well-tip");
        var wellHi = el("exp-well-highlight");
        if (wellStage) {
            wellStage.addEventListener("mousemove", function (e) {
                var geom = scanGeometry();
                var rows = (geom && geom.grid_rows) || 11;
                var cols = (geom && geom.grid_cols) || 11;
                var rect = wellStage.getBoundingClientRect();
                var c = Math.floor(((e.clientX - rect.left) / rect.width) * cols);
                var r = Math.floor(((e.clientY - rect.top) / rect.height) * rows);
                var curScan = state.scans[state.idx];
                var hit = getCellsByGrid(state.well).find(function (cell) {
                    if (cell.gr !== r || cell.gc !== c) return false;
                    return cell.status === "captured" || !!(curScan && resolveAvailableCoord(curScan, state.well, cell.x, cell.y));
                });
                if (hit) {
                    if (wellHi) {
                        wellHi.hidden = false;
                        positionGridBox(wellHi, hit.gr, hit.gc);
                    }
                    if (wellTip) {
                        wellTip.textContent = "(" + hit.x + ", " + hit.y + ")";
                        wellTip.hidden = false;
                        wellTip.style.left = Math.min(rect.width - 90, e.clientX - rect.left + 10) + "px";
                        wellTip.style.top = Math.max(4, e.clientY - rect.top - 24) + "px";
                    }
                } else {
                    if (wellHi) wellHi.hidden = true;
                    if (wellTip) wellTip.hidden = true;
                }
            });
            wellStage.addEventListener("mouseleave", function () {
                if (wellHi) wellHi.hidden = true;
                if (wellTip) wellTip.hidden = true;
            });
            wellStage.addEventListener("click", function (e) {
                var geom = scanGeometry();
                var rows = (geom && geom.grid_rows) || 11;
                var cols = (geom && geom.grid_cols) || 11;
                var rect = wellStage.getBoundingClientRect();
                var c = Math.floor(((e.clientX - rect.left) / rect.width) * cols);
                var r = Math.floor(((e.clientY - rect.top) / rect.height) * rows);
                var curScan = state.scans[state.idx];
                var hit = getCellsByGrid(state.well).find(function (cell) {
                    if (cell.gr !== r || cell.gc !== c) return false;
                    return cell.status === "captured" || !!(curScan && resolveAvailableCoord(curScan, state.well, cell.x, cell.y));
                });
                if (hit) {
                    state.coord = { x: hit.x, y: hit.y };
                    setMode("coord");
                }
            });
        }

        // Scrubber controls
        var slider = el("exp-time-slider");
        if (slider) {
            slider.addEventListener("input", function () {
                state.idx = parseInt(slider.value, 10) || 0;
                render();
            });
        }
        var btnPrev = el("exp-btn-prev");
        if (btnPrev) {
            btnPrev.addEventListener("click", function () {
                if (!state.scans.length) return;
                state.idx = (state.idx - 1 + state.scans.length) % state.scans.length;
                render();
            });
        }
        var btnNext = el("exp-btn-next");
        if (btnNext) {
            btnNext.addEventListener("click", function () {
                if (!state.scans.length) return;
                state.idx = (state.idx + 1) % state.scans.length;
                render();
            });
        }
        var btnPlay = el("exp-btn-play");
        if (btnPlay) {
            btnPlay.addEventListener("click", function () {
                state.playing = !state.playing;
                btnPlay.textContent = state.playing ? "⏸ Pause" : "▶ Play";
                clearInterval(state.playTimer);
                if (state.playing && state.scans.length > 1) {
                    state.playTimer = setInterval(function () {
                        state.idx = (state.idx + 1) % state.scans.length;
                        render();
                    }, 400);
                }
            });
        }

        var dateBtns = document.querySelectorAll(".exp-date-btn");
        for (var di = 0; di < dateBtns.length; di++) {
            dateBtns[di].addEventListener("click", function (ev) {
                ev.stopPropagation();
                openDatePicker(this);
            });
        }
        document.addEventListener("click", closeDatePicker);
        document.addEventListener("keydown", function (ev) { if (ev.key === "Escape") closeDatePicker(); });
        window.addEventListener("resize", closeDatePicker);
        window.addEventListener("scroll", closeDatePicker, true);

        var btnDl = el("exp-download");
        if (btnDl) btnDl.addEventListener("click", function () { triggerDownload("tiles"); });
        var btnStitched = el("exp-export-stitched");
        if (btnStitched) btnStitched.addEventListener("click", function () { triggerDownload("stitched"); });

        var btnRefresh = el("exp-refresh");
        if (btnRefresh) btnRefresh.addEventListener("click", function () { loadManifest(true); });
    }

    window.addEventListener("DOMContentLoaded", bindEvents);

    window.ExplorerTab = {
        onOpen: function () {
            loadManifest(false);
        }
    };
})();
