#!/usr/bin/env python3
"""Speed audit for Shopify storefronts: what each page loads, and who put it there.

Apps are the usual reason a Shopify store gets slow, and an uninstalled app
often leaves its script behind. This tool loads the home page, a collection
and a product, then measures every script and stylesheet (transfer size, as
gzip over the wire) and sorts them by source: theme, Shopify, app embeds,
ScriptTag apps (Shopify's asyncLoad list) and other third parties.

It flags render-blocking scripts in <head>, app scripts that 404 (left behind
by uninstalled apps), libraries loaded twice, a lazy-loaded first image (slow
LCP), images without width and height (layout shift), and heavy pages.
Standard library only.

Usage:
    python speed_audit.py https://your-store.com
    python speed_audit.py https://your-store.com --page /pages/about --resources resources.csv
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import re
import sys
import time
import zlib
from collections import defaultdict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

USER_AGENT = "Mozilla/5.0 (compatible; shopify-speed-audit/0.1)"
RATE_LIMITED = (429, 430, 503)
JS_HEAVY = 800_000        # bytes over the wire across a page's scripts
HTML_HEAVY = 150_000      # bytes over the wire for the HTML alone
MANY_THIRD_PARTIES = 10   # third-party hosts on one page


@dataclass
class Fetched:
    url: str
    status: int | None
    transfer: int = 0      # bytes as sent (compressed if the server compressed)
    size: int = 0          # bytes after decompression
    body: bytes = b""
    seconds: float = 0.0
    error: str = ""


def fetch(url: str, timeout: float, keep_body: bool = False) -> Fetched:
    req = Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip, deflate"})
    start = time.monotonic()
    for attempt in range(3):
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                encoding = (resp.headers.get("Content-Encoding") or "").lower()
                final = resp.geturl()
                status = resp.status
            break
        except HTTPError as exc:
            exc.close()
            if exc.code in RATE_LIMITED and attempt < 2:
                time.sleep(10 * (attempt + 1))
                continue
            return Fetched(url, exc.code, seconds=time.monotonic() - start)
        except (URLError, TimeoutError, OSError, ValueError) as exc:
            return Fetched(url, None, error=str(getattr(exc, "reason", exc)))
    try:
        if encoding == "gzip":
            body = gzip.decompress(raw)
        elif encoding == "deflate":
            body = zlib.decompress(raw)
        else:
            body = raw
    except (OSError, zlib.error):
        body = raw
    return Fetched(final, status, len(raw), len(body), body if keep_body else b"", time.monotonic() - start)


# ---------- page parsing ----------

@dataclass
class Asset:
    url: str
    kind: str              # script or css
    blocking: bool = False
    source: str = ""       # theme, shopify, app-embed, scripttag, third-party
    fetched: Fetched | None = None


@dataclass
class Page:
    url: str
    html: Fetched
    assets: list[Asset] = field(default_factory=list)
    images: list[dict] = field(default_factory=list)
    inline_script_bytes: int = 0


class PageParser(HTMLParser):
    def __init__(self, base: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base = base
        self.in_head = True
        self.scripts: list[tuple[str, bool]] = []
        self.styles: list[tuple[str, bool]] = []
        self.images: list[dict] = []
        self.inline: list[str] = []
        self._inline_buf: list[str] | None = None
        self._nav_depth = 0   # inside <header> or <nav>: menus, logos
        self._main_depth = 0

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v if v is not None else "") for k, v in attrs}
        if tag == "body":
            self.in_head = False
        elif tag == "script":
            src = a.get("src", "").strip()
            if src:
                deferred = "async" in a or "defer" in a or a.get("type", "").lower() == "module"
                self.scripts.append((urljoin(self.base, src), self.in_head and not deferred))
            elif a.get("type", "text/javascript").lower() in ("", "text/javascript", "application/javascript",
                                                                "module"):
                self._inline_buf = []
        elif tag == "link" and "stylesheet" in a.get("rel", "").lower() and a.get("href"):
            media = a.get("media", "all").lower()
            blocking = self.in_head and media in ("", "all", "screen") and not a.get("onload")
            self.styles.append((urljoin(self.base, a["href"].strip()), blocking))
        elif tag in ("header", "nav"):
            self._nav_depth += 1
        elif tag == "main":
            self._main_depth += 1
        elif tag == "img" and not self.in_head:
            zone = "nav" if self._nav_depth else "main" if self._main_depth else "other"
            self.images.append({**a, "_zone": zone})

    def handle_data(self, data):
        if self._inline_buf is not None:
            self._inline_buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._inline_buf is not None:
            self.inline.append("".join(self._inline_buf))
            self._inline_buf = None
        elif tag == "head":
            self.in_head = False
        elif tag in ("header", "nav") and self._nav_depth:
            self._nav_depth -= 1
        elif tag == "main" and self._main_depth:
            self._main_depth -= 1


def scripttag_urls(inline_scripts: list[str], base: str) -> list[str]:
    """Scripts that apps add through Shopify's ScriptTag API, listed in the asyncLoad snippet."""
    urls: list[str] = []
    for text in inline_scripts:
        if "asyncLoad" not in text:
            continue
        for match in re.finditer(r"var\s+urls\s*=\s*(\[.*?\])\s*;", text, re.S):
            try:
                urls += [urljoin(base, u) for u in json.loads(match.group(1)) if isinstance(u, str)]
            except json.JSONDecodeError:
                continue
    return urls


def classify(url: str, store_host: str) -> str:
    parts = urlparse(url)
    host, path = parts.netloc.lower(), parts.path
    shopify_cdn = host == "cdn.shopify.com" or host.endswith(".shopifycdn.net")
    if host == store_host and path.startswith("/apps/"):
        return "app-proxy"
    if host == store_host or shopify_cdn:
        if "/extensions/" in path:
            return "app-embed"
        if "/shopifycloud/" in path or "/cdn/wpm/" in path or "/s/trekkie" in path or "/cdn/s/" in path:
            return "shopify"
        if "/t/" in path or "/cdn/shop/" in path or host == store_host:
            return "theme"
        return "shopify"
    if host.endswith(("shopify.com", "shop.app", "shopifysvc.com")):
        return "shopify"
    return "third-party"


def app_name(url: str) -> str:
    """Best guess at the app behind a script: an app embed's folder name, or the host."""
    parts = urlparse(url)
    m = re.search(r"/extensions/[0-9a-f-]+/([^/]+)/", parts.path)
    if m:
        return re.sub(r"-\d+(\.\d+)*$", "", m.group(1))
    host = parts.netloc.lower()
    return host[4:] if host.startswith("www.") else host


def load_page(url: str, store_host: str, timeout: float, cache: dict[str, Fetched]) -> Page:
    html = fetch(url, timeout, keep_body=True)
    page = Page(url, html)
    if html.status != 200:
        return page
    parser = PageParser(html.url)
    parser.feed(html.body.decode("utf-8", errors="replace"))
    page.images = parser.images
    page.inline_script_bytes = sum(len(s.encode()) for s in parser.inline)
    tagged = scripttag_urls(parser.inline, html.url)
    seen: set[str] = set()
    for src, blocking in parser.scripts:
        if src not in seen:
            seen.add(src)
            page.assets.append(Asset(src, "script", blocking, classify(src, store_host)))
    for src in tagged:
        if src not in seen:
            seen.add(src)
            page.assets.append(Asset(src, "script", False, "scripttag"))
        else:
            next(a for a in page.assets if a.url == src).source = "scripttag"
    for href, blocking in parser.styles:
        if href not in seen:
            seen.add(href)
            page.assets.append(Asset(href, "css", blocking, classify(href, store_host)))
    for asset in page.assets:
        if not asset.url.startswith(("http://", "https://")):
            continue
        if asset.url not in cache:
            cache[asset.url] = fetch(asset.url, timeout)
        asset.fetched = cache[asset.url]
    return page


# ---------- findings ----------

def kb(n: int) -> str:
    return f"{n / 1024:,.0f} KB"


def page_findings(page: Page, store_host: str) -> list[tuple[str, str, str]]:
    out: list[tuple[str, str, str]] = []

    def add(level: str, issue: str, detail: str) -> None:
        out.append((level, issue, detail))

    if page.html.status != 200:
        add("error", "page_error", f"{page.html.status or page.html.error}")
        return out
    if page.html.transfer > HTML_HEAVY:
        add("warning", "html_heavy", f"HTML is {kb(page.html.transfer)} over the wire ({kb(page.html.size)} "
                                     f"unpacked, {kb(page.inline_script_bytes)} of it inline scripts)")
    scripts = [a for a in page.assets if a.kind == "script" and a.fetched]
    js_total = sum(a.fetched.transfer for a in scripts if a.fetched.status == 200)
    if js_total > JS_HEAVY:
        add("warning", "js_heavy", f"{len(scripts)} scripts, {kb(js_total)} over the wire")

    for a in page.assets:
        if a.kind == "script" and a.blocking:
            add("warning", "render_blocking_script",
                f"{a.url} ({a.source}) in <head> without async or defer: the page waits for it")
        elif a.kind == "css" and a.blocking and a.source == "third-party":
            add("warning", "render_blocking_css", f"third-party stylesheet in <head>: {a.url}")
        if a.fetched and a.fetched.status != 200 and a.source in ("scripttag", "app-embed", "app-proxy", "third-party"):
            where = ("a ScriptTag: ask the app's developer, or delete it with the Admin API" if a.source == "scripttag"
                     else "check theme.liquid and the theme's app embeds")
            add("error", "dead_app_script", f"{a.url} returns {a.fetched.status or a.fetched.error}: likely left by "
                                            f"an uninstalled app. Remove it ({where})")

    libraries: dict[str, set[str]] = defaultdict(set)
    for a in scripts:
        name = urlparse(a.url).path.rsplit("/", 1)[-1].lower()
        m = re.match(r"(jquery|lodash|swiper|slick|vue|react(?:-dom)?|moment|bootstrap)[.-]?", name)
        if m:
            libraries[m.group(1)].add(a.url)
    for lib, urls in sorted(libraries.items()):
        if len(urls) > 1:
            add("warning", "duplicate_library", f"{lib} loaded {len(urls)} times: {', '.join(sorted(urls)[:3])}")

    hosts = {urlparse(a.url).netloc for a in page.assets if a.source == "third-party"}
    if len(hosts) > MANY_THIRD_PARTIES:
        add("warning", "many_third_parties", f"{len(hosts)} third-party hosts: {', '.join(sorted(hosts)[:8])}...")

    # The likely LCP image: first image in <main>, else first outside header and nav, never a logo.
    candidates = [i for i in page.images if i["_zone"] != "nav"
                  and "logo" not in (i.get("src", "") + i.get("alt", "") + i.get("class", "")).lower()]
    content = [i for i in candidates if i["_zone"] == "main"] or candidates
    if content and content[0].get("loading", "").lower() == "lazy":
        add("warning", "lcp_image_lazy", f"first content image is loading=lazy, which delays LCP: "
                                         f"{content[0].get('src', '')[:120]}")
    no_size = [i for i in page.images if not (i.get("width") and i.get("height"))]
    if no_size:
        add("warning", "images_missing_dimensions",
            f"{len(no_size)} of {len(page.images)} images lack width and height (layout shift)")
    return out


def source_summary(page: Page) -> list[tuple[str, int, int]]:
    """(source, number of files, bytes over the wire), heaviest first."""
    totals: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for a in page.assets:
        if a.fetched and a.fetched.status == 200:
            key = a.source if a.source in ("theme", "shopify") else f"{a.source}: {app_name(a.url)}"
            totals[key][0] += 1
            totals[key][1] += a.fetched.transfer
    return sorted(((k, n, b) for k, (n, b) in totals.items()), key=lambda t: -t[2])


# ---------- run ----------

def default_pages(base: str, timeout: float) -> list[str]:
    pages = [base + "/", base + "/collections/all"]
    got = fetch(f"{base}/products.json?limit=20", timeout, keep_body=True)
    try:
        products = json.loads(got.body)["products"]
        # Stores keep placeholder "products" for content blocks; a real one has images.
        handle = next(p["handle"] for p in products if p.get("images"))
        pages.append(f"{base}/products/{handle}")
    except (ValueError, KeyError, StopIteration):
        print(f"note: no product page found via /products.json ({got.status or got.error}); "
              "add one with --page /products/<handle>", file=sys.stderr)
    return pages


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Find what slows a Shopify storefront down: scripts, apps, images.")
    ap.add_argument("url", help="store URL, e.g. https://your-store.com")
    ap.add_argument("--page", action="append", default=[], help="extra path or URL to audit (repeatable)")
    ap.add_argument("--only", action="store_true", help="audit only the --page URLs")
    ap.add_argument("--out", default="speed-report.csv", help="findings CSV (default: speed-report.csv)")
    ap.add_argument("--resources", help="also write every script and stylesheet to this CSV")
    ap.add_argument("--timeout", type=float, default=20.0, help="seconds per request (default: 20)")
    args = ap.parse_args(argv)

    url = args.url if "://" in args.url else "https://" + args.url
    parts = urlparse(url)
    base = f"{parts.scheme}://{parts.netloc.lower()}"
    home = fetch(base + "/", args.timeout)
    if home.status != 200:
        print(f"error: cannot open {base}: {home.status or home.error}", file=sys.stderr)
        return 2
    final = urlparse(home.url)
    base, store_host = f"{final.scheme}://{final.netloc.lower()}", final.netloc.lower()

    urls = [] if args.only else default_pages(base, args.timeout)
    urls += [urljoin(base + "/", p) for p in args.page]
    cache: dict[str, Fetched] = {}
    findings: list[tuple[str, str, str, str]] = []
    resources: list[tuple] = []
    for page_url in urls:
        page = load_page(page_url, store_host, args.timeout, cache)
        print(f"\n{page_url}")
        if page.html.status == 200:
            scripts = [a for a in page.assets if a.kind == "script"]
            print(f"  HTML {kb(page.html.transfer)} in {page.html.seconds:.1f}s, {len(scripts)} scripts, "
                  f"{len(page.assets) - len(scripts)} stylesheets, {len(page.images)} images")
            for source, n, size in source_summary(page)[:12]:
                print(f"  {kb(size):>9}  {n:>2} files  {source}")
        for level, issue, detail in page_findings(page, store_host):
            findings.append((page_url, level, issue, detail))
            print(f"  {level}: {issue}: {detail}")
        for a in page.assets:
            f = a.fetched
            resources.append((page_url, a.kind, a.source, app_name(a.url), a.url, f.status if f else "",
                              f.transfer if f else "", f.size if f else "", a.blocking))

    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["page", "level", "issue", "detail"])
        writer.writerows(findings)
    if args.resources:
        with open(args.resources, "w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["page", "kind", "source", "app_or_host", "url", "status", "transfer_bytes",
                             "unpacked_bytes", "render_blocking"])
            writer.writerows(resources)
    errors = sum(1 for f in findings if f[1] == "error")
    print(f"\n{len(urls)} pages, {len(findings)} findings ({errors} errors) -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
