"""Tests for the redirect mapper, using local files only."""

import csv
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import redirect_mapper as rm  # noqa: E402

NEW_SITEMAP = """<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"
        xmlns:image="http://www.google.com/schemas/sitemap-image/1.1">
  <url><loc>https://store.example/</loc></url>
  <url><loc>https://store.example/products/photo-frame</loc>
    <image:image><image:loc>https://cdn.example/s/files/products/contact-form.jpg</image:loc></image:image></url>
  <url><loc>https://store.example/products/blue-cotton-shirt</loc></url>
  <url><loc>https://store.example/products/red-wool-hat</loc></url>
  <url><loc>https://store.example/collections/hats</loc></url>
  <url><loc>https://store.example/products/hats</loc></url>
  <url><loc>https://store.example/pages/about-us</loc></url>
  <url><loc>https://store.example/blogs/news/summer-sale-2024</loc></url>
  <url><loc>https://store.example/products/green-socks</loc></url>
  <url><loc>https://store.example/collections/green-socks</loc></url>
  <url><loc>https://store.example/products/leather-wallet-brown</loc></url>
  <url><loc>https://store.example/products/leather-wallet-black</loc></url>
</urlset>"""

OLD_URLS = [
    "https://old.example/",                                 # home: nothing to do
    "https://old.example/index.php",                        # home file
    "https://old.example/product/blue-cotton-shirt.html",   # exact slug
    "https://old.example/shop/item/123-red-wool-hat",       # reserved /shop path
    "https://old.example/catalog/hats/",                    # prefers the collection
    "https://old.example/p/red_wool_hats",                  # fuzzy
    "https://old.example/about-us.php",                     # exact slug, page
    "https://old.example/blog/summer-sale-2024",            # article
    "https://old.example/green-socks",                      # ambiguous: product and collection
    "https://old.example/leather-wallet",                   # two close matches
    "https://old.example/contact-form",                     # nothing similar
    "https://old.example/products/blue-cotton-shirt",       # already exists on new store
    "https://old.example/product/blue-cotton-shirt.html",   # duplicate input
    "https://old.example/search.php?q=hat",                 # keeps query, no match
]


class MappingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        new = rm.urls_from_sitemap(NEW_SITEMAP.encode(), timeout=1)
        cls.result = rm.map_redirects(OLD_URLS, new)
        cls.redirects = dict(cls.result.redirects)
        cls.review = {r[0]: r for r in cls.result.review}

    def test_matches(self):
        r = self.redirects
        self.assertEqual(r["/index.php"], "/")
        self.assertEqual(r["/product/blue-cotton-shirt.html"], "/products/blue-cotton-shirt")
        self.assertEqual(r["/catalog/hats"], "/collections/hats")
        self.assertEqual(r["/p/red_wool_hats"], "/products/red-wool-hat")
        self.assertEqual(r["/about-us.php"], "/pages/about-us")
        self.assertEqual(r["/blog/summer-sale-2024"], "/blogs/news/summer-sale-2024")

    def test_review(self):
        v = self.review
        self.assertIn("reserved", v["/shop/item/123-red-wool-hat"][3])
        self.assertIn("same slug on several", v["/green-socks"][3])
        self.assertIn("several close matches", v["/leather-wallet"][3])
        self.assertIn("no similar", v["/contact-form"][3])  # not matched to an <image:loc> file
        self.assertIn("/search.php", v)  # query dropped by default
        for old in v:
            self.assertNotIn(old, self.redirects)

    def test_unchanged_and_duplicates(self):
        self.assertEqual(self.result.unchanged, 2)  # "/" and the existing product path
        froms = [f for f, _ in self.result.redirects]
        self.assertEqual(len(froms), len(set(froms)))

    def test_fallback(self):
        new = rm.urls_from_sitemap(NEW_SITEMAP.encode(), timeout=1)
        result = rm.map_redirects(OLD_URLS, new, fallback="/collections/all")
        redirects = dict(result.redirects)
        self.assertEqual(redirects["/contact-form"], "/collections/all")
        self.assertNotIn("/shop/item/123-red-wool-hat", redirects)  # still not allowed

    def test_keep_query(self):
        new = rm.urls_from_sitemap(NEW_SITEMAP.encode(), timeout=1)
        old = ["https://old.example/index.php?route=product&id=7", "https://old.example/index.php?route=about"]
        result = rm.map_redirects(old, new, keep_query=True)
        self.assertEqual(len(result.redirects) + len(result.review), 2)
        self.assertEqual(len(rm.map_redirects(old, new).redirects), 1)  # both collapse to /index.php

    def test_slug_and_kind(self):
        self.assertEqual(rm.slug_key("/en/Product/123-Blue_Shirt.HTML"), "blue-shirt")
        self.assertEqual(rm.slug_key("/2024/05/"), "")
        self.assertEqual(rm.kind_of("/products/x"), "product")
        self.assertEqual(rm.kind_of("/category/shoes/"), "collection")
        self.assertIsNone(rm.kind_of("/green-socks"))
        self.assertTrue(rm.is_blocked("/cart/add"))
        self.assertFalse(rm.is_blocked("/shopping-guide"))


class CliTest(unittest.TestCase):
    def test_files_in_and_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            old = os.path.join(tmp, "old.csv")
            new = os.path.join(tmp, "sitemap.xml")
            out = os.path.join(tmp, "redirects.csv")
            review = os.path.join(tmp, "review.csv")
            with open(old, "w", encoding="utf-8") as fh:
                fh.write("url,title\n" + "\n".join(f"{u},x" for u in OLD_URLS))
            with open(new, "w", encoding="utf-8") as fh:
                fh.write(NEW_SITEMAP)
            stdout = io.StringIO()
            with redirect_stdout(stdout):
                code = rm.main([old, new, "--out", out, "--review", review])
            self.assertEqual(code, 0)
            with open(out, encoding="utf-8") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(rows[0], ["Redirect from", "Redirect to"])
            self.assertIn(["/about-us.php", "/pages/about-us"], rows)
            self.assertIn("to review", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
