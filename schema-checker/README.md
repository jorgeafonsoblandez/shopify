# schema-checker

Checks the Product structured data (JSON-LD) on a Shopify store's product pages. Google builds product rich results (price, stock, rating in search) and free Merchant Center listings from it. Themes and apps often break it, and Search Console reports the damage weeks later. Standard library only.

## Usage

```sh
python schema_checker.py https://your-store.com                  # first 50 products from the sitemap
python schema_checker.py https://your-store.com --max-products 500
python schema_checker.py https://your-store.com/products/a-handle # one product
```

```
5 products checked, 5 without errors
  warning: identifiers_missing: 1
  warning: return_policy_missing: 5
  warning: shipping_missing: 5
report: schema-report.csv
```

The report (`url, level, issue, detail`) lists errors first. Errors stop a product from getting rich results or a merchant listing. Warnings are fields Google recommends.

| Option | Default | Meaning |
| --- | --- | --- |
| `--out FILE` | `schema-report.csv` | CSV file, or `-` for stdout |
| `--max-products N` | 50 | Product pages to check |
| `--delay S` | 1 | Seconds between products |
| `--timeout S` | 20 | Seconds per request |
| `--quiet` | off | No progress output |

## What it checks

| Issue | Level | When |
| --- | --- | --- |
| `json_ld_invalid` | error | A JSON-LD block doesn't parse, so Google drops it |
| `product_schema_missing` | error | No `Product` or `ProductGroup` on the page |
| `product_schema_duplicate` | warning | Several product blocks, usually theme plus a reviews or SEO app |
| `name_missing`, `image_missing` | error | Required fields |
| `offers_missing` | error | No offers, rating or review: no rich result at all |
| `price_missing`, `price_zero`, `currency_missing` | error | Merchant listings need a price above 0 and a currency |
| `price_mismatch` | error | Schema price differs from the store's real price. Merchant Center disapproves these |
| `availability_mismatch` | error | Schema says in stock while the variant is sold out, or the reverse |
| `availability_missing`, `brand_missing`, `description_missing`, `sku_missing` | warning | Recommended fields |
| `identifiers_missing` | warning | No GTIN or MPN. Says so when the store has barcodes the theme doesn't output |
| `shipping_missing`, `return_policy_missing` | warning | `shippingDetails` and `hasMerchantReturnPolicy`, recommended for merchant listings |

It reads `@graph` blocks and lists of nodes, and handles both a `Product` with an `offers` list and the newer `ProductGroup` with `hasVariant`. The real prices and stock come from `/products/<handle>.js`. When an offer's URL carries `?variant=`, it compares that exact variant; otherwise it compares against the set of variant prices.

## Tests

```sh
python -m unittest discover -s tests
```
