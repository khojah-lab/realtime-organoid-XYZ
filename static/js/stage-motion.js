// =========================
// STAGE NAVIGATION, BOOKMARKS & MOTION CONTROLS
// =========================
var tapStepsInput = document.getElementById("nav-tap-steps");
var WELL_GRID_ORDER = [
    "top_left", "top_middle", "top_right",
    "bottom_left", "bottom_middle", "bottom_right"
];

function formatSigned(val) {
    var n = parseInt(val || 0, 10);
    return (n >= 0 ? "+" : "") + n;
}

function updateNavUI(state) {
    if (!state) return;
    $("#plate-calibration-status").text(state.needs_home_xy ? "Run Home XY to establish the plate origin." :
        state.saved_height == null ? "Focus at the scan height, then choose Save Height." : "");
    var limits = $("#movement-limits");
    if (typeof state.movement_limits_enabled === "boolean" && !limits.data("saving")) {
        limits.prop("checked", state.movement_limits_enabled).prop("disabled", false);
    }
    if (typeof state.focus_saved === "boolean") {
        $("#return-height").prop("disabled", state.saved_height == null);
        $("#saved-height-label").text(state.saved_height == null ? "" : "Saved Z: " + state.saved_height);
        var actions = $("#focus-actions");
        actions.prop("disabled", !!actions.data("busy"));
    }
    if (state.current_position) {
        $("#nav-pos-x").text(formatSigned(state.current_position.x));
        $("#nav-pos-y").text(formatSigned(state.current_position.y));
        $("#nav-pos-z").text(formatSigned(state.current_position.z));
    }
    $("#nav-uncertain-badge").toggle(!!state.position_uncertain);

    if (state.soft_limits) {
        $("#nav-lim-x").text(state.soft_limits.min_x + ", " + state.soft_limits.max_x);
        $("#nav-lim-y").text(state.soft_limits.min_y + ", " + state.soft_limits.max_y);
    }
    if (state.geometry && !$("#scan-geom-r").is(":focus") && !$("#scan-geom-sx").is(":focus") && !$("#scan-geom-sy").is(":focus")) {
        $("#scan-geom-r").val(state.geometry.well_radius_steps);
        $("#scan-geom-sx").val(state.geometry.step_x);
        $("#scan-geom-sy").val(state.geometry.step_y);
    }
    if (window.PlateMap) {
        window.PlateMap.updateNavState(state);
    }
}

$("#movement-limits").on("change", function () {
    var input = $(this);
    var enabled = this.checked;
    input.data("saving", true).prop("disabled", true);
    $.ajax({
        url: "/nav/config",
        method: "POST",
        contentType: "application/json",
        data: JSON.stringify({movement_limits_enabled: enabled})
    }).done(function (state) {
        input.data("saving", false);
        updateNavUI(state);
    }).fail(function () {
        input.data("saving", false).prop("disabled", false).prop("checked", !enabled);
        $("#nav-set-status").text("Could not save XY movement limits.");
    });
});

socket.on('nav_state', function(state) {
    updateNavUI(state);
});

socket.on("nav_limit", function (event) {
    $("#nav-set-status").text(event.message);
});

$("#btn-nav-zero").click(function() {
    $.post("/nav/zero", function(state) {
        updateNavUI(state);
        $("#scan-verify-banner").slideUp(150);
    });
});

$("#btn-home-xy").click(function() {
    var button = $(this).prop("disabled", true);
    var status = $("#nav-stop-status").text("Homing X, then Y...");
    $.post("/nav/home_xy").done(function() {
        status.text("XY homed. Both switches released.");
    }).fail(function(xhr) {
        status.text((xhr.responseJSON || {}).error || "Home XY result unavailable.");
    }).always(function() {
        button.prop("disabled", false);
    });
});

$("#btn-nav-stop").click(function() {
    var status = $("#nav-stop-status").text("Stopping...");
    $.post("/nav/stop").done(function(result) {
        var messages = {idle: "No active Go move.", stopped: "Move stopped.", stopping: "Stop requested."};
        status.text(messages[result.status]);
    }).fail(function() {
        status.text("Stop unconfirmed. Retry.");
    });
});

$("#nav-goto-x, #nav-goto-y").on("input", function() {
    if (!window.PlateMap) return;
    var tx = parseInt($("#nav-goto-x").val(), 10);
    var ty = parseInt($("#nav-goto-y").val(), 10);
    window.PlateMap.setGotoTarget(tx, ty);
});

$("#btn-nav-goto-xy").click(function() {
    $("#nav-stop-status").text("");
    var tx = parseInt($("#nav-goto-x").val(), 10) || 0;
    var ty = parseInt($("#nav-goto-y").val(), 10) || 0;
    $.ajax({
        url: "/nav/goto",
        method: "POST",
        contentType: "application/json",
        data: JSON.stringify({ x: tx, y: ty })
    });
});

$("#btn-nav-set-xy").click(function() {
    var status = $("#nav-set-status").text("Setting...");
    var tx = parseInt($("#nav-set-x").val(), 10);
    var ty = parseInt($("#nav-set-y").val(), 10);
    if (!Number.isFinite(tx) || !Number.isFinite(ty)) {
        status.text("Enter integer X and Y.");
        return;
    }
    $.ajax({
        url: "/nav/set_position",
        method: "POST",
        contentType: "application/json",
        data: JSON.stringify({ x: tx, y: ty })
    }).done(function(state) {
        updateNavUI(state);
        $("#scan-verify-banner").slideUp(150);
        status.text("Position set to (" + formatSigned(tx) + ", " + formatSigned(ty) + ").");
    }).fail(function(xhr) {
        status.text((xhr.responseJSON && xhr.responseJSON.error) || "Could not set position.");
    });
});

// ── Stepper Hold-to-Move & Scan Lock ─────────────────────────
// Press moves once; holding repeats until release. The server drops a request
// while the axis is still moving, so the repeat interval only needs to be short.
var HOLD_REPEAT_MS = 100;
var jogMode = document.getElementById("jog-mode");

var scanRunning  = false;
var scanOverride = false;  // user confirmed manual moves for the current scan
var MOVE_BUTTONS = "#btn-forward, #btn-backward, #btn-left, #btn-right, #btn-up, #btn-down";

function updateMotionLock() {
    $(MOVE_BUTTONS).prop("disabled", scanRunning && !scanOverride);
    $("#scan-lock-notice").toggle(scanRunning);
    $("#scan-unlock-btn").toggle(!scanOverride);
    $("#scan-lock-text").text(scanOverride
        ? "Manual override active. The rest of this scan will be misaligned."
        : "Scan in progress: manual movement is locked.");
}

function setScanRunning(running) {
    scanRunning = running;
    if (!running) scanOverride = false;
    updateMotionLock();
}

$("#scan-unlock-btn").click(function() {
    var confirmed = confirm(
        "A scan is running. Moving the stage manually will shift the remaining " +
        "chamber positions, because the motors have no position feedback.\n\n" +
        "Unlock manual movement anyway?");
    if (confirmed) {
        scanOverride = true;
        updateMotionLock();
    }
});

var stepPresets = document.querySelectorAll(".nav-step-preset");

function updateStepPresets() {
    stepPresets.forEach(function(button) {
        button.setAttribute("aria-pressed", Number(button.dataset.steps) === tapStepsInput.valueAsNumber);
    });
}

stepPresets.forEach(function(button) {
    button.addEventListener("click", function() {
        tapStepsInput.value = button.dataset.steps;
        updateStepPresets();
    });
});
tapStepsInput.addEventListener("input", updateStepPresets);
updateStepPresets();

function moveParams(steps, isRepeat) {
    var params = { steps: steps };
    if (isRepeat) {
        params.repeat = 1;
    }
    if (scanOverride) params.override = 1;
    return params;
}

function bindHoldToMove(buttonId, url) {
    var repeatTimer = null;
    var pressSteps;
    var pressStartMs = 0;
    var burstsAccepted = 0;   // responses of "OK"; the server answers "BUSY" mid-burst
    var requestsInFlight = 0;
    var reportWhenSettled = false;

    function sendMove(isRepeat) {
        requestsInFlight++;
        $.post(url, moveParams(pressSteps, isRepeat))
            .done(function(response) { if (response === "OK") burstsAccepted++; })
            .always(function() {
                requestsInFlight--;
                if (reportWhenSettled && requestsInFlight === 0) reportHoldEnd();
            });
    }

    // A single tap is already in the log as the press, so only report real holds
    function reportHoldEnd() {
        reportWhenSettled = false;
        if (burstsAccepted <= 1) return;
        $.post("/move_hold_end", {
            direction: url.slice(1),
            seconds: ((Date.now() - pressStartMs) / 1000).toFixed(1),
            bursts: burstsAccepted
        });
    }

    function stopRepeating() {
        if (repeatTimer === null) return;
        clearInterval(repeatTimer);
        repeatTimer = null;
        // The count is only final once the last responses have come back
        if (requestsInFlight === 0) reportHoldEnd(); else reportWhenSettled = true;
    }

    $(buttonId).on("pointerdown", function(event) {
        if (event.button !== 0 || repeatTimer !== null) return;
        if (!tapStepsInput.reportValidity()) return;
        if (jogMode.value === "single") {
            $.post(url, moveParams(tapStepsInput.valueAsNumber, false));
            return;
        }
        pressSteps = tapStepsInput.valueAsNumber;
        pressStartMs = Date.now();
        burstsAccepted = 0;
        sendMove(false);
        repeatTimer = setInterval(function() { sendMove(true); }, HOLD_REPEAT_MS);
    });
    // Listen on window so releasing the pointer off the button still stops it
    $(window).on("pointerup pointercancel blur", stopRepeating);
    jogMode.addEventListener("change", stopRepeating);
    $(buttonId).on("keydown", function(event) {
        if (jogMode.value === "single" && event.originalEvent.repeat &&
            (event.key === "Enter" || event.key === " ")) event.preventDefault();
    });
    // Keyboard activation (Enter/Space) has no pointer events; detail is 0 for it
    $(buttonId).on("click", function(event) {
        if (event.detail === 0 && tapStepsInput.reportValidity()) $.post(url, moveParams(tapStepsInput.valueAsNumber, false));
    });
}

bindHoldToMove("#btn-forward",  "/forward");
bindHoldToMove("#btn-backward", "/backward");
bindHoldToMove("#btn-left",     "/left");
bindHoldToMove("#btn-right",    "/right");
bindHoldToMove("#btn-up",       "/up");
bindHoldToMove("#btn-down",     "/down");
$("#btn-stop").click(function() { $.post("/stop"); });
