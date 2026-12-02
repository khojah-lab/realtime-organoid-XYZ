// =========================
// LED & AUTOFOCUS CONTROLS
// =========================

// ── LED Light Control ────────────────────────────────────────
$("#led-btn").click(function() {
    $.get("/led_toggle", function(state) {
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
$("#focus-auto, #focus-recall").click(function() {
    var focusing = this.id === "focus-auto";
    var actions = $("#focus-actions").data("busy", true).prop("disabled", true);
    $("#focus-status").text(focusing ? "Measuring pixel sharpness..." : "Moving to saved height...");
    $.post(focusing ? "/nav/focus/auto" : "/nav/focus/return").done(function(state) {
        updateNavUI(state);
        $("#focus-status").text(focusing ? "Saved Z " + state.focus_z + " (sharpness " + state.focus_score.toFixed(1) + ")." : "At saved focus height.");
    }).fail(function(xhr) {
        $("#focus-status").text((xhr.responseJSON || {}).error || "Focus action unconfirmed.");
    }).always(function() {
        actions.data("busy", false).prop("disabled", false);
    });
});
