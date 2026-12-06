"""Profile Check always uses https; actor URL can be checked too."""
import json
import os
import sys
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import fb_to_bonfire as conv  # noqa: E402

WEB = HERE.parent / "web"
sys.path.insert(0, str(WEB))


class ForceHttps(unittest.TestCase):
    def test_http_rewritten(self):
        self.assertEqual(
            conv.force_https_url("http://b.example.org/pub/person/01ABC"),
            "https://b.example.org/pub/person/01ABC")

    def test_https_left(self):
        u = "https://b.example.org/pub/person/01ABC"
        self.assertEqual(conv.force_https_url(u), u)

    def test_webfinger_url_is_https(self):
        # Intercept: the request URL must be https, never http.
        seen = []
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                self.send_response(404)
                self.end_headers()
                self.wfile.write(b"{}")
            def log_message(self, *a):
                pass
        # We can't easily intercept urllib's host, so just assert the URL builder
        # by calling webfinger_lookup against a host that won't be reached if
        # scheme were wrong... Instead parse the function's constructed URL via a fake.
        import io, contextlib
        # Call with a clearly fake host; it will error, but we check source.
        src = (HERE.parent / "fb_to_bonfire.py").read_text()
        self.assertIn('url = f"https://{host}/.well-known/webfinger', src)
        self.assertNotIn('url = f"http://{host}/.well-known/webfinger', src)
        self.assertIn("class _HttpsOnlyRedirect", src)


class LiveHttps(unittest.TestCase):
    """Optional: hits the real instance when FB2BONFIRE_LIVE_HOST is set."""

    def test_live(self):
        host = os.environ.get("FB2BONFIRE_LIVE_HOST")
        handle = os.environ.get("FB2BONFIRE_LIVE_HANDLE")
        if not host or not handle:
            self.skipTest("no live host")
        r = conv.webfinger_lookup(handle)
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["actor"].startswith("https://"), r)
        a = conv.actor_lookup(r["actor"])
        self.assertTrue(a["ok"], a)
        self.assertEqual(a["actor"], r["actor"])
        http_a = conv.actor_lookup(r["actor"].replace("https://", "http://", 1))
        self.assertTrue(http_a["ok"], http_a)
        self.assertEqual(http_a["actor"], r["actor"])


class WebPrefix(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import app as webapp
        from pathlib import Path as P
        import tempfile
        webapp.S.data_dir = P(tempfile.mkdtemp()) / "data"
        (webapp.S.data_dir / "uploads").mkdir(parents=True)
        (webapp.S.data_dir / "jobs").mkdir(parents=True)
        webapp.S.max_upload = 10_000_000
        webapp.S.local_dir = None
        webapp.S.keep_hours = 24
        webapp.S.password = None
        webapp.S.user = "fb2bonfire"
        cls.httpd = HTTPServer(("127.0.0.1", 0), webapp.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.t = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.t.start()
        cls.base = f"http://127.0.0.1:{cls.port}"

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()

    def json(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"} if data else {})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                st = r.status
        except urllib.error.HTTPError as e:
            raw = e.read()
            st = e.code
        if path.rstrip("/").endswith((".html",)) or path in ("/fb2bonfire",) or not path.startswith("/api") and "/api/" not in path:
            return st, {"_html": raw[:20].decode("utf-8", "replace")}
        return st, json.loads(raw or b"{}")

    def test_config_and_prefixed_lookup_route(self):
        st, j = self.json("GET", "/api/config")
        self.assertEqual(st, 200, j)
        self.assertEqual(j.get("default_bonfire_url"), "")
        st, j = self.json("GET", "/fb2bonfire/api/config")
        self.assertEqual(st, 200, j)
        st, j = self.json("GET", "/fb2bonfire")
        self.assertEqual(st, 200)
        st, j = self.json("POST", "/fb2bonfire/api/lookup", {"handle": "not a handle"})
        self.assertEqual(st, 200, j)
        self.assertFalse(j["ok"])
        self.assertEqual(j["status"], "bad_handle")
        st, j = self.json("POST", "/api/lookup", {"actor": "ftp://nope/x"})
        self.assertEqual(st, 200, j)
        self.assertEqual(j["status"], "bad_actor")

    def test_index_has_actor_check_and_apiUrl(self):
        html = (WEB / "index.html").read_text()
        self.assertIn('id="lookupActor"', html)
        self.assertIn("function apiUrl", html)
        self.assertIn("Checking over https", html)


if __name__ == "__main__":
    unittest.main()
