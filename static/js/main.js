// =========================
// PAGE LOAD HYDRATION & POLLING
// =========================
window.addEventListener('load', function() {
    $.getJSON({ type: "GET", url: '/get_system_parameters_from_html' });
    $.getJSON('/nav/state', function(state) { updateNavUI(state); });
    $.getJSON('/recent_logs', function(res) {
        if (res && res.logs) {
            $("#action-log").empty();
            res.logs.forEach(function(item) { appendLogRow(item, false); });
        }
    });
    $.getJSON('/scan_status', renderScanStatus);
    $.getJSON('/hardware_status', function(data) {
        updateHardwareBanner(data.disconnected);
        updateCameraWatchdog(data.camera);
    });

    // Poll hardware & camera watchdog every 5s to detect stalled feeds and auto-reconnect
    setInterval(function() {
        if (document.hidden) return;
        $.getJSON('/hardware_status', function(data) {
            updateHardwareBanner(data.disconnected);
            updateCameraWatchdog(data.camera);
        }).fail(function() {
            markCameraStreamStalled('\u26a0 Server connection lost \u2014 reconnecting...');
        });
    }, 5000);

    // Bottom tab bar toggle (click active tab again to collapse)
    var activeBottomTab = null;
    document.querySelectorAll(".bottom-tab-btn").forEach(function(btn) {
        btn.addEventListener("click", function() {
            var target = btn.dataset.tab;
            activeBottomTab = (activeBottomTab === target) ? null : target;
            document.querySelectorAll(".bottom-tab-btn").forEach(function(b) {
                b.setAttribute("aria-selected", String(b.dataset.tab === activeBottomTab));
            });
            document.querySelectorAll(".bottom-tab-panel").forEach(function(p) {
                p.hidden = (p.dataset.panel !== activeBottomTab);
            });
            // The time plot script is only loaded for logged-in users
            if (activeBottomTab === "beads") { if (window.BeadPlot) window.BeadPlot(); }
            else if (window.closeBeadPlot) window.closeBeadPlot();
            if (activeBottomTab === "capture") {
                if (window.ManualCaptureTab) window.ManualCaptureTab.onOpen();
                if (window.ImageBrowserTab) window.ImageBrowserTab.onOpen();
            }
            if (window.StorageTab) {
                if (activeBottomTab === "storage") window.StorageTab.onOpen();
                else window.StorageTab.onClose();
            }
            if (activeBottomTab === "explorer" && window.ExplorerTab) {
                window.ExplorerTab.onOpen();
            }
        });
    });

    // Poll scan status every 30s in case socket misses an update
    setInterval(function() {
        if (document.hidden) return;
        $.getJSON('/scan_status', renderScanStatus);
    }, 30000);
});
