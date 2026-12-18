"""Tests for orders-report with a fixture laid out like Shopify's orders export."""

import csv
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import orders_report as orr  # noqa: E402

HEADERS = ["Name", "Email", "Financial Status", "Paid at", "Fulfillment Status", "Fulfilled at", "Accepts Marketing",
           "Currency", "Subtotal", "Shipping", "Taxes", "Total", "Discount Code", "Discount Amount", "Shipping Method",
           "Created at", "Lineitem quantity", "Lineitem name", "Lineitem price", "Lineitem compare at price",
           "Lineitem sku", "Lineitem requires shipping", "Lineitem taxable", "Lineitem fulfillment status",
           "Billing Name", "Billing City", "Billing Country", "Shipping Name", "Notes", "Canceled at",
           "Payment Method", "Refunded Amount", "Vendor", "Id", "Tags", "Risk Level", "Source", "Lineitem discount"]


def order(name, email, status, total, created, items, code="", disc="0", refunded="0", canceled="", marketing="yes",
          oid=None):
    """First row has order fields; later rows only the name and line item, as Shopify exports them."""
    rows = []
    for i, (qty, item, price, sku) in enumerate(items):
        row = dict.fromkeys(HEADERS, "")
        row.update({"Name": name, "Lineitem quantity": qty, "Lineitem name": item, "Lineitem price": price,
                    "Lineitem sku": sku, "Lineitem discount": "0.00"})
        if i == 0:
            row.update({"Email": email, "Financial Status": status, "Accepts Marketing": marketing, "Currency": "USD",
                        "Total": total, "Discount Code": code, "Discount Amount": disc,
                        "Created at": f"{created} 10:23:45 -0500", "Billing Name": email.split("@")[0].title(),
                        "Canceled at": canceled, "Refunded Amount": refunded, "Id": oid or name.strip("#"),
                        "Source": "web" if email else "pos"})
        rows.append(row)
    return rows


TEE, MUG = ("Tee - M", "20.00", "TEE"), ("Mug", "10.00", "MUG")
ORDERS = [
    *order("#1001", "a@x.com", "paid", "50.00", "2024-01-05", [(2, *TEE), (1, *MUG)], "welcome10", "5.00"),
    *order("#1002", "b@x.com", "paid", "30.00", "2024-01-20", [(3, *MUG)], marketing="no"),
    *order("#1003", "A@x.com", "partially_refunded", "40.00", "2024-02-10", [(2, *TEE)], refunded="10.00"),
    *order("#1004", "c@x.com", "paid", "99.00", "2024-02-15", [(1, *TEE)], canceled="2024-02-16 09:00:00 -0500"),
    *order("#1005", "d@x.com", "voided", "99.00", "2024-03-01", [(1, *TEE)]),
    *order("#1006", "", "paid", "20.00", "2024-03-05", [(1, *TEE)]),
    *order("#1007", "a@x.com", "paid", "20.00", "2024-04-01", [(1, *TEE)], "WELCOME10", "2.00"),
    *order("#1008", "e@x.com", "pending", "99.00", "2024-04-02", [(1, *MUG)]),
]


def write(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=HEADERS)
        writer.writeheader()
        writer.writerows(rows)


class ReportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        # split across two files, as Shopify does with big exports
        cls.files = [os.path.join(cls.tmp.name, f"orders_export_{i}.csv") for i in (1, 2)]
        write(cls.files[0], ORDERS[:6])
        write(cls.files[1], ORDERS[6:])
        orders, notes = orr.read_orders(cls.files)
        cls.report = orr.build_report(orders, notes=notes)
        cls.overview = dict(cls.report.overview)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_overview(self):
        o = self.overview
        self.assertEqual(o["Period"], "2024-01-05 to 2024-04-01")
        self.assertEqual(o["Orders"], "5")
        self.assertEqual(o["Net revenue (after refunds)"], "150.00 USD")
        self.assertEqual(o["Average order value"], "30.00 USD")
        self.assertEqual(o["Customers (by email)"], "2")
        self.assertEqual(o["Repeat customer rate"], "50.0%")
        self.assertEqual(o["Revenue from returning customers"], "33.3%")
        self.assertEqual(o["Median days to 2nd order"], "36")
        self.assertEqual(o["Refunded"], "10.00 USD (6.2% of sales)")
        self.assertEqual(o["Orders with a discount code"], "40.0%")
        self.assertEqual(o["Orders without email (POS, guest)"], "1")
        self.assertEqual(dict(self.report.excluded), {"canceled": 1, "voided": 1, "pending": 1})

    def test_monthly_and_cohorts(self):
        self.assertEqual([(m["month"], m["orders"], m["revenue"], m["new_customers"], m["returning_orders"])
                          for m in self.report.monthly],
                         [("2024-01", 2, 80.0, 2, 0), ("2024-02", 1, 30.0, 0, 1), ("2024-03", 1, 20.0, 0, 0),
                          ("2024-04", 1, 20.0, 0, 1)])
        self.assertEqual(self.report.cohorts, [{"cohort": "2024-01", "customers": 2, "m1": "50%", "m2": "0%",
                                                "m3": "50%"}])

    def test_products_discounts_segments(self):
        self.assertEqual([(p["sku"], p["units"], p["revenue"], p["orders"]) for p in self.report.products],
                         [("TEE", 6, 120.0, 4), ("MUG", 4, 40.0, 2)])
        self.assertEqual(self.report.discounts, [{"code": "WELCOME10", "orders": 2, "revenue": 70.0,
                                                  "discount_given": 7.0, "aov": 35.0, "aov_vs_no_code": "+31%",
                                                  "new_customers": 1}])
        customers = {c["email"]: c for c in self.report.customers}
        self.assertEqual(customers["a@x.com"]["segment"], "champion")
        self.assertEqual(customers["a@x.com"]["orders"], 3)
        self.assertEqual(customers["b@x.com"]["segment"], "one_time")
        self.assertEqual(customers["b@x.com"]["days_since_last"], 72)
        self.assertEqual(customers["b@x.com"]["accepts_marketing"], "no")

    def test_include_pending(self):
        orders, _ = orr.read_orders(self.files)
        self.assertEqual(len(orr.build_report(orders, include_pending=True).orders), 6)

    def test_segment_rules(self):
        rule = {name: fn for name, fn in orr.SEGMENTS}
        pick = lambda r, f: next(n for n, fn in orr.SEGMENTS if fn(r, f))  # noqa: E731
        self.assertTrue(rule["lost"](999, 9))
        self.assertEqual([pick(30, 1), pick(200, 2), pick(100, 2), pick(400, 5), pick(90, 1)],
                         ["new", "at_risk", "loyal", "lost", "one_time"])

    def test_cli(self):
        out_dir = os.path.join(self.tmp.name, "out")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(orr.main([*self.files, "--out", out_dir]), 0)
        for name in ("report.md", "monthly.csv", "cohorts.csv", "products.csv", "discounts.csv", "customers.csv"):
            self.assertTrue(os.path.exists(os.path.join(out_dir, name)), name)
        with open(os.path.join(out_dir, "report.md"), encoding="utf-8") as fh:
            md = fh.read()
        self.assertIn("| Repeat customer rate | 50.0% |", md)
        self.assertIn("Not counted: 1 canceled, 1 voided, 1 pending.", md)
        self.assertIn("champion 1", stdout.getvalue())

    def test_not_an_orders_file(self):
        bad = os.path.join(self.tmp.name, "products.csv")
        with open(bad, "w", encoding="utf-8") as fh:
            fh.write("Handle,Title\nx,y\n")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(orr.main([bad]), 2)
        self.assertIn("not an orders export", err.getvalue())


class ParseTest(unittest.TestCase):
    def test_dates_and_money(self):
        self.assertEqual(str(orr.parse_date("2024-01-05 10:23:45 -0500")), "2024-01-05")
        self.assertEqual(str(orr.parse_date("2024-01-05T10:23:45+02:00")), "2024-01-05")
        self.assertEqual(str(orr.parse_date("01/31/2024 10:23")), "2024-01-31")
        self.assertIsNone(orr.parse_date(""))
        self.assertEqual(orr.money("$1,234.50"), 1234.5)
        self.assertEqual(orr.money(""), 0.0)


if __name__ == "__main__":
    unittest.main()
