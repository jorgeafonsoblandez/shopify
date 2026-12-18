#!/usr/bin/env python3
"""Watch Shopify stores (yours or competitors') for price, stock and catalog changes.

Each run reads every store's public /products.json, saves a snapshot, and
compares it with the last one. Changes go to a CSV log and the console:
price drops and rises, sales starting and ending, items selling out and coming
back, and products or variants added or removed. Run it on a schedule (cron,
Task Scheduler or the GitHub Actions example in this folder) to build a price
history. Standard library only.

Usage:
    python price_watch.py competitor-one.com competitor-two.com
    python price_watch.py --stores stores.txt --data data --changes changes.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

USER_AGENT = "shopify-price-watch/0.1"
PAGE_SIZE = 250
RATE_LIMITED = (429, 430, 503)
RETRY_WAITS = (10, 30, 60)
CHANGE_FIELDS = ["time", "store", "change", "handle", "product", "variant", "old", "new", "percent", "url"]


def fetch_json(url: str, timeout: float, log=None) -> dict:
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
            with urlopen(req, timeout=timeout) as resp:
                if "json" not in (resp.headers.get("Content-Type") or "").lower():
                    raise ValueError(f"{resp.geturl()} is not JSON (password page or not a Shopify store?)")
                return json.loads(resp.read())
        except HTTPError as exc:
            exc.close()
            if exc.code not in RATE_LIMITED or attempt == len(RETRY_WAITS):
                raise
            retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
            wait = min(float(retry_after), 120) if retry_after.replace(".", "", 1).isdigit() else RETRY_WAITS[attempt]
            if log:
                log(f"  rate limited, waiting {wait:g}s")
            time.sleep(wait)
    raise AssertionError("unreachable")


def store_base(store: str) -> str:
    url = store if "://" in store else "https://" + store
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def snapshot(base: str, timeout: float = 20, delay: float = 1.0, log=None) -> dict:
    """{variant_id: {...}} for every published variant."""
    variants: dict[str, dict] = {}
    page = 1
    while True:
        data = fetch_json(f"{base}/products.json?limit={PAGE_SIZE}&page={page}", timeout, log)
        batch = data.get("products") or []
        for p in batch:
            for v in p.get("variants") or []:
                variants[str(v["id"])] = {
                    "handle": p.get("handle", ""),
                    "product": p.get("title", ""),
                    "variant": "" if v.get("title") == "Default Title" else v.get("title", ""),
                    "price": v.get("price"),
                    "compare_at": v.get("compare_at_price") or None,
                    "available": v.get("available"),
                    "sku": v.get("sku") or "",
                }
        if len(batch) < PAGE_SIZE:
            return variants
        page += 1
        if delay:
            time.sleep(delay)


def money(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def on_sale(v: dict) -> bool:
    price, compare = money(v.get("price")), money(v.get("compare_at"))
    return price is not None and compare is not None and compare > price


def diff(old: dict, new: dict) -> list[dict]:
    """Changes between two snapshots, as rows without time, store and url."""
    changes: list[dict] = []

    def add(change, v, old_value="", new_value="", percent=""):
        changes.append({"change": change, "handle": v["handle"], "product": v["product"], "variant": v["variant"],
                        "old": old_value, "new": new_value, "percent": percent})

    old_handles = {v["handle"] for v in old.values()}
    new_handles = {v["handle"] for v in new.values()}
    first_variant: dict[str, dict] = {}
    for v in new.values():
        first_variant.setdefault(v["handle"], v)
    for handle in sorted(new_handles - old_handles):
        v = first_variant[handle]
        add("new_product", {**v, "variant": ""}, new_value=v["price"])
    gone: dict[str, dict] = {}
    for v in old.values():
        if v["handle"] not in new_handles:
            gone.setdefault(v["handle"], v)
    for handle in sorted(gone):
        add("removed_product", {**gone[handle], "variant": ""}, old_value=gone[handle]["price"])

    for vid, v in new.items():
        before = old.get(vid)
        if before is None:
            if v["handle"] in old_handles:
                add("new_variant", v, new_value=v["price"])
            continue
        p0, p1 = money(before["price"]), money(v["price"])
        if p0 is not None and p1 is not None and abs(p1 - p0) >= 0.005:
            pct = f"{(p1 - p0) / p0 * 100:+.1f}" if p0 else ""
            add("price_down" if p1 < p0 else "price_up", v, before["price"], v["price"], pct)
        if on_sale(v) and not on_sale(before):
            add("sale_started", v, v["compare_at"], v["price"],
                f"{(money(v['price']) - money(v['compare_at'])) / money(v['compare_at']) * 100:+.1f}")
        elif on_sale(before) and not on_sale(v):
            add("sale_ended", v, before["price"], v["price"])
        if before.get("available") and v.get("available") is False:
            add("sold_out", v)
        elif before.get("available") is False and v.get("available"):
            add("back_in_stock", v)
    for vid, v in old.items():
        if vid not in new and v["handle"] in new_handles:
            add("removed_variant", v, old_value=v["price"])

    order = ["price_down", "price_up", "sale_started", "sale_ended", "sold_out", "back_in_stock",
             "new_product", "removed_product", "new_variant", "removed_variant"]
    changes.sort(key=lambda c: (order.index(c["change"]), c["handle"], c["variant"]))
    return changes


def snapshot_path(data_dir: str, base: str) -> str:
    return os.path.join(data_dir, urlparse(base).netloc.replace(":", "_") + ".json")


def save_json(path: str, data: dict) -> None:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    os.replace(tmp, path)


def watch(stores: list[str], data_dir: str, changes_csv: str, timeout: float = 20, delay: float = 1.0,
          log=print) -> tuple[list[dict], list[str]]:
    os.makedirs(data_dir, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    all_changes: list[dict] = []
    failed: list[str] = []
    for store in stores:
        base = store_base(store)
        host = urlparse(base).netloc
        log(f"{host}")
        try:
            current = snapshot(base, timeout, delay, log)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            log(f"  failed: {getattr(exc, 'code', None) or getattr(exc, 'reason', exc)}; snapshot kept as it was")
            failed.append(host)
            continue
        path = snapshot_path(data_dir, base)
        previous = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as fh:
                previous = json.load(fh).get("variants")
        products = len({v["handle"] for v in current.values()})
        if not current and previous:
            log("  0 products returned; snapshot kept (the store may be closed or blocking)")
            failed.append(host)
            continue
        save_json(path, {"store": base, "time": now, "variants": current})
        if previous is None:
            log(f"  baseline saved: {products} products, {len(current)} variants")
            continue
        changes = diff(previous, current)
        for c in changes:
            c.update(time=now, store=host, url=f"{base}/products/{c['handle']}")
        all_changes += changes
        log(f"  {products} products, {len(changes)} changes")
        for c in changes[:15]:
            name = c["product"] + (f" ({c['variant']})" if c["variant"] else "")
            values = f": {c['old']} -> {c['new']}" if c["old"] and c["new"] else ""
            pct = f" ({c['percent']}%)" if c["percent"] else ""
            log(f"    {c['change']}: {name}{values}{pct}")
        if len(changes) > 15:
            log(f"    ... {len(changes) - 15} more in {changes_csv}")

    if all_changes:
        new_file = not os.path.exists(changes_csv)
        with open(changes_csv, "a", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=CHANGE_FIELDS)
            if new_file:
                writer.writeheader()
            writer.writerows(all_changes)
    return all_changes, failed


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Track price, stock and catalog changes on Shopify stores.")
    ap.add_argument("stores", nargs="*", help="store URLs or domains")
    ap.add_argument("--stores", dest="stores_file", help="file with one store per line (# for comments)")
    ap.add_argument("--data", default="price-watch-data", help="folder for snapshots (default: price-watch-data)")
    ap.add_argument("--changes", default="changes.csv", help="CSV log, appended each run (default: changes.csv)")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between pages (default: 1)")
    ap.add_argument("--timeout", type=float, default=20.0, help="seconds per request (default: 20)")
    args = ap.parse_args(argv)

    stores = list(args.stores)
    if args.stores_file:
        with open(args.stores_file, encoding="utf-8") as fh:
            stores += [line.split("#")[0].strip() for line in fh if line.split("#")[0].strip()]
    if not stores:
        ap.error("give at least one store")
    changes, failed = watch(stores, args.data, args.changes, args.timeout, args.delay)
    print(f"\n{len(stores)} stores, {len(changes)} changes" + (f" -> {args.changes}" if changes else "")
          + (f"; failed: {', '.join(failed)}" if failed else ""))
    return 1 if failed and len(failed) == len(stores) else 0


if __name__ == "__main__":
    sys.exit(main())
