# seo-checker

Crawls a Shopify store and writes a CSV of SEO issues. Uses only the Python standard library, so there is nothing to install. It works on most other sites too.

## Usage

```sh
python seo_checker.py https://your-store.com
```

The report goes to `seo-report.csv`, and a summary prints at the end:

```
15 pages checked, 52 issues
  h1_missing: 5
  img_missing_alt: 15
  meta_description_too_long: 9
  ...
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--out FILE` | `seo-report.csv` | CSV file to write, or `-` for stdout |
| `--max-pages N` | 200 | Pages to crawl |
| `--max-links N` | 1000 | Extra internal links to status-check after the crawl |
| `--delay S` | 0.5 | Seconds between requests |
| `--timeout S` | 15 | Seconds per request |
| `--no-sitemap` | off | Follow links only, skip `/sitemap.xml` |
| `--quiet` | off | No progress output |

## What it checks

| Issue | When |
| --- | --- |
| `title_missing` | No `<title>` |
| `title_too_long` | Title over 60 characters |
| `title_duplicate` | Same title on more than one page |
| `meta_description_missing` | No meta description, or an empty one |
| `meta_description_too_long` | Meta description over 160 characters |
| `meta_description_duplicate` | Same meta description on more than one page |
| `h1_missing` / `h1_multiple` | No H1, or more than one |
| `img_missing_alt` | Images with a missing or empty `alt` (count and first 3) |
| `broken_link` | Internal link that returns 4xx/5xx or fails (with the page that links to it) |
| `sitemap_url_error` | URL in the sitemap that returns 4xx/5xx |

## How it crawls

1. Opens the store URL and follows redirects, so a `*.myshopify.com` address moves to the real domain.
2. Reads `/sitemap.xml`, including Shopify's sitemap index.
3. Follows internal links from each page until `--max-pages` is reached.
4. Status-checks the internal links it didn't crawl.

It strips query strings and fragments, so variants and filters count once, and skips `/cart`, `/account`, `/checkout`, `/search`, `/cdn/` and `/apps/`. Run it on stores you manage, and keep the delay polite.

## Tests

```sh
python -m unittest discover -s tests
```

The tests run the checker against a fake store on localhost.
