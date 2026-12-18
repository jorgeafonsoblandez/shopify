# csv-validator

Checks a Shopify product CSV before you import it, so you fix problems with line numbers in hand instead of decoding Shopify's import email. Standard library only.

## Usage

```sh
python csv_validator.py products.csv
```

```
line 1: warning: unknown column 'Mystery column': Shopify will ask you to match it, or ignore it
line 2: error: 'shirt': Status 'Live' must be active, draft or archived
line 2: error: Price '$20' must be a plain number like 9.99 (no currency or commas)
line 3: error: 'shirt': variant 'S' repeats line 2 (Shopify: 'options are not unique')
line 7: error: handle 'shirt' already used on line 2: Shopify ignores these rows. Keep all rows of a product together, one handle each

4 products, 6 variants: 16 errors, 3 warnings
```

| Option | Meaning |
| --- | --- |
| `--errors-only` | Hide warnings |
| `--strict` | Exit 1 on warnings too |

Exit codes: `0` no errors, `1` errors (or warnings with `--strict`), `2` file unreadable. Use it in a script or CI before automated imports.

It accepts both the current header names (`URL handle`, `Price`, `Product image URL`) and the older ones (`Handle`, `Variant Price`, `Image Src`), which Shopify still imports. Shopify's own sample file passes with no errors.

## What it checks

**File:** UTF-8 encoding (Excel's default isn't), broken or smart quotes, empty file.

**Columns:** Title column present, unknown columns, the same column twice under old and new names, `Barcode` and `Barcodes` together (Shopify rejects the file), option value columns without option name columns, variant columns without option columns (an update would delete existing variants).

**Products:** handles with spaces or invalid characters, a product's rows split across the file (Shopify ignores the later block), a product's first row without a Title ("did not contain product data"), rows with neither handle nor title, blank or invalid Status, and the limits Shopify documents: 3 options, 250 images, 250 tags, 2,048 variants, 20 barcodes, Collection 255 characters, image alt text 512 characters, and SEO title (70) and description (320) as warnings.

**Variants:** blank or repeated option values ("options are not unique"), option values without an option name, prices and costs that aren't plain numbers, compare-at prices not above the price, invalid true/false values, inventory policy (`deny`/`continue`), inventory tracker, quantity missing or not a whole number when Shopify tracks stock, blank or invalid fulfillment service, weight not in whole grams, weight and dimension units, and packed dimensions only partly filled.

**Images:** URLs that don't start with `http(s)://`, resized copies (`_thumb`, `_small`, `_medium`), and invalid image positions.

## Tests

```sh
python -m unittest discover -s tests
```
