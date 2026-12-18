"""Tests for the JSON-LD checker: unit checks plus a fake store on localhost."""

import io
import json
import os
import sys
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import schema_checker as sc  # noqa: E402


def page(*blocks):
    scripts = "".join(f'<script type="application/ld+json">{b if isinstance(b, str) else json.dumps(b)}</script>'
                      for b in blocks)
    return f"<html><head>{scripts}</head><body></body></html>"


def offer(price="20.00", variant=1, availability="http://schema.org/InStock", **extra):
    o = {"@type": "Offer", "price": price, "priceCurrency": "USD", "availability": availability,
         "url": f"https://s.example/products/tee?variant={variant}", "sku": f"SKU{variant}"}
    o.update(extra)
    return o


FULL = {
    "@context": "http://schema.org/", "@type": "Product", "name": "Tee", "image": ["https://cdn/tee.jpg"],
    "description": "Soft tee", "brand": {"@type": "Brand", "name": "Acme"}, "gtin13": "1234567890123",
    "offers": [dict(offer(), shippingDetails={"@type": "OfferShippingDetails"},
                    hasMerchantReturnPolicy={"@type": "MerchantReturnPolicy"}),
               offer("25.00", 2)],
}
STORE = {"variants": [{"id": 1, "price": 2000, "available": True, "barcode": "1234567890123"},
                      {"id": 2, "price": 2500, "available": True, "barcode": ""}]}


def issues(html, store=None):
    return {f.issue: f for f in sc.check_product("u", html, store)}


class CheckTest(unittest.TestCase):
    def test_clean_product(self):
        self.assertEqual(issues(page(FULL), STORE), {})

    def test_missing_schema_and_invalid_json(self):
        found = issues(page('{"@type": "Product", "name": "x",}'))
        self.assertIn("json_ld_invalid", found)
        self.assertIn("product_schema_missing", found)

    def test_raw_newline_in_string_is_tolerated(self):
        broken = json.dumps(FULL).replace("Soft tee", "Soft\ntee")
        self.assertEqual(issues(page(broken), STORE), {})

    def test_required_fields(self):
        bare = {"@type": "Product", "offers": {"@type": "Offer", "price": "0"}}
        found = issues(page(bare))
        for name in ("name_missing", "image_missing", "price_zero", "currency_missing", "availability_missing",
                     "brand_missing", "identifiers_missing", "sku_missing"):
            self.assertIn(name, found)
        self.assertEqual(found["price_zero"].level, "error")
        self.assertIn("offers_missing", issues(page({"@type": "Product", "name": "x", "image": "i"})))

    def test_duplicate_blocks_and_graph(self):
        app_block = {"@type": "Product", "name": "Tee", "aggregateRating": {"ratingValue": 5}}
        found = issues(page({"@graph": [{"@type": "WebSite"}, FULL]}, app_block), STORE)
        self.assertIn("product_schema_duplicate", found)
        self.assertNotIn("offers_missing", found)  # checks the block that has offers

    def test_product_group(self):
        group = {"@type": "ProductGroup", "name": "Tee", "image": "i", "brand": "Acme",
                 "description": "d", "hasVariant": [
                     {"@type": "Product", "name": "Tee S", "gtin": "1", "offers": offer()},
                     {"@type": "Product", "name": "Tee M", "offers": offer("25.00", 2)}]}
        found = issues(page(group), STORE)
        self.assertNotIn("product_schema_duplicate", found)
        self.assertNotIn("identifiers_missing", found)
        self.assertNotIn("price_mismatch", found)

    def test_store_mismatches(self):
        stale = dict(FULL, offers=[offer("18.00"), offer("25.00", 2, "http://schema.org/OutOfStock")])
        found = issues(page(stale), STORE)
        self.assertIn("schema 18, store 20", found["price_mismatch"].detail)
        self.assertIn("variant 2: schema outofstock, store available", found["availability_mismatch"].detail)

    def test_aggregate_offer_and_barcode_hint(self):
        agg = dict(FULL, gtin13=None, offers={"@type": "AggregateOffer", "lowPrice": "15", "highPrice": "25",
                                              "priceCurrency": "USD", "availability": "InStock"})
        found = issues(page(agg), STORE)
        self.assertIn("lowPrice 15, store lowest 20", found["price_mismatch"].detail)
        self.assertIn("1234567890123", found["identifiers_missing"].detail)

    def test_sold_out_but_schema_in_stock(self):
        sold = {"variants": [{"id": 9, "price": 2000, "available": False}]}
        plain = dict(FULL, offers={"@type": "Offer", "price": "20", "priceCurrency": "USD",
                                   "availability": "https://schema.org/InStock"})
        self.assertIn("availability_mismatch", issues(page(plain), sold))


class FakeStore(BaseHTTPRequestHandler):
    def do_GET(self):
        base = f"http://{self.headers['Host']}"
        ns = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
        image_ns = 'xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"'
        routes = {
            "/sitemap.xml": ("application/xml", f"<sitemapindex {ns}>"
                             f"<sitemap><loc>{base}/sitemap_pages_1.xml</loc></sitemap>"
                             f"<sitemap><loc>{base}/sitemap_products_1.xml?from=1</loc></sitemap></sitemapindex>"),
            "/sitemap_products_1.xml": ("application/xml", f"<urlset {ns} {image_ns}>"
                                        f"<url><loc>{base}/</loc></url>"
                                        f"<url><loc>{base}/products/tee</loc><image:image><image:loc>"
                                        f"https://cdn.example/products/tee.jpg</image:loc></image:image></url>"
                                        f"<url><loc>{base}/products/gone</loc></url></urlset>"),
            "/products/tee": ("text/html", page(FULL)),
            "/products/tee.js": ("application/json", json.dumps(STORE)),
        }
        path = self.path.split("?")[0]
        if path not in routes:
            self.send_response(404)
            self.end_headers()
            return
        ctype, body = routes[path]
        data = body.encode()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class StoreTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeStore)
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_store_run(self):
        pages, findings = sc.check_store(self.base, delay=0, timeout=5)
        self.assertEqual(pages, [f"{self.base}/products/tee", f"{self.base}/products/gone"])
        self.assertEqual([(f.url.rsplit("/", 1)[-1], f.issue) for f in findings], [("gone", "page_error")])

    def test_cli(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = sc.main([f"{self.base}/products/tee", "--out", "-", "--quiet"])
        self.assertEqual(code, 0)
        self.assertEqual(out.getvalue().strip(), "url,level,issue,detail")
        self.assertIn("1 products checked, 1 without errors", err.getvalue())


if __name__ == "__main__":
    unittest.main()
