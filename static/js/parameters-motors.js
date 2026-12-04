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
$("#focus-save, #focus-recall").click(function() {
    var saving = this.id === "focus-save";
    var actions = $("#focus-actions").data("busy", true).prop("disabled", true);
    $("#focus-status").text(saving ? "Saving focus height..." : "Moving to saved height...");
    $.post(saving ? "/nav/focus/set" : "/nav/focus/return").done(function(state) {
        updateNavUI(state);
        $("#focus-status").text(saving ? "Current height saved." : "At saved focus height.");
    }).fail(function(xhr) {
        $("#focus-status").text((xhr.responseJSON || {}).error || "Focus action unconfirmed.");
    }).always(function() {
        actions.data("busy", false).prop("disabled", false);
    });
});
