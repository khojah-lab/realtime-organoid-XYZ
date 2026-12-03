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
$("#focus-auto, #focus-save, #focus-recall").click(function() {
    var action = {"focus-auto": "auto", "focus-save": "save", "focus-recall": "return"}[this.id];
    var progress = {auto: "Measuring pixel sharpness...", save: "Saving current height...", return: "Moving to saved height..."};
    var actions = $("#focus-actions").data("busy", true).prop("disabled", true);
    $("#focus-status").text(progress[action]);
    $.post("/nav/focus/" + action).done(function(state) {
        updateNavUI(state);
        var message = "At saved focus height.";
        if (action === "save") message = "Saved current height at Z " + state.focus_z + ".";
        if (action === "auto") message = "Saved Z " + state.focus_z + " (sharpness " + state.focus_score.toFixed(1) + ").";
        $("#focus-status").text(message);
    }).fail(function(xhr) {
        $("#focus-status").text((xhr.responseJSON || {}).error || "Focus action unconfirmed.");
    }).always(function() {
        actions.data("busy", false).prop("disabled", false);
    });
});
