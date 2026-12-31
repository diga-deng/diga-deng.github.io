"""Offline browser tests for the counter. Run python3 qa/test_map_browser.py.

Set STAGE=stage if using a staging subtree. Set CHROMIUM to the Chrome executable.

Only the visitor bundle in STAGE is loaded. All requests are intercepted, including
the public-origin simulation, and fulfilled from local files or in-process WSGI.
Unrelated assets are blocked. No real visits, current visitor DB, or network needed.
"""
import io
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import unittest
from urllib.parse import urlsplit
from uuid import UUID

from playwright.sync_api import sync_playwright, expect

sys.dont_write_bytecode = True
STAGE = Path(os.getenv("STAGE", Path(__file__).resolve().parent.parent)).resolve()
sys.path.insert(0, str(STAGE / "server"))
import app
import storage

HOME = app.ORIGIN + "/"
MAP = HOME + "visits/"
SNAP = json.loads((STAGE / "visits/snapshot.json").read_text())
KEY = "diga:visitor-browser:v1"
CHOICE = "diga:visitor-opt-in:v1"
STATIC = {"/": "index.html", "/visitors.css": "visitors.css", "/visitors.js": "visitors.js",
          "/visits/": "visits/index.html", "/visits/world.svg": "visits/world.svg",
          "/visits/snapshot.json": "visits/snapshot.json"}
API = re.search(r"const base\s*=\s*['\"]([^'\"]+)", (STAGE / "visitors.js").read_text()).group(1)


class Geo:
    """Fixed geolocation for the loopback proxy fixture."""
    def get(self, ip):
        return {"country": {"iso_code":"CN"}, "city":{"names":{"en":"Guangzhou"}},
                "location":{"latitude":23.13, "longitude":113.26}}


def history():
    rows = []
    for p in SNAP["places"]:
        place = [p[k] for k in ("country", "region", "city", "lat", "lon")]
        rows.append(dict(p, day=SNAP["through"], place=storage.canonical(place)))
    return rows


class MapTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(
            executable_path=os.getenv("CHROMIUM", "/usr/bin/chromium"),
            args=["--disable-background-networking", "--disable-quic",
                  "--host-resolver-rules=MAP * ~NOTFOUND", "--no-proxy-server", "--disable-sync"],
            headless=True,
        )

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        storage.DB = Path(tmp.name) / "test.db"
        app.reader = Geo()
        storage.init()
        storage.import_history(history())
        self.posts = []
        self.errors = []
        self.offline = False
        self.snapshot_down = False
        self.lose_ack = False
        self.bad_stats = None
        self.last_stats = None
        self.stats_reads = 0
        self.defer_stats = False
        self.held = []

    def page(self, width=1400, init=None, javascript=True):
        c = self.browser.new_context(viewport={"width": width, "height": 880},
                                     is_mobile=width < 600, has_touch=width < 600,
                                     java_script_enabled=javascript, service_workers="block")
        self.addCleanup(c.close)
        c.route("**/*", self.intercept)
        c.route_web_socket("**/*", lambda socket: socket.close())
        if init:
            c.add_init_script(init)
        p = c.new_page()
        p.set_default_timeout(4000)
        p.on("pageerror", lambda err: self.errors.append(str(err)))
        return p

    def tearDown(self):
        self.assertEqual([], self.errors)

    def intercept(self, route):
        req = route.request
        u = urlsplit(req.url)
        if (u.netloc in (urlsplit(HOME).netloc, "preview.invalid") and u.path in STATIC
            and req.method == "GET"):
            if self.snapshot_down and u.path == "/visits/snapshot.json":
                return route.abort()
            return route.fulfill(path=STAGE / STATIC[u.path])
        if not (req.url in (API + "/api/visit", API + "/api/stats")):
            return route.abort()
        if req.method == "POST":
            self.posts.append(req.post_data_json)
        if self.offline:
            return route.abort()
        payload = req.post_data_buffer or b""
        env = dict(REQUEST_METHOD=req.method, PATH_INFO=u.path, HTTP_ORIGIN=req.headers.get("origin"),
                   REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="192.0.2.3", CONTENT_LENGTH=str(len(payload)),
                   CONTENT_TYPE=req.headers.get("content-type", ""))
        env["wsgi.input"] = io.BytesIO(payload)
        out = {}
        body = b"".join(app.application(
            env, lambda s, h: out.update(status=int(s.split()[0]), headers=dict(h))))
        if req.method == "POST" and self.lose_ack and len(self.posts) == 1:
            # Server committed, but client only sees a transient network failure.
            return route.abort()
        if u.path == "/api/stats" and req.method == "GET":
            self.stats_reads += 1
            self.last_stats = json.loads(body)
            if self.bad_stats:
                body = json.dumps(self.bad_stats).encode()
                out["headers"].pop("Content-Length", None)
            if self.defer_stats:
                self.held.append(lambda: route.fulfill(**out, body=body))
                return
        return route.fulfill(**out, body=body)

    def totals(self, p, views, countries):
        expect(p.locator("[data-views]")).to_have_text(str(views))
        expect(p.locator("[data-countries]")).to_have_text(str(countries))
        expect(p.locator(".atlas-map img")).to_have_js_property("complete", True)
        self.assertGreater(p.locator(".atlas-map img").evaluate("img => img.naturalWidth"), 0)

    def breakdown(self, p):
        p.locator("summary").filter(has_text="United States").click()
        seattle = p.locator("[data-list] details div").filter(has_text="Seattle")
        expect(seattle).to_have_count(1)
        expect(seattle.locator("b")).to_have_text("188")
        expect(p.locator("summary").filter(has_text="Location unavailable").locator("b")).to_have_text("1")
        self.assertEqual(289, sum(map(int, p.locator("summary b").all_text_contents())))
        titles = p.locator("[data-points] circle title").all_text_contents()
        self.assertEqual(18, len(titles))
        self.assertEqual(243, sum(int(re.search(r"(\d+) views?$", t)[1]) for t in titles))
        self.assertEqual(0, p.evaluate("document.documentElement.scrollWidth - innerWidth"))
        self.assertTrue(p.locator(".atlas-map").evaluate("""el=>{
            const a=el.querySelector('img').getBoundingClientRect();
            const b=el.querySelector('svg').getBoundingClientRect();
            return a.width>260 && ['x','y','width','height'].every(k=>Math.abs(a[k]-b[k])<1)
        }"""))

    def test_desktop_mobile_detail_no_write(self):
        for width in (390, 1400):
            with self.subTest(width=width):
                p = self.page(width)
                p.goto(MAP)
                expect(p.locator("[data-stamp]")).to_have_text("All-time views")
                self.totals(p, 289, 7)
                self.breakdown(p)
                expect(p.locator("[data-estimate]")).to_be_hidden()
                self.assertEqual([], self.posts)
                self.assertEqual(289, storage.statistics()["pageViews"])

    def test_api_and_snapshot_fallback(self):
        self.offline = True
        for self.snapshot_down in (False, True):
            p = self.page(390)
            p.goto(MAP, wait_until="networkidle")
            self.totals(p, 289, 7)
            expect(p.locator("[data-stamp]")).to_have_text("Through Dec 30, 2026")
            self.breakdown(p)
        self.assertEqual([], self.posts)

    def test_delayed_refresh_keeps_open_country_and_keyboard_focus(self):
        p = self.page()
        self.defer_stats = True
        with p.expect_response("**/visits/snapshot.json") as snapshot:
            p.goto(MAP)
        snapshot.value.finished()
        p.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(() => done(true))))")
        self.assertEqual(1, len(self.held))
        expect(p.locator("[data-stamp]")).to_have_text("Through Dec 30, 2026")
        summary = p.locator("summary").filter(has_text="United States")
        summary.focus()
        p.keyboard.press("Enter")
        expect(summary).to_be_focused()
        seattle = p.locator("[data-list] details div").filter(has_text="Seattle")
        expect(seattle).to_be_visible()
        self.held.pop()()
        expect(p.locator("[data-stamp]")).to_have_text("All-time views")
        expect(seattle).to_be_visible()
        expect(summary).to_be_focused()
        self.assertEqual([], self.posts)

    def test_invalid_live_data(self):
        p = self.page()
        for self.bad_stats in (dict(SNAP, pageViews=300),
                               dict(pageViews=1, places=[dict(SNAP["places"][0], views=1)])):
            p.goto(MAP, wait_until="networkidle")
            self.totals(p, 289, 7)
            expect(p.locator("[data-stamp]")).to_have_text("Through Dec 30, 2026")
        self.assertEqual([], self.posts)

    def test_normal_home_detail_then_return(self):
        p = self.page(390)
        p.goto(HOME)
        self.totals(p, 290, 8)
        self.assertEqual(1, len(self.posts))
        self.assertEqual({"id"}, set(self.posts[0]))
        self.assertEqual(4, UUID(self.posts[0]["id"]).version)
        self.assertIsNone(p.evaluate("key=>localStorage.getItem(key)", KEY))
        p.locator(".atlas-link").click()
        expect(p).to_have_url(MAP)
        self.totals(p, 290, 8)
        expect(p.locator("summary").filter(has_text="China").locator("b")).to_have_text("1")
        self.assertEqual(1, len(self.posts))
        p.goto(HOME)
        self.totals(p, 291, 8)
        self.assertEqual(2, len(self.posts))
        self.assertNotEqual(self.posts[0]["id"], self.posts[1]["id"])

    def test_retry_lost_response_one_view(self):
        self.lose_ack = True
        p = self.page()
        p.goto(HOME)
        self.totals(p, 290, 8)
        p.wait_for_timeout(2600)
        self.assertEqual(2, len(self.posts))
        self.assertEqual(self.posts[0], self.posts[1])
        self.assertEqual(290, storage.statistics()["pageViews"])

    def test_opt_in_repeat_month_and_revoke(self):
        p = self.page()
        p.goto(MAP)
        p.check("[data-opt-in]")
        self.assertEqual([], self.posts)
        self.assertIsNone(p.evaluate("key=>localStorage.getItem(key)", KEY))
        for n in (290,291):
            p.goto(HOME)
            self.totals(p, n, 8)
            expect(p.locator("[data-estimate]")).to_contain_text("1 opted-in browser since")
        self.assertEqual(self.posts[0]["browserId"], self.posts[1]["browserId"])
        self.assertEqual(1, storage.statistics()["uniqueBrowsers"])
        p.evaluate("key=>localStorage.setItem(key,'2000-01/'+localStorage.getItem(key).slice(8))",KEY)
        p.goto(HOME)
        self.totals(p, 292, 8)
        self.assertNotEqual(self.posts[1]["browserId"], self.posts[2]["browserId"])
        p.goto(MAP)
        p.uncheck("[data-opt-in]")
        for key in (KEY, CHOICE):
            self.assertIsNone(p.evaluate("k=>localStorage.getItem(k)", key))
        p.goto(HOME)
        self.totals(p, 293, 8)
        self.assertNotIn("browserId", self.posts[-1])

    def test_dnt_gpc_and_preview(self):
        for forced in ("Object.defineProperty(navigator,'doNotTrack',{value:'1'})",
                       "Object.defineProperty(window,'doNotTrack',{value:'1'})",
                       "Object.defineProperty(navigator,'globalPrivacyControl',{value:true})"):
            p = self.page(init=forced)
            p.goto(HOME)
            expect(p.locator("[data-stamp]")).to_have_text("All-time views")
            p.goto(MAP)
            expect(p.locator("[data-opt-in]")).to_be_disabled()
        p = self.page()
        p.goto("https://preview.invalid/", wait_until="networkidle")
        self.assertEqual([], self.posts)
        self.assertEqual(289, storage.statistics()["pageViews"])

    def test_no_local_storage(self):
        p = self.page(init="Object.defineProperty(window,'localStorage',{get(){throw Error('disabled')}})")
        p.goto(MAP)
        expect(p.locator("[data-opt-in]")).to_be_disabled()
        p.goto(HOME)
        self.totals(p, 290, 8)
        self.assertEqual({"id"}, set(self.posts[0]))

    def test_no_javascript(self):
        p = self.page(390, javascript=False)
        p.goto(MAP)
        self.totals(p, 289, 7)
        self.breakdown(p)
        self.assertEqual([], self.posts)
        self.assertEqual(0, self.stats_reads)


if __name__ == "__main__":
    unittest.main(verbosity=2)
