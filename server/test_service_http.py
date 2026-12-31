"""Smoke-test the counter over loopback with disposable data and no external lookups."""
from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from uuid import uuid4
from wsgiref.simple_server import make_server, WSGIRequestHandler

import app
import storage


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


class LocalGeo:
    def get(self, ip):
        return {"country": {"iso_code": "CN"}, "city": {"names": {"en": "Guangzhou"}},
                "location": {"latitude": 23.13, "longitude": 113.26}}


class ServiceHTTP(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        for change in (patch.object(storage, "DB", Path(temp.name) / "test.db"),
                       patch.object(app, "reader", LocalGeo())):
            change.start()
            self.addCleanup(change.stop)
        storage.init()
        with patch("socket.getfqdn", return_value="localhost"):
            self.server = make_server("127.0.0.1", 0, app.application, handler_class=QuietHandler)
        self.addCleanup(self.server.server_close)
        worker = Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)
        worker.start()
        self.addCleanup(worker.join, 3)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, status, headers=None, data=None):
        client = HTTPConnection(*self.server.server_address, timeout=4)
        try:
            client.request(method, path, body=json.dumps(data) if data else None, headers=headers or {})
            response = client.getresponse()
            body = response.read()
            self.assertEqual(response.status, status, (method, path, body[:160]))
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            allowed = app.ORIGIN if (headers or {}).get("Origin") == app.ORIGIN else None
            self.assertEqual(response.getheader("Access-Control-Allow-Origin"), allowed)
            if status == 204:
                self.assertEqual(body, b"")
            return json.loads(body) if body else None
        finally:
            client.close()

    def test_install_and_retry(self):
        self.request("GET", "/healthz", 503)
        storage.import_history([dict(day="2026-10-27", place=storage.canonical(app.UNKNOWN),
                                     country="XX", region="", city="", lat=None, lon=None, views=3)])
        self.assertEqual(self.request("GET", "/healthz", 200), {"ready": True})
        origin = {"Origin": app.ORIGIN}
        self.request("GET", "/api/stats", 403, {"Origin": "https://untrusted.invalid"})
        self.request("OPTIONS", "/api/visit", 204, origin)
        self.assertEqual(self.request("GET", "/api/stats", 200, origin)["pageViews"], 3)
        headers = {**origin, "Content-Type": "text/plain;charset=UTF-8", "X-Real-IP": "192.0.2.2"}
        event = {"id": str(uuid4())}
        for _ in range(2):
            self.request("POST", "/api/visit", 204, headers, event)
        result = self.request("GET", "/api/stats", 200, origin)
        self.assertEqual((result["pageViews"], result["countryCount"]), (4, 1))
        self.assertIn(dict(country="CN", region="", city="Guangzhou", lat=23, lon=113, views=1),
                      result["places"])

    def test_no_writes_for_opt_out_or_missing_proxy_address(self):
        headers = {"Origin": app.ORIGIN, "Content-Type": "application/json"}
        for extra, status in [({}, 400), ({"X-Real-IP": "invalid"}, 400),
                              ({"X-Forwarded-For": "192.0.2.1"}, 400),
                              ({"X-Real-IP": "192.0.2.1", "DNT": "1"}, 204),
                              ({"X-Real-IP": "192.0.2.1", "Sec-GPC": "1"}, 204),
                              ({"X-Real-IP": "192.0.2.1", "Origin": "https://untrusted.invalid"}, 403)]:
            with self.subTest(extra=extra):
                self.request("POST", "/api/visit", status, {**headers, **extra},
                             {"id": str(uuid4()), "browserId": str(uuid4())})
        result = self.request("GET", "/api/stats", 200, {"Origin": app.ORIGIN})
        self.assertEqual((result["pageViews"], result["uniqueBrowsers"]), (0, 0))
        with storage.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM retry").fetchone()[0], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
