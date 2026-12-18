# price-watch

Tracks price, stock and catalog changes on Shopify stores: competitors, suppliers, or your own store as a change log. Each run reads the public `/products.json` of every store, saves a snapshot and compares it with the last one. Standard library only.

## Usage

```sh
python price_watch.py competitor-one.com competitor-two.com
python price_watch.py --stores stores.txt
```

The first run saves a baseline. Later runs report what changed:

```
competitor-one.com
  145 products, 4 changes
    price_down: Tee (S): 20.00 -> 16.00 (-20.0%)
    sale_started: Tee (S): 20.00 -> 16.00 (-20.0%)
    sold_out: Tee (M)
    new_product: Winter Hat

2 stores, 4 changes -> changes.csv
```

| Change | Meaning |
| --- | --- |
| `price_down`, `price_up` | Variant price changed, with the percentage |
| `sale_started`, `sale_ended` | Compare-at price went above the price, or stopped being above it |
| `sold_out`, `back_in_stock` | Variant availability changed |
| `new_product`, `removed_product` | Product published or unpublished |
| `new_variant`, `removed_variant` | Variant added to or removed from a product |

`changes.csv` gets new rows each run (`time, store, change, handle, product, variant, old, new, percent, url`), so it builds a price history you can filter or chart in a spreadsheet.

| Option | Default | Meaning |
| --- | --- | --- |
| `--stores FILE` | | One store per line; `#` starts a comment |
| `--data DIR` | `price-watch-data` | Snapshot folder, one JSON file per store |
| `--changes FILE` | `changes.csv` | Change log, appended each run |
| `--delay S` | 1 | Seconds between pages of 250 products |
| `--timeout S` | 20 | Seconds per request |

A store that fails (blocked, rate-limited, offline) is reported and its last snapshot is kept, so the next good run still compares against real data. Exit code 1 only when every store fails.

## Run it daily

- **GitHub Actions:** copy [example-workflow.yml](example-workflow.yml) to `.github/workflows/` in your own repo with `price_watch.py` and a `stores.txt`. It runs every morning and commits the snapshots and `changes.csv`, so the git history is your price history.
- **Windows:** Task Scheduler, action `python C:\path\price_watch.py --stores C:\path\stores.txt`.
- **Mac or Linux:** cron, `0 7 * * * cd /path && python3 price_watch.py --stores stores.txt`.

## Limits

- Only products published to the Online Store are visible, priced in the store's default currency.
- Stock is in or out only; quantities are not public.
- Some stores block `/products.json`. Running more than a few times an hour gets you rate-limited; once or twice a day is plenty.

## Tests

```sh
python -m unittest discover -s tests
```
