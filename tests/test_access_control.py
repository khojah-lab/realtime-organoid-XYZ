import sys
import unittest
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
# Fake RPi/picamera2/adafruit modules so the real routes import off the Pi
sys.path[:0] = [str(REPO_DIR / "dev" / "fakes"), str(REPO_DIR)]

from flask import Flask
from flask_socketio import SocketIO

from access_control import Access, ControlLock, LoginThrottle, register_access_control, required_access

ORIGIN = {"Origin": "http://localhost"}
PASSWORD = "correct horse"


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class RequiredAccessTests(unittest.TestCase):
    def test_default_is_control(self):
        self.assertIs(required_access("motion.up", "POST"), Access.CONTROL)
        self.assertIs(required_access("something.new", "GET"), Access.CONTROL)

    def test_viewing_is_public_but_only_for_reads(self):
        self.assertIs(required_access("main.video", "GET"), Access.PUBLIC)
        self.assertIs(required_access("analysis.scan_schedule", "GET"), Access.PUBLIC)
        self.assertIs(required_access("analysis.scan_schedule", "POST"), Access.CONTROL)

    def test_reduced_resolution_images_are_public(self):
        for endpoint in ("captures.dates", "captures.scans", "manual_capture.list_manual_captures",
                         "drive_library.calendar", "drive_library.listing", "drive_library.photo",
                         "explorer.explorer_manifest", "explorer.explorer_plate_mosaic",
                         "explorer.explorer_well_mosaic"):
            self.assertIs(required_access(endpoint, "GET"), Access.PUBLIC, endpoint)
        self.assertIs(required_access("drive_library.bundle", "POST"), Access.PUBLIC)
        for endpoint in ("captures.image", "manual_capture.manual_capture_image"):
            self.assertIs(required_access(endpoint, "GET", {"thumb": "1"}), Access.PUBLIC, endpoint)

    def test_full_size_images_and_downloads_need_login(self):
        for endpoint in ("captures.image", "manual_capture.manual_capture_image"):
            self.assertIs(required_access(endpoint, "GET"), Access.LOGIN, endpoint)
            self.assertIs(required_access(endpoint, "GET", {"thumb": ""}), Access.LOGIN, endpoint)
        # ?download wins over ?thumb in the manual route, so it must not pass as a thumbnail
        self.assertIs(required_access("manual_capture.manual_capture_image", "GET",
                                      {"thumb": "1", "download": "1"}), Access.LOGIN)
        for endpoint in ("captures.zip", "explorer.explorer_full_tile", "explorer.explorer_download",
                         "explorer.explorer_page", "bead_plot.dates", "bead_plot.day_data",
                         "drive_storage.status"):
            self.assertIs(required_access(endpoint, "GET", {"thumb": "1"}), Access.LOGIN, endpoint)
        self.assertIs(required_access("explorer.explorer_rebuild", "POST"), Access.CONTROL)
        self.assertIs(required_access("drive_storage.control", "POST"), Access.CONTROL)
        self.assertIs(required_access("motion.nav_scan_plan", "GET"), Access.PUBLIC)

    def test_unmatched_url_is_left_to_flask(self):
        self.assertIs(required_access(None, "GET"), Access.PUBLIC)


class ControlLockTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.lock = ControlLock(idle_timeout=120, disconnect_grace=10, clock=self.clock)

    def test_only_one_holder(self):
        self.assertTrue(self.lock.acquire("a"))
        self.assertFalse(self.lock.acquire("b"))
        self.assertTrue(self.lock.acquire("a"))
        self.assertFalse(self.lock.release("b"))
        self.assertTrue(self.lock.release("a"))
        self.assertTrue(self.lock.acquire("b"))

    def test_idle_holder_loses_lock_but_activity_extends_it(self):
        self.lock.acquire("a")
        self.lock.socket_connected("s1", "a")
        self.clock.now += 100
        self.assertTrue(self.lock.touch("a"))
        self.clock.now += 100
        self.assertTrue(self.lock.is_holder("a"))
        self.clock.now += 21
        self.assertFalse(self.lock.is_holder("a"))
        self.assertTrue(self.lock.acquire("b"))

    def test_closed_page_releases_after_grace_period(self):
        self.lock.acquire("a")
        self.lock.socket_connected("s1", "a")
        self.lock.socket_disconnected("s1")
        self.clock.now += 5
        self.assertTrue(self.lock.is_holder("a"))
        self.clock.now += 6
        self.assertFalse(self.lock.is_holder("a"))

    def test_reload_within_grace_keeps_lock(self):
        self.lock.acquire("a")
        self.lock.socket_connected("s1", "a")
        self.lock.socket_disconnected("s1")
        self.clock.now += 5
        self.lock.socket_connected("s2", "a")
        self.clock.now += 60
        self.assertTrue(self.lock.is_holder("a"))

    def test_second_tab_closing_does_not_release(self):
        self.lock.acquire("a")
        self.lock.socket_connected("s1", "a")
        self.lock.socket_connected("s2", "a")
        self.lock.socket_disconnected("s2")
        self.clock.now += 60
        self.assertTrue(self.lock.is_holder("a"))

    def test_expire_reports_change(self):
        self.lock.acquire("a")
        self.assertFalse(self.lock.expire())
        self.clock.now += 11
        self.assertTrue(self.lock.expire())
        self.assertFalse(self.lock.expire())


class LoginThrottleTests(unittest.TestCase):
    def test_client_limit_then_window_expires(self):
        clock = FakeClock()
        throttle = LoginThrottle(client_limit=3, client_window=60, clock=clock)
        for _ in range(3):
            self.assertTrue(throttle.allowed("1.2.3.4"))
            throttle.record_failure("1.2.3.4")
        self.assertFalse(throttle.allowed("1.2.3.4"))
        self.assertTrue(throttle.allowed("5.6.7.8"))
        clock.now += 61
        self.assertTrue(throttle.allowed("1.2.3.4"))

    def test_global_limit_applies_across_spoofed_clients(self):
        throttle = LoginThrottle(client_limit=100, global_limit=5, clock=FakeClock())
        for index in range(5):
            throttle.record_failure(f"spoofed-{index}")
        self.assertFalse(throttle.allowed("another-spoofed-client"))


class AccessFlowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from routes import register_routes

        cls.app = Flask(__name__, template_folder=str(REPO_DIR / "templates"),
                        static_folder=str(REPO_DIR / "static"))
        cls.app.config.update(SECRET_KEY="test", TESTING=True)
        cls.socketio = SocketIO(cls.app, async_mode="threading")
        cls.throttle = LoginThrottle()
        cls.lock = register_access_control(
            cls.app, cls.socketio, password=PASSWORD, throttle=cls.throttle, start_reaper=False
        )
        register_routes(cls.app)

    def setUp(self):
        self.lock._holder = None
        self.throttle.__init__()
        self.alice = self.app.test_client()
        self.bob = self.app.test_client()

    def login(self, client, password=PASSWORD):
        return client.post("/access/login", json={"password": password}, headers=ORIGIN)

    def test_every_real_route_is_classified_safely(self):
        for rule in self.app.url_map.iter_rules():
            for method in rule.methods - {"HEAD", "OPTIONS"}:
                access = required_access(rule.endpoint, method)
                if method == "GET" and access is Access.CONTROL:
                    self.fail(f"GET {rule.rule} would need control; state-changing routes must use POST")

    def test_anonymous_can_view_but_not_control_or_browse_images(self):
        client = self.app.test_client()
        self.assertEqual(client.get("/scan_status").status_code, 200)
        developers = client.get("/developers")
        self.assertEqual(developers.status_code, 200)
        page = developers.get_data(as_text=True)
        names = ["Ricki Rui Chen", "Eric Gan", "Nicolas Toon", "Amy Zhao"]
        self.assertEqual(sorted(names, key=page.index), names)
        self.assertEqual(client.get("/access/state").get_json()["authed"], False)
        self.assertEqual(client.post("/up", headers=ORIGIN).status_code, 401)
        self.assertEqual(client.post("/scan_now", headers=ORIGIN).status_code, 401)

    def test_page_shows_image_tabs_but_no_download_data_to_anonymous_viewers(self):
        anonymous = self.app.test_client().get("/").get_data(as_text=True)
        # Every tab is listed; the login-only ones show a prompt instead of their content
        for shown in ('data-tab="capture"', 'data-tab="library"', 'data-tab="explorer"', 'data-tab="log"',
                      'data-tab="storage"', 'data-tab="beads"', "drive-library.js", "explorer-tab.js", "image-browser.js",
                      'class="bottom-tab-panel login-prompt" data-panel="storage"',
                      'class="bottom-tab-panel login-prompt" data-panel="beads"'):
            self.assertIn(shown, anonymous)
        for hidden in ("bead-plot.js", 'id="storage-panel"', 'id="bead-charts"'):
            self.assertNotIn(hidden, anonymous)
        client = self.app.test_client()
        self.assertEqual(client.get("/api/bead-plot/dates").status_code, 401)
        self.assertEqual(client.get("/drive-storage/status").status_code, 401)
        self.assertIn('class="cb-row login-only" id="cb-actions"', anonymous)  # hidden by CSS for anonymous
        self.login(self.alice)
        logged_in = self.alice.get("/").get_data(as_text=True)
        for shown in ('data-tab="storage"', 'data-tab="beads"', "bead-plot.js"):
            self.assertIn(shown, logged_in)
        self.assertNotIn("login-prompt", logged_in)

    def test_anonymous_gets_thumbnails_but_not_full_size_or_downloads(self):
        client = self.app.test_client()
        self.assertEqual(client.get("/manual_captures").status_code, 200)
        self.assertEqual(client.get("/manual_captures/image/missing.jpg").status_code, 401)
        self.assertEqual(client.get("/manual_captures/image/missing.jpg?thumb=1&download=1").status_code, 401)
        # Past the access check: the name is invalid, so the route itself answers 404
        self.assertEqual(client.get("/manual_captures/image/missing.jpg?thumb=1").status_code, 404)
        self.assertEqual(client.get("/captures/image/missing.jpg").status_code, 401)
        self.assertEqual(client.get("/captures/image/missing.jpg?thumb=1").status_code, 404)
        self.assertEqual(client.get("/captures/zip?name=x").status_code, 401)
        self.assertEqual(client.get("/api/explorer/download?scope=plate").status_code, 401)
        self.assertEqual(client.get("/api/explorer/tile/s/bottom_left/0/0").status_code, 401)
        self.assertEqual(client.get("/api/bead-plot/dates").status_code, 401)
        self.assertEqual(client.get("/nav/scan_plan").status_code, 200)

    def test_logged_in_viewer_reaches_full_size_routes(self):
        self.login(self.alice)
        self.assertEqual(self.alice.get("/manual_captures/image/missing.jpg").status_code, 404)
        self.assertEqual(self.alice.get("/captures/image/missing.jpg").status_code, 404)

    def test_control_routes_reject_get(self):
        self.login(self.alice)
        self.alice.post("/access/acquire", headers=ORIGIN)
        self.assertEqual(self.alice.get("/up").status_code, 405)
        self.assertEqual(self.alice.get("/nav/focus/save-height").status_code, 405)

    def test_post_needs_matching_origin(self):
        self.assertEqual(self.alice.post("/access/login", json={"password": PASSWORD}).status_code, 403)
        evil = {"Origin": "https://evil.example"}
        self.assertEqual(self.alice.post("/access/login", json={"password": PASSWORD}, headers=evil).status_code, 403)

    def test_wrong_password_is_rejected_and_throttled(self):
        client = self.app.test_client()
        statuses = [self.login(client, "wrong").status_code for _ in range(6)]
        self.assertEqual(statuses[:5], [401] * 5)
        self.assertEqual(statuses[5], 429)

    def test_login_alone_does_not_grant_control(self):
        self.assertEqual(self.login(self.alice).status_code, 200)
        response = self.alice.post("/stop", headers=ORIGIN)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.get_json()["error"], "Take control first")
        self.assertEqual(self.alice.get("/manual_captures").status_code, 200)

    def test_only_one_session_controls_at_a_time(self):
        self.login(self.alice)
        self.login(self.bob)
        self.assertEqual(self.alice.post("/access/acquire", headers=ORIGIN).status_code, 200)
        self.assertEqual(self.alice.post("/stop", headers=ORIGIN).status_code, 200)

        self.assertEqual(self.bob.post("/access/acquire", headers=ORIGIN).status_code, 409)
        blocked = self.bob.post("/stop", headers=ORIGIN)
        self.assertEqual(blocked.status_code, 403)
        self.assertIn("Another user", blocked.get_json()["error"])
        self.assertTrue(self.bob.get("/access/state").get_json()["held"])
        self.assertFalse(self.bob.get("/access/state").get_json()["controlling"])

        self.alice.post("/access/release", headers=ORIGIN)
        self.assertEqual(self.bob.post("/access/acquire", headers=ORIGIN).status_code, 200)
        self.assertEqual(self.alice.post("/stop", headers=ORIGIN).status_code, 403)

    def test_logout_releases_control(self):
        self.login(self.alice)
        self.alice.post("/access/acquire", headers=ORIGIN)
        self.alice.post("/access/logout", headers=ORIGIN)
        self.assertFalse(self.lock.is_held())
        self.assertEqual(self.alice.post("/stop", headers=ORIGIN).status_code, 401)

    def test_forged_session_cookie_without_secret_is_rejected(self):
        client = self.app.test_client()
        with client.session_transaction() as flask_session:
            flask_session["authed"] = True  # no "sid": must not count as logged in
        self.assertEqual(client.post("/stop", headers=ORIGIN).status_code, 401)

    def test_login_unavailable_without_password(self):
        app = Flask(__name__)
        app.config.update(SECRET_KEY="test", TESTING=True)
        register_access_control(app, SocketIO(app, async_mode="threading"), password="", start_reaper=False)
        response = app.test_client().post("/access/login", json={"password": ""}, headers=ORIGIN)
        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
