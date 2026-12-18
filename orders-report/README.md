# orders-report

Turns Shopify's orders export into a sales and retention report, offline and on any plan. Shopify's own customer and retention reports need higher plans; this needs only the CSV. Standard library only.

## Usage

1. In Shopify admin: **Orders > Export > All orders > Export orders** (CSV for Excel or plain CSV). Big exports arrive by email, sometimes as several files.
2. Run:

```sh
python orders_report.py orders_export_1.csv orders_export_2.csv
```

On a generated export of 20,000 orders:

```
Period                               2023-01-01 to 2024-12-30
Orders                               20,000
Net revenue (after refunds)          800,000.00 USD
Average order value                  40.00 USD
Customers (by email)                 4,961
Repeat customer rate                 61.0%
Revenue from returning customers     75.2%
Median days to 2nd order             104
...
segments: champion 1184, loyal 857, new 156, at_risk 675, one_time 836, lost 1253
```

It writes an `orders-report/` folder:

| File | Contents |
| --- | --- |
| `report.md` | Everything below in one readable page |
| `monthly.csv` | Orders, revenue, AOV, new customers and returning orders per month |
| `cohorts.csv` | Retention: share of each month's new customers who ordered again 1 to 12 months later |
| `products.csv` | Units, revenue (after line discounts) and orders per product or SKU |
| `discounts.csv` | Per discount code: orders, revenue, discount given, AOV against orders without a code, new customers won |
| `customers.csv` | One row per customer: segment, orders, revenue, first and last order, days since last order, accepts marketing |

| Option | Meaning |
| --- | --- |
| `--out DIR` | Output folder (default `orders-report`) |
| `--include-pending` | Count pending and authorized orders too |

## Customer segments

Recency counts back from the newest order in the export, so an old export still segments correctly.

| Segment | Rule | What to send |
| --- | --- | --- |
| `champion` | 3+ orders, last within 90 days | Early access, referral asks |
| `loyal` | 2+ orders, last within 180 days | New arrivals, bundles |
| `new` | 1 order within 60 days | Welcome series, second-order offer |
| `at_risk` | 2+ orders, none for 6 to 12 months | Win-back offer |
| `one_time` | 1 order, 2 to 12 months ago | Second-order nudge |
| `lost` | Nothing for over a year | Last-chance offer, or stop emailing |

Filter `customers.csv` on `accepts_marketing = yes` before uploading a segment to your email tool.

## What counts

- Revenue is order Total minus Refunded Amount.
- Canceled, voided and expired orders are left out, and pending or authorized ones too unless `--include-pending` is set. The report says how many were left out.
- Customers are matched by email, ignoring case. Orders without email (POS, some guest checkouts) count in revenue but not in customer metrics.
- Discount codes come from the export's Discount Code column, which per Shopify holds manual codes only, not automatic discounts.
- The export carries one row per line item, with order fields only on an order's first row; rows are grouped by order Name.

`customers.csv` holds customer emails and names. Keep it private.

## Tests

```sh
python -m unittest discover -s tests
```
