#!/usr/bin/env python3
"""Product structured data (JSON-LD) checker for Shopify stores. Standard library only.

Google builds product rich results and free Merchant Center listings from the
Product JSON-LD in a theme. Themes and apps often break it: invalid JSON, two
competing Product blocks, missing price or currency, or a price that no longer
matches the store. This tool reads product pages and checks each one against
Google's required and recommended fields, then compares the schema's prices and
availability with the store's real variant data (/products/<handle>.js).

Usage:
    python schema_checker.py https://your-store.com
    python schema_checker.py https://your-store.com --max-products 200 --out schema.csv
    python schema_checker.py https://your-store.com/products/some-handle   # one product
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

USER_AGENT = "shopify-schema-checker/0.1"
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
RATE_LIMITED = (429, 430, 503)
RETRY_WAITS = (10, 30, 60)
PRODUCT_TYPES = {"Product", "ProductGroup"}
IN_STOCK = {"instock", "limitedavailability", "onlineonly", "preorder", "presale", "backorder"}


# ---------- fetching ----------

def fetch(url: str, timeout: float, log=None) -> bytes:
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            with urlopen(Request(url, headers={"User-Agent": USER_AGENT}), timeout=timeout) as resp:
                return resp.read()
        except HTTPError as exc:
            exc.close()
            if exc.code not in RATE_LIMITED or attempt == len(RETRY_WAITS):
                raise
            retry_after = exc.headers.get("Retry-After", "") if exc.headers else ""
            wait = min(float(retry_after), 120) if retry_after.replace(".", "", 1).isdigit() else RETRY_WAITS[attempt]
            if log:
                log(f"rate limited ({exc.code}), waiting {wait:g}s")
            time.sleep(wait)
    raise AssertionError("unreachable")


def sitemap_locs(root: ET.Element) -> list[str]:
    """The <loc> of each <url> or <sitemap> entry; skips nested <image:loc> and similar."""
    return [loc.text.strip() for entry in root for loc in entry
            if loc.tag in ("loc", "{" + SITEMAP_NS + "}loc") and loc.text and loc.text.strip()]


def product_urls(base: str, limit: int, timeout: float, log=None) -> list[str]:
    """Product page URLs from the sitemap (Shopify: sitemap_products_N.xml), else /products.json."""
    urls: list[str] = []
    try:
        root = ET.fromstring(fetch(f"{base}/sitemap.xml", timeout, log))
        children = sitemap_locs(root)
        maps = [c for c in children if "sitemap_products" in c] if root.tag.endswith("sitemapindex") else []
        for child in maps:
            sub = ET.fromstring(fetch(child, timeout, log))
            urls += [u for u in sitemap_locs(sub) if "/products/" in urlparse(u).path]
            if len(urls) >= limit:
                break
    except (HTTPError, URLError, TimeoutError, OSError, ET.ParseError):
        pass
    if not urls:
        data = json.loads(fetch(f"{base}/products.json?limit={min(limit, 250)}", timeout, log))
        urls = [f"{base}/products/{p['handle']}" for p in data.get("products", [])]
    return urls[:limit]


# ---------- JSON-LD ----------

class LdParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.blocks: list[str] = []
        self._buf: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (dict(attrs).get("type") or "").strip().lower() == "application/ld+json":
            self._buf = []

    def handle_data(self, data):
        if self._buf is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._buf is not None:
            self.blocks.append("".join(self._buf))
            self._buf = None


def extract_json_ld(html: str) -> tuple[list[dict], list[str]]:
    """All JSON-LD nodes (with @graph and lists flattened) and parse errors."""
    parser = LdParser()
    parser.feed(html)
    nodes: list[dict] = []
    errors: list[str] = []
    for block in parser.blocks:
        text = block.strip()
        if not text:
            continue
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            try:
                data = json.loads(text, strict=False)  # raw newlines in strings: browsers accept, Google mostly too
            except json.JSONDecodeError as exc:
                errors.append(f"{exc.msg} at line {exc.lineno} col {exc.colno}")
                continue
        stack = data if isinstance(data, list) else [data]
        for item in stack:
            if isinstance(item, dict):
                nodes.append(item)
                if isinstance(item.get("@graph"), list):
                    nodes.extend(n for n in item["@graph"] if isinstance(n, dict))
    return nodes, errors


def types_of(node: dict) -> set[str]:
    t = node.get("@type")
    values = t if isinstance(t, list) else [t]
    return {str(v).rsplit("/", 1)[-1] for v in values if v}


def as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def offers_of(node: dict) -> list[dict]:
    offers = [o for o in as_list(node.get("offers")) if isinstance(o, dict)]
    for variant in as_list(node.get("hasVariant")):
        if isinstance(variant, dict):
            offers += [o for o in as_list(variant.get("offers")) if isinstance(o, dict)]
    return offers


def number(value) -> float | None:
    try:
        return round(float(str(value).replace(",", "")), 2)
    except (TypeError, ValueError):
        return None


def availability(offer: dict) -> str:
    return str(offer.get("availability") or "").rsplit("/", 1)[-1].lower()


def has_value(node: dict, *keys: str) -> bool:
    return any(node.get(k) not in (None, "", [], {}) for k in keys)


# ---------- checks ----------

@dataclass
class Finding:
    url: str
    level: str  # error, warning
    issue: str
    detail: str = ""


def check_product(url: str, html: str, store: dict | None) -> list[Finding]:
    found: list[Finding] = []

    def add(level: str, issue: str, detail: str = "") -> None:
        found.append(Finding(url, level, issue, detail))

    nodes, errors = extract_json_ld(html)
    for error in errors:
        add("error", "json_ld_invalid", f"a JSON-LD block does not parse ({error}); Google ignores it")
    products = [n for n in nodes if types_of(n) & PRODUCT_TYPES]
    # A ProductGroup lists its variants as Products; count only top-level product entities.
    nested = {id(v) for n in products for v in as_list(n.get("hasVariant")) if isinstance(v, dict)}
    products = [n for n in products if id(n) not in nested]
    if not products:
        add("error", "product_schema_missing", "no Product or ProductGroup JSON-LD on the page")
        return found
    if len(products) > 1:
        sources = ", ".join(sorted("/".join(sorted(types_of(n))) for n in products))
        add("warning", "product_schema_duplicate",
            f"{len(products)} product blocks ({sources}), often theme plus an app; Google may pick the wrong one")

    node = max(products, key=lambda n: len(offers_of(n)))
    if not has_value(node, "name"):
        add("error", "name_missing")
    if not has_value(node, "image") and not any(has_value(v, "image") for v in as_list(node.get("hasVariant"))
                                                if isinstance(v, dict)):
        add("error", "image_missing", "required for merchant listings")
    if not has_value(node, "description"):
        add("warning", "description_missing")
    if not has_value(node, "brand"):
        add("warning", "brand_missing")

    offers = offers_of(node)
    if not offers:
        if not has_value(node, "aggregateRating", "review"):
            add("error", "offers_missing", "no offers, review or rating: not eligible for product rich results")
        else:
            add("warning", "offers_missing", "no offers: not eligible for merchant listings")
        return found

    no_price = [o for o in offers if number(o.get("price", o.get("lowPrice"))) is None
                and not has_value(o, "priceSpecification")]
    if no_price:
        add("error", "price_missing", f"{len(no_price)} of {len(offers)} offers")
    zero = [o for o in offers if number(o.get("price", o.get("lowPrice"))) == 0]
    if zero:
        add("error", "price_zero", f"{len(zero)} of {len(offers)} offers at 0; Google rejects free products")
    no_currency = [o for o in offers if not has_value(o, "priceCurrency")
                   and not any(has_value(s, "priceCurrency") for s in as_list(o.get("priceSpecification"))
                               if isinstance(s, dict))]
    if no_currency:
        add("error", "currency_missing", f"{len(no_currency)} of {len(offers)} offers")
    if any(not availability(o) for o in offers):
        add("warning", "availability_missing")

    all_nodes = [node, *[v for v in as_list(node.get("hasVariant")) if isinstance(v, dict)], *offers]
    if not any(has_value(n, "gtin", "gtin8", "gtin12", "gtin13", "gtin14", "mpn") for n in all_nodes):
        barcodes = [v.get("barcode") for v in (store or {}).get("variants", []) if v.get("barcode")]
        hint = f"; the store has barcodes (e.g. {barcodes[0]}) the theme doesn't output" if barcodes else ""
        add("warning", "identifiers_missing", f"no gtin or mpn{hint}")
    if not any(has_value(n, "sku") for n in all_nodes):
        add("warning", "sku_missing")
    if not any(has_value(o, "shippingDetails") for o in offers) and not has_value(node, "shippingDetails"):
        add("warning", "shipping_missing", "no shippingDetails (recommended for merchant listings)")
    if not any(has_value(o, "hasMerchantReturnPolicy") for o in offers) and not has_value(
            node, "hasMerchantReturnPolicy"):
        add("warning", "return_policy_missing", "no hasMerchantReturnPolicy (recommended for merchant listings)")

    if store:
        found += compare_with_store(url, offers, store)
    return found


def compare_with_store(url: str, offers: list[dict], store: dict) -> list[Finding]:
    """Schema prices and availability against /products/<handle>.js (prices in cents)."""
    found: list[Finding] = []
    variants = {str(v.get("id")): v for v in store.get("variants", [])}
    if not variants:
        return found
    prices = {round(v["price"] / 100, 2) for v in variants.values() if isinstance(v.get("price"), int)}
    mismatches, stock = [], []
    for offer in offers:
        price = number(offer.get("price"))
        variant_id = parse_qs(urlparse(str(offer.get("url") or "")).query).get("variant", [""])[0]
        variant = variants.get(variant_id)
        if variant is not None:
            real = round(variant["price"] / 100, 2) if isinstance(variant.get("price"), int) else None
            if price is not None and real is not None and abs(price - real) > 0.005:
                mismatches.append(f"variant {variant_id}: schema {price:g}, store {real:g}")
            state = availability(offer)
            if state and (state in IN_STOCK) != bool(variant.get("available")):
                stock.append(f"variant {variant_id}: schema {state}, store "
                             f"{'available' if variant.get('available') else 'sold out'}")
        elif price is not None and prices and all(abs(price - p) > 0.005 for p in prices):
            mismatches.append(f"schema {price:g}, store prices {', '.join(f'{p:g}' for p in sorted(prices))}")
        low, high = number(offer.get("lowPrice")), number(offer.get("highPrice"))
        if low is not None and prices and abs(low - min(prices)) > 0.005:
            mismatches.append(f"lowPrice {low:g}, store lowest {min(prices):g}")
        if high is not None and prices and abs(high - max(prices)) > 0.005:
            mismatches.append(f"highPrice {high:g}, store highest {max(prices):g}")
    if mismatches:
        found.append(Finding(url, "error", "price_mismatch",
                             f"{len(mismatches)}: {'; '.join(mismatches[:3])} (Merchant Center disapproves these)"))
    if stock:
        found.append(Finding(url, "error", "availability_mismatch", f"{len(stock)}: {'; '.join(stock[:3])}"))
    if not any(parse_qs(urlparse(str(o.get("url") or "")).query).get("variant") for o in offers):
        sold_out = not any(v.get("available") for v in variants.values())
        says_in_stock = any(availability(o) in IN_STOCK for o in offers)
        if sold_out and says_in_stock:
            found.append(Finding(url, "error", "availability_mismatch",
                                 "schema says in stock, every variant is sold out"))
    return found


# ---------- run ----------

def store_base(url: str) -> str:
    if "://" not in url:
        url = "https://" + url
    parts = urlparse(url)
    return f"{parts.scheme}://{parts.netloc.lower()}"


def check_store(url: str, max_products: int = 50, delay: float = 1.0, timeout: float = 20.0,
                log=None) -> tuple[list[str], list[Finding]]:
    base = store_base(url)
    path = urlparse(url if "://" in url else "https://" + url).path
    if "/products/" in path:
        pages = [base + path.rstrip("/")]
    else:
        pages = product_urls(base, max_products, timeout, log)
    findings: list[Finding] = []
    for i, page in enumerate(pages, 1):
        if log:
            log(f"[{i}/{len(pages)}] {page}")
        try:
            html = fetch(page, timeout, log).decode("utf-8", errors="replace")
        except (HTTPError, URLError, TimeoutError, OSError) as exc:
            findings.append(Finding(page, "error", "page_error", str(getattr(exc, "code", None) or exc)))
            continue
        store = None
        handle = urlparse(page).path.rstrip("/").rsplit("/", 1)[-1]
        try:
            store = json.loads(fetch(f"{base}/products/{handle}.js", timeout, log))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            pass
        findings += check_product(page, html, store)
        if delay and i < len(pages):
            time.sleep(delay)
    return pages, findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check Product JSON-LD on a Shopify store against Google's rules.")
    ap.add_argument("url", help="store URL, or one product URL")
    ap.add_argument("--out", default="schema-report.csv", help="CSV file, or - for stdout (default: schema-report.csv)")
    ap.add_argument("--max-products", type=int, default=50, help="product pages to check (default: 50)")
    ap.add_argument("--delay", type=float, default=1.0, help="seconds between products (default: 1)")
    ap.add_argument("--timeout", type=float, default=20.0, help="seconds per request (default: 20)")
    ap.add_argument("--quiet", action="store_true", help="no progress output")
    args = ap.parse_args(argv)

    log = None if args.quiet else (lambda msg: print(msg, file=sys.stderr))
    try:
        pages, findings = check_store(args.url, args.max_products, args.delay, args.timeout, log)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"error: cannot list products: {getattr(exc, 'code', None) or getattr(exc, 'reason', exc)}",
              file=sys.stderr)
        return 2

    findings.sort(key=lambda f: (f.level != "error", f.issue, f.url))
    rows = [("url", "level", "issue", "detail"), *[(f.url, f.level, f.issue, f.detail) for f in findings]]
    if args.out == "-":
        csv.writer(sys.stdout).writerows(rows)
    else:
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            csv.writer(fh).writerows(rows)

    clean = len(set(pages) - {f.url for f in findings if f.level == "error"})
    print(f"\n{len(pages)} products checked, {clean} without errors", file=sys.stderr)
    for (level, issue), n in sorted(Counter((f.level, f.issue) for f in findings).items()):
        print(f"  {level}: {issue}: {n}", file=sys.stderr)
    if args.out != "-":
        print(f"report: {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
