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
    $('#btn-stop-scan')
        .prop('disabled', !msg.running || !!msg.stopping)
        .text(msg.stopping ? "Stopping..." : "■ Stop Scan");
    $("#scan_last").text(msg.last_manual_scan || "No scan recorded");
    $("#scheduled-scan-last").text(msg.last_scheduled_scan || "No scan recorded");
    showNextScan(msg.next_scan_iso, msg.next_scan);
    var progress = msg.stopping ? "Stopping scan..." : msg.current_step || "";
    $("#scan_progress").text(msg.running && !automaticRunActive ? progress : "");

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

function displayScheduleDate(iso) {
    return iso.split("-").reverse().join("/");
}

function renderSchedule(settings) {
    savedSchedule = settings;
    updateAutomaticStop();
    if (!settings.enabled) showNextScan(null);
    var useWindow = settings.timing !== "interval" && (settings.enabled || settings.start_date ||
        settings.end_date || settings.start !== "00:00" || settings.end !== "23:59");
    scheduleFields.start_date.value = settings.start_date || "";
    scheduleFields.end_date.value = settings.end_date || "";
    scheduleFields.end_date.min = scheduleFields.start_date.value;
    scheduleFields.start.value = useWindow && settings.wait_for_start !== false ? settings.start : "";
    scheduleFields.end.value = useWindow ? settings.end : "";
    scheduleFields.interval.value = settings.interval;
    $("#schedule-mode").val(useWindow ? "window" : "now");
    updateStartLabel();
    scheduleForm.hidden = settings.enabled;
    $("#schedule-active").prop("hidden", !settings.enabled);
    $(scheduleForm).find("fieldset").prop("disabled", false);
    if (settings.enabled) {
        var overnight = settings.end < settings.start ? " the next day" : "";
        var dates = settings.start_date ? " From " + displayScheduleDate(settings.start_date) : "";
        if (settings.end_date) dates += " through " + displayScheduleDate(settings.end_date) + " inclusive";
        var summary = "6-Well Scan runs every " + settings.interval + " min";
        if (settings.timing !== "interval") {
            summary += ", daily from " + settings.start + " to " + settings.end + overnight + " (Los Angeles time)";
        }
        $("#schedule-summary").text(summary + "." + (dates ? dates + "." : ""));
    }
    scheduleFeedback.text(settings.enabled ? "" : "Automatic scanning is off.");
}

function submitSchedule(settings) {
    var controls = $(scheduleForm).find("fieldset").add("#schedule-cancel");
    controls.prop("disabled", true);
    $.ajax({url: "/scan_schedule", method: "POST", contentType: "application/json",
        data: JSON.stringify(settings)}).done(renderSchedule).fail(function(xhr) {
        scheduleFeedback.text((xhr.responseJSON || {}).error || "Schedule update unconfirmed. Refresh to check.");
    }).always(function() { controls.prop("disabled", false); });
}

function updateStartLabel() {
    var windowed = $("#schedule-mode").val() === "window";
    var f = scheduleFields;
    $("#schedule-window").prop("hidden", !windowed).find("input").prop("disabled", !windowed);
    var message = "First scan starts immediately.";
    var error = "";
    if (windowed) {
        var now = new Date();
        var parts = new Intl.DateTimeFormat("sv-SE", {timeZone:"America/Los_Angeles",
            year:"numeric", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit",
            hourCycle:"h23"}).formatToParts(now);
        var local = Object.fromEntries(parts.map(p => [p.type, p.value]));
        var today = local.year + "-" + local.month + "-" + local.day;
        var time = local.hour + ":" + local.minute;
        if (!(f.start.value || f.end.value || f.start_date.value || f.end_date.value))
            error = "Choose a date or time, or select Start now.";
        else if (f.end_date.value && (f.end_date.value < today ||
                 (f.end_date.value === today && f.start.value && f.start.value < time)))
            error = "This schedule has ended. Change the dates or select Start now.";
        message = f.start.value ? "First scan waits for the next eligible " + f.start.value + " in Los Angeles."
            : "First scan starts when the selected window is open.";
    }
    $("#schedule-preview").text(error || message);
    $("#schedule-start").text(windowed ? "Enable schedule" : "Start repeating scans now").prop("disabled", Boolean(error));
}
$(scheduleForm).on("input change", function() {
    scheduleFeedback.text("");
    updateStartLabel();
});
socket.on("scan_schedule", renderSchedule);
$(scheduleFields.start_date).on("input", function() {
    scheduleFields.end_date.min = this.value;
});
$.getJSON("/scan_schedule", renderSchedule).fail(function() {
    scheduleFeedback.text("Could not load automatic scan settings. Refresh to retry.");
});
$(scheduleForm).on("submit", function(event) {
    event.preventDefault();
    var settings = {enabled: true, mode: "six_chamber", start: scheduleFields.start.value,
        end: scheduleFields.end.value, interval: scheduleFields.interval.valueAsNumber};
    settings.start_date = scheduleFields.start_date.value;
    settings.end_date = scheduleFields.end_date.value;
    updateStartLabel();
    if ($("#schedule-start").prop("disabled")) return;
    if ($("#schedule-mode").val() === "window") {
        settings.wait_for_start = Boolean(settings.start);
        settings.start = settings.start || "00:00";
        settings.end = settings.end || "23:59";
    } else {
        settings = {enabled:true, mode:"six_chamber", timing:"interval", interval:settings.interval};
    }
    submitSchedule(settings);
});
$("#schedule-cancel").on("click", function() {
    submitSchedule(Object.assign({}, savedSchedule, {enabled: false}));
});
