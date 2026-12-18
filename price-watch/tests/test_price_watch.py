"""Tests for price-watch: snapshot diffs, plus two runs against a fake store."""

import copy
import csv
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import price_watch as pw  # noqa: E402


def v(vid, title="Default Title", price="20.00", compare=None, available=True):
    return {"id": vid, "title": title, "price": price, "compare_at_price": compare, "available": available,
            "sku": f"S{vid}"}


BEFORE = [
    {"handle": "tee", "title": "Tee", "variants": [v(1, "S"), v(2, "M"), v(3, "L")]},
    {"handle": "mug", "title": "Mug", "variants": [v(10, price="12.00")]},
    {"handle": "cap", "title": "Cap", "variants": [v(20, price="15.00", compare="20.00")]},
    {"handle": "old", "title": "Old thing", "variants": [v(30)]},
]
AFTER = [
    {"handle": "tee", "title": "Tee", "variants": [v(1, "S", "16.00", "20.00"), v(2, "M", available=False),
                                                   v(4, "XL", "22.00")]},
    {"handle": "mug", "title": "Mug", "variants": [v(10, price="13.50")]},
    {"handle": "cap", "title": "Cap", "variants": [v(20, price="20.00")]},
    {"handle": "new", "title": "New thing", "variants": [v(40, price="9.00")]},
]
CATALOG = {"products": BEFORE}


class FakeStore(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlparse(self.path)
        if url.path != "/products.json":
            self.send_response(404)
            self.end_headers()
            return
        q = parse_qs(url.query)
        limit, page = int(q["limit"][0]), int(q["page"][0])
        body = json.dumps({"products": CATALOG["products"][(page - 1) * limit: page * limit]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class DiffTest(unittest.TestCase):
    def snap(self, products):
        out = {}
        for p in products:
            for var in p["variants"]:
                out[str(var["id"])] = {"handle": p["handle"], "product": p["title"],
                                       "variant": "" if var["title"] == "Default Title" else var["title"],
                                       "price": var["price"], "compare_at": var["compare_at_price"],
                                       "available": var["available"], "sku": var["sku"]}
        return out

    def test_diff(self):
        changes = pw.diff(self.snap(BEFORE), self.snap(AFTER))
        got = [(c["change"], c["handle"], c["variant"], c["old"], c["new"], c["percent"]) for c in changes]
        self.assertEqual(got, [
            ("price_down", "tee", "S", "20.00", "16.00", "-20.0"),
            ("price_up", "cap", "", "15.00", "20.00", "+33.3"),
            ("price_up", "mug", "", "12.00", "13.50", "+12.5"),
            ("sale_started", "tee", "S", "20.00", "16.00", "-20.0"),
            ("sale_ended", "cap", "", "15.00", "20.00", ""),
            ("sold_out", "tee", "M", "", "", ""),
            ("new_product", "new", "", "", "9.00", ""),
            ("removed_product", "old", "", "20.00", "", ""),
            ("new_variant", "tee", "XL", "", "22.00", ""),
            ("removed_variant", "tee", "L", "20.00", "", ""),
        ])

    def test_no_changes(self):
        self.assertEqual(pw.diff(self.snap(BEFORE), self.snap(copy.deepcopy(BEFORE))), [])


class WatchTest(unittest.TestCase):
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
        self._page_size = pw.PAGE_SIZE
        pw.PAGE_SIZE = 3  # two pages per run

    def tearDown(self):
        pw.PAGE_SIZE = self._page_size
        CATALOG["products"] = BEFORE

    def test_two_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            data, log = os.path.join(tmp, "data"), os.path.join(tmp, "changes.csv")
            out = io.StringIO()
            with redirect_stdout(out):
                self.assertEqual(pw.main([self.base, "--data", data, "--changes", log, "--delay", "0"]), 0)
                self.assertIn("baseline saved: 4 products, 6 variants", out.getvalue())
                self.assertFalse(os.path.exists(log))
                CATALOG["products"] = AFTER
                self.assertEqual(pw.main([self.base, "--data", data, "--changes", log, "--delay", "0"]), 0)
                # an unreachable store does not touch the others or the saved snapshots
                self.assertEqual(pw.main(["http://127.0.0.1:1", "--data", data, "--changes", log,
                                          "--timeout", "2"]), 1)
            with open(log, encoding="utf-8") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(len(rows), 10)
            self.assertEqual(rows[0]["change"], "price_down")
            self.assertEqual(rows[0]["url"], f"{self.base}/products/tee")
            self.assertIn("price_down: Tee (S): 20.00 -> 16.00 (-20.0%)", out.getvalue())
            self.assertIn("failed", out.getvalue())


if __name__ == "__main__":
    unittest.main()
