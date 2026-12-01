// =========================
// SYSTEM PARAMETERS, LED & ZOOM/FOCUS
// =========================

// System parameters sync on load
socket.on('system_parameters_to_html', function(msg) {
    var r = msg.data.data;
    $("#zoom_text").html(r.zoom);          $("#zoom_slider").val(r.zoom);
    $("#focus_text").html(r.focus);        $("#focus_slider").val(r.focus);
    $("#motor_text").html(r.motor_speed);  $("#motor_slider").val(r.motor_speed);
    $("#spin_dur_text").html(r.spin_duration); $("#spin_dur_slider").val(r.spin_duration);
    $("#flowdir_text").html(r.flow_direction);
});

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

// ── Zoom / Focus & Autofocus ─────────────────────────────────
function fetchdata_zoom_focus() {
    $.getJSON({
        type: "GET",
        url: '/update_parameters_zoom_focus',
        data: { zoom: $('#zoom_slider').val(), focus: $('#focus_slider').val() }
    });
}

$("#zoom_slider").change(function()  { $("#zoom_text").html($(this).val());  fetchdata_zoom_focus(); });
$("#focus_slider").change(function() { $("#focus_text").html($(this).val()); fetchdata_zoom_focus(); });

$(".zoomplus").click(function() {
    var s = $("#zoom_slider"), v = Math.min(20000, +s.val() + +s.attr('step'));
    s.val(v); $("#zoom_text").html(v); fetchdata_zoom_focus();
});
$(".zoomminus").click(function() {
    var s = $("#zoom_slider"), v = Math.max(0, +s.val() - +s.attr('step'));
    s.val(v); $("#zoom_text").html(v); fetchdata_zoom_focus();
});
$(".focusplus").click(function() {
    var s = $("#focus_slider"), v = Math.min(20000, +s.val() + +s.attr('step'));
    s.val(v); $("#focus_text").html(v); fetchdata_zoom_focus();
});
$(".focusminus").click(function() {
    var s = $("#focus_slider"), v = Math.max(0, +s.val() - +s.attr('step'));
    s.val(v); $("#focus_text").html(v); fetchdata_zoom_focus();
});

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
