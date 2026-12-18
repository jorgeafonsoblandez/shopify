# shopify

Small, practical tools for Shopify stores. Each one is a single Python file with no dependencies (Python 3.10+), and each folder has its own README.

| Project | What it does |
| --- | --- |
| [seo-checker](seo-checker/) | Crawls a store and reports SEO issues: titles, meta descriptions, H1s, image alt text, broken internal links. |
| [catalog-audit](catalog-audit/) | Audits product data from the public `/products.json`: missing images and descriptions, fake discounts, missing or duplicate SKUs, zero weights, and more. No API key needed. |
| [csv-validator](csv-validator/) | Checks a product CSV before import and reports what Shopify would reject or import wrong, with line numbers. |
| [redirect-mapper](redirect-mapper/) | For a move to Shopify: matches old site URLs to new store URLs and writes a redirects CSV ready to import. |
| [schema-checker](schema-checker/) | Checks product JSON-LD against Google's rich result and merchant listing rules, and compares schema prices and stock with the store's real data. |
| [speed-audit](speed-audit/) | Measures every script and stylesheet by source (theme, Shopify, app embeds, ScriptTag apps, third parties) and finds dead app scripts, render-blocking code and image problems. |
| [price-watch](price-watch/) | Tracks competitors' (or your own) prices, sales, stock and new products run after run, into a CSV price history. |

All tools write CSV reports you can open in Excel or Google Sheets.

## Development

```sh
pip install ruff
ruff check .
for d in */tests; do python -m unittest discover -s "$d"; done
```

CI runs the same checks on every push and pull request.
