"""Tests for the Shopify product CSV validator."""

import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import csv_validator  # noqa: E402

CURRENT = """\
Title,URL handle,Description,Vendor,Type,Tags,Published on online store,Status,SKU,Option1 name,Option1 value,\
Price,Compare-at price,Charge tax,Inventory tracker,Inventory quantity,Continue selling when out of stock,\
Weight value (grams),Weight unit for display,Requires shipping,Fulfillment service,Product image URL,Image position,\
Image alt text,Google Shopping / Gender,Color (product.metafields.shopify.color-pattern)
Tee,tee,"<p>Soft, ""heavy"" cotton</p>",Acme,Shirts,"summer, cotton",true,active,TEE-S,Size,S,20.00,25.00,TRUE,\
shopify,5,deny,200,kg,true,manual,https://cdn.example/tee.jpg,1,Tee front,Unisex,
,tee,,,,,,,TEE-M,,M,20.00,,true,shopify,3,DENY,200,kg,true,manual,https://cdn.example/tee-back.jpg,2,Tee back,,
,tee,,,,,,,,,,,,,,,,,,,,https://cdn.example/tee-side.jpg,3,,,
Mug,mug,Big mug,Acme,Mugs,,true,draft,MUG,Title,Default Title,12.50,,true,,,deny,400,g,true,manual,,,,,
"""

LEGACY = """\
Handle,Title,Body (HTML),Vendor,Type,Tags,Published,Option1 Name,Option1 Value,Variant SKU,Variant Grams,\
Variant Inventory Tracker,Variant Inventory Qty,Variant Inventory Policy,Variant Fulfillment Service,Variant Price,\
Variant Compare At Price,Variant Requires Shipping,Variant Taxable,Variant Barcode,Image Src,Image Position,\
Image Alt Text,Status
cap,Cap,<p>Cap</p>,Acme,Hats,,TRUE,Color,Red,CAP-R,100,shopify,4,deny,manual,15,,TRUE,TRUE,123,https://cdn.example/c.jpg,1,Cap,active
cap,,,,,,,,Blue,CAP-B,100,shopify,0,continue,manual,15,,TRUE,TRUE,,,,,
"""

BROKEN = """\
Title,URL handle,Status,Option1 name,Option1 value,Option2 name,Option2 value,Price,Compare-at price,\
Inventory tracker,Inventory quantity,Continue selling when out of stock,Weight value (grams),Fulfillment service,\
Product image URL,Packed product length,Packed product width,Packed product height,Packed product dimension unit,\
SEO title,Mystery column
Shirt,shirt,Live,Size,S,,,$20,,shopify,,maybe,1.5,manual,//cdn.example/a_small.jpg,10,,,,\
"An SEO title that is much too long for Shopify's search results because it keeps on going",x
,shirt,,,S,,,20.00,15.00,,,,,manual,,,,,,,
,shirt,,,,,,,,,,,,,https://cdn.example/b.jpg,,,,,,
,shirt,,,M,,Red,20.00,,,ten,,100,,,,,,,,
Hat,hat,active,,,,,10.00,,,,,,manual,,,,,,,
,shirt,,,L,,,20.00,,,,,,manual,,,,,,,
,,,,,,,,,,,,,,,,,,,,
,,,,XL,,,5.00,,,,,,manual,,,,,,,
,Bad Handle,active,,,,,1.00,,,,,,manual,,,,,,,
,new,active,,,,,1.00,,,,,,manual,,,,,,,
"""


def run(text, encoding="utf-8"):
    v = csv_validator.Validator()
    v.validate(text.encode(encoding) if isinstance(text, str) else text)
    return v


def messages(v, level=None):
    return [(f.line, f.message) for f in v.findings if level is None or f.level == level]


class ValidFilesTest(unittest.TestCase):
    def test_current_format(self):
        v = run(CURRENT)
        self.assertEqual(messages(v), [])
        self.assertEqual((v.products, v.variants), (2, 3))

    def test_legacy_format(self):
        v = run(LEGACY)
        self.assertEqual(messages(v), [])
        self.assertEqual((v.products, v.variants), (1, 2))

    def test_utf8_bom_and_crlf(self):
        v = run(b"\xef\xbb\xbf" + CURRENT.replace("\n", "\r\n").encode())
        self.assertEqual(messages(v), [])


class BrokenFileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.v = run(BROKEN)
        cls.errors = messages(cls.v, "error")
        cls.warnings = messages(cls.v, "warning")

    def assertFinding(self, findings, line, text):
        hits = [m for n, m in findings if n == line and text in m]
        self.assertTrue(hits, f"no finding on line {line} containing {text!r}; got {findings}")

    def test_header(self):
        self.assertFinding(self.warnings, 1, "unknown column 'Mystery column'")

    def test_values(self):
        e = self.errors
        self.assertFinding(e, 2, "Status 'Live'")
        self.assertFinding(e, 2, "Price '$20'")
        self.assertFinding(e, 2, "Inventory quantity is blank")
        self.assertFinding(e, 2, "Continue selling when out of stock 'maybe'")
        self.assertFinding(e, 2, "whole grams")
        self.assertFinding(e, 2, "must start with https://")
        self.assertFinding(e, 2, "all four packed product columns")
        self.assertFinding(self.warnings, 2, "SEO title is")

    def test_variants(self):
        e = self.errors
        self.assertFinding(e, 3, "repeats line 2")
        self.assertFinding(self.warnings, 3, "Compare-at price 15.00 is not above")
        self.assertFinding(e, 5, "Option2 value 'Red' but no Option2 name")
        self.assertFinding(e, 5, "'ten' is not a whole number")
        self.assertFinding(e, 5, "Fulfillment service is blank")

    def test_grouping(self):
        e = self.errors
        self.assertFinding(e, 7, "handle 'shirt' already used on line 2")
        self.assertFinding(e, 9, "no URL handle and no Title")
        self.assertFinding(e, 10, "has spaces")
        self.assertFinding(e, 11, "first row has no Title")
        # blank line 8 is skipped; image-only line 4 is not a variant
        self.assertFalse([m for n, m in self.errors + self.warnings if n in (4, 8)])
        self.assertEqual(self.v.variants, 3 + 1 + 1 + 1)


class FileLevelTest(unittest.TestCase):
    def test_not_utf8(self):
        v = run(CURRENT.replace("Soft", "Suave Ñandú").encode("cp1252"))
        self.assertIn((2, "file is not UTF-8"), [(n, m[:17]) for n, m in messages(v, "error")])

    def test_broken_quoting(self):
        v = run('Title,URL handle\n"Tee "x" shirt,tee\n')
        self.assertTrue(any("broken quoting" in m for _, m in messages(v, "error")))

    def test_header_clashes(self):
        v = run("Handle,URL handle,Barcode,Barcodes,Option1 value,Price,SKU\nx,x,1,2,S,1,A\n")
        errors = " | ".join(m for _, m in messages(v, "error"))
        for text in ("mean the same thing", "both 'Barcode' and 'Barcodes'", "no Title column",
                     "'Option1 value' column without 'Option1 name'"):
            self.assertIn(text, errors)

    def test_no_handle_column(self):
        v = run("Title,Price\nTee,10\nTee,12\nMug,5\n")
        self.assertEqual(v.products, 3)
        self.assertTrue(any("same Title as line 2" in m for _, m in messages(v, "warning")))

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as tmp:
            good, bad = os.path.join(tmp, "good.csv"), os.path.join(tmp, "bad.csv")
            with open(good, "w", encoding="utf-8", newline="") as fh:
                fh.write(CURRENT)
            with open(bad, "w", encoding="utf-8", newline="") as fh:
                fh.write(BROKEN)
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                self.assertEqual(csv_validator.main([good]), 0)
                self.assertEqual(csv_validator.main([bad]), 1)
                self.assertEqual(csv_validator.main([os.path.join(tmp, "missing.csv")]), 2)
            self.assertIn("ready to import", out.getvalue())
            self.assertIn("line 2: error: 'shirt': Status 'Live'", out.getvalue())


if __name__ == "__main__":
    unittest.main()
