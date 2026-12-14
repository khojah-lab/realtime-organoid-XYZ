// =========================
// 6-WELL PLATE POSITION MAP & LIVE SCAN PATH VISUALIZER
// =========================
(function () {
    "use strict";

    var SVG_NS = "http://www.w3.org/2000/svg";
    var VIEW_W = 540;
    var PAD = { left: 46, right: 8, top: 8, bottom: 26 };

    var WELL_SHORT_LABELS = {
        top_left: "TL",
        top_middle: "TM",
        top_right: "TR",
        bottom_left: "BL",
        bottom_middle: "BM",
        bottom_right: "BR",
    };

    var navState = null;
    var scanRunning = false;
    var scanProgress = null;
    var flatTiles = [];
    var planCacheKey = null;
    var planFetchInFlight = false;
    var gotoTarget = null;
    var liveSvgRefs = null;

    function fmtSigned(val) {
        var n = parseInt(val || 0, 10);
        return (n >= 0 ? "+" : "") + n;
    }

    function svgEl(tag, attrs, text) {
        var node = document.createElementNS(SVG_NS, tag);
        if (attrs) {
            Object.keys(attrs).forEach(function (k) {
                node.setAttribute(k, attrs[k]);
            });
        }
        if (text !== undefined && text !== null) {
            node.textContent = text;
        }
        return node;
    }

    function computePlanKey(state) {
        if (!state) return null;
        return JSON.stringify({
            l: state.soft_limits || null,
            g: state.geometry || null,
            b: state.bookmarks || null,
            rows: state.well_row_steps || null,
            axes: state.well_axes || null,
            leftWidths: state.well_left_width_ratio || null,
        });
    }

    function fetchScanPlan(expectedKey) {
        if (planFetchInFlight) return;
        planFetchInFlight = true;
        $.getJSON("/nav/scan_plan")
            .done(function (plan) {
                var tiles = [];
                if (plan && Array.isArray(plan.wells)) {
                    plan.wells.forEach(function (wellEntry) {
                        var wellName = wellEntry.well;
                        var shortId = wellEntry.short_id || wellName;
                        (wellEntry.tiles || []).forEach(function (t) {
                            tiles.push({
                                well: wellName,
                                short_id: shortId,
                                x: t.x,
                                y: t.y,
                            });
                        });
                    });
                }
                flatTiles = tiles;
                planCacheKey = expectedKey;
                render();
            })
            .always(function () {
                planFetchInFlight = false;
                var latestKey = computePlanKey(navState);
                if (latestKey && latestKey !== planCacheKey) {
                    fetchScanPlan(latestKey);
                }
            });
    }

    // A well's outline in stage steps: a circle seen through the skewed stage
    // axes is an ellipse c + u*cos(t) + v*sin(t) with conjugate half-axes u, v.
    function wellShape(name, center) {
        var radii = (navState.well_radii || {})[name] || [1665, 1665, 1665, 1665];
        var axes = navState.well_axes && navState.well_axes[name];
        var leftRatio = (navState.well_left_width_ratio || {})[name] || 1;
        var cx = center[0], cy = center[1];
        // Unit coordinates (s, t): the rim is s*s + t*t = 1.
        function toUnit(x, y) {
            var dx = x - cx, dy = y - cy;
            if (!axes) {
                return [dx / (dx < 0 ? radii[0] : radii[1]), dy / (dy < 0 ? radii[2] : radii[3])];
            }
            var u = axes[0], v = axes[1];
            var det = u[0] * v[1] - u[1] * v[0];
            var s = (dx * v[1] - dy * v[0]) / det;
            return [s < 0 ? s / leftRatio : s, (u[0] * dy - u[1] * dx) / det];
        }
        function fromUnit(s, t) {
            if (!axes) {
                return [cx + s * (s < 0 ? radii[0] : radii[1]), cy + t * (t < 0 ? radii[2] : radii[3])];
            }
            var u = axes[0], v = axes[1];
            if (s < 0) s *= leftRatio;
            return [cx + u[0] * s + v[0] * t, cy + u[1] * s + v[1] * t];
        }
        function contains(x, y) {
            var p = toUnit(x, y);
            return p[0] * p[0] + p[1] * p[1] <= 1;
        }
        return {
            contains: contains,
            outline: function (count) {
                var points = [];
                for (var i = 0; i < count; i++) {
                    var angle = 2 * Math.PI * i / count;
                    points.push(fromUnit(Math.cos(angle), Math.sin(angle)));
                }
                return points;
            },
            // The outline is convex, so a photo is inside it when its corners are.
            containsFrame: function (x, y, width, height) {
                return contains(x - width / 2, y - height / 2) && contains(x + width / 2, y - height / 2) &&
                    contains(x - width / 2, y + height / 2) && contains(x + width / 2, y + height / 2);
            },
            // Share of a photo centered at (x, y) that lies beyond the rim.
            edgeShare: function (x, y, width, height) {
                var n = 24, outside = 0;
                for (var i = 0; i < n; i++) {
                    for (var j = 0; j < n; j++) {
                        if (!contains(x + ((i + 0.5) / n - 0.5) * width, y + ((j + 0.5) / n - 0.5) * height)) {
                            outside++;
                        }
                    }
                }
                return outside / (n * n);
            }
        };
    }

    function chooseGridStep(span) {
        if (span <= 2500) return 500;
        if (span <= 12000) return 1000;
        return 2000;
    }

    // The stage flags its position as unconfirmed after an interrupted move
    // or Home XY, and keeps the flag until Home XY (or a Sync) succeeds.
    var UNCERTAIN_HINT = "Position not confirmed: a move or Home XY was interrupted, " +
        "so these coordinates may be off. Run Home XY (or Sync to a well) to clear this.";

    function showCamReadout(readout, cam, isUncertain) {
        readout.textContent =
            "Cam: (" + fmtSigned(cam.x) + ", " + fmtSigned(cam.y) + ", " + fmtSigned(cam.z) + ")" +
            (isUncertain ? " ⚠ unconfirmed" : "");
        readout.classList.toggle("is-uncertain", !!isUncertain);
        if (isUncertain) readout.setAttribute("title", UNCERTAIN_HINT);
        else readout.removeAttribute("title");
    }

    function renderLegend(cam, isUncertain) {
        var readout = document.getElementById("plate-map-cam-readout");
        var legend = document.getElementById("plate-map-legend-items");
        if (readout) {
            showCamReadout(readout, cam, isUncertain);
        }
        if (!legend) return;

        if (scanRunning) {
            legend.innerHTML =
                '<span class="pm-leg-item"><span class="pm-swatch pm-swatch-cam"></span>Camera view</span>' +
                '<span class="pm-leg-item"><span class="pm-swatch pm-swatch-done"></span>Scanned</span>' +
                '<span class="pm-leg-item"><span class="pm-swatch pm-swatch-todo"></span>Upcoming</span>' +
                '<span class="pm-leg-item"><span class="pm-swatch pm-swatch-fail"></span>Failed</span>';
        } else {
            var camSwatchClass = isUncertain ? "pm-swatch pm-swatch-cam is-uncertain" : "pm-swatch pm-swatch-cam";
            legend.innerHTML =
                '<span class="pm-leg-item"><span class="' + camSwatchClass + '"></span>Camera view' +
                (isUncertain ? ' <span class="pm-leg-uncertain" title="' + UNCERTAIN_HINT +
                    '">(position unconfirmed · run Home XY)</span>' : "") + '</span>' +
                '<span class="pm-leg-item"><span class="pm-swatch pm-swatch-center"></span>Well center</span>' +
                '<span class="pm-leg-item"><span class="pm-dot pm-dot-origin"></span>Origin (0,0)</span>' +
                '<span class="pm-leg-item pm-leg-hint">Hover: camera field · Click: fill XY</span>';
        }
        legend.innerHTML +=
            '<span class="pm-leg-item"><span class="pm-swatch pm-swatch-edge"></span>Well edge in photo</span>' +
            '<span class="pm-leg-item"><span class="pm-swatch" style="background:#163d82"></span>Outside scan range</span>';
    }

    function render() {
        var container = document.getElementById("plate-map-container");
        var tooltip = document.getElementById("plate-map-tooltip");
        if (!container || !navState || !navState.soft_limits) return;

        var displayTiles = scanRunning && scanProgress && scanProgress.well
            ? flatTiles.filter(function (tile) { return tile.well === scanProgress.well; }) : flatTiles;
        var travel = navState.soft_limits;
        var lims = Object.assign({}, travel);
        var geom = navState.geometry || { well_radius_steps: 1665 };
        var fovWidth = geom.fov_width || 220, fovHeight = geom.fov_height || 210;
        var bookmarks = navState.bookmarks || {};
        var cam = navState.current_position || { x: 0, y: 0 };
        var isUncertain = !!navState.position_uncertain;

        // A well spans more X steps than Y steps. Stretch Y by that ratio so
        // the surveyed wells are drawn as circles.
        var spanW = 0, spanH = 0;
        Object.keys(navState.well_radii || {}).forEach(function (name) {
            var extents = navState.well_radii[name];
            // A left half widened by a rim sighting does not change the scale.
            spanW += 2 * extents[1];
            spanH += extents[2] + extents[3];
        });
        var yRatio = spanW > 0 && spanH > 0 ? spanW / spanH : 1;
        // At a travel limit the photo still reaches half a frame further out.
        var seen = {
            min_x: travel.min_x - fovWidth / 2, max_x: travel.max_x + fovWidth / 2,
            min_y: travel.min_y - fovHeight / 2, max_y: travel.max_y + fovHeight / 2
        };
        Object.keys(bookmarks).forEach(function (name) {
            var center = bookmarks[name], bounds = navState.well_radii[name];
            lims.min_x = Math.min(lims.min_x, center[0] - bounds[1] - 150);
            lims.max_x = Math.max(lims.max_x, center[0] + bounds[1] + 150);
            lims.min_y = Math.min(lims.min_y, center[1] - bounds[2] - 150);
            lims.max_y = Math.max(lims.max_y, center[1] + bounds[3] + 350);
        });
        var spanX = Math.max(1, lims.max_x - lims.min_x);
        var spanY = Math.max(1, lims.max_y - lims.min_y);
        var plotW = VIEW_W - PAD.left - PAD.right;
        var plotH = Math.max(180, Math.min(460, Math.round(plotW * (spanY * yRatio / spanX))));
        var viewH = plotH + PAD.top + PAD.bottom;
        var scale = Math.min(plotW / spanX, plotH / (spanY * yRatio));
        var drawW = spanX * scale;
        var drawH = spanY * scale * yRatio;
        var ox = PAD.left + (plotW - drawW) / 2;
        var oy = PAD.top + (plotH - drawH) / 2;

        function toSvgX(x) { return ox + (x - lims.min_x) * scale; }
        function toSvgY(y) { return oy + (lims.max_y - y) * scale * yRatio; }

        container.innerHTML = "";
        if (tooltip) tooltip.hidden = true;

        var svg = svgEl("svg", {
            viewBox: "0 0 " + VIEW_W + " " + viewH,
            class: "plate-map-svg",
            role: "img",
            "aria-label": "6-well plate camera position map",
        });

        var defs = svgEl("defs");
        var clip = svgEl("clipPath", { id: "plate-soft-limit-clip" });
        clip.appendChild(svgEl("rect", { x: ox, y: oy, width: drawW, height: drawH }));
        defs.appendChild(clip);
        svg.appendChild(defs);

        // Soft-limit interior plot box
        svg.appendChild(svgEl("rect", {
            x: ox,
            y: oy,
            width: drawW,
            height: drawH,
            class: "pm-plot-bg",
        }));

        // Coordinate gridlines & axis ticks (always visible)
        var gridG = svgEl("g", { "pointer-events": "none" });
        var stepX = chooseGridStep(spanX);
        var startGx = Math.ceil(Math.max(0, lims.min_x) / stepX) * stepX;
        for (var gx = startGx; gx <= lims.max_x; gx += stepX) {
            var sx = toSvgX(gx);
            gridG.appendChild(svgEl("line", {
                x1: sx, y1: oy, x2: sx, y2: oy + drawH,
                class: gx === 0 ? "pm-grid-axis" : "pm-grid-line",
            }));
            if (gx % (stepX * 2) === 0 || gx === 0) {
                gridG.appendChild(svgEl("text", {
                    x: sx, y: oy + drawH + 13,
                    "text-anchor": "middle",
                    class: "pm-axis-tick",
                }, String(gx)));
            }
        }

        var stepY = chooseGridStep(spanY);
        var startGy = Math.ceil(Math.max(0, lims.min_y) / stepY) * stepY;
        for (var gy = startGy; gy <= lims.max_y; gy += stepY) {
            var sy = toSvgY(gy);
            gridG.appendChild(svgEl("line", {
                x1: ox, y1: sy, x2: ox + drawW, y2: sy,
                class: gy === 0 ? "pm-grid-axis" : "pm-grid-line",
            }));
            if (gy % (stepY * 2) === 0 || gy === 0) {
                gridG.appendChild(svgEl("text", {
                    x: ox - 5, y: sy + 3.5,
                    "text-anchor": "end",
                    class: "pm-axis-tick",
                }, fmtSigned(gy)));
            }
        }
        svg.appendChild(gridG);

        // Bottom axis label
        svg.appendChild(svgEl("text", {
            x: ox + drawW / 2,
            y: viewH - 3,
            "text-anchor": "middle",
            "pointer-events": "none",
            class: "pm-axis-label",
        }, "Stage X (steps) · Scan range X[" + travel.min_x + ", " + travel.max_x + "] Y[" + travel.min_y + ", " + travel.max_y + "]"));

        // Clipped plate layer (strictly within soft limits)
        var clipped = svgEl("g", { "clip-path": "url(#plate-soft-limit-clip)" });


        var wellBorders = svgEl("g", {"pointer-events": "none"});
        var tileLayers = {};
        var edgeLayers = {};
        var shapes = {};
        // Photo area beyond a well's rim is hatched: the camera shows the well edge there.
        var hatch = svgEl("pattern", {
            id: "pm-edge-hatch", patternUnits: "userSpaceOnUse",
            width: 2.4, height: 2.4, patternTransform: "rotate(45)"
        });
        hatch.appendChild(svgEl("rect", { width: 2.4, height: 2.4, fill: "#eef1f3" }));
        hatch.appendChild(svgEl("line", { x1: 0, y1: 0, x2: 0, y2: 2.4, stroke: "#90a4ae", "stroke-width": 0.8 }));
        defs.appendChild(hatch);
        var edgeG = svgEl("g");

        // Lowest planned row of each well: below its photos nothing is scanned.
        var lowestRow = {};
        var lastColumn = {};
        var rowsOf = {};
        flatTiles.forEach(function (tile) {
            if (!(tile.well in lowestRow) || tile.y < lowestRow[tile.well]) lowestRow[tile.well] = tile.y;
            if (!(tile.well in lastColumn) || tile.x > lastColumn[tile.well]) lastColumn[tile.well] = tile.x;
            // Rows are looked up per column: a well's rows may be slightly tilted.
            var column = tile.well + "|" + tile.x;
            (rowsOf[column] = rowsOf[column] || {})[tile.y] = true;
        });
        // A row moved up to the limit-switch margin sits closer than one row
        // step to the row above it; its cells stop where that row's cells begin.
        function cellTop(tile, rowStep) {
            var top = tile.y + rowStep / 2;
            Object.keys(rowsOf[tile.well + "|" + tile.x] || {}).forEach(function (y) {
                y = Number(y);
                if (y > tile.y && y - rowStep / 2 < top) top = y - rowStep / 2;
            });
            return top;
        }

        Object.keys(bookmarks).forEach(function (name) {
            var coords = bookmarks[name];
            if (!Array.isArray(coords) || coords.length < 2) return;
            var shape = wellShape(name, coords);
            // The light area ends where the lowest row's photos end, so wells
            // show the same margin between their last row and the dark area.
            // The dark area never rises above the travel limit.
            var seenMinY = name in lowestRow
                ? Math.max(seen.min_y, Math.min(travel.min_y, lowestRow[name] - fovHeight / 2)) : seen.min_y;
            // Same on the right: no blank strip between the last column of
            // tiles and the dark area, which stays outside the travel limit.
            var seenMaxX = name in lastColumn
                ? Math.min(seen.max_x, Math.max(travel.max_x, lastColumn[name] + fovWidth / 2)) : seen.max_x;
            shapes[name] = shape;
            var d = shape.outline(144).map(function (p, i) {
                return (i ? "L" : "M") + toSvgX(p[0]).toFixed(2) + " " + toSvgY(p[1]).toFixed(2);
            }).join(" ") + " Z";
            var wellClipId = "pm-well-" + name;
            var wellClip = svgEl("clipPath", { id: wellClipId });
            wellClip.appendChild(svgEl("path", { d: d }));
            defs.appendChild(wellClip);
            // Everything in the plot except this well.
            var rimClipId = "pm-rim-" + name;
            var rimClip = svgEl("clipPath", { id: rimClipId });
            rimClip.appendChild(svgEl("path", {
                d: "M" + ox + " " + oy + " h" + drawW + " v" + drawH + " h" + (-drawW) + " Z " + d,
                "clip-rule": "evenodd"
            }));
            defs.appendChild(rimClip);
            clipped.appendChild(svgEl("path", { d: d, fill: "#163d82", "pointer-events": "none" }));
            // Light area: the part of the well that photos taken inside the travel range can show.
            clipped.appendChild(svgEl("rect", {
                x: toSvgX(seen.min_x), y: toSvgY(seen.max_y),
                width: toSvgX(seenMaxX) - toSvgX(seen.min_x), height: toSvgY(seenMinY) - toSvgY(seen.max_y),
                fill: "#f4f8fd", "clip-path": "url(#" + wellClipId + ")",
                "pointer-events": "none"
            }));
            wellBorders.appendChild(svgEl("path", { d: d, fill: "none", stroke: "#5796dd", "stroke-width": 1.3 }));
            tileLayers[name] = svgEl("g", {"clip-path": "url(#" + wellClipId + ")"});
            edgeLayers[name] = svgEl("g", {"clip-path": "url(#" + rimClipId + ")"});
            edgeG.appendChild(edgeLayers[name]);
        });

        // Build lookup sets for live scan progress
        var completedSet = {};
        var failedSet = {};
        var activeIdx = null;
        var lastTraveledIdx = -1;
        var phase = null;

        if (scanRunning && scanProgress) {
            phase = scanProgress.phase || null;
            if (typeof scanProgress.current_tile_index === "number") {
                activeIdx = scanProgress.current_tile_index;
                lastTraveledIdx = Math.max(lastTraveledIdx, activeIdx);
            }
            (scanProgress.completed_indices || []).forEach(function (idx) {
                completedSet[idx] = true;
                if (idx > lastTraveledIdx) lastTraveledIdx = idx;
            });
            (scanProgress.failed_indices || []).forEach(function (idx) {
                failedSet[idx] = true;
                if (idx > lastTraveledIdx) lastTraveledIdx = idx;
            });
        }

        // Build set of well center coordinates so center tiles can be highlighted
        var centerKeys = {};
        Object.keys(bookmarks).forEach(function (name) {
            var coords = bookmarks[name];
            if (Array.isArray(coords) && coords.length >= 2) {
                // A well's rows need not pass through its center: mark the
                // tile of that well that is closest to it.
                var nearest = null, nearestD = Infinity;
                flatTiles.forEach(function (tile) {
                    if (tile.well !== name) return;
                    var d = Math.abs(tile.x - coords[0]) + Math.abs(tile.y - coords[1]);
                    if (d < nearestD) { nearestD = d; nearest = tile; }
                });
                if (nearest && nearestD < 200) centerKeys[nearest.x + "," + nearest.y] = true;
                else centerKeys[coords[0] + "," + coords[1]] = true;
            }
        });

        // Inside a well every tile is drawn as its stitched cell. Where a photo
        // reaches past the rim, the part beyond it is drawn too, hatched, so a
        // rim tile shows how much of its photo is well and how much is edge.
        var tileClip = svgEl("clipPath", { id: "pm-travel-tiles" });
        tileClip.appendChild(svgEl("rect", {
            x: toSvgX(seen.min_x), y: toSvgY(seen.max_y),
            width: (seen.max_x - seen.min_x) * scale,
            height: (seen.max_y - seen.min_y) * scale * yRatio
        }));
        defs.appendChild(tileClip);
        var tilesG = svgEl("g", { "clip-path": "url(#pm-travel-tiles)" });
        Object.values(tileLayers).forEach(function (layer) { tilesG.appendChild(layer); });
        var dotsG = svgEl("g", { "pointer-events": "none" });
        var frameW = fovWidth * scale, frameH = fovHeight * scale * yRatio;

        displayTiles.forEach(function (tile, idx) {
            var rowStep = navState.well_row_steps && navState.well_row_steps[tile.well];
            var layer = tileLayers[tile.well] || tilesG;
            var shape = shapes[tile.well];
            var colStep = navState.well_col_steps && navState.well_col_steps[tile.well];
            var tileW = (colStep || geom.step_x || 187) * scale;
            var tileH = (rowStep || geom.step_y || 178) * scale * yRatio;
            var isCenter = !!centerKeys[tile.x + "," + tile.y];
            var tileClass = "pm-tile";
            var dotClass = "pm-tile-dot";

            if (scanRunning) {
                tileClass += " is-locked";
                if (idx === activeIdx) {
                    tileClass += " is-active";
                    dotClass += " is-active";
                } else if (failedSet[idx]) {
                    tileClass += " is-failed";
                    dotClass += " is-failed";
                } else if (completedSet[idx]) {
                    tileClass += " is-done";
                    dotClass += " is-done";
                } else {
                    tileClass += " is-upcoming";
                    dotClass += " is-upcoming";
                }
            } else if (isCenter) {
                tileClass += " is-center";
                dotClass += " is-center";
            }

            var tx = toSvgX(tile.x);
            var ty = toSvgY(tile.y);
            var stepY = rowStep || geom.step_y || 178;
            var cellY = toSvgY(cellTop(tile, stepY));
            layer.appendChild(svgEl("rect", {
                x: tx - tileW / 2,
                y: cellY,
                width: tileW,
                height: ty + tileH / 2 - cellY,
                class: tileClass,
                "data-idx": String(idx),
            }));
            if (shape && !shape.containsFrame(tile.x, tile.y, fovWidth, fovHeight)) {
                edgeLayers[tile.well].appendChild(svgEl("rect", {
                    x: tx - frameW / 2,
                    y: ty - frameH / 2,
                    width: frameW,
                    height: frameH,
                    class: tileClass + " pm-tile-edge",
                    style: "fill:url(#pm-edge-hatch)",
                    "data-idx": String(idx),
                }));
            }
            dotsG.appendChild(svgEl("circle", {
                cx: tx,
                cy: ty,
                r: (!scanRunning && isCenter) ? "1.8" : "1.4",
                class: dotClass,
            }));
        });
        clipped.appendChild(edgeG);
        clipped.appendChild(tilesG);
        clipped.appendChild(dotsG);


        // Snake path overlay (ONLY during scanning)
        if (scanRunning && displayTiles.length > 0) {
            var start = (scanProgress && scanProgress.start_position) || {x: 0, y: 0};
            var plannedPts = [[start.x, start.y]];
            displayTiles.forEach(function (t) { plannedPts.push([t.x, t.y]); });
            plannedPts.push([0, 0]);
            var plannedStr = plannedPts.map(function (p) {
                return toSvgX(p[0]).toFixed(1) + "," + toSvgY(p[1]).toFixed(1);
            }).join(" ");

            clipped.appendChild(svgEl("polyline", {
                points: plannedStr,
                fill: "none",
                "pointer-events": "none",
                class: "pm-path-planned",
            }));

            if (lastTraveledIdx >= 0) {
                var traveledPts = [[start.x, start.y]];
                for (var i = 0; i <= lastTraveledIdx && i < displayTiles.length; i++) {
                    traveledPts.push([displayTiles[i].x, displayTiles[i].y]);
                }
                if (phase === "returning_to_zero") {
                    traveledPts.push([0, 0]);
                }
                var traveledStr = traveledPts.map(function (p) {
                    return toSvgX(p[0]).toFixed(1) + "," + toSvgY(p[1]).toFixed(1);
                }).join(" ");

                clipped.appendChild(svgEl("polyline", {
                    points: traveledStr,
                    fill: "none",
                    "pointer-events": "none",
                    class: "pm-path-traveled",
                }));
            }
        }

        clipped.appendChild(wellBorders);
        svg.appendChild(clipped);
        svg.appendChild(svgEl("rect", {
            x: toSvgX(travel.min_x), y: toSvgY(travel.max_y),
            width: toSvgX(travel.max_x) - toSvgX(travel.min_x), height: toSvgY(travel.min_y) - toSvgY(travel.max_y),
            fill: "none", stroke: "#c33939", "stroke-width": 1.4,
            "stroke-dasharray": "6 4", "pointer-events": "none"
        }));

        // Well labels (positioned cleanly above each well so they never cover center tiles)
        Object.keys(bookmarks).forEach(function (name) {
            var coords = bookmarks[name];
            if (!Array.isArray(coords) || coords.length < 2) return;
            var labelText = WELL_SHORT_LABELS[name] || name;
            var lx = Math.max(lims.min_x + 380, Math.min(lims.max_x - 380, coords[0]));
            var ly = Math.max(lims.min_y + 320, Math.min(lims.max_y - 220, coords[1] + navState.well_radii[name][3] + 90));
            svg.appendChild(svgEl("text", {
                x: toSvgX(lx),
                y: toSvgY(ly),
                "text-anchor": "middle",
                "pointer-events": "none",
                class: "pm-well-label",
            }, labelText));
        });

        // Origin (0, 0) landmark ring (if within soft limits)
        if (0 >= lims.min_x && 0 <= lims.max_x && 0 >= lims.min_y && 0 <= lims.max_y) {
            svg.appendChild(svgEl("circle", {
                cx: toSvgX(0),
                cy: toSvgY(0),
                r: "5",
                "pointer-events": "none",
                class: "pm-origin-ring",
            }));
        }

        // Target preview pin (idle only)
        if (!scanRunning && gotoTarget) {
            var gxClamped = Math.max(lims.min_x, Math.min(lims.max_x, gotoTarget.x));
            var gyClamped = Math.max(lims.min_y, Math.min(lims.max_y, gotoTarget.y));
            var ptx = toSvgX(gxClamped);
            var pty = toSvgY(gyClamped);
            var pinG = svgEl("g", { "pointer-events": "none", class: "pm-goto-pin" });
            pinG.appendChild(svgEl("line", { x1: ptx - 6, y1: pty, x2: ptx + 6, y2: pty }));
            pinG.appendChild(svgEl("line", { x1: ptx, y1: pty - 6, x2: ptx, y2: pty + 6 }));
            pinG.appendChild(svgEl("circle", { cx: ptx, cy: pty, r: "4" }));
            svg.appendChild(pinG);
        }

        // Live camera position marker
        var camX = Math.max(lims.min_x, Math.min(lims.max_x, cam.x));
        var camY = Math.max(lims.min_y, Math.min(lims.max_y, cam.y));
        var cx = toSvgX(camX);
        var cy = toSvgY(camY);
        var camG = svgEl("g", {
            "pointer-events": "none",
            class: isUncertain ? "pm-cam-marker is-uncertain" : "pm-cam-marker",
        });
        // The marker is the photo's real footprint, with a small dot at its center.
        var camFrame = { x: cx - frameW / 2, y: cy - frameH / 2, width: frameW, height: frameH };
        var pulseEl = svgEl("rect", Object.assign({ class: "pm-cam-pulse" }, camFrame));
        var viewEl = svgEl("rect", Object.assign({ class: "pm-cam-view" }, camFrame));
        var dotEl = svgEl("circle", { cx: cx, cy: cy, r: "1.3", class: "pm-cam-dot" });
        var warnEl = null;
        camG.appendChild(pulseEl);
        camG.appendChild(viewEl);
        camG.appendChild(dotEl);
        // An unconfirmed position only changes the marker's color and outline;
        // the reason is spelled out in the legend and the readout, off the map.
        svg.appendChild(camG);

        liveSvgRefs = {
            planKey: computePlanKey(navState),
            isUncertain: isUncertain,
            lims: lims,
            ox: ox,
            oy: oy,
            drawW: drawW,
            toSvgX: toSvgX,
            toSvgY: toSvgY,
            frameW: frameW,
            frameH: frameH,
            pulseEl: pulseEl,
            viewEl: viewEl,
            dotEl: dotEl,
            warnEl: warnEl,
        };

        // Hover always shows the uncropped camera frame.
        var frame = svgEl("rect", {
            width: fovWidth * scale, height: fovHeight * scale * yRatio,
            fill: "none", stroke: "#a53570", "stroke-width": 1.7,
            visibility: "hidden", "pointer-events": "none"
        });
        svg.appendChild(frame);
        // Tile-only hover & idle click-to-fill interaction
        var hoveredTile = null;
        function clearHover() {
            frame.setAttribute("visibility", "hidden");
            if (hoveredTile) {
                hoveredTile.classList.remove("is-hovered");
                hoveredTile = null;
            }
            if (tooltip) tooltip.hidden = true;
        }

        svg.addEventListener("mousemove", function (e) {
            var target = e.target;
            if (!target || !target.classList || !target.classList.contains("pm-tile")) {
                clearHover();
                return;
            }
            if (hoveredTile && hoveredTile !== target) {
                hoveredTile.classList.remove("is-hovered");
            }
            hoveredTile = target;
            hoveredTile.classList.add("is-hovered");

            var idx = parseInt(target.getAttribute("data-idx"), 10);
            var tile = displayTiles[idx];
            if (!tile) return;

            frame.setAttribute("x", toSvgX(tile.x - fovWidth / 2));
            frame.setAttribute("y", toSvgY(tile.y + fovHeight / 2));
            frame.setAttribute("visibility", "visible");
            if (!tooltip) return;
            var isCenterTile = !!centerKeys[tile.x + "," + tile.y];
            var text = tile.well + (isCenterTile ? " (center)" : "") +
                " · (" + fmtSigned(tile.x) + ", " + fmtSigned(tile.y) + ")";
            if (scanRunning) {
                text += " · #" + (idx + 1) + "/" + displayTiles.length;
            }
            var live = navState.current_position;
            var tileShape = shapes[tile.well];
            var edge = tileShape ? Math.round(100 * tileShape.edgeShare(tile.x, tile.y, fovWidth, fovHeight)) : 0;
            tooltip.textContent = "Tile " + text + (live ? " · Camera (" + live.x + ", " + live.y + ")" : "") +
                " · photo " + fovWidth + " × " + fovHeight + " steps" +
                (edge > 0 ? " · well edge ≈ " + edge + "% of photo" : "");
            tooltip.hidden = false;

            var wrapRect = container.getBoundingClientRect();
            var relX = e.clientX - wrapRect.left;
            var relY = e.clientY - wrapRect.top;
            var left = Math.min(wrapRect.width - tooltip.offsetWidth - 6, Math.max(6, relX + 12));
            var top = Math.max(4, relY - 26);
            tooltip.style.left = left + "px";
            tooltip.style.top = top + "px";
        });

        svg.addEventListener("mouseleave", clearHover);

        svg.addEventListener("click", function (e) {
            if (scanRunning) return;
            var target = e.target;
            if (!target || !target.classList || !target.classList.contains("pm-tile")) return;
            var idx = parseInt(target.getAttribute("data-idx"), 10);
            var tile = displayTiles[idx];
            if (!tile) return;

            gotoTarget = { x: tile.x, y: tile.y };
            var xInput = document.getElementById("nav-goto-x");
            var yInput = document.getElementById("nav-goto-y");
            if (xInput) xInput.value = tile.x;
            if (yInput) yInput.value = tile.y;
            var setXInput = document.getElementById("nav-set-x");
            var setYInput = document.getElementById("nav-set-y");
            if (setXInput) setXInput.value = tile.x;
            if (setYInput) setYInput.value = tile.y;
            render();
        });

        container.appendChild(svg);
        renderLegend(cam, isUncertain);
    }

    function updateCameraMarkerInPlace(cam, isUncertain) {
        if (!liveSvgRefs || !cam) return false;
        var lims = liveSvgRefs.lims;
        var camX = Math.max(lims.min_x, Math.min(lims.max_x, cam.x));
        var camY = Math.max(lims.min_y, Math.min(lims.max_y, cam.y));
        var cx = liveSvgRefs.toSvgX(camX);
        var cy = liveSvgRefs.toSvgY(camY);

        [liveSvgRefs.pulseEl, liveSvgRefs.viewEl].forEach(function (el) {
            el.setAttribute("x", cx - liveSvgRefs.frameW / 2);
            el.setAttribute("y", cy - liveSvgRefs.frameH / 2);
        });
        liveSvgRefs.dotEl.setAttribute("cx", cx);
        liveSvgRefs.dotEl.setAttribute("cy", cy);
        if (liveSvgRefs.warnEl) {
            var warnAnchor = cx > liveSvgRefs.ox + liveSvgRefs.drawW - 80 ? "end" : "start";
            var warnDx = warnAnchor === "end" ? -10 : 10;
            liveSvgRefs.warnEl.setAttribute("x", cx + warnDx);
            liveSvgRefs.warnEl.setAttribute("y", Math.max(liveSvgRefs.oy + 12, cy - 8));
            liveSvgRefs.warnEl.setAttribute("text-anchor", warnAnchor);
        }

        var readout = document.getElementById("plate-map-cam-readout");
        if (readout) {
            showCamReadout(readout, cam, isUncertain);
        }
        return true;
    }

    window.PlateMap = {
        updateNavState: function (state) {
            if (!state) return;
            navState = state;
            var nextKey = computePlanKey(state);
            var isUncertain = !!state.position_uncertain;
            if (nextKey && nextKey !== planCacheKey) {
                fetchScanPlan(nextKey);
            }
            if (
                liveSvgRefs &&
                liveSvgRefs.planKey === nextKey &&
                liveSvgRefs.isUncertain === isUncertain &&
                updateCameraMarkerInPlace(state.current_position || { x: 0, y: 0 }, isUncertain)
            ) {
                return;
            }
            render();
        },
        updateScanStatus: function (msg) {
            if (!msg) return;
            scanRunning = !!msg.running;
            scanProgress = msg.scan_progress || null;
            if (scanRunning && navState && !flatTiles.length) {
                var key = computePlanKey(navState);
                if (key) fetchScanPlan(key);
            }
            render();
        },
        setGotoTarget: function (x, y) {
            if (Number.isFinite(x) && Number.isFinite(y)) {
                gotoTarget = { x: Math.round(x), y: Math.round(y) };
            } else {
                gotoTarget = null;
            }
            render();
        },
    };
})();
