# price-rules

Bulk price changes that Shopify's bulk editor can't do, such as "raise every Acme product 8%, end prices in .99, never below a 35% margin". It reads a product export, applies the rules, and writes a small import CSV that changes only prices. Standard library only.

## Usage

1. **Products > Export**: all products, or the ones you want, as plain CSV.
2. Run one action, with any filters:

```sh
python price_rules.py products_export_1.csv --vendor Acme --change +8% --round .99 --min-margin 35%
python price_rules.py products_export_1.csv --tag summer --sale 20%
python price_rules.py products_export_1.csv --tag summer --end-sale
```

On Shopify's sample product file, with `--change +8% --round .99`:

```
16 variants in 3 products get new prices (16 matched the filters)
  compare-at cleared on 1 variants (it would no longer be above the price)
  physical-product-the-band-t-shirt (Small / green): 19.99 -> 21.99
  ...
import: price-update.csv  (Products > Import, tick 'Overwrite products with matching handles')
log: price-changes.csv
```

3. Check `price-changes.csv` (every variant, old and new price and compare-at, % change, notes).
4. Import `price-update.csv` in **Products > Import** with **Overwrite products with matching handles** ticked.

Optional: run `price-update.csv` through [csv-validator](../csv-validator/) first.

## Actions (pick one)

| Action | Effect |
| --- | --- |
| `--change +10%` / `-15%` / `+2.50` / `-1` / `=19.99` | Raise, cut or set prices |
| `--sale 20%` | Compare-at becomes the current price, and the price drops 20%. Already on sale: the discount is taken from the compare-at |
| `--end-sale` | Price goes back to the compare-at, and the compare-at is cleared |

| Modifier | Effect |
| --- | --- |
| `--round .99` | End new prices in .99 (or .95, .00...). `--round-mode up/down/nearest` (default nearest) |
| `--min-margin 35%` | Skip variants whose new price would leave less than 35% margin over Cost per item |
| `--scale-compare-at` | Apply `--change` to compare-at prices too. Without it, a compare-at that would end up at or below the new price is cleared, so no fake sale shows |

## Filters (all must match)

`--vendor`, `--type`, `--tag` (any of the given tags), `--handle`, `--handles-file`, `--title-contains`, `--status active`, and per variant `--sku-prefix`, `--min-price`, `--max-price`. Repeat a filter to allow several values.

## Why the import file is safe

- It holds only the handle, the title, the option name and value columns, and the price and compare-at columns. Shopify leaves every column that isn't in the file unchanged.
- Shopify's docs warn that a CSV update touching variant fields without the option columns deletes the variants and creates a default one. The option columns are always included.
- When one variant of a product changes, every variant row of that product goes into the file, unchanged ones with their current prices, so the product's option set stays complete.
- It accepts both the current (`URL handle`, `Price`) and older (`Handle`, `Variant Price`) export headers, and writes the same names back.

## Tests

```sh
python -m unittest discover -s tests
```
