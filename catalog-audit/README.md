# catalog-audit

Audits a Shopify store's product data and writes a CSV of problems to fix. It reads the store's public `/products.json` feed, so it needs no API key or app install. Standard library only.

## Usage

```sh
python catalog_audit.py https://your-store.com
```

The report goes to `catalog-report.csv` (`handle, url, issue, detail`), and a summary prints at the end:

```
145 products, 413 variants, 30 issues on 29 products
  compare_at_not_higher: 25
  image_low_res: 1
  product_type_missing: 1
  sold_out: 3
```

| Option | Default | Meaning |
| --- | --- | --- |
| `--out FILE` | `catalog-report.csv` | CSV file to write, or `-` for stdout |
| `--max-products N` | 25000 | Stop after this many products |
| `--delay S` | 1 | Seconds between pages of 250 products |
| `--timeout S` | 20 | Seconds per request |
| `--quiet` | off | No progress output |

## What it checks

| Issue | Why it matters |
| --- | --- |
| `no_images` | Products without images barely sell and are rejected by Google Shopping |
| `image_low_res` | Images under 800 px on the short side look soft and can't zoom |
| `description_missing` / `description_short` | No description, or under 30 words: weak for SEO and for buyers |
| `product_type_missing` | Product type drives filters, collections and feeds |
| `tags_missing` | Tags drive automated collections and search filters |
| `title_duplicate` | Same title on several products confuses customers and search engines |
| `price_zero` | A variant at 0.00, usually a mistake |
| `compare_at_not_higher` | Compare-at price equal to or below the price, so the "sale" shows no saving |
| `sku_missing` / `sku_duplicate` | Breaks inventory, fulfilment apps and marketplace feeds |
| `weight_missing` | Shipped variants at 0 g get wrong weight-based shipping rates |
| `sold_out` | Every variant unavailable |
| `variant_images_missing` | Several colours and several images, but no variant shows its own image |

## Limits

- Only products published to the Online Store appear in `/products.json`. Drafts don't.
- Some stores block the feed (headless or custom setups) and return 403 or 404; the tool says so. Password-protected stores are detected too.
- Shopify rate-limits the feed. The tool waits as long as Shopify asks (`Retry-After`). If the store still refuses, it audits the pages it already has.

## Tests

```sh
python -m unittest discover -s tests
```
