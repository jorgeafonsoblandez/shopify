#!/usr/bin/env python3
"""Bulk price changes for Shopify, from a product CSV export to a safe import file.

Shopify's bulk editor can't do "raise every Acme product 8% and end prices in
.99, but never below a 35% margin". This tool applies such rules to a product
export and writes a small import CSV with only what Shopify needs to update
prices: handle, title, option columns (without them Shopify would delete and
recreate variants) and the price columns. A change log lists every variant
before and after. Standard library only.

Usage:
    python price_rules.py products_export.csv --vendor Acme --change +8% --round .99 --min-margin 35%
    python price_rules.py products_export.csv --tag summer --sale 20%
    python price_rules.py products_export.csv --tag summer --end-sale
Then import price-update.csv in Products > Import with "Overwrite products with matching handles".
"""

from __future__ import annotations

import argparse
import csv
import math
import re
import sys
from collections import Counter
from dataclasses import dataclass

COLUMNS = {
    "handle": ["URL handle", "Handle"],
    "title": ["Title"],
    "vendor": ["Vendor"],
    "type": ["Type"],
    "tags": ["Tags"],
    "status": ["Status"],
    "sku": ["SKU", "Variant SKU"],
    "price": ["Price", "Variant Price"],
    "compare": ["Compare-at price", "Variant Compare At Price", "Variant Compare-at Price"],
    "cost": ["Cost per item"],
    **{f"option{n}_{part}": [f"Option{n} {part}"] for n in (1, 2, 3) for part in ("name", "value")},
}
NUMBER = re.compile(r"\d+(\.\d+)?")


def find_columns(header: list[str]) -> dict[str, int]:
    lookup = {" ".join(h.replace("﻿", "").split()).lower(): i for i, h in enumerate(header)}
    found = {}
    for key, names in COLUMNS.items():
        for name in names:
            if name.lower() in lookup:
                found[key] = lookup[name.lower()]
                break
    return found


def parse_change(text: str) -> tuple[str, float, bool]:
    m = re.fullmatch(r"\s*([+\-=])\s*(\d+(?:\.\d+)?)\s*(%?)\s*", text)
    if not m:
        raise argparse.ArgumentTypeError(f"'{text}': use +10%, -15%, +2.50, -1 or =19.99")
    return m[1], float(m[2]), m[3] == "%"


def parse_percent(text: str) -> float:
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*%?\s*", text)
    if not m or not 0 < float(m[1]) < 100:
        raise argparse.ArgumentTypeError(f"'{text}': give a percentage between 0 and 100, e.g. 20%")
    return float(m[1]) / 100


def parse_ending(text: str) -> float:
    m = re.fullmatch(r"\s*\.?(\d{2})\s*", text)
    if not m:
        raise argparse.ArgumentTypeError(f"'{text}': give the cents to end on, e.g. .99, .95 or .00")
    return int(m[1]) / 100


def apply_change(price: float, change: tuple[str, float, bool]) -> float:
    sign, amount, percent = change
    if sign == "=":
        return amount
    delta = price * amount / 100 if percent else amount
    return price + delta if sign == "+" else price - delta


def round_to_ending(price: float, ending: float, mode: str = "nearest") -> float:
    base = math.floor(price)
    candidates = [c for c in (base - 1 + ending, base + ending, base + 1 + ending) if c > 0]
    if mode == "up":
        return min(c for c in candidates if c >= price - 1e-9)
    if mode == "down":
        below = [c for c in candidates if c <= price + 1e-9]
        return max(below) if below else min(candidates)
    return min(candidates, key=lambda c: (abs(c - price), -c))


@dataclass
class Rules:
    change: tuple[str, float, bool] | None = None
    sale: float | None = None
    end_sale: bool = False
    ending: float | None = None
    round_mode: str = "nearest"
    min_margin: float | None = None
    scale_compare_at: bool = False


def new_prices(price: float, compare: float | None, cost: float | None, rules: Rules) -> tuple[float, float | None,
                                                                                                str]:
    """(new price, new compare-at or None, note). The note explains skips and side effects."""
    note = ""
    if rules.end_sale:
        if compare is None or compare <= price:
            return price, compare, "not on sale"
        return compare, None, ""
    if rules.sale is not None:
        base = compare if compare is not None and compare > price else price
        new = base * (1 - rules.sale)
        if rules.ending is not None:
            new = round_to_ending(new, rules.ending, rules.round_mode)
        new_compare = base
    else:
        new = apply_change(price, rules.change)
        if rules.ending is not None:
            new = round_to_ending(new, rules.ending, rules.round_mode)
        new_compare = compare
        if compare is not None and rules.scale_compare_at:
            new_compare = apply_change(compare, rules.change)
            if rules.ending is not None:
                new_compare = round_to_ending(new_compare, rules.ending, rules.round_mode)
        if new_compare is not None and new_compare <= new:
            new_compare, note = None, f"compare-at {compare:.2f} cleared: no longer above the new price"
    new = round(new, 2)
    if new <= 0:
        return price, compare, "skipped: price would be 0 or less"
    if rules.min_margin is not None and cost:
        floor = cost / (1 - rules.min_margin)
        if new < floor - 1e-9:
            return price, compare, f"skipped: {new:.2f} is under the {rules.min_margin:.0%} margin floor " \
                                   f"{floor:.2f} (cost {cost:.2f})"
    return new, (round(new_compare, 2) if new_compare is not None else None), note


@dataclass
class Filters:
    vendors: set[str]
    types: set[str]
    tags: set[str]
    handles: set[str]
    sku_prefixes: tuple[str, ...]
    title_contains: str
    min_price: float | None
    max_price: float | None
    status: str


def product_matches(product: dict, f: Filters) -> bool:
    if f.vendors and product["vendor"].lower() not in f.vendors:
        return False
    if f.types and product["type"].lower() not in f.types:
        return False
    if f.tags and not f.tags & {t.strip().lower() for t in product["tags"].split(",")}:
        return False
    if f.handles and product["handle"].lower() not in f.handles:
        return False
    if f.title_contains and f.title_contains.lower() not in product["title"].lower():
        return False
    if f.status and product["status"].lower() not in ("", f.status.lower()):
        return False
    return True


def variant_matches(sku: str, price: float, f: Filters) -> bool:
    if f.sku_prefixes and not sku.upper().startswith(f.sku_prefixes):
        return False
    if f.min_price is not None and price < f.min_price:
        return False
    if f.max_price is not None and price > f.max_price:
        return False
    return True


def money(value: str) -> float | None:
    value = (value or "").strip()
    return float(value) if NUMBER.fullmatch(value) else None


def run(path: str, rules: Rules, filters: Filters) -> tuple[list[str], list[list[str]], list[dict], Counter]:
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    if not rows:
        raise ValueError("file is empty")
    header, body = rows[0], rows[1:]
    cols = find_columns(header)
    for need in ("handle", "price"):
        if need not in cols:
            raise ValueError(f"not a Shopify product export: no {COLUMNS[need][0]} column")

    def get(row, key):
        i = cols.get(key)
        return row[i].strip() if i is not None and i < len(row) else ""

    # group rows by handle (a product's rows are consecutive in an export)
    products: list[tuple[dict, list[list[str]]]] = []
    for row in body:
        handle = get(row, "handle")
        if not handle:
            continue
        if not products or products[-1][0]["handle"] != handle:
            products.append(({"handle": handle, "title": get(row, "title"), "vendor": get(row, "vendor"),
                              "type": get(row, "type"), "tags": get(row, "tags"), "status": get(row, "status")}, []))
        products[-1][1].append(row)

    out_keys = ["handle", "title"] + [f"option{n}_{p}" for n in (1, 2, 3) for p in ("name", "value")
                                      if f"option{n}_{p}" in cols] + ["price", "compare"]
    out_header = [header[cols[k]] if k in cols else COLUMNS[k][0] for k in out_keys]
    output: list[list[str]] = []
    changes: list[dict] = []
    stats = Counter()

    for product, prows in products:
        if not product_matches(product, filters):
            continue
        variant_rows = [r for r in prows if money(get(r, "price")) is not None]
        planned = []
        for r in variant_rows:
            price = money(get(r, "price"))
            compare = money(get(r, "compare"))
            if not variant_matches(get(r, "sku"), price, filters):
                planned.append((r, price, compare, None))
                continue
            new, new_compare, note = new_prices(price, compare, money(get(r, "cost")), rules)
            stats["variants matched"] += 1
            if note.startswith("skipped"):
                stats["skipped (margin or zero)"] += 1
            elif note == "not on sale":
                stats["not on sale"] += 1
            values = (get(r, f"option{n}_value") for n in (1, 2, 3))
            variant = " / ".join(v for v in values if v and v != "Default Title")
            if (new, new_compare) != (price, compare) or note.startswith("skipped"):
                changes.append({"handle": product["handle"], "variant": variant, "sku": get(r, "sku"),
                                "old_price": f"{price:.2f}", "new_price": f"{new:.2f}",
                                "old_compare_at": f"{compare:.2f}" if compare is not None else "",
                                "new_compare_at": f"{new_compare:.2f}" if new_compare is not None else "",
                                "change": f"{(new - price) / price:+.1%}" if price else "", "note": note})
            planned.append((r, price, compare, (new, new_compare)))
        if not any(p[3] and (p[3][0], p[3][1]) != (p[1], p[2]) for p in planned):
            continue
        stats["products changed"] += 1
        # every variant row of a changed product goes out, so Shopify sees the full option set
        for i, (r, price, compare, result) in enumerate(planned):
            new, new_compare = result if result else (price, compare)
            if result and (new, new_compare) != (price, compare):
                stats["variants changed"] += 1
            line = []
            for k in out_keys:
                if k == "price":
                    line.append(f"{new:.2f}")
                elif k == "compare":
                    line.append(f"{new_compare:.2f}" if new_compare is not None else "")
                elif k == "title":
                    line.append(product["title"] if i == 0 else "")
                else:
                    line.append(get(r, k))
            output.append(line)
    return out_header, output, changes, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Apply price rules to a Shopify product export; write an import CSV.")
    ap.add_argument("file", help="product CSV export")
    action = ap.add_mutually_exclusive_group(required=True)
    action.add_argument("--change", type=parse_change, help="+10%%, -15%%, +2.50, -1, or =19.99")
    action.add_argument("--sale", type=parse_percent, help="start a sale: compare-at = current price, price cut by N%%")
    action.add_argument("--end-sale", action="store_true",
                        help="end sales: price back to compare-at, compare-at cleared")
    ap.add_argument("--round", dest="ending", type=parse_ending, help="end new prices in these cents: .99, .95, .00")
    ap.add_argument("--round-mode", choices=["nearest", "up", "down"], default="nearest",
                    help="direction for --round (default: nearest)")
    ap.add_argument("--min-margin", type=parse_percent, help="skip variants whose new price would fall under this "
                                                             "margin over Cost per item, e.g. 35%%")
    ap.add_argument("--scale-compare-at", action="store_true", help="apply --change to compare-at prices too")
    filters = ap.add_argument_group("which products (all must match)")
    filters.add_argument("--vendor", action="append", default=[], help="vendor (repeatable)")
    filters.add_argument("--type", action="append", default=[], help="product type (repeatable)")
    filters.add_argument("--tag", action="append", default=[], help="has this tag (repeatable: any of them)")
    filters.add_argument("--handle", action="append", default=[], help="product handle (repeatable)")
    filters.add_argument("--handles-file", help="file with one handle per line")
    filters.add_argument("--sku-prefix", action="append", default=[], help="variant SKU starts with (repeatable)")
    filters.add_argument("--title-contains", default="", help="product title contains")
    filters.add_argument("--min-price", type=float, help="only variants priced at least this")
    filters.add_argument("--max-price", type=float, help="only variants priced at most this")
    filters.add_argument("--status", default="", help="only products with this status, e.g. active")
    ap.add_argument("--out", default="price-update.csv", help="import CSV to write (default: price-update.csv)")
    ap.add_argument("--log", default="price-changes.csv", help="before/after log (default: price-changes.csv)")
    args = ap.parse_args(argv)

    handles = {h.lower() for h in args.handle}
    if args.handles_file:
        with open(args.handles_file, encoding="utf-8-sig") as fh:
            handles |= {line.strip().lower() for line in fh if line.strip()}
    f = Filters({v.lower() for v in args.vendor}, {t.lower() for t in args.type}, {t.lower() for t in args.tag},
                handles, tuple(p.upper() for p in args.sku_prefix), args.title_contains, args.min_price,
                args.max_price, args.status)
    rules = Rules(args.change, args.sale, args.end_sale, args.ending, args.round_mode, args.min_margin,
                  args.scale_compare_at)
    try:
        header, rows, changes, stats = run(args.file, rules, f)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    with open(args.log, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=["handle", "variant", "sku", "old_price", "new_price",
                                                "old_compare_at", "new_compare_at", "change", "note"])
        writer.writeheader()
        writer.writerows(changes)
    if not rows:
        print(f"no prices change ({stats['variants matched']} variants matched the filters); nothing to import")
        return 1
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(header)
        writer.writerows(rows)

    print(f"{stats['variants changed']} variants in {stats['products changed']} products get new prices "
          f"({stats['variants matched']} matched the filters)")
    for key in ("skipped (margin or zero)", "not on sale"):
        if stats[key]:
            print(f"  {key}: {stats[key]}")
    cleared = sum(1 for c in changes if c["note"].startswith("compare-at"))
    if cleared:
        print(f"  compare-at cleared on {cleared} variants (it would no longer be above the price)")
    for c in changes[:10]:
        print(f"  {c['handle']}" + (f" ({c['variant']})" if c["variant"] else "") +
              f": {c['old_price']} -> {c['new_price']}" + (f"  {c['note']}" if c["note"] else ""))
    print(f"\nimport: {args.out}  (Products > Import, tick 'Overwrite products with matching handles')")
    print(f"log: {args.log}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
