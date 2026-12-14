// =========================
// LOGIN & CONTROL LOCK
// =========================
// Anyone can view. One shared password unlocks control, and only one browser
// session at a time holds the control lock. The server enforces all of this;
// this file only reflects the state in the UI.
(function() {
    var pageWasRenderedLoggedIn = document.body.dataset.authed === "1";
    // Other scripts read this to pick thumbnails (public) or full-size images (login only)
    window.xyzLoggedIn = pageWasRenderedLoggedIn;
    var state = { authed: false, controlling: false, held: false, login_available: false };

    function showMessage(text) {
        $("#access-message").text(text || "");
    }

    function render() {
        // The captures browser and storage panel are only rendered for logged-in users
        if (state.authed !== pageWasRenderedLoggedIn) {
            location.reload();
            return;
        }
        var label, detail, mood;
        if (!state.authed) {
            label = "Viewing only";
            detail = state.login_available
                ? "Log in to control the system."
                : "Control login is not configured on this server.";
            mood = "is-viewing";
        } else if (state.controlling) {
            label = "You have control";
            detail = "Control is released after 2 minutes without input.";
            mood = "is-controlling";
        } else if (state.held) {
            label = "In use by someone else";
            detail = "Another user is controlling the system.";
            mood = "is-blocked";
        } else {
            label = "Control is free";
            detail = "You are logged in. Take control to move the stage.";
            mood = "is-free";
        }
        $("#access-status").text(label).attr("title", detail);
        $("#access-bar").removeClass("is-viewing is-controlling is-blocked is-free").addClass(mood);
        $("#login-form").prop("hidden", state.authed || !state.login_available);
        $("#btn-take-control").prop("hidden", !state.authed || state.controlling)
                              .prop("disabled", state.held);
        $("#btn-release-control").prop("hidden", !state.controlling);
        $("#btn-logout").prop("hidden", !state.authed);
        $(".needs-control").prop("inert", !state.controlling);
        $(".control-hint").text(!state.authed
            ? (state.login_available ? "Log in to control the microscope." : "Viewing only: control login is not configured.")
            : state.controlling ? "" : "Take control to use these controls.");
    }

    function refresh() {
        return $.getJSON("/access/state", function(newState) {
            state = newState;
            render();
        });
    }

    function postAccess(path, body) {
        return $.ajax({
            url: "/access/" + path,
            method: "POST",
            contentType: "application/json",
            data: JSON.stringify(body || {})
        });
    }

    function errorText(xhr, fallback) {
        return (xhr.responseJSON || {}).error || fallback;
    }

    $("#login-form").on("submit", function(event) {
        event.preventDefault();
        showMessage("");
        postAccess("login", { password: $("#login-password").val() })
            .done(function() { location.reload(); })
            .fail(function(xhr) { showMessage(errorText(xhr, "Login failed.")); });
    });

    $("#btn-take-control").click(function() {
        showMessage("");
        postAccess("acquire").done(function(newState) { state = newState; render(); })
            .fail(function(xhr) { showMessage(errorText(xhr, "Could not take control.")); refresh(); });
    });

    $("#btn-release-control").click(function() {
        postAccess("release").done(function(newState) { state = newState; render(); });
    });

    $("#btn-logout").click(function() {
        postAccess("logout").always(function() { location.reload(); });
    });

    // A rejected control request means the lock or login changed under us
    $(document).ajaxError(function(event, xhr, settings) {
        if (settings.url.indexOf("/access/") === 0) return;
        if (xhr.status === 401 || xhr.status === 403) {
            showMessage(errorText(xhr, "Control request rejected."));
            refresh();
        }
    });

    socket.on("control_state", refresh);
    socket.on("connect", refresh);
    // Fallback in case a Socket.IO event is missed
    setInterval(refresh, 15000);
    $(window).on("pageshow", refresh);
    // Locked until the server confirms this session holds the control lock
    $(".needs-control").prop("inert", true);
    refresh();
})();
