# reorder-planner

Tells you what runs out first, what to reorder now and how many, and which stock isn't moving. It combines how fast each SKU sells (orders export) with stock and incoming units across all locations (inventory export). Offline, any plan, standard library only.

## Usage

1. **Orders > Export**: orders from at least the last 60 days.
2. **Products > Inventory > Export**: all locations, "All states" format (the other format works too).
3. Run:

```sh
python reorder_planner.py --orders orders_export_1.csv --inventory inventory_export_1.csv --lead-time 21
```

On the test fixture, with a 21-day lead time:

```
5 variants in inventory, 151 line items sold; plan from the last 60 days
  out_of_stock: 1, reorder_now: 1, ok: 0, overstock: 1, no_sales: 1

  status        days  order  product
  out_of_stock     0     58  Hat
  reorder_now     20     52  Tee - S [TEE-S]
note: orders not counted: 1 canceled, 1 refunded
note: 1 items sold in the window are not in the inventory file (custom items, deleted products or SKU changes), e.g. Custom engraving

plan: reorder.csv
```

`reorder.csv` has every active variant, most urgent first: status, SKU, product, available, incoming, units sold, units per day, days of stock, the date it runs out, reorder point, suggested order and 30-day trend.

| Option | Default | Meaning |
| --- | --- | --- |
| `--window N` | 60 | Days of sales used for the selling rate |
| `--lead-time N` | 14 | Days from placing an order to stock arriving |
| `--safety N` | 7 | Extra days of stock kept as a buffer |
| `--cover N` | 30 | Days of sales each reorder should cover |
| `--pack N` | 1 | Round order quantities up to the case size |
| `--overstock-days N` | 180 | Flag stock that lasts longer than this |
| `--as-of DATE` | newest order | Plan from this date (YYYY-MM-DD) |
| `--out FILE` | `reorder.csv` | Plan CSV |

## How it works

- **Selling rate** = units sold in the window ÷ window days. Canceled, voided and fully refunded orders don't count.
- **Stock** = Available plus Incoming, summed over all locations.
- **Reorder point** = rate × (lead time + safety days).
- **Status:** `out_of_stock` when nothing is available but it sells; `reorder_now` when stock plus incoming is at or below the reorder point; `overstock` when stock lasts longer than `--overstock-days`; `no_sales` when nothing sold in the window (dead stock); `ok` otherwise. Variants with no stock and no sales are left out.
- **Suggested order** = rate × (lead time + safety + cover) − stock − incoming, rounded up to `--pack`.
- **Trend** compares the last 30 days with the rest of the window: `+100%` means it now sells twice as fast.

Sales are matched to inventory by SKU, and by "Product - Variant" name for variants without a SKU. Items that match nothing (custom items, deleted products, changed SKUs) are counted in a note.

## Tests

```sh
python -m unittest discover -s tests
```
