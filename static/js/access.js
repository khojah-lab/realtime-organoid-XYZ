// =========================
// LOGIN & CONTROL LOCK
// =========================
// Anyone can view. One shared password unlocks control, and only one browser
// session at a time holds the control lock. The server enforces all of this;
// this file only reflects the state in the UI.
(function() {
    var pageWasRenderedLoggedIn = document.body.dataset.authed === "1";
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
        var status;
        if (!state.authed) {
            status = state.login_available
                ? "Viewing only. Log in to control the system."
                : "Viewing only. Control login is not configured on this server.";
        } else if (state.controlling) {
            status = "You are controlling the system. Control is released after 2 minutes without input.";
        } else if (state.held) {
            status = "Another user is controlling the system.";
        } else {
            status = "Logged in. Control is free.";
        }
        $("#access-status").text(status);
        $("#access-bar").toggleClass("is-controlling", state.controlling);
        $("#login-form").prop("hidden", state.authed || !state.login_available);
        $("#btn-take-control").prop("hidden", !state.authed || state.controlling)
                              .prop("disabled", state.held);
        $("#btn-release-control").prop("hidden", !state.controlling);
        $("#btn-logout").prop("hidden", !state.authed);
        $(".needs-control").prop("inert", !state.controlling);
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
