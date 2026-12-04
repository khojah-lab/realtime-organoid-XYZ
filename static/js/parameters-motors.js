// =========================
// LED & AUTOFOCUS CONTROLS
// =========================

// ── LED Light Control ────────────────────────────────────────
$("#led-btn").click(function() {
    $.post("/led_toggle", function(state) {
        if (state === "1") {
            $("#led-btn").addClass("on");
        } else {
            $("#led-btn").removeClass("on");
        }
    });
});

socket.on('led_state', function(msg) {
    if (msg.state) {
        $("#led-btn").addClass("on");
    } else {
        $("#led-btn").removeClass("on");
    }
});

// ── Autofocus ────────────────────────────────────────────────
$("#focus-auto").click(function() {
    var actions = $("#focus-actions").data("busy", true).prop("disabled", true);
    $("#focus-status").text("Measuring pixel sharpness...");
    $.post("/nav/focus/auto").done(function(state) {
        updateNavUI(state);
        $("#focus-status").text("Focused at Z " + state.focus_z + " (sharpness " + state.focus_score.toFixed(1) + ").");
    }).fail(function(xhr) {
        $("#focus-status").text((xhr.responseJSON || {}).error || "Focus action unconfirmed.");
    }).always(function() {
        actions.data("busy", false).prop("disabled", false);
    });
});
