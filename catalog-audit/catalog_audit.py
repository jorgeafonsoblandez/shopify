#!/usr/bin/env python3
"""Catalog audit for Shopify stores. Standard library only.

Reads the store's public /products.json feed (no API key needed) and writes a
CSV of product-data problems: no images, low-resolution images, thin or missing
descriptions, missing product type or tags, zero prices, compare-at prices that
are not a real discount, missing or duplicate SKUs, missing shipping weights,
colour variants without their own image, and duplicate titles.

Usage:
    python catalog_audit.py https://your-store.com
    python catalog_audit.py your-store.myshopify.com --out catalog.csv
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
import time
from collections import Counter, defaultdict
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

USER_AGENT = "shopify-catalog-audit/0.1"
PAGE_SIZE = 250  # the most /products.json returns per page
MIN_DESCRIPTION_WORDS = 30
MIN_IMAGE_PX = 800  # Shopify's zoom needs about 800 px or more on the short side
COLOUR_OPTIONS = {"color", "colour", "colors", "colours"}


def fetch_json(url: str, timeout: float) -> dict:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(req, timeout=timeout) as resp:
        content_type = resp.headers.get("Content-Type", "")
        body = resp.read()
        final_url = resp.geturl()
    if "json" not in content_type.lower():
        hint = " (the store has a password page)" if "/password" in final_url else ""
        raise ValueError(f"expected JSON from {final_url}, got {content_type or 'no content type'}{hint}")
    return json.loads(body)


RATE_LIMITED = (429, 430, 503)
RETRY_WAITS = (10, 30, 60)  # seconds; Retry-After wins when the store sends it


def fetch_with_retry(url: str, timeout: float, log=None) -> dict:
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            return fetch_json(url, timeout)
        except HTTPError as exc:
            if exc.code not in RATE_LIMITED or attempt == len(RETRY_WAITS):
                raise
            retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
            wait = min(float(retry_after), 120) if retry_after.replace(".", "", 1).isdigit() else RETRY_WAITS[attempt]
            if log:
                log(f"rate limited ({exc.code}), waiting {wait:g}s")
            time.sleep(wait)
    raise AssertionError("unreachable")


def fetch_products(base: str, timeout: float = 20, delay: float = 1.0, max_products: int = 25000, log=None) -> list:
    products: list = []
    page = 1
    while len(products) < max_products:
        url = f"{base}/products.json?limit={PAGE_SIZE}&page={page}"
        try:
            data = fetch_with_retry(url, timeout, log)
        except HTTPError as exc:
            if exc.code in RATE_LIMITED and products:  # keep what we have
                if log:
                    log(f"still rate limited on page {page}; auditing the first {len(products)} products only")
                break
            raise
        batch = data.get("products") or []
        products.extend(batch)
        if log:
            log(f"page {page}: {len(batch)} products")
        if len(batch) < PAGE_SIZE:
            break
        page += 1
        if delay:
            time.sleep(delay)
    return products[:max_products]


def plain_text(html: str) -> str:
    html = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html)
    return unescape(re.sub(r"<[^>]+>", " ", html))


def to_number(value) -> float | None:
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def sample(items: list[str], n: int = 3) -> str:
    more = f" (+{len(items) - n} more)" if len(items) > n else ""
    return ", ".join(items[:n]) + more


def audit(products: list, base: str) -> list[tuple[str, str, str, str]]:
    """Returns (handle, url, issue, detail) rows, sorted by issue then handle."""
    issues: list[tuple[str, str, str, str]] = []
    titles = Counter((p.get("title") or "").strip().lower() for p in products)
    sku_owners: dict[str, list[tuple[str, str]]] = defaultdict(list)

    for p in products:
        handle = p.get("handle") or str(p.get("id"))
        url = f"{base}/products/{handle}"

        def add(issue: str, detail: str = "", handle=handle, url=url) -> None:
            issues.append((handle, url, issue, detail))

        images = p.get("images") or []
        variants = p.get("variants") or []
        options = p.get("options") or []

        if not images:
            add("no_images")
        else:
            small = [
                img for img in images
                if img.get("width") and img.get("height") and min(img["width"], img["height"]) < MIN_IMAGE_PX
            ]
            if small:
                worst = min(small, key=lambda img: min(img["width"], img["height"]))
                add("image_low_res", f"{len(small)} of {len(images)} images under {MIN_IMAGE_PX}px, "
                                     f"smallest {worst['width']}x{worst['height']}")

        words = len(re.findall(r"\w+", plain_text(p.get("body_html") or "")))
        if words == 0:
            add("description_missing")
        elif words < MIN_DESCRIPTION_WORDS:
            add("description_short", f"{words} words")

        if not (p.get("product_type") or "").strip():
            add("product_type_missing")
        tags = p.get("tags") or []
        if isinstance(tags, str):
            tags = [t for t in tags.split(",") if t.strip()]
        if not tags:
            add("tags_missing")
        title = (p.get("title") or "").strip()
        if title and titles[title.lower()] > 1:
            add("title_duplicate", title)

        zero_price, fake_discount, no_sku, no_weight = [], [], [], []
        for v in variants:
            label = v.get("title") or ""
            label = "" if label == "Default Title" else label
            name = label or "default variant"
            price = to_number(v.get("price"))
            compare = to_number(v.get("compare_at_price"))
            if price is not None and price <= 0:
                zero_price.append(name)
            if compare and price is not None and compare <= price:
                fake_discount.append(f"{name}: {price:g} vs {compare:g}")
            sku = (v.get("sku") or "").strip()
            if sku:
                sku_owners[sku].append((handle, url))
            else:
                no_sku.append(name)
            if v.get("requires_shipping") and not v.get("grams"):
                no_weight.append(name)

        n = len(variants)
        if zero_price:
            add("price_zero", f"{len(zero_price)} of {n} variants: {sample(zero_price)}")
        if fake_discount:
            add("compare_at_not_higher", f"compare-at price is not above the price on {len(fake_discount)} of {n} "
                                         f"variants: {sample(fake_discount)}")
        if no_sku:
            add("sku_missing", f"{len(no_sku)} of {n} variants")
        if no_weight:
            add("weight_missing", f"{len(no_weight)} of {n} shipped variants have 0 g (shipping rates by weight break)")
        if n and all("available" in v for v in variants) and not any(v["available"] for v in variants):
            add("sold_out", f"all {n} variants")

        colour = next((o for o in options if (o.get("name") or "").strip().lower() in COLOUR_OPTIONS), None)
        if colour and len(colour.get("values") or []) > 1 and len(images) > 1:
            if not any(v.get("featured_image") for v in variants):
                add("variant_images_missing", f"{len(colour['values'])} colours, no variant has its own image")

    for sku, owners in sku_owners.items():
        handles = sorted({h for h, _ in owners})
        if len(owners) > 1:
            for handle, url in dict(owners).items():
                others = [h for h in handles if h != handle]
                detail = f"{sku} on {len(owners)} variants" + (f", also on {sample(others)}" if others else "")
                issues.append((handle, url, "sku_duplicate", detail))

    issues.sort(key=lambda row: (row[2], row[0]))
    return issues


def store_base(url: str) -> str:
    if "://" not in url:
        url = "https://" + url
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Audit a Shopify store's product data. Writes a CSV report.")
    ap.add_argument("url", help="store URL, e.g. https://your-store.com")
    ap.add_argument("--out", default="catalog-report.csv",
                    help="CSV file, or - for stdout (default: catalog-report.csv)")
    ap.add_argument("--max-products", type=int, default=25000, help="stop after this many products (default: 25000)")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between pages (default: 1)")
    ap.add_argument("--timeout", type=float, default=20.0, help="seconds per request (default: 20)")
    ap.add_argument("--quiet", action="store_true", help="no progress output")
    args = ap.parse_args(argv)

    base = store_base(args.url)
    log = None if args.quiet else (lambda msg: print(msg, file=sys.stderr))
    try:
        products = fetch_products(base, args.timeout, args.delay, args.max_products, log)
    except HTTPError as exc:
        hints = {401: " (this store blocks /products.json)", 403: " (this store blocks /products.json)",
                 404: " (not a Shopify store, or it blocks /products.json)",
                 429: " (rate limited: wait a few minutes and try again)"}
        hint = hints.get(exc.code, "")
        print(f"error: {base}/products.json returned {exc.code}{hint}", file=sys.stderr)
        return 2
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"error: {getattr(exc, 'reason', exc)}", file=sys.stderr)
        return 2

    issues = audit(products, base)
    rows = [("handle", "url", "issue", "detail"), *issues]
    if args.out == "-":
        csv.writer(sys.stdout).writerows(rows)
    else:
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows(rows)

    variants = sum(len(p.get("variants") or []) for p in products)
    affected = len({handle for handle, *_ in issues})
    print(f"\n{len(products)} products, {variants} variants, {len(issues)} issues on {affected} products",
          file=sys.stderr)
    for issue, n in sorted(Counter(row[2] for row in issues).items()):
        print(f"  {issue}: {n}", file=sys.stderr)
    if args.out != "-":
        print(f"report: {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
