"""Tests against a fake /products.json served on localhost."""

import io
import json
import os
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import catalog_audit  # noqa: E402

LONG_TEXT = "<p>" + " ".join(["word"] * 40) + "</p>"
BIG = {"src": "https://cdn.example/a.jpg", "width": 2000, "height": 2000}


def variant(title="Default Title", price="20.00", compare=None, sku="SKU", grams=500, available=True, image=None):
    return {"title": title, "price": price, "compare_at_price": compare, "sku": sku, "grams": grams,
            "requires_shipping": True, "available": available, "featured_image": image}


def product(handle, **kw):
    base = {
        "id": hash(handle) % 10**6, "title": handle.replace("-", " ").title(), "handle": handle,
        "body_html": LONG_TEXT, "product_type": "Shoes", "tags": ["new"], "images": [BIG],
        "options": [{"name": "Title", "values": ["Default Title"]}], "variants": [variant(sku=handle)],
    }
    base.update(kw)
    return base


PRODUCTS = [
    product("good"),
    product("bare", body_html="", product_type="", tags=[], images=[]),
    product("thin", body_html="<p>Nice <b>shoe</b>.</p><style>.x{color:red}</style>",
            images=[BIG, {"src": "s.jpg", "width": 400, "height": 600}]),
    product("priced", variants=[variant("S", "0.00", sku="P-S"), variant("M", "50.00", "50.00", sku="P-M"),
                                variant("L", "50.00", "70.00", sku="")]),
    product("dupe-a", variants=[variant(sku="SAME")]),
    product("dupe-b", variants=[variant(sku="SAME", grams=0, available=False)]),
    product("colours", images=[BIG, BIG],
            options=[{"name": "Color", "values": ["Red", "Blue"]}],
            variants=[variant("Red", sku="C-R"), variant("Blue", sku="C-B")]),
    product("twin", title="Same Name"),
    product("twin-2", title="same name"),
]


class FakeStore(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if self.headers["Host"].startswith("localhost"):  # a store with a password page
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/password")
            self.end_headers()
            return
        if url.path == "/products.json":
            q = parse_qs(url.query)
            limit, page = int(q["limit"][0]), int(q["page"][0])
            body = json.dumps({"products": PRODUCTS[(page - 1) * limit: page * limit]}).encode()
            ctype = "application/json"
        else:
            body, ctype = b"<html>password</html>", "text/html"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class CatalogAuditTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeStore)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        self._page_size = catalog_audit.PAGE_SIZE
        catalog_audit.PAGE_SIZE = 2  # forces 5 pages, so paging is tested

    def tearDown(self):
        catalog_audit.PAGE_SIZE = self._page_size

    def test_paging_and_issues(self):
        products = catalog_audit.fetch_products(self.base, timeout=5, delay=0)
        self.assertEqual(len(products), len(PRODUCTS))
        issues = catalog_audit.audit(products, self.base)
        found = {(h, i) for h, _, i, _ in issues}
        detail = {(h, i): d for h, _, i, d in issues}

        self.assertFalse([i for h, i in found if h == "good"])
        for issue in ("no_images", "description_missing", "product_type_missing", "tags_missing"):
            self.assertIn(("bare", issue), found)
        self.assertIn(("thin", "description_short"), found)
        self.assertEqual(detail[("thin", "description_short")], "2 words")
        self.assertIn("400x600", detail[("thin", "image_low_res")])
        self.assertIn("S", detail[("priced", "price_zero")])
        self.assertIn("1 of 3", detail[("priced", "compare_at_not_higher")])
        self.assertIn(("priced", "sku_missing"), found)
        self.assertIn(("dupe-a", "sku_duplicate"), found)
        self.assertIn("dupe-a", detail[("dupe-b", "sku_duplicate")])
        self.assertIn(("dupe-b", "weight_missing"), found)
        self.assertIn(("dupe-b", "sold_out"), found)
        self.assertIn(("colours", "variant_images_missing"), found)
        self.assertIn(("twin", "title_duplicate"), found)
        self.assertIn(("twin-2", "title_duplicate"), found)

    def test_cli_writes_csv(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = catalog_audit.main([self.base, "--out", "-", "--delay", "0", "--quiet"])
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "handle,url,issue,detail")
        self.assertIn(f"{self.base}/products/bare", out.getvalue())
        self.assertIn("9 products", err.getvalue())

    def test_password_page(self):
        err = io.StringIO()
        with redirect_stderr(err):
            code = catalog_audit.main([f"http://localhost:{self.server.server_port}", "--quiet", "--delay", "0"])
        self.assertEqual(code, 2)
        self.assertIn("password page", err.getvalue())


if __name__ == "__main__":
    unittest.main()
