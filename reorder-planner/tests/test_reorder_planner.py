"""Tests for reorder-planner with exports laid out like Shopify's."""

import csv
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date, timedelta

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import reorder_planner as rp  # noqa: E402

ORDER_HEADERS = ["Name", "Email", "Financial Status", "Created at", "Lineitem quantity", "Lineitem name",
                 "Lineitem price", "Lineitem sku", "Canceled at", "Id"]
# Shopify's inventory template header ("All states" format, one row per variant per location)
INV_HEADERS = ["Handle", "Title", "Option1 Name", "Option1 Value", "Option2 Name", "Option2 Value", "Option3 Name",
               "Option3 Value", "SKU", "HS Code", "COO", "Location", "Incoming", "Unavailable", "Committed",
               "Available", "On hand", "Variant Packed Length", "Variant Packed Width", "Variant Packed Height",
               "Variant Packed Dimension Unit"]
AS_OF = date(2024, 6, 30)


def write(path, headers, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=headers, restval="")
        w.writeheader()
        w.writerows(rows)


def orders():
    rows, n = [], 1000
    for day in range(60):  # 60 days up to AS_OF
        d = AS_OF - timedelta(days=day)
        created = f"{d.isoformat()} 12:00:00 +0000"
        n += 1
        # TEE-S: 1/day, but 2/day in the last 30 days; MUG: 1 every 2 days; HAT (no SKU): 1/day
        items = [(2 if day < 30 else 1, "Tee - S", "TEE-S"), (1, "Hat", "")]
        if day % 2 == 0:
            items.append((1, "Mug", "MUG"))
        if day == 5:
            items.append((1, "Custom engraving", ""))
        for i, (qty, name, sku) in enumerate(items):
            row = {"Name": f"#{n}", "Lineitem quantity": qty, "Lineitem name": name, "Lineitem sku": sku,
                   "Lineitem price": "10.00"}
            if i == 0:
                row.update({"Financial Status": "paid", "Created at": created, "Id": str(n)})
            rows.append(row)
    rows.append({"Name": "#9001", "Financial Status": "paid", "Created at": f"{AS_OF} 10:00:00 +0000",
                 "Canceled at": f"{AS_OF} 11:00:00 +0000", "Lineitem quantity": 500, "Lineitem name": "Mug",
                 "Lineitem sku": "MUG"})
    rows.append({"Name": "#9002", "Financial Status": "refunded", "Created at": f"{AS_OF} 10:00:00 +0000",
                 "Lineitem quantity": 500, "Lineitem name": "Mug", "Lineitem sku": "MUG"})
    return rows


def inv(handle, title, sku, location, available, incoming=0, option="Default Title"):
    return {"Handle": handle, "Title": title, "Option1 Name": "Size" if option != "Default Title" else "Title",
            "Option1 Value": option, "SKU": sku, "Location": location, "Available": available,
            "Incoming": incoming, "On hand": available}


INVENTORY = [
    inv("tee", "Tee", "TEE-S", "Shop", 20, option="S"),
    inv("tee", "", "TEE-S", "Warehouse", 10, incoming=5, option="S"),  # Title blank on later rows
    inv("mug", "Mug", "MUG", "Shop", 400),
    inv("hat", "Hat", "", "Shop", 0),
    inv("scarf", "Scarf", "SCARF", "Shop", 12),
    inv("sock", "Sock", "SOCK", "Shop", 0),
]


class PlanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.orders = os.path.join(cls.tmp.name, "orders_export_1.csv")
        cls.inventory = os.path.join(cls.tmp.name, "inventory_export_1.csv")
        write(cls.orders, ORDER_HEADERS, orders())
        write(cls.inventory, INV_HEADERS, INVENTORY)
        sales, cls.notes = rp.read_sales([cls.orders])
        cls.stock = rp.read_inventory(cls.inventory)
        rows, cls.plan_notes = rp.plan(sales, cls.stock, lead_time=14, safety=7, cover=30)
        cls.rows = {r["sku"] or r["product"]: r for r in rows}
        cls.order = [r["sku"] or r["product"] for r in rows]

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_inventory_sums_locations(self):
        tee = self.stock["TEE-S"]
        self.assertEqual((tee.available, tee.incoming, tee.locations, tee.name), (30, 5, 2, "Tee - S"))

    def test_statuses_and_quantities(self):
        tee = self.rows["TEE-S"]  # 90 units / 60 days = 1.5/day; 30 + 5 incoming is above ceil(1.5 * 21) = 32
        self.assertEqual((tee["units_sold"], tee["per_day"], tee["days_of_stock"]), (90, 1.5, 20))
        self.assertEqual(tee["status"], "ok")
        self.assertEqual(tee["trend_30d"], "+100%")
        hat = self.rows["Hat"]  # matched by name, no SKU; 1/day, 0 in stock
        self.assertEqual((hat["status"], hat["units_sold"], hat["suggested_order"]), ("out_of_stock", 60, 51))
        mug = self.rows["MUG"]  # 30 units / 60 days; canceled and refunded orders ignored
        self.assertEqual((mug["units_sold"], mug["status"], mug["days_of_stock"]), (30, "overstock", 800))
        self.assertEqual(self.rows["SCARF"]["status"], "no_sales")
        self.assertNotIn("SOCK", self.rows)  # no stock, no sales: inactive
        self.assertEqual(self.order, ["Hat", "TEE-S", "MUG", "SCARF"])
        self.assertEqual(self.rows["TEE-S"]["runs_out"], "2024-07-20")

    def test_reorder_now_and_pack(self):
        sales, _ = rp.read_sales([self.orders])
        rows, _ = rp.plan(sales, self.stock, lead_time=21, safety=7, cover=30, pack=12)
        tee = next(r for r in rows if r["sku"] == "TEE-S")
        # reorder point ceil(1.5 * 28) = 42 >= 35 on hand + incoming; order 1.5 * 58 - 35 = 52 -> 60 in 12s
        self.assertEqual((tee["status"], tee["reorder_point"], tee["suggested_order"]), ("reorder_now", 42, 60))

    def test_notes(self):
        self.assertIn("1 canceled", self.notes[0])
        self.assertIn("1 refunded", self.notes[0])
        self.assertIn("Custom engraving", self.plan_notes[0])

    def test_available_format(self):
        path = os.path.join(self.tmp.name, "inventory_available.csv")
        write(path, ["Handle", "Title", "Option1 Name", "Option1 Value", "SKU", "Shop", "Warehouse"],
              [{"Handle": "tee", "Title": "Tee", "Option1 Name": "Size", "Option1 Value": "S", "SKU": "TEE-S",
                "Shop": "20", "Warehouse": "not stocked"}])
        tee = rp.read_inventory(path)["TEE-S"]
        self.assertEqual((tee.available, tee.locations), (20, 1))

    def test_cli(self):
        out = os.path.join(self.tmp.name, "plan.csv")
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = rp.main(["--orders", self.orders, "--inventory", self.inventory, "--out", out])
        self.assertEqual(code, 0)
        self.assertIn("out_of_stock: 1, reorder_now: 0, ok: 1, overstock: 1, no_sales: 1", stdout.getvalue())
        with open(out, encoding="utf-8") as fh:
            self.assertEqual(next(csv.DictReader(fh))["product"], "Hat")


if __name__ == "__main__":
    unittest.main()
