#!/usr/bin/env python3
"""SEO checker for Shopify stores (works on most sites). Standard library only.

Crawls a store from its sitemap and its internal links, then writes a CSV of
issues: missing, long or duplicate titles and meta descriptions, missing or
multiple H1s, images without alt text, and broken internal links.

Usage:
    python seo_checker.py https://your-store.com
    python seo_checker.py https://your-store.com --max-pages 500 --out report.csv
"""

from __future__ import annotations

import argparse
import csv
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.error import HTTPError, URLError
from urllib.parse import urldefrag, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen

USER_AGENT = "seo-checker/0.1"
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
TITLE_MAX = 60
DESCRIPTION_MAX = 160
MAX_BODY_BYTES = 5_000_000

# Shopify paths that are private, per visitor, or endless; never crawl them.
SKIP_PREFIXES = ("/cart", "/account", "/checkout", "/checkouts", "/search", "/cdn/", "/apps/")
ASSET_EXTENSIONS = (
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".css", ".js",
    ".pdf", ".zip", ".xml", ".json", ".txt", ".mp4", ".woff", ".woff2",
)


@dataclass
class Response:
    url: str
    status: int | None
    content_type: str = ""
    body: bytes = b""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.status is not None and self.status < 400

    @property
    def is_html(self) -> bool:
        return "html" in self.content_type.lower()

    def text(self) -> str:
        charset = "utf-8"
        for part in self.content_type.split(";"):
            key, _, value = part.strip().partition("=")
            if key.lower() == "charset" and value:
                charset = value.strip("\"'")
        try:
            return self.body.decode(charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


@dataclass
class Page:
    url: str
    title: str | None = None
    description: str | None = None
    h1_count: int = 0
    images_missing_alt: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)


class PageParser(HTMLParser):
    """Collects the SEO-relevant parts of one HTML page."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.title: str | None = None
        self.description: str | None = None
        self.h1_count = 0
        self.images_missing_alt: list[str] = []
        self.links: list[str] = []
        self._in_title = False
        self._title_parts: list[str] = []
        self._svg_depth = 0  # <title> inside an SVG icon is not the page title

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {key.lower(): (value or "") for key, value in attrs}
        if tag == "svg":
            self._svg_depth += 1
        elif tag == "title" and self.title is None and self._svg_depth == 0:
            self._in_title = True
            self._title_parts = []
        elif tag == "meta" and a.get("name", "").lower() == "description":
            if self.description is None:
                self.description = a.get("content", "").strip()
        elif tag == "h1":
            self.h1_count += 1
        elif tag == "img":
            if not a.get("alt", "").strip():
                self.images_missing_alt.append(a.get("src") or a.get("data-src") or "(no src)")
        elif tag == "a" and a.get("href"):
            self.links.append(a["href"].strip())

    def handle_endtag(self, tag: str) -> None:
        if tag == "svg" and self._svg_depth:
            self._svg_depth -= 1
        elif tag == "title" and self._in_title:
            self._in_title = False
            self.title = " ".join("".join(self._title_parts).split())

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)


def parse_page(url: str, html: str) -> Page:
    parser = PageParser()
    parser.feed(html)
    parser.close()
    return Page(
        url=url,
        title=parser.title,
        description=parser.description,
        h1_count=parser.h1_count,
        images_missing_alt=parser.images_missing_alt,
        links=parser.links,
    )


def fetch(url: str, timeout: float, method: str = "GET") -> Response:
    headers = {"User-Agent": USER_AGENT, "Accept": "text/html,application/xml;q=0.9,*/*;q=0.8"}
    try:
        with urlopen(Request(url, headers=headers, method=method), timeout=timeout) as resp:
            body = resp.read(MAX_BODY_BYTES) if method == "GET" else b""
            return Response(resp.geturl(), resp.status, resp.headers.get("Content-Type", ""), body)
    except HTTPError as exc:
        return Response(url, exc.code, exc.headers.get("Content-Type", "") if exc.headers else "")
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return Response(url, None, error=str(reason))


def normalize(url: str) -> str:
    """Drop fragment and query (variants, filters, tracking) so each page is crawled once."""
    url, _ = urldefrag(url)
    parts = urlparse(url)
    return urlunparse((parts.scheme.lower(), parts.netloc.lower(), parts.path or "/", "", "", ""))


def site_key(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def is_crawlable(url: str, site: str) -> bool:
    parts = urlparse(url)
    if parts.scheme not in ("http", "https") or site_key(url) != site:
        return False
    path = parts.path.lower()
    if any(path == p.rstrip("/") or path.startswith(p) for p in SKIP_PREFIXES):
        return False
    return not path.endswith(ASSET_EXTENSIONS)


def sitemap_locs(root: ET.Element) -> list[str]:
    """The <loc> of each <url> or <sitemap> entry; skips nested <image:loc> and similar."""
    return [loc.text.strip() for entry in root for loc in entry
            if loc.tag in ("loc", "{" + SITEMAP_NS + "}loc") and loc.text and loc.text.strip()]


def sitemap_urls(base: str, timeout: float, limit: int) -> list[str]:
    """Page URLs from /sitemap.xml, following a sitemap index (Shopify uses one)."""
    urls: list[str] = []
    queue = deque([urljoin(base, "/sitemap.xml")])
    seen: set[str] = set()
    while queue and len(urls) < limit and len(seen) < 50:
        sitemap = queue.popleft()
        if sitemap in seen:
            continue
        seen.add(sitemap)
        resp = fetch(sitemap, timeout)
        if resp.status != 200 or not resp.body:
            continue
        try:
            root = ET.fromstring(resp.body)
        except ET.ParseError:
            continue
        is_index = root.tag.endswith("sitemapindex")
        (queue if is_index else urls).extend(sitemap_locs(root))
    return urls[:limit]


@dataclass
class Report:
    pages: dict[str, Page]
    statuses: dict[str, Response]
    issues: list[tuple[str, str, str]]


def check_site(
    start_url: str,
    max_pages: int = 200,
    max_links: int = 1000,
    delay: float = 0.5,
    timeout: float = 15.0,
    use_sitemap: bool = True,
    log=None,
) -> Report:
    if "://" not in start_url:
        start_url = "https://" + start_url
    home = fetch(normalize(start_url), timeout)
    if not home.ok:
        raise RuntimeError(f"cannot open {start_url}: {home.status or home.error}")
    base = normalize(home.url)  # after redirects, e.g. *.myshopify.com to the real domain
    site = site_key(base)

    queue: deque[str] = deque([base])
    sitemap_set: set[str] = set()
    if use_sitemap:
        for url in sitemap_urls(base, timeout, max_pages):
            url = normalize(url)
            if is_crawlable(url, site):
                sitemap_set.add(url)
                queue.append(url)

    pages: dict[str, Page] = {}
    statuses: dict[str, Response] = {base: home}
    linked_from: dict[str, set[str]] = defaultdict(set)
    seen: set[str] = set()

    while queue and len(pages) < max_pages:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)
        resp = home if url == base else fetch(url, timeout)
        statuses[url] = resp
        if url != base and delay:
            time.sleep(delay)
        if not resp.ok or not resp.is_html:
            continue
        page = parse_page(url, resp.text())
        pages[url] = page
        if log:
            log(f"[{len(pages)}/{max_pages}] {url}")
        for href in page.links:
            target = normalize(urljoin(resp.url, href))
            if is_crawlable(target, site):
                linked_from[target].add(url)
                if target not in seen:
                    queue.append(target)

    # Internal links the crawl did not reach still get a status check.
    unchecked = [t for t in linked_from if t not in statuses][:max_links]
    for target in unchecked:
        resp = fetch(target, timeout, method="HEAD")
        if resp.status in (403, 405, 501):  # some servers refuse HEAD
            resp = fetch(target, timeout)
        statuses[target] = resp
        if delay:
            time.sleep(delay)

    return Report(pages, statuses, find_issues(pages, statuses, linked_from, sitemap_set))


def find_issues(
    pages: dict[str, Page],
    statuses: dict[str, Response],
    linked_from: dict[str, set[str]],
    sitemap_set: set[str],
) -> list[tuple[str, str, str]]:
    issues: list[tuple[str, str, str]] = []
    titles = Counter(p.title.lower() for p in pages.values() if p.title)
    descriptions = Counter(p.description.lower() for p in pages.values() if p.description)

    for page in pages.values():
        if not page.title:
            issues.append((page.url, "title_missing", ""))
        else:
            if len(page.title) > TITLE_MAX:
                issues.append((page.url, "title_too_long", f"{len(page.title)} chars: {page.title}"))
            if titles[page.title.lower()] > 1:
                issues.append((page.url, "title_duplicate", page.title))
        if not page.description:
            issues.append((page.url, "meta_description_missing", ""))
        else:
            if len(page.description) > DESCRIPTION_MAX:
                issues.append((page.url, "meta_description_too_long", f"{len(page.description)} chars"))
            if descriptions[page.description.lower()] > 1:
                issues.append((page.url, "meta_description_duplicate", page.description[:100]))
        if page.h1_count == 0:
            issues.append((page.url, "h1_missing", ""))
        elif page.h1_count > 1:
            issues.append((page.url, "h1_multiple", f"{page.h1_count} H1 tags"))
        if page.images_missing_alt:
            sample = ", ".join(page.images_missing_alt[:3])
            issues.append((page.url, "img_missing_alt", f"{len(page.images_missing_alt)} images: {sample}"))

    for url, resp in statuses.items():
        if resp.ok:
            continue
        status = str(resp.status) if resp.status else f"error: {resp.error}"
        sources = sorted(linked_from.get(url, ()))
        if sources:
            more = f" (+{len(sources) - 1} more)" if len(sources) > 1 else ""
            issues.append((url, "broken_link", f"{status}, linked from {sources[0]}{more}"))
        elif url in sitemap_set:
            issues.append((url, "sitemap_url_error", status))

    issues.sort(key=lambda row: (row[1], row[0]))
    return issues


def write_csv(issues: list[tuple[str, str, str]], out) -> None:
    writer = csv.writer(out)
    writer.writerow(["url", "issue", "detail"])
    writer.writerows(issues)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="SEO checker for Shopify stores. Writes a CSV report.")
    ap.add_argument("url", help="store URL, e.g. https://your-store.com")
    ap.add_argument("--out", default="seo-report.csv", help="CSV file, or - for stdout (default: seo-report.csv)")
    ap.add_argument("--max-pages", type=int, default=200, help="pages to crawl (default: 200)")
    ap.add_argument("--max-links", type=int, default=1000, help="extra internal links to status-check (default: 1000)")
    ap.add_argument("--delay", type=float, default=0.5, help="seconds between requests (default: 0.5)")
    ap.add_argument("--timeout", type=float, default=15.0, help="seconds per request (default: 15)")
    ap.add_argument("--no-sitemap", action="store_true", help="crawl links only, skip /sitemap.xml")
    ap.add_argument("--quiet", action="store_true", help="no progress output")
    args = ap.parse_args(argv)

    log = None if args.quiet else (lambda msg: print(msg, file=sys.stderr))
    try:
        report = check_site(
            args.url,
            max_pages=args.max_pages,
            max_links=args.max_links,
            delay=args.delay,
            timeout=args.timeout,
            use_sitemap=not args.no_sitemap,
            log=log,
        )
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.out == "-":
        write_csv(report.issues, sys.stdout)
    else:
        with open(args.out, "w", newline="", encoding="utf-8") as fh:
            write_csv(report.issues, fh)

    counts = Counter(issue for _, issue, _ in report.issues)
    print(f"\n{len(report.pages)} pages checked, {len(report.issues)} issues", file=sys.stderr)
    for issue, n in sorted(counts.items()):
        print(f"  {issue}: {n}", file=sys.stderr)
    if args.out != "-":
        print(f"report: {args.out}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
