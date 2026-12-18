"""Tests for the speed audit against a fake storefront on localhost."""

import csv
import gzip
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import speed_audit as sa  # noqa: E402

BIG_JS = ("var x = " + json.dumps(["a" * 50] * 2000) + ";").encode()  # ~100 KB, compresses well


def home_html(base):
    urls = json.dumps([f"{base}/apps/reviews.js?shop=s.myshopify.com", f"{base}/apps/gone.js?shop=s"])
    return f"""<html><head>
<link rel="stylesheet" href="/cdn/shop/t/3/assets/base.css">
<link rel="stylesheet" href="http://127.0.0.1:1/font.css">
<script src="/cdn/shop/t/3/assets/jquery-3.6.0.min.js"></script>
<script src="/cdn/shop/t/3/assets/global.js" defer></script>
<script src="/cdn/shopifycloud/storefront.js" async></script>
<script src="/cdn/extensions/0a1b2c3d-1111/judgeme-reviews-42/assets/widget.js" defer></script>
<script src="/cdn/extensions/0a1b2c3d-2222/old-popup-7/assets/popup.js" defer></script>
<script>(function(){{function asyncLoad(){{var urls = {urls};}}}})();</script>
</head><body>
<header><nav><img src="/menu-promo.jpg" alt="Promo" loading="lazy" width="1" height="1"></nav>
<img src="/brand.png" alt="Store logo" width="100" height="40"></header>
<main><img src="/hero.jpg" alt="Hero" loading="lazy">
<img src="/b.jpg" alt="b" width="10" height="10">
</main><script src="/assets/jquery.min.js" async></script>
</body></html>"""


class FakeStore(BaseHTTPRequestHandler):
    def do_GET(self):
        base = f"http://{self.headers['Host']}"
        path = self.path.split("?")[0]
        if path in ("/", "/collections/all"):
            body, ctype = home_html(base).encode(), "text/html"
        elif path == "/products.json":
            products = [{"handle": "content-block"}, {"handle": "tee", "images": [{}]}]
            body, ctype = json.dumps({"products": products}).encode(), "application/json"
        elif path == "/products/tee":
            body, ctype = b"<html><head></head><body><img src='/p.jpg' width='1' height='1'></body></html>", "text/html"
        elif path.endswith(".js") and "gone" not in path and "old-popup" not in path:
            body, ctype = BIG_JS, "application/javascript"
        elif path.endswith(".css"):
            body, ctype = b"body{margin:0}" * 100, "text/css"
        else:
            self.send_response(404)
            self.end_headers()
            return
        gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
        data = gzip.compress(body) if gz else body
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class SpeedAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeStore)
        cls.host = f"127.0.0.1:{cls.server.server_port}"
        cls.base = f"http://{cls.host}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.page = sa.load_page(cls.base + "/", cls.host, 5, {})
        cls.findings = sa.page_findings(cls.page, cls.host)
        cls.by_issue = {}
        for level, issue, detail in cls.findings:
            cls.by_issue.setdefault(issue, []).append((level, detail))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_sources_and_sizes(self):
        sources = {a.url.split("/")[-1].split("?")[0]: a.source for a in self.page.assets}
        self.assertEqual(sources["jquery-3.6.0.min.js"], "theme")
        self.assertEqual(sources["storefront.js"], "shopify")
        self.assertEqual(sources["widget.js"], "app-embed")
        self.assertEqual(sources["reviews.js"], "scripttag")
        self.assertEqual(sources["font.css"], "third-party")
        jq = next(a for a in self.page.assets if a.url.endswith("jquery-3.6.0.min.js"))
        self.assertLess(jq.fetched.transfer, jq.fetched.size / 5)  # measured gzip, not unpacked size
        summary = dict((s, n) for s, n, _ in sa.source_summary(self.page))
        self.assertIn("app-embed: judgeme-reviews", summary)

    def test_findings(self):
        blocking = [d for _, d in self.by_issue["render_blocking_script"]]
        self.assertEqual(len(blocking), 1)
        self.assertIn("jquery-3.6.0.min.js", blocking[0])
        dead = " ".join(d for _, d in self.by_issue["dead_app_script"])
        self.assertIn("gone.js", dead)
        self.assertIn("old-popup", dead)
        self.assertEqual(self.by_issue["dead_app_script"][0][0], "error")
        self.assertIn("render_blocking_css", self.by_issue)
        self.assertIn("jquery loaded 2 times", self.by_issue["duplicate_library"][0][1])
        self.assertIn("hero.jpg", self.by_issue["lcp_image_lazy"][0][1])
        self.assertIn("1 of 4 images", self.by_issue["images_missing_dimensions"][0][1])
        self.assertNotIn("js_heavy", self.by_issue)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            out, res = os.path.join(tmp, "f.csv"), os.path.join(tmp, "r.csv")
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = sa.main([self.base, "--out", out, "--resources", res, "--timeout", "5"])
            self.assertEqual(code, 0)
            text = stdout.getvalue()
            self.assertIn(f"{self.base}/products/tee", text)
            self.assertIn("3 pages", text)
            with open(res, encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertTrue(any(r["source"] == "scripttag" and r["status"] == "404" for r in rows))


if __name__ == "__main__":
    unittest.main()
