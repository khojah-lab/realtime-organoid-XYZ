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

$("#save-height, #return-height").click(function() {
    var action = this.id;
    var controls = $("#focus-actions").data("busy", true).prop("disabled", true);
    $("#focus-status").text(action === "save-height" ? "Saving..." : "Returning to saved height...");
    $.post("/nav/focus/" + action).done(function(state) {
        updateNavUI(state);
        $("#focus-status").text(action === "save-height" ? "Height saved." : "Saved height reached.");
    }).fail(function(xhr) {
        $("#focus-status").text((xhr.responseJSON || {}).error || "Height action unconfirmed.");
    }).always(function() {
        controls.data("busy", false).prop("disabled", false);
    });
});
