# redirect-mapper

Builds the URL redirects for a move to Shopify. Every old URL that Google or customers know needs a redirect to its new page, or you lose rankings and send people to 404s. This tool matches old URLs to the new store's URLs and writes a CSV you can import straight into Shopify. Standard library only.

## Usage

```sh
python redirect_mapper.py OLD NEW
```

`OLD` and `NEW` can each be:

- a site URL (its `/sitemap.xml` is read, including sitemap indexes): `https://your-store.com`
- a sitemap URL: `https://old-site.com/sitemap_index.xml`
- a local sitemap `.xml` file
- a `.txt` or `.csv` list of URLs or paths, one per line. The first URL in each row is used, so an analytics or Search Console export works as it is.

Old site already offline? Use a list exported from Google Search Console or analytics, or a crawl you saved before the move.

```
19 old URLs, 2546 new URLs
  17 redirects -> redirects.csv
  0 already exist on the new store (no redirect needed)
  2 to review -> review.csv
    best match below threshold: 1
    no similar new page: 1
```

Import `redirects.csv` in Shopify admin: **Content > Menus > URL redirects > Import**. Then work through `review.csv` (`old, suggestion, score, reason`) and add those by hand.

| Option | Default | Meaning |
| --- | --- | --- |
| `--out FILE` | `redirects.csv` | Redirects to import |
| `--review FILE` | `review.csv` | URLs to check by hand |
| `--threshold N` | 0.8 | Similarity (0 to 1) a fuzzy match needs |
| `--fallback PATH` | none | Also redirect unmatched URLs here, e.g. `/collections/all` (they stay in the review file) |
| `--keep-query` | off | Keep query strings in "Redirect from", for old URLs like `/index.php?id=12` |
| `--timeout S` | 20 | Seconds per request |

## How it matches

1. Skips URLs that already exist on the new store, and `/` itself. Sends `/index.php`, `/default.aspx` and similar to `/`.
2. Turns each URL's last segment into a slug: lowercase, no `.html`/`.php`/`.aspx`, underscores as dashes, numeric IDs dropped (`/product/123-blue-shirt.html` becomes `blue-shirt`).
3. Exact slug match first. If the slug exists on several new pages, it prefers the same kind of page. The kind comes from the old path: `/product/`, `/p/` or `/item/` means a product; `/category/` or `/catalog/` a collection; `/blog/` or `/news/` an article; `/page/` or `/info/` a page.
4. Then a fuzzy match, accepted only above the threshold and clearly ahead of the next candidate.
5. Anything ambiguous, below the threshold or on a path Shopify reserves (`/cart`, `/shop`, `/apps`, `/orders` and the others) goes to review, never to a guessed redirect.

Shopify allows 100,000 redirects (more on Plus); the tool warns above that.

## Tests

```sh
python -m unittest discover -s tests
```
