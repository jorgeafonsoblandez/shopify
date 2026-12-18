"""Tests for price-rules: price maths, filters and the import file."""

import csv
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import price_rules as pr  # noqa: E402

EXPORT = """\
Title,URL handle,Description,Vendor,Type,Tags,Status,SKU,Option1 name,Option1 value,Option2 name,Option2 value,\
Price,Compare-at price,Cost per item,Product image URL
Tee,tee,<p>Soft</p>,Acme,Shirts,"summer, cotton",active,TEE-S,Size,S,Color,Red,20.00,,8.00,https://cdn/a.jpg
,tee,,,,,,TEE-M,,M,,Red,20.00,25.00,8.00,https://cdn/b.jpg
,tee,,,,,,,,,,,,,,https://cdn/c.jpg
Mug,mug,Big,Acme,Mugs,kitchen,active,MUG,Title,Default Title,,,12.00,,10.00,
Cap,cap,Hat,Other,Hats,summer,draft,CAP,Title,Default Title,,,15.00,20.00,,
"""


def rules(**kw):
    return pr.Rules(**kw)


def filters(**kw):
    base = dict(vendors=set(), types=set(), tags=set(), handles=set(), sku_prefixes=(), title_contains="",
                min_price=None, max_price=None, status="")
    base.update(kw)
    return pr.Filters(**base)


class MathTest(unittest.TestCase):
    def test_change_and_rounding(self):
        self.assertAlmostEqual(pr.apply_change(20, pr.parse_change("+10%")), 22.0)
        self.assertAlmostEqual(pr.apply_change(20, pr.parse_change("-2.5")), 17.5)
        self.assertEqual(pr.apply_change(20, pr.parse_change("=9.99")), 9.99)
        self.assertEqual(pr.round_to_ending(21.37, 0.99), 20.99)
        self.assertEqual(pr.round_to_ending(21.37, 0.99, "up"), 21.99)
        self.assertEqual(pr.round_to_ending(21.37, 0.95, "down"), 20.95)
        self.assertEqual(pr.round_to_ending(21.5, 0.00), 22.0)
        self.assertEqual(pr.round_to_ending(0.40, 0.99), 0.99)
        for bad in ("10%", "+x", "*2"):
            with self.assertRaises(pr.argparse.ArgumentTypeError):
                pr.parse_change(bad)

    def test_new_prices(self):
        self.assertEqual(pr.new_prices(20, None, 8, rules(change=pr.parse_change("+10%"), ending=0.99)),
                         (21.99, None, ""))
        # sale: compare-at becomes the old price; already on sale: discount from the compare-at
        self.assertEqual(pr.new_prices(20, None, None, rules(sale=0.2)), (16.0, 20.0, ""))
        self.assertEqual(pr.new_prices(20, 25, None, rules(sale=0.2)), (20.0, 25.0, ""))
        self.assertEqual(pr.new_prices(16, 20, None, rules(end_sale=True)), (20.0, None, ""))
        self.assertEqual(pr.new_prices(20, None, None, rules(end_sale=True))[2], "not on sale")
        # a rise that passes the compare-at clears it, unless compare-at is scaled too
        price, compare, note = pr.new_prices(20, 21, None, rules(change=pr.parse_change("+10%")))
        self.assertEqual((price, compare), (22.0, None))
        self.assertIn("cleared", note)
        self.assertEqual(pr.new_prices(20, 21, None, rules(change=pr.parse_change("+10%"), scale_compare_at=True))[:2],
                         (22.0, 23.1))
        # margin floor: cost 10, 35% margin -> at least 15.38
        result = pr.new_prices(12, None, 10, rules(change=pr.parse_change("+20%"), min_margin=0.35))
        self.assertEqual(result[:2], (12, None))
        self.assertIn("margin floor 15.38", result[2])
        self.assertIn("0 or less", pr.new_prices(5, None, None, rules(change=pr.parse_change("-10")))[2])


class RunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = os.path.join(cls.tmp.name, "products_export_1.csv")
        with open(cls.path, "w", encoding="utf-8", newline="") as fh:
            fh.write(EXPORT)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_vendor_increase(self):
        header, rows, changes, stats = pr.run(self.path, rules(change=pr.parse_change("+10%"), ending=0.99),
                                              filters(vendors={"acme"}))
        self.assertEqual(header, ["URL handle", "Title", "Option1 name", "Option1 value", "Option2 name",
                                  "Option2 value", "Price", "Compare-at price"])
        self.assertEqual(rows, [
            ["tee", "Tee", "Size", "S", "Color", "Red", "21.99", ""],
            ["tee", "", "", "M", "", "Red", "21.99", "25.00"],
            ["mug", "Mug", "Title", "Default Title", "", "", "12.99", ""],
        ])  # image-only row and the other vendor's product are left out
        self.assertEqual((stats["products changed"], stats["variants changed"]), (2, 3))
        self.assertEqual(changes[0]["change"], "+9.9%")  # 20.00 -> 21.99 after rounding

    def test_unmatched_variants_stay_in_output(self):
        _, rows, changes, stats = pr.run(self.path, rules(change=pr.parse_change("=18")),
                                         filters(sku_prefixes=("TEE-M",)))
        self.assertEqual([r[6] for r in rows], ["20.00", "18.00"])  # TEE-S unchanged but listed
        self.assertEqual(stats["variants changed"], 1)

    def test_sale_by_tag_and_status(self):
        _, rows, changes, _ = pr.run(self.path, rules(sale=0.25), filters(tags={"summer"}, status="active"))
        self.assertEqual([(r[0], r[6], r[7]) for r in rows], [("tee", "15.00", "20.00"), ("tee", "18.75", "25.00")])

    def test_margin_blocks_whole_product(self):
        _, rows, changes, stats = pr.run(self.path, rules(change=pr.parse_change("-30%"), min_margin=0.5),
                                         filters(handles={"mug"}))
        self.assertEqual(rows, [])
        self.assertIn("margin floor", changes[0]["note"])

    def test_legacy_headers(self):
        legacy = os.path.join(self.tmp.name, "legacy.csv")
        with open(legacy, "w", encoding="utf-8", newline="") as fh:
            fh.write("Handle,Title,Vendor,Option1 Name,Option1 Value,Variant SKU,Variant Price,"
                     "Variant Compare At Price\ncap,Cap,Acme,Title,Default Title,CAP,10.00,\n")
        header, rows, _, _ = pr.run(legacy, rules(change=pr.parse_change("+5")), filters())
        self.assertEqual(header, ["Handle", "Title", "Option1 Name", "Option1 Value", "Variant Price",
                                  "Variant Compare At Price"])
        self.assertEqual(rows, [["cap", "Cap", "Title", "Default Title", "15.00", ""]])

    def test_cli(self):
        out, log = os.path.join(self.tmp.name, "update.csv"), os.path.join(self.tmp.name, "log.csv")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = pr.main([self.path, "--tag", "summer", "--end-sale", "--out", out, "--log", log])
            self.assertEqual(code, 0)
            self.assertEqual(pr.main([self.path, "--vendor", "nobody", "--change", "+1%", "--out", out,
                                      "--log", log]), 1)
        self.assertIn("2 variants in 2 products", stdout.getvalue())
        with open(out, encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        self.assertIn(["cap", "Cap", "Title", "Default Title", "", "", "20.00", ""], rows)


if __name__ == "__main__":
    unittest.main()
