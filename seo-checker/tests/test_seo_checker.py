"""Tests against a fake store served on localhost."""

import io
import os
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import seo_checker  # noqa: E402

LONG_TITLE = "A very long product title that goes well past the sixty character limit"


def page(title="", description="", body=""):
    head = f"<title>{title}</title>" if title else ""
    if description:
        head += f'<meta name="description" content="{description}">'
    return f"<html><head>{head}</head><body>{body}</body></html>"


PAGES = {
    "/": page(
        "Home | Store",
        "Welcome to the store.",
        '<h1>Store</h1><svg><title>cart icon</title></svg>'
        '<a href="/products/good">Good</a> <a href="/products/no-meta#reviews">No meta</a> '
        '<a href="/collections/all?page=2">All</a> <a href="/products/gone">Gone</a> '
        '<a href="/cart">Cart</a> <a href="https://elsewhere.example/">Other site</a>',
    ),
    "/products/good": page(
        "Good product | Store",
        "A good product.",
        '<h1>Good</h1><img src="/a.jpg" alt="A good product">',
    ),
    "/products/no-meta": page(
        LONG_TITLE,
        "",
        '<h1>One</h1><h1>Two</h1><img src="/b.jpg"><img src="/c.jpg" alt="  ">',
    ),
    "/collections/all": page("Home | Store", "Welcome to the store.", "<p>No heading</p>"),
    "/pages/only-in-sitemap": page("", "Sitemap page.", "<h1>Hidden</h1>"),
}

SITEMAP_INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>{base}/sitemap_pages.xml</loc></sitemap>
</sitemapindex>"""

SITEMAP_PAGES = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{base}/pages/only-in-sitemap</loc></url>
  <url><loc>{base}/pages/deleted</loc></url>
</urlset>"""


class FakeStore(BaseHTTPRequestHandler):
    def _respond(self, send_body):
        path = self.path.split("?")[0]
        base = f"http://{self.headers['Host']}"
        if path == "/sitemap.xml":
            status, ctype, body = 200, "application/xml", SITEMAP_INDEX.format(base=base)
        elif path == "/sitemap_pages.xml":
            status, ctype, body = 200, "application/xml", SITEMAP_PAGES.format(base=base)
        elif path in PAGES:
            status, ctype, body = 200, "text/html; charset=utf-8", PAGES[path]
        else:
            status, ctype, body = 404, "text/html", "<h1>Not found</h1>"
        data = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if send_body:
            self.wfile.write(data)

    def do_GET(self):
        self._respond(True)

    def do_HEAD(self):
        self._respond(False)

    def log_message(self, *args):
        pass


class SeoCheckerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeStore)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_finds_issues(self):
        report = seo_checker.check_site(self.base, delay=0, timeout=5)
        found = {(url.replace(self.base, ""), issue) for url, issue, _ in report.issues}

        self.assertIn(("/products/no-meta", "title_too_long"), found)
        self.assertIn(("/products/no-meta", "meta_description_missing"), found)
        self.assertIn(("/products/no-meta", "h1_multiple"), found)
        self.assertIn(("/products/no-meta", "img_missing_alt"), found)
        self.assertIn(("/", "title_duplicate"), found)
        self.assertIn(("/collections/all", "title_duplicate"), found)
        self.assertIn(("/collections/all", "meta_description_duplicate"), found)
        self.assertIn(("/collections/all", "h1_missing"), found)
        self.assertIn(("/pages/only-in-sitemap", "title_missing"), found)
        self.assertIn(("/products/gone", "broken_link"), found)
        self.assertIn(("/pages/deleted", "sitemap_url_error"), found)

        # Clean page, the SVG <title>, /cart and other sites raise nothing.
        self.assertFalse([i for u, i in found if u == "/products/good"])
        self.assertNotIn(("/", "title_missing"), found)
        self.assertFalse([u for u, _ in found if "cart" in u or "elsewhere" in u])

        alt = next(d for u, i, d in report.issues if i == "img_missing_alt")
        self.assertTrue(alt.startswith("2 images"))

    def test_cli_writes_csv(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = seo_checker.main([self.base, "--out", "-", "--delay", "0", "--quiet"])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "url,issue,detail")
        self.assertTrue(any(",broken_link," in line for line in lines))
        self.assertIn("pages checked", err.getvalue())

    def test_unreachable_site(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = seo_checker.main(["http://127.0.0.1:1", "--quiet", "--timeout", "2"])
        self.assertEqual(code, 2)
        self.assertIn("cannot open", err.getvalue())


if __name__ == "__main__":
    unittest.main()
