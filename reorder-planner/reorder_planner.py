#!/usr/bin/env python3
"""Reorder planner from Shopify's orders and inventory CSV exports. Works offline.

Combines how fast each SKU sells (orders export) with what is in stock and
incoming (inventory export, any number of locations) to answer: what runs out
first, what to reorder now and how many, and what stock isn't moving at all.
Standard library only.

Usage:
    python reorder_planner.py --orders orders_export_1.csv --inventory inventory_export_1.csv
    python reorder_planner.py --orders o1.csv o2.csv --inventory inv.csv --lead-time 21 --cover 45 --pack 12
"""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta

DATE_FORMATS = ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%d", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y")
COUNTED = {"paid", "partially_refunded", "partially_paid", "pending", "authorized", ""}
INVENTORY_KNOWN = {"handle", "title", "option1 name", "option1 value", "option2 name", "option2 value",
                   "option3 name", "option3 value", "sku", "hs code", "coo", "location", "bin name", "incoming",
                   "unavailable", "committed", "available", "on hand", "on hand (current)", "on hand (new)",
                   "variant packed length", "variant packed width", "variant packed height",
                   "variant packed dimension unit"}
STATUS_ORDER = ["out_of_stock", "reorder_now", "ok", "overstock", "no_sales"]


def parse_date(value: str) -> date | None:
    value = value.strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def to_int(value: str) -> int:
    value = (value or "").strip().replace(",", "")
    return int(float(value)) if re.fullmatch(r"-?\d+(\.\d+)?", value) else 0


def norm_name(name: str) -> str:
    return " ".join(name.lower().split())


def reader(path: str) -> tuple[csv.DictReader, dict[str, str], object]:
    fh = open(path, encoding="utf-8-sig", newline="")
    r = csv.DictReader(fh)
    return r, {h.strip().lower(): h for h in r.fieldnames or []}, fh


# ---------- sales ----------

def read_sales(paths: list[str]) -> tuple[list[tuple[date, str, str, int]], list[str]]:
    """(date, sku, line item name, units) for every counted line item."""
    orders: dict[str, dict] = {}
    for path in paths:
        r, headers, fh = reader(path)
        with fh:
            if not {"name", "created at", "lineitem name", "lineitem quantity"} <= headers.keys():
                raise ValueError(f"{path}: not an orders export")

            def col(row, name, headers=headers):
                h = headers.get(name)
                return (row.get(h) or "").strip() if h else ""

            for row in r:
                name = col(row, "name")
                if not name:
                    continue
                o = orders.get(name)
                if o is None:
                    o = orders[name] = {"date": parse_date(col(row, "created at")),
                                        "status": col(row, "financial status").lower(),
                                        "canceled": bool(col(row, "canceled at") or col(row, "cancelled at")),
                                        "items": []}
                if col(row, "lineitem name"):
                    o["items"].append((col(row, "lineitem sku"), col(row, "lineitem name"),
                                       to_int(col(row, "lineitem quantity"))))
    sales, notes = [], []
    skipped = Counter()
    for o in orders.values():
        if o["canceled"] or o["status"] not in COUNTED or o["date"] is None:
            skipped["canceled" if o["canceled"] else o["status"] or "undated"] += 1
            continue
        sales += [(o["date"], sku, item, qty) for sku, item, qty in o["items"]]
    if skipped:
        notes.append("orders not counted: " + ", ".join(f"{n} {k}" for k, n in skipped.most_common()))
    return sales, notes


# ---------- inventory ----------

@dataclass
class Stock:
    sku: str
    name: str
    available: int = 0
    incoming: int = 0
    locations: int = 0


def read_inventory(path: str) -> dict[str, Stock]:
    """Variants keyed by SKU (or by 'Title - Option / Option' when a variant has no SKU)."""
    r, headers, fh = reader(path)
    stock: dict[str, Stock] = {}
    titles: dict[str, str] = {}
    with fh:
        if "handle" not in headers:
            raise ValueError(f"{path}: not an inventory export (no Handle column)")
        by_location = "location" in headers
        location_cols = [h for k, h in headers.items() if k not in INVENTORY_KNOWN]

        def col(row, name):
            h = headers.get(name)
            return (row.get(h) or "").strip() if h else ""

        available_col = next((c for c in ("available", "on hand (current)", "on hand") if c in headers), None)
        if by_location and not available_col:
            raise ValueError(f"{path}: no Available or On hand column")
        for row in r:
            handle = col(row, "handle")
            if not handle:
                continue
            title = col(row, "title") or titles.get(handle, handle)
            titles[handle] = title
            values = [col(row, f"option{n} value") for n in (1, 2, 3)]
            values = [v for v in values if v and v != "Default Title"]
            name = f"{title} - {' / '.join(values)}" if values else title
            sku = col(row, "sku")
            key = sku or "name:" + norm_name(name)
            s = stock.setdefault(key, Stock(sku, name))
            if by_location:
                s.available += to_int(col(row, available_col))
                s.incoming += to_int(col(row, "incoming"))
                s.locations += 1
            else:  # "Available" format: one column per location
                for h in location_cols:
                    if (row.get(h) or "").strip().lower() not in ("", "not stocked"):
                        s.available += to_int(row[h])
                        s.locations += 1
    return stock


# ---------- plan ----------

def plan(sales, stock: dict[str, Stock], as_of: date | None = None, window: int = 60, lead_time: int = 14,
         safety: int = 7, cover: int = 30, pack: int = 1, overstock_days: int = 180) -> tuple[list[dict], list[str]]:
    notes: list[str] = []
    if as_of is None:
        as_of = max((d for d, *_ in sales), default=date.today())
    start = as_of - timedelta(days=window - 1)
    recent_start = as_of - timedelta(days=min(30, window) - 1)
    by_name = {norm_name(s.name): key for key, s in stock.items()}

    units: Counter = Counter()
    recent: Counter = Counter()
    unknown: Counter = Counter()
    for d, sku, item, qty in sales:
        if d < start or d > as_of:
            continue
        key = sku if sku in stock else by_name.get(norm_name(item))
        if key is None:
            unknown[sku or item] += qty
            continue
        units[key] += qty
        if d >= recent_start:
            recent[key] += qty
    if unknown:
        top = ", ".join(k for k, _ in unknown.most_common(3))
        notes.append(f"{len(unknown)} items sold in the window are not in the inventory file (custom items, "
                     f"deleted products or SKU changes), e.g. {top}")

    rows = []
    for key, s in stock.items():
        per_day = units[key] / window
        position = s.available + s.incoming
        reorder_point = math.ceil(per_day * (lead_time + safety))
        if per_day == 0:
            if s.available <= 0:
                continue  # nothing in stock and nothing sold: not active
            status = "no_sales"
        elif s.available <= 0:
            status = "out_of_stock"
        elif position <= reorder_point:
            status = "reorder_now"
        elif s.available / per_day > overstock_days:
            status = "overstock"
        else:
            status = "ok"
        suggested = 0
        if status in ("out_of_stock", "reorder_now"):
            suggested = max(0, math.ceil(per_day * (lead_time + safety + cover) - position))
            suggested = math.ceil(suggested / pack) * pack if pack > 1 else suggested
        recent_days = min(30, window)
        trend = ""
        if window > recent_days and units[key]:
            earlier_rate = (units[key] - recent[key]) / (window - recent_days)
            recent_rate = recent[key] / recent_days
            trend = f"{recent_rate / earlier_rate - 1:+.0%}" if earlier_rate else "new"
        rows.append({"status": status, "sku": s.sku, "product": s.name, "available": s.available,
                     "incoming": s.incoming, "units_sold": units[key], "per_day": round(per_day, 2),
                     "days_of_stock": round(s.available / per_day) if per_day else "",
                     "runs_out": (as_of + timedelta(days=int(s.available / per_day))).isoformat()
                     if per_day and s.available > 0 else "",
                     "reorder_point": reorder_point, "suggested_order": suggested, "trend_30d": trend})
    rows.sort(key=lambda r: (STATUS_ORDER.index(r["status"]),
                             r["days_of_stock"] if r["days_of_stock"] != "" else 10**9, -r["units_sold"]))
    return rows, notes


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="What to reorder, from Shopify's orders and inventory exports.")
    ap.add_argument("--orders", nargs="+", required=True, help="orders export CSV files")
    ap.add_argument("--inventory", required=True, help="inventory export CSV")
    ap.add_argument("--out", default="reorder.csv", help="plan CSV (default: reorder.csv)")
    ap.add_argument("--window", type=int, default=60, help="days of sales used for the selling rate (default: 60)")
    ap.add_argument("--lead-time", type=int, default=14, help="days from ordering to stock arriving (default: 14)")
    ap.add_argument("--safety", type=int, default=7, help="extra days of stock kept as buffer (default: 7)")
    ap.add_argument("--cover", type=int, default=30, help="days of sales each order should cover (default: 30)")
    ap.add_argument("--pack", type=int, default=1, help="round order quantities up to this case size (default: 1)")
    ap.add_argument("--overstock-days", type=int, default=180, help="flag stock lasting longer (default: 180)")
    ap.add_argument("--as-of", help="date to plan from, YYYY-MM-DD (default: newest order in the export)")
    args = ap.parse_args(argv)

    try:
        sales, notes = read_sales(args.orders)
        stock = read_inventory(args.inventory)
        as_of = datetime.strptime(args.as_of, "%Y-%m-%d").date() if args.as_of else None
        rows, plan_notes = plan(sales, stock, as_of, args.window, args.lead_time, args.safety, args.cover,
                                args.pack, args.overstock_days)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        fields = ["status", "sku", "product", "available", "incoming", "units_sold", "per_day", "days_of_stock",
                  "runs_out", "reorder_point", "suggested_order", "trend_30d"]
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    counts = Counter(r["status"] for r in rows)
    print(f"{len(stock)} variants in inventory, {len(sales)} line items sold; plan from the last {args.window} days")
    print("  " + ", ".join(f"{s}: {counts.get(s, 0)}" for s in STATUS_ORDER))
    urgent = [r for r in rows if r["status"] in ("out_of_stock", "reorder_now")]
    if urgent:
        print("\n  status        days  order  product")
        for r in urgent[:15]:
            print(f"  {r['status']:<13} {str(r['days_of_stock']):>4}  {r['suggested_order']:>5}  "
                  f"{r['product']}" + (f" [{r['sku']}]" if r["sku"] else ""))
        if len(urgent) > 15:
            print(f"  ... {len(urgent) - 15} more")
    for note in notes + plan_notes:
        print(f"note: {note}")
    print(f"\nplan: {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
