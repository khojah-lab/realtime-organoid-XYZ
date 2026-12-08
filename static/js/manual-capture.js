// =========================
// MANUAL PICTURE CAPTURE & RECENT GALLERY
// =========================
(function() {
    var day = "latest", revision = 0, chosen = new Set();
    function drive() { return window.xyzLoggedIn && $("#mc-drive").prop("checked") ? 1 : 0; }
    function updateCount() {
        $("#mc-backup").prop("disabled", !chosen.size);
        $("#mc-zip").prop("disabled", !chosen.size).text("Download selected (" + chosen.size + ")");
    }
    var manualCaptures = [];   // newest first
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
        var times = $("#mc-times").empty();
        updateCount();
        var count = manualCaptures.length;

        $("#manual-capture-count").text(
            count === 0 ? "" : count + " photo" + (count === 1 ? "" : "s")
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
            var metaText = shortTime + (item.source === "Drive" ? " · Drive" : "") + (item.label ? " · " + item.label : "");
            $("<div class='manual-thumb-meta'>").text(metaText).appendTo(card);

            var wrap = $("<div>").css("position","relative").appendTo(grid);
            card.css("width","100%").appendTo(wrap);
            $("<button type='button'>").text(shortTime).attr("title",item.source || "Local")
                .css(index === activeIndex ? {background:"#287b39",color:"white"} : {})
                .on("click",function(){showCapture(index);}).appendTo(times);
            if (window.xyzLoggedIn) {
                $("<input type='checkbox'>").attr("aria-label","Select " + item.name)
                    .css({position:"absolute",top:4,left:4,width:18,height:18})
                    .prop("checked",chosen.has(item.name)).on("change",function(){
                        if (this.checked) chosen.add(item.name); else chosen.delete(item.name);
                        updateCount();
                    }).appendTo(wrap);
            }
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
        if (item.backup) parts.push(item.backup);
        if (item.label) parts.push(item.label);
        var posText = formatPosition(item.position);
        if (posText) parts.push(posText);
        if (item.bytes) parts.push(formatSize(item.bytes));

        // Only logged-in users may fetch the full-size image
        $("#manual-preview-img").attr("src", window.xyzLoggedIn ? item.url : (item.thumb_url || item.url + "?thumb=1"));
        $("#manual-capture-caption").text(parts.join(" · "));
        $("#manual-download-link")
            .attr("href", item.url + (item.source === "Drive" ? "&" : "?") + "download=1")
            .attr("download", item.name);
        $("#manual-prev-btn").prop("disabled", activeIndex <= 0);
        $("#manual-next-btn").prop("disabled", activeIndex >= manualCaptures.length - 1);
        $("#manual-capture-viewer").prop("hidden", false);

        renderGrid();
    }

    function upsertCapture(capture, selectNew) {
        if (!capture || !capture.name) return;
        var date = capture.time_display.slice(0,10);
        if (date !== day) {
            if (selectNew) loadManualCaptures(true, date);
            return;
        }
        var existing = manualCaptures.findIndex(function(c){return c.name === capture.name;});
        if (existing >= 0) {
            if (selectNew) showCapture(existing);
            return;
        }
        manualCaptures.unshift(capture);
        showCapture(selectNew ? 0 : activeIndex + 1);
    }

    function query(date, cloud) {
        return $.getJSON("/manual_captures", {date:date, drive:cloud});
    }
    function loadManualCaptures(first, date) {
        var id = ++revision;
        day = date || day;
        chosen.clear();
        manualCaptures = [];
        showCapture(-1);
        $("#manual-capture-empty").prop("hidden",true);
        $("#mc-message").text("Loading photos…");
        $("#manual-preview-img").removeAttr("src");
        if (day !== "latest") $("#mc-day").val(day);
        query(day, drive()).done(function(res){
            if (id !== revision) return;
            day = res.date;
            $("#mc-day").val(day);
            $("#mc-message").text(res.warning || "");
            manualCaptures = res.captures;
            showCapture(0);
        }).fail(function(){
            if (id === revision) $("#mc-message").text("Could not load photos. Refresh to retry.");
        });
    }
    function shift(date, n) {
        var d = new Date(date+"T12:00:00Z");
        d.setUTCDate(d.getUTCDate()+n);
        return d.toISOString().slice(0,10);
    }
    $("#mc-back,#mc-forward").on("click",function(){
        var date = $("#mc-day").val();
        if (date) loadManualCaptures(true, shift(date,this.id==="mc-back" ? -1 : 1));
    });
    $("#mc-day").on("change",function(){ if (this.value) loadManualCaptures(true,this.value); });
    $("#mc-latest").on("click",function(){loadManualCaptures(true,"latest");});
    $("#mc-drive").on("change",function(){loadManualCaptures(true);});
    $("#mc-all").on("click",function(){chosen = new Set(manualCaptures.map(function(c){return c.name;})); renderGrid();});
    $("#mc-clear").on("click",function(){chosen.clear(); renderGrid();});

    $("#mc-backup").on("click", async function(){
        const names = Array.from(chosen);
        this.disabled = true;
        try {
            const res = await fetch("/manual_captures/backup", {
                method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({names})
            });
            const data = await res.json();
            if (!res.ok) throw Error(data.error || "Upload queue unavailable");
            setStatus(data.queued + " queued. " + (data.paused ? "Resume Drive in Storage." : "Refresh after upload to verify."), data.paused);
            loadManualCaptures(true);
        } catch(e) { setStatus(e.message, true); }
        finally { updateCount(); }
    });

    async function download(names) {
        if (!names.length || names.length>500) throw Error("Choose 1–500 photos per download.");
        var res = await fetch("/manual_captures/zip", {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({names:names})});
        if (!res.ok) throw Error((await res.json()).error || "Download failed.");
        var link = document.createElement("a");
        link.href = URL.createObjectURL(await res.blob());
        link.download = "manual-"+names[0].slice(7,15)+".zip";
        link.click();
        setTimeout(function(){URL.revokeObjectURL(link.href);},60000);
    }
    $("#mc-zip,#mc-range").on("click",async function(){
        var btn = this, cloud = drive(), names = Array.from(chosen);
        btn.disabled=true;
        try {
            setStatus("Preparing download…",false);
            if (btn.id==="mc-range") {
                var a=$("#mc-from").val(), b=$("#mc-to").val();
                if (!a || !b || a>b) throw Error("Enter a valid start and end time.");
                if (b.slice(0,10)>shift(a.slice(0,10),30)) throw Error("Choose up to 31 days per download.");
                names=[];
                for (var d=a.slice(0,10); d<=b.slice(0,10); d=shift(d,1)) {
                    var result=await query(d,cloud);
                    if (result.warning) throw Error("Drive unavailable. Range download cancelled.");
                    result.captures.forEach(function(c){
                        var t=c.time_display.slice(0,16).replace(" ","T");
                        if (a<=t && t<=b) names.push(c.name);
                    });
                    if (names.length>500) throw Error("Choose a shorter range (500 photos maximum).");
                }
                if (!names.length) throw Error("No photos in this time range.");
            }
            await download(names);
            setStatus("Downloaded "+names.length+" photos.",false);
        } catch(e) { setStatus(e.message || "Download failed.",true); }
        finally {btn.disabled=false;updateCount();}
    });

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
                loadManualCaptures(true);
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
        loadManualCaptures(true);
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
                loadManualCaptures(true);
            }
        }
    };
})();
