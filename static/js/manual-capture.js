// =========================
// MANUAL PICTURE CAPTURE & RECENT 24 FILMSTRIP
// =========================
(function() {
    var RECENT_LIMIT = 24;
    var revision = 0;
    var manualCaptures = [];   // newest first, capped at 24
    var activeIndex = -1;

    function formatSize(bytes) {
        if (bytes < 1024 * 1024) return Math.max(1, Math.round(bytes / 1024)) + " KB";
        return (bytes / (1024 * 1024)).toFixed(1) + " MB";
    }

    function formatPosition(pos) {
        if (!pos || typeof pos.x !== "number") return "";
        function signed(v) { return (v >= 0 ? "+" : "") + v; }
        return "Stage (" + signed(pos.x) + ", " + signed(pos.y) + ", " + signed(pos.z) + ")";
    }

    function setStatus(text, isError) {
        $("#manual-capture-status")
            .toggleClass("error", !!isError)
            .text(text || "");
    }

    function renderGrid() {
        var grid = $("#manual-capture-grid").empty();
        var count = manualCaptures.length;

        $("#manual-capture-count").text(
            count === 0 ? "" : "Recent " + count + " photo" + (count === 1 ? "" : "s")
        );
        $("#manual-capture-empty").prop("hidden", count > 0);

        manualCaptures.forEach(function(item, index) {
            var card = $("<button type='button' class='manual-thumb-card'>")
                .toggleClass("active", index === activeIndex)
                .attr("title", item.label ? item.label + " — " + item.time_display : item.time_display)
                .data("index", index);

            $("<img loading='lazy'>")
                .attr("src", item.thumb_url || (item.url + "?thumb=1"))
                .attr("alt", item.label || item.name)
                .appendTo(card);

            var shortTime = (item.time_display || "").split(" ").pop() || item.name;
            var metaText = shortTime + (item.label ? " · " + item.label : "");
            $("<div class='manual-thumb-meta'>").text(metaText).appendTo(card);

            card.appendTo(grid);
        });
    }

    function showCapture(index) {
        if (manualCaptures.length === 0) {
            activeIndex = -1;
            $("#manual-capture-viewer").prop("hidden", true);
            renderGrid();
            return;
        }

        if (index < 0) index = 0;
        if (index >= manualCaptures.length) index = manualCaptures.length - 1;
        activeIndex = index;

        var item = manualCaptures[activeIndex];
        var parts = [
            "#" + (activeIndex + 1) + "/" + manualCaptures.length,
            item.time_display || item.timestamp || item.name
        ];
        if (item.label) parts.push(item.label);
        var posText = formatPosition(item.position);
        if (posText) parts.push(posText);
        if (item.bytes) parts.push(formatSize(item.bytes));

        // Only logged-in users may fetch the full-size image
        $("#manual-preview-img").attr("src", window.xyzLoggedIn ? item.url : (item.thumb_url || item.url + "?thumb=1"));
        $("#manual-capture-caption").text(parts.join(" · "));
        $("#manual-download-link")
            .attr("href", item.url + "?download=1")
            .attr("download", item.name);
        $("#manual-prev-btn").prop("disabled", activeIndex <= 0);
        $("#manual-next-btn").prop("disabled", activeIndex >= manualCaptures.length - 1);
        $("#manual-capture-viewer").prop("hidden", false);

        renderGrid();
    }

    function upsertCapture(capture, selectNew) {
        if (!capture || !capture.name) return;
        var existing = manualCaptures.findIndex(function(c){return c.name === capture.name;});
        if (existing >= 0) {
            if (selectNew) showCapture(existing);
            return;
        }
        manualCaptures.unshift(capture);
        if (manualCaptures.length > RECENT_LIMIT) {
            manualCaptures.length = RECENT_LIMIT;
        }
        showCapture(selectNew ? 0 : activeIndex + 1);
    }

    function loadManualCaptures() {
        var id = ++revision;
        $.getJSON("/manual_captures", { limit: RECENT_LIMIT }).done(function(res){
            if (id !== revision) return;
            manualCaptures = Array.isArray(res.captures) ? res.captures.slice(0, RECENT_LIMIT) : [];
            showCapture(0);
        }).fail(function(){
            if (id === revision) setStatus("Could not load recent photos. Click Refresh to retry.", true);
        });
    }

    $("#btn-manual-capture").on("click", function() {
        var btn = $(this);
        var label = ($("#manual-capture-label").val() || "").trim();
        btn.prop("disabled", true);
        setStatus("Capturing...", false);

        fetch("/manual_capture", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ label: label })
        }).then(function(response) {
            return response.json().catch(function() { return {}; }).then(function(body) {
                if (!response.ok) {
                    throw new Error(body.error || "Capture failed.");
                }
                return body;
            });
        }).then(function(body) {
            if (body && body.capture) {
                upsertCapture(body.capture, true);
                setStatus("Saved " + body.capture.name + " · " + body.capture.backup, false);
            } else {
                loadManualCaptures();
                setStatus("Photo saved.", false);
            }
        }).catch(function(err) {
            setStatus(err.message || "Capture failed.", true);
        }).then(function() {
            btn.prop("disabled", false);
        });
    });

    $("#manual-capture-label").on("keydown", function(event) {
        if (event.key === "Enter") {
            event.preventDefault();
            $("#btn-manual-capture").click();
        }
    });

    $("#btn-manual-refresh").on("click", function() {
        loadManualCaptures();
    });

    $("#manual-prev-btn").on("click", function() {
        showCapture(activeIndex - 1);
    });

    $("#manual-next-btn").on("click", function() {
        showCapture(activeIndex + 1);
    });

    $(document).on("click", ".manual-thumb-card", function() {
        showCapture($(this).data("index"));
    });

    if (window.socket) {
        window.socket.on("manual_capture_taken", function(msg) {
            if (msg && msg.capture) {
                upsertCapture(msg.capture, false);
            }
        });
    }

    var _manualLoaded = false;
    window.ManualCaptureTab = {
        onOpen: function() {
            if (!_manualLoaded) {
                _manualLoaded = true;
                loadManualCaptures();
            }
        }
    };
})();
