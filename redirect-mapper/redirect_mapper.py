#!/usr/bin/env python3
"""Map old site URLs to new Shopify URLs and write a redirects CSV for import.

When you move a site to Shopify, every old URL that Google or customers know
must redirect to its new page, or you lose rankings and get 404s. This tool
reads the old URLs and the new store's URLs, matches them by slug (exact, then
fuzzy, preferring the same kind of page), and writes:

  redirects.csv  "Redirect from,Redirect to", ready for Shopify's
                 Content > Menus > URL redirects > Import
  review.csv     URLs it could not match safely, with its best guess

Old and new URLs can come from a sitemap URL, a site URL (its /sitemap.xml is
read), a local sitemap .xml, or a .txt/.csv list of URLs or paths.

Usage:
    python redirect_mapper.py old-urls.txt https://your-store.com
    python redirect_mapper.py https://old-site.com/sitemap.xml https://your-store.com --fallback /collections/all
"""

from __future__ import annotations

import argparse
import csv
import difflib
import re
import sys
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import Request, urlopen

USER_AGENT = "shopify-redirect-mapper/0.1"
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"
SHOPIFY_MAX_REDIRECTS = 100_000  # 200,000,000 on Shopify Plus
# Shopify refuses redirects from these paths.
BLOCKED_PREFIXES = ("/apps", "/application", "/cart", "/carts", "/orders", "/services", "/shop")
BLOCKED_EXACT = {"/products", "/collections", "/collections/all"}
OLD_EXTENSIONS = re.compile(r"\.(html?|php\d?|aspx?|jsp|cfm|cgi|shtml)$", re.I)
HOME_FILES = re.compile(r"^/(index|default|home)(\.\w+)?$", re.I)

# Path words that say what kind of page an old URL is.
KIND_HINTS = {
    "product": {"product", "products", "p", "item", "items", "shop", "store", "buy"},
    "collection": {"category", "categories", "collection", "collections", "c", "catalog", "catalogue",
                   "department", "range", "product-category"},
    "article": {"blog", "blogs", "news", "article", "articles", "post", "posts", "journal", "stories"},
    "page": {"page", "pages", "info", "about", "help", "content", "cms"},
}
SHOPIFY_KINDS = {"products": "product", "collections": "collection", "blogs": "article", "pages": "page"}


def fetch(url: str, timeout: float) -> bytes:
    req = Request(url, headers={"User-Agent": USER_AGENT})
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def sitemap_locs(root: ET.Element) -> list[str]:
    """The <loc> of each <url> or <sitemap> entry; skips nested <image:loc> and similar."""
    return [loc.text.strip() for entry in root for loc in entry
            if loc.tag in ("loc", "{" + SITEMAP_NS + "}loc") and loc.text and loc.text.strip()]


def urls_from_sitemap(data: bytes, timeout: float, seen: set[str] | None = None) -> list[str]:
    """Page URLs from sitemap XML, following a sitemap index over HTTP."""
    seen = seen if seen is not None else set()
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"not a valid sitemap: {exc}") from exc
    locs = sitemap_locs(root)
    if not root.tag.endswith("sitemapindex"):
        return locs
    urls: list[str] = []
    queue = deque(locs)
    while queue and len(seen) < 500:
        child = queue.popleft()
        if child in seen:
            continue
        seen.add(child)
        try:
            urls.extend(urls_from_sitemap(fetch(child, timeout), timeout, seen))
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            print(f"warning: skipped sitemap {child}: {getattr(exc, 'reason', exc)}", file=sys.stderr)
    return urls


def urls_from_list(text: str) -> list[str]:
    """First URL or /path on each line of a .txt or .csv file."""
    urls = []
    for row in csv.reader(text.splitlines()):
        for cell in row:
            cell = cell.strip()
            if cell.startswith(("http://", "https://", "/")):
                urls.append(cell)
                break
    return urls


def load_urls(source: str, timeout: float = 20) -> list[str]:
    if source.startswith(("http://", "https://")):
        parts = urlparse(source)
        if parts.path in ("", "/"):
            source = urljoin(source, "/sitemap.xml")
        data = fetch(source, timeout)
    else:
        with open(source, "rb") as fh:
            data = fh.read()
    head = data[:500].lstrip().lower()
    if head.startswith(b"<?xml") or b"<urlset" in head or b"<sitemapindex" in head:
        return urls_from_sitemap(data, timeout)
    return urls_from_list(data.decode("utf-8-sig", errors="replace"))


def path_of(url: str, keep_query: bool = False) -> str:
    """URL path for Shopify's redirect fields; the query only when asked (old sites like ?id=12)."""
    parts = urlparse(url)
    path = parts.path or "/"
    if len(path) > 1:
        path = path.rstrip("/")
    return path + (f"?{parts.query}" if keep_query and parts.query else "")


def slug_key(path: str) -> str:
    """Comparable slug: last path segment, no extension, lowercase words joined by dashes."""
    segments = [s for s in unquote(urlparse(path).path).split("/") if s]
    if not segments:
        return ""
    last = OLD_EXTENSIONS.sub("", segments[-1].lower())
    words = [w for w in re.split(r"[^\w]+|_", last) if w]
    named = [w for w in words if not w.isdigit()]  # drop numeric IDs like /123-blue-shirt
    return "-".join(named)  # a bare number (/product/123, /2024/05) can't be matched by name


def kind_of(path: str) -> str | None:
    segments = [s.lower() for s in urlparse(path).path.split("/") if s]
    if not segments:
        return None
    if segments[0] in SHOPIFY_KINDS and len(segments) > 1:
        return SHOPIFY_KINDS[segments[0]]
    for segment in segments[:-1] or segments[:1]:
        for kind, words in KIND_HINTS.items():
            if segment in words:
                return kind
    return None


def is_blocked(path: str) -> bool:
    bare = urlparse(path).path.lower().rstrip("/") or "/"
    return bare in BLOCKED_EXACT or any(bare == p or bare.startswith(p + "/") for p in BLOCKED_PREFIXES)


@dataclass
class Result:
    redirects: list[tuple[str, str]]
    review: list[tuple[str, str, str, str]]  # old, suggestion, score, reason
    unchanged: int


def map_redirects(old_urls: list[str], new_urls: list[str], threshold: float = 0.8,
                  fallback: str | None = None, keep_query: bool = False) -> Result:
    new_paths = sorted({path_of(u) for u in new_urls})
    existing = set(new_paths)
    by_key: dict[str, list[str]] = defaultdict(list)
    for path in new_paths:
        key = slug_key(path)
        if key:
            by_key[key].append(path)
    keys = list(by_key)

    redirects: list[tuple[str, str]] = []
    review: list[tuple[str, str, str, str]] = []
    unchanged = 0
    done: set[str] = set()

    def unmatched(old: str, suggestion: str, score: str, reason: str) -> None:
        if fallback:
            redirects.append((old, fallback))
            reason += f"; sent to fallback {fallback}"
        review.append((old, suggestion, score, reason))

    for url in old_urls:
        old = path_of(url, keep_query)
        if old in done:
            continue
        done.add(old)
        if urlparse(old).path in existing and not urlparse(old).query or old == "/":
            unchanged += 1
            continue
        if HOME_FILES.match(urlparse(old).path):
            redirects.append((old, "/"))
            continue
        if is_blocked(old):
            review.append((old, "", "", "Shopify can't redirect this path (it is reserved)"))
            continue
        key = slug_key(old)
        if not key:
            unmatched(old, "", "", "no slug to match")
            continue
        kind = kind_of(old)

        def rank(candidates: list[str], kind=kind) -> list[str]:
            same = [c for c in candidates if kind and kind_of(c) == kind]
            return same or candidates

        exact = rank(by_key.get(key, []))
        if len(exact) == 1:
            redirects.append((old, exact[0]))
            continue
        if len(exact) > 1:
            review.append((old, " | ".join(exact[:3]), "1.00", "same slug on several new pages"))
            continue

        scored = []
        for cand_key in difflib.get_close_matches(key, keys, n=5, cutoff=threshold - 0.15):
            ratio = difflib.SequenceMatcher(None, key, cand_key).ratio()
            for path in by_key[cand_key]:
                penalty = 0.1 if kind and kind_of(path) not in (kind, None) else 0.0
                scored.append((ratio - penalty, path))
        scored.sort(key=lambda s: (-s[0], s[1]))
        if not scored:
            unmatched(old, "", "", "no similar new page")
            continue
        best_score, best = scored[0]
        runner_up = scored[1][0] if len(scored) > 1 else 0.0
        if best_score >= threshold and best_score - runner_up >= 0.05:
            redirects.append((old, best))
        elif best_score >= threshold:
            unmatched(old, " | ".join(p for _, p in scored[:3]), f"{best_score:.2f}", "several close matches")
        else:
            unmatched(old, best, f"{best_score:.2f}", "best match below threshold")

    return Result(redirects, review, unchanged)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build a Shopify URL redirects CSV from old and new site URLs.")
    ap.add_argument("old", help="old URLs: site URL, sitemap URL, sitemap .xml, or .txt/.csv list")
    ap.add_argument("new", help="new store URLs: store URL (reads its sitemap), sitemap, or list")
    ap.add_argument("--out", default="redirects.csv", help="redirects CSV (default: redirects.csv)")
    ap.add_argument("--review", default="review.csv", help="URLs to check by hand (default: review.csv)")
    ap.add_argument("--threshold", type=float, default=0.8, help="fuzzy match score needed, 0-1 (default: 0.8)")
    ap.add_argument("--fallback", help="redirect unmatched URLs here too, e.g. / or /collections/all")
    ap.add_argument("--keep-query", action="store_true",
                    help="keep query strings in 'Redirect from' (for old URLs like /index.php?id=12)")
    ap.add_argument("--timeout", type=float, default=20.0, help="seconds per request (default: 20)")
    args = ap.parse_args(argv)

    try:
        old_urls = load_urls(args.old, args.timeout)
        new_urls = load_urls(args.new, args.timeout)
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        print(f"error: {getattr(exc, 'reason', exc)}", file=sys.stderr)
        return 2
    if not old_urls or not new_urls:
        print(f"error: found {len(old_urls)} old and {len(new_urls)} new URLs; need both", file=sys.stderr)
        return 2

    result = map_redirects(old_urls, new_urls, args.threshold, args.fallback, args.keep_query)
    with open(args.out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["Redirect from", "Redirect to"])
        writer.writerows(result.redirects)
    with open(args.review, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["old", "suggestion", "score", "reason"])
        writer.writerows(result.review)

    reasons = Counter(r[3].split(";")[0] for r in result.review)
    print(f"{len(old_urls)} old URLs, {len(new_urls)} new URLs")
    print(f"  {len(result.redirects)} redirects -> {args.out}")
    print(f"  {result.unchanged} already exist on the new store (no redirect needed)")
    print(f"  {len(result.review)} to review -> {args.review}")
    for reason, n in reasons.most_common():
        print(f"    {reason}: {n}")
    if len(result.redirects) > SHOPIFY_MAX_REDIRECTS:
        print(f"warning: Shopify allows {SHOPIFY_MAX_REDIRECTS:,} redirects (more on Plus)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
