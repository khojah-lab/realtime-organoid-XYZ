// =========================
// SCANNER CONTROLS & LANDMARK VERIFY
// =========================

var nextScanIso = null;
var countdownTimer = null;

function showNextScan(iso, label) {
    var due = Date.parse(iso);
    if (!Number.isFinite(due)) iso = null;
    if (iso === nextScanIso) return;
    nextScanIso = iso;
    clearInterval(countdownTimer);
    $("#schedule-next").prop("hidden", !iso);
    if (!iso) return;

    $("#schedule-next-time").attr("datetime", iso).text(label);
    function tick() {
        var left = Math.ceil((due - Date.now()) / 1000);
        if (left <= 0) {
            $("#schedule-remaining").text("(due now)");
            clearInterval(countdownTimer);
            return;
        }
        var h = Math.floor(left / 3600);
        var m = Math.floor(left / 60) % 60;
        $("#schedule-remaining").text("(in " + (h ? h + "h " : "") + m + "m " + left % 60 + "s)");
    }
    countdownTimer = setInterval(tick, 1000);
    tick();
}

var automaticRunActive = false;

function updateAutomaticStop() {
    var enabled = savedSchedule && savedSchedule.enabled;
    $("#schedule-cancel").prop("hidden", !enabled && !automaticRunActive)
        .text(automaticRunActive ? "Stop current scan and cancel schedule" : "Cancel schedule");
}

// Scan status updates
function renderScanStatus(msg) {
    automaticRunActive = msg.running && msg.source === "scheduled";
    updateAutomaticStop();
    $("#schedule-counts").prop("hidden", !(automaticRunActive || savedSchedule?.enabled || msg.scheduled_completed || msg.scheduled_skipped))
        .text("Completed: " + (msg.scheduled_completed || 0) + " · Skipped: " + (msg.scheduled_skipped || 0));
    $('#btn-stop-scan')
        .prop('disabled', !msg.running || !!msg.stopping || automaticRunActive)
        .text(msg.stopping ? "Stopping..." : "■ Stop Scan");
    $("#scan_last").text(msg.last_manual_scan || "No scan recorded");
    $("#scheduled-scan-last").text(msg.last_scheduled_scan || "No scan recorded");
    showNextScan(msg.next_scan_iso, msg.next_scan);
    var progress = msg.stopping ? "Stopping scan..." : msg.current_step || "";
    $("#scan_progress").text(msg.running && !automaticRunActive ? progress : "");

    if (msg.running) $("#scan-verify-banner").hide();
    setScanRunning(!!msg.running);
    var modeLabel = msg.running ? "6-Well Scan" : "";
    $("#scheduled-progress").text(automaticRunActive ? modeLabel + " · " + progress : "");
    $("#scan-mode-status").text(modeLabel && !automaticRunActive ? modeLabel + " · " : "");
    $("#scan_box").toggleClass("scan-running", !!msg.running);
    $("#scannowbtn").prop("disabled", !!msg.running).toggleClass("active-scan", !!msg.running && !automaticRunActive);
    if (window.PlateMap) {
        window.PlateMap.updateScanStatus(msg);
    }
}

socket.on('scan_status', renderScanStatus);

$("#btn-stop-scan").click(function() {
    $.post("/scan/stop").done(function() {
        $.getJSON("/scan_status", renderScanStatus);
    }).fail(function() {
        $("#scan_progress").text("Stop unconfirmed. Please retry.");
    });
});

// Post-scan (0, 0) landmark verification
socket.on('scan_verify_prompt', function(info) {
    $("#scan-verify-text").text(
        "6-well scan complete (" + info.tiles_captured + "/" + info.tiles_total +
        " photos). Returned to (0, 0) landmark — is the landmark centered?"
    );
    $("#scan-verify-banner").slideDown(150);
});

$("#btn-verify-skip").click(function() { $("#scan-verify-banner").hide(); });

$("#btn-verify-yes").click(function() {
    $.post("/nav/verify_landmark", { centered: "true" });
    $("#scan-verify-banner").slideUp(150);
});

$("#btn-verify-no").click(function() {
    $.post("/nav/verify_landmark", { centered: "false" });
    $("#scan-verify-banner").slideUp(150);
});

// 6-Chamber Single Shot — position confirmation modal
$("#scannowbtn").click(function() {
    $("#position-modal-overlay").addClass("active");
});

$("#modal-yes").click(function() {
    $("#position-modal-overlay").removeClass("active");
    $.post("/scan_now");
});

$("#modal-no").click(function() {
    $("#position-modal-overlay").removeClass("active");
});

$("#position-modal-overlay").click(function(e) {
    if (e.target === this) {
        $(this).removeClass("active");
    }
});

var scheduleForm = document.getElementById("scan-schedule-form");
var scheduleFeedback = $("#schedule-feedback");
var savedSchedule;
var scheduleFields = scheduleForm.elements;

function updateSummary() {
    var values = {};
    ["start", "end"].forEach(function(key) {
        var scheduled = scheduleFields[key + "_mode"].value === "scheduled";
        var field = scheduleFields[key + "_at"];
        field.hidden = field.disabled = !scheduled;
        field.required = scheduled;
        values[key] = scheduled ? field.value.replace("T", " ") || "Choose date and time"
            : (key === "start" ? "Immediately" : "Until manually stopped");
    });
    $("#schedule-summary").text("Starts: " + values.start + "\nRepeats: Every " +
        scheduleFields.interval.value + " minutes\nEnds: " + values.end);
}

function renderSchedule(settings) {
    savedSchedule = settings;
    updateAutomaticStop();
    if (!settings.enabled) showNextScan(null);
    scheduleForm.hidden = settings.enabled;
    $("#schedule-active").prop("hidden", !settings.enabled);
    scheduleFields.interval.value = settings.interval;
    ["start", "end"].forEach(function(key) {
        scheduleFields[key + "_at"].value = settings[key + "_at"] || "";
        scheduleFields[key + "_mode"].value = settings[key + "_at"] ? "scheduled" : "default";
    });
    updateSummary();
    if (settings.enabled && settings.timing !== "interval") {
        $("#schedule-summary").text("Daily: " + settings.start + " – " + settings.end +
            " Pacific · Every " + settings.interval + " minutes" +
            (settings.start_date ? " · From " + settings.start_date : "") +
            (settings.end_date ? " through " + settings.end_date : ""));
    }
    $(scheduleForm).find("fieldset").prop("disabled", false);
    scheduleFeedback.text("");
}

function submitSchedule(settings) {
    var controls = $(scheduleForm).find("fieldset").add("#schedule-cancel");
    controls.prop("disabled", true);
    $.ajax({url: "/scan_schedule", method: "POST", contentType: "application/json",
        data: JSON.stringify(settings)}).done(renderSchedule).fail(function(xhr) {
        scheduleFeedback.text((xhr.responseJSON || {}).error || "Schedule update unconfirmed. Refresh to check.");
    }).always(function() { controls.prop("disabled", false); });
}

$(scheduleForm).on("input change", function() {
    scheduleFeedback.text("");
    updateSummary();
});
socket.on("scan_schedule", renderSchedule);
$.getJSON("/scan_schedule", renderSchedule).fail(function() {
    scheduleFeedback.text("Could not load automatic scan settings. Refresh to retry.");
});
$(scheduleForm).on("submit", function(event) {
    event.preventDefault();
    var settings = {enabled:true, timing:"interval", interval:scheduleFields.interval.valueAsNumber};
    ["start", "end"].forEach(function(key) {
        if (scheduleFields[key + "_mode"].value === "scheduled") settings[key + "_at"] = scheduleFields[key + "_at"].value;
    });
    submitSchedule(settings);
});
$("#schedule-cancel").on("click", function() {
    submitSchedule(Object.assign({}, savedSchedule, {enabled: false}));
});
