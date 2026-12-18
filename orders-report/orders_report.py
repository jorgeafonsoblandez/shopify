#!/usr/bin/env python3
"""Sales report from Shopify's orders CSV export. Works offline, on any plan.

Shopify's own retention and customer reports need higher plans. This turns
the orders export (Orders > Export > All orders) into the numbers a growing
store needs: revenue by month, average order value, repeat customer rate,
cohort retention, top products, discount code performance, refunds, and a
customer list split into segments (champions, at risk, lost...) ready for
email campaigns. Standard library only.

Usage:
    python orders_report.py orders_export_1.csv orders_export_2.csv
    python orders_report.py orders_export.csv --out report --include-pending
Writes report.md and CSV tables into the --out folder.
"""

from __future__ import annotations

import argparse
import csv
import os
import re
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime

PAID = {"paid", "partially_refunded", "refunded", "partially_paid"}
PENDING = {"pending", "authorized"}
DATE_FORMATS = ("%Y-%m-%d %H:%M:%S %z", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                "%Y-%m-%d", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y", "%d/%m/%Y %H:%M", "%d/%m/%Y")
COHORT_MONTHS = 12

# Segment rules, checked in order. Recency is days since the customer's last
# order, counted back from the newest order in the export.
SEGMENTS = [
    ("champion", lambda r, f: f >= 3 and r <= 90),
    ("loyal", lambda r, f: f >= 2 and r <= 180),
    ("new", lambda r, f: f == 1 and r <= 60),
    ("at_risk", lambda r, f: f >= 2 and r <= 365),
    ("one_time", lambda r, f: f == 1 and r <= 365),
    ("lost", lambda r, f: True),
]


def parse_date(value: str) -> date | None:
    value = value.strip()
    if not value:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt).date()
        except ValueError:
            continue
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", value)
    return date(int(m[1]), int(m[2]), int(m[3])) if m else None


def money(value: str) -> float:
    cleaned = re.sub(r"[^\d.\-]", "", (value or "").replace(",", ""))
    try:
        return float(cleaned) if cleaned not in ("", "-", ".") else 0.0
    except ValueError:
        return 0.0


@dataclass
class LineItem:
    name: str
    sku: str
    quantity: int
    price: float
    discount: float

    @property
    def revenue(self) -> float:
        return self.quantity * self.price - self.discount


@dataclass
class Order:
    key: str
    name: str
    email: str
    customer_name: str
    created: date | None
    status: str
    canceled: bool
    total: float
    refunded: float
    discount_code: str
    discount_amount: float
    currency: str
    accepts_marketing: bool
    source: str
    items: list[LineItem] = field(default_factory=list)

    @property
    def net(self) -> float:
        return self.total - self.refunded


def read_orders(paths: list[str]) -> tuple[list[Order], list[str]]:
    orders: dict[str, Order] = {}
    notes: list[str] = []
    for path in paths:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = {h.strip().lower(): h for h in reader.fieldnames or []}
            missing = [h for h in ("name", "created at", "total", "lineitem name") if h not in headers]
            if missing:
                raise ValueError(f"{path}: not an orders export (missing {', '.join(missing)})")

            def col(row, name, headers=headers):
                h = headers.get(name)
                return (row.get(h) or "").strip() if h else ""

            for row in reader:
                name = col(row, "name")
                if not name:
                    continue
                key = name  # Name is on every row; Id and most order fields only on an order's first row
                order = orders.get(key)
                if order is None:
                    order = orders[key] = Order(
                        key=key, name=name, email=col(row, "email").lower(),
                        customer_name=col(row, "billing name") or col(row, "shipping name"),
                        created=parse_date(col(row, "created at")),
                        status=col(row, "financial status").lower(),
                        canceled=bool(col(row, "canceled at") or col(row, "cancelled at")),
                        total=money(col(row, "total")), refunded=money(col(row, "refunded amount")),
                        discount_code=col(row, "discount code"), discount_amount=money(col(row, "discount amount")),
                        currency=col(row, "currency"),
                        accepts_marketing=col(row, "accepts marketing").lower() in ("yes", "true"),
                        source=col(row, "source"))
                item_name = col(row, "lineitem name")
                if item_name:
                    qty = col(row, "lineitem quantity")
                    order.items.append(LineItem(item_name, col(row, "lineitem sku"),
                                                int(float(qty)) if re.fullmatch(r"-?\d+(\.0+)?", qty) else 0,
                                                money(col(row, "lineitem price")),
                                                money(col(row, "lineitem discount"))))
    undated = [o for o in orders.values() if o.created is None]
    if undated:
        notes.append(f"{len(undated)} orders skipped: unreadable 'Created at' date (e.g. {undated[0].name})")
    return [o for o in orders.values() if o.created is not None], notes


def keep(order: Order, include_pending: bool) -> bool:
    if order.canceled or order.status in ("voided", "expired"):
        return False
    return order.status in PAID or (include_pending and order.status in PENDING) or order.status == ""


def month(d: date) -> str:
    return f"{d.year}-{d.month:02d}"


def months_between(a: date, b: date) -> int:
    return (b.year - a.year) * 12 + b.month - a.month


@dataclass
class Report:
    orders: list[Order]
    excluded: Counter
    notes: list[str]
    overview: list[tuple[str, str]]
    monthly: list[dict]
    cohorts: list[dict]
    products: list[dict]
    discounts: list[dict]
    customers: list[dict]
    segments: Counter


def build_report(all_orders: list[Order], include_pending: bool = False, notes: list[str] | None = None) -> Report:
    notes = list(notes or [])
    excluded = Counter()
    orders = []
    for o in all_orders:
        if keep(o, include_pending):
            orders.append(o)
        else:
            excluded["canceled" if o.canceled else o.status or "unknown"] += 1
    orders.sort(key=lambda o: (o.created, o.name))
    if not orders:
        raise ValueError("no paid orders in the export")
    currencies = Counter(o.currency for o in orders if o.currency)
    if len(currencies) > 1:
        notes.append(f"several currencies ({', '.join(currencies)}); totals add them as if they were one")
    currency = currencies.most_common(1)[0][0] if currencies else ""
    as_of = orders[-1].created

    # customers
    by_customer: dict[str, list[Order]] = defaultdict(list)
    for o in orders:
        if o.email:
            by_customer[o.email].append(o)
    first_order = {email: os_[0] for email, os_ in by_customer.items()}

    revenue = sum(o.net for o in orders)
    refunds = sum(o.refunded for o in orders)
    repeat = [e for e, os_ in by_customer.items() if len(os_) > 1]
    returning_revenue = sum(o.net for o in orders if o.email and first_order[o.email] is not o)
    gaps = [(os_[1].created - os_[0].created).days for os_ in by_customer.values() if len(os_) > 1]
    with_code = [o for o in orders if o.discount_code]
    guests = sum(1 for o in orders if not o.email)

    def fmt(x: float) -> str:
        return f"{x:,.2f} {currency}".strip()

    overview = [
        ("Period", f"{orders[0].created} to {as_of}"),
        ("Orders", f"{len(orders):,}"),
        ("Net revenue (after refunds)", fmt(revenue)),
        ("Average order value", fmt(revenue / len(orders))),
        ("Customers (by email)", f"{len(by_customer):,}"),
        ("Repeat customer rate", f"{len(repeat) / len(by_customer):.1%}" if by_customer else "n/a"),
        ("Revenue from returning customers", f"{returning_revenue / revenue:.1%}" if revenue else "n/a"),
        ("Median days to 2nd order", f"{statistics.median(gaps):.0f}" if gaps else "n/a"),
        ("Refunded", f"{fmt(refunds)} ({refunds / (revenue + refunds):.1%} of sales)" if revenue + refunds else "0"),
        ("Orders with a discount code", f"{len(with_code) / len(orders):.1%}"),
        ("Orders without email (POS, guest)", f"{guests:,}"),
    ]

    # monthly
    monthly_rows: dict[str, dict] = {}
    for o in orders:
        m = monthly_rows.setdefault(month(o.created), {"month": month(o.created), "orders": 0, "revenue": 0.0,
                                                        "new_customers": 0, "returning_orders": 0})
        m["orders"] += 1
        m["revenue"] += o.net
        if o.email:
            if first_order[o.email] is o:
                m["new_customers"] += 1
            else:
                m["returning_orders"] += 1
    monthly = []
    for m in sorted(monthly_rows.values(), key=lambda r: r["month"]):
        m["aov"] = round(m["revenue"] / m["orders"], 2)
        m["revenue"] = round(m["revenue"], 2)
        monthly.append(m)

    # cohorts: share of each first-order month's customers who ordered again in month +k
    cohort_customers: dict[str, list[str]] = defaultdict(list)
    for email, o in first_order.items():
        cohort_customers[month(o.created)].append(email)
    cohorts = []
    for cohort in sorted(cohort_customers):
        emails = cohort_customers[cohort]
        start = first_order[emails[0]].created
        row = {"cohort": cohort, "customers": len(emails)}
        span = min(COHORT_MONTHS, months_between(start, as_of))
        for k in range(1, span + 1):
            active = sum(1 for e in emails
                         if any(months_between(first_order[e].created, o.created) == k for o in by_customer[e]))
            row[f"m{k}"] = f"{active / len(emails):.0%}"
        cohorts.append(row)

    # products
    prod: dict[str, dict] = {}
    for o in orders:
        for item in o.items:
            key = item.sku or item.name
            p = prod.setdefault(key, {"product": item.name, "sku": item.sku, "units": 0, "revenue": 0.0,
                                      "orders": set()})
            p["units"] += item.quantity
            p["revenue"] += item.revenue
            p["orders"].add(o.key)
    products = sorted(({**p, "revenue": round(p["revenue"], 2), "orders": len(p["orders"])} for p in prod.values()),
                      key=lambda p: -p["revenue"])

    # discount codes
    no_code = [o for o in orders if not o.discount_code]
    aov_no_code = sum(o.net for o in no_code) / len(no_code) if no_code else 0
    codes: dict[str, list[Order]] = defaultdict(list)
    for o in with_code:
        codes[o.discount_code.upper()].append(o)
    discounts = sorted(({"code": code, "orders": len(os_), "revenue": round(sum(o.net for o in os_), 2),
                         "discount_given": round(sum(o.discount_amount for o in os_), 2),
                         "aov": round(sum(o.net for o in os_) / len(os_), 2),
                         "aov_vs_no_code": f"{(sum(o.net for o in os_) / len(os_)) / aov_no_code - 1:+.0%}"
                         if aov_no_code else "",
                         "new_customers": sum(1 for o in os_ if o.email and first_order[o.email] is o)}
                        for code, os_ in codes.items()), key=lambda d: -d["revenue"])

    # customer segments
    customers = []
    for email, os_ in by_customer.items():
        recency = (as_of - os_[-1].created).days
        segment = next(name for name, rule in SEGMENTS if rule(recency, len(os_)))
        customers.append({"email": email, "name": next((o.customer_name for o in reversed(os_) if o.customer_name),
                                                       ""),
                          "segment": segment, "orders": len(os_), "revenue": round(sum(o.net for o in os_), 2),
                          "first_order": os_[0].created.isoformat(), "last_order": os_[-1].created.isoformat(),
                          "days_since_last": recency,
                          "accepts_marketing": "yes" if os_[-1].accepts_marketing else "no"})
    order_of = {name: i for i, (name, _) in enumerate(SEGMENTS)}
    customers.sort(key=lambda c: (order_of[c["segment"]], -c["revenue"]))
    segments = Counter(c["segment"] for c in customers)

    return Report(orders, excluded, notes, overview, monthly, cohorts, products, discounts, customers, segments)


def write_csv(path: str, rows: list[dict]) -> None:
    if not rows:
        return
    fields = list(rows[0].keys())
    for row in rows:
        fields += [k for k in row if k not in fields]
    with open(path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, restval="")
        writer.writeheader()
        writer.writerows(rows)


def table(rows: list[dict], columns: list[str], limit: int | None = None) -> str:
    rows = rows[:limit] if limit else rows
    lines = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(str(r.get(c, "")) for c in columns) + " |" for r in rows]
    return "\n".join(lines)


def markdown(report: Report) -> str:
    seg_text = {"champion": "3+ orders, last one within 90 days", "loyal": "2+ orders, last within 180 days",
                "new": "first order within 60 days", "at_risk": "2+ orders, none for 6 to 12 months",
                "one_time": "1 order, 2 to 12 months ago", "lost": "nothing for over a year"}
    parts = ["# Sales report", "", table([{"metric": k, "value": v} for k, v in report.overview], ["metric", "value"])]
    if report.excluded:
        parts += ["", "Not counted: " + ", ".join(f"{n} {k}" for k, n in report.excluded.most_common()) + "."]
    for note in report.notes:
        parts += ["", f"Note: {note}."]
    parts += ["", "## By month", "", table(report.monthly, ["month", "orders", "revenue", "aov", "new_customers",
                                                             "returning_orders"])]
    if report.cohorts:
        width = max(len(r) for r in report.cohorts) - 2
        parts += ["", "## Retention by first-order month",
                  "", "Share of each month's new customers who ordered again 1, 2, 3... months later.", "",
                  table(report.cohorts, ["cohort", "customers"] + [f"m{k}" for k in range(1, width + 1)])]
    parts += ["", "## Top products", "", table(report.products, ["product", "sku", "units", "revenue", "orders"], 20)]
    if report.discounts:
        parts += ["", "## Discount codes", "", table(report.discounts, ["code", "orders", "revenue", "discount_given",
                                                                        "aov", "aov_vs_no_code", "new_customers"], 20)]
    parts += ["", "## Customer segments", "", "Full list with emails in customers.csv.", "",
              table([{"segment": s, "customers": report.segments.get(s, 0), "rule": seg_text[s]}
                     for s, _ in SEGMENTS], ["segment", "customers", "rule"])]
    return "\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Sales, retention and customer segments from Shopify's orders export.")
    ap.add_argument("files", nargs="+", help="orders export CSV files (Shopify splits big exports into several)")
    ap.add_argument("--out", default="orders-report", help="output folder (default: orders-report)")
    ap.add_argument("--include-pending", action="store_true", help="count pending and authorized orders too")
    args = ap.parse_args(argv)

    try:
        orders, notes = read_orders(args.files)
        report = build_report(orders, args.include_pending, notes)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    os.makedirs(args.out, exist_ok=True)
    md = markdown(report)
    with open(os.path.join(args.out, "report.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    for name, rows in (("monthly", report.monthly), ("cohorts", report.cohorts), ("products", report.products),
                       ("discounts", report.discounts), ("customers", report.customers)):
        write_csv(os.path.join(args.out, f"{name}.csv"), rows)

    for k, v in report.overview:
        print(f"{k:<36} {v}")
    print("segments: " + ", ".join(f"{s} {report.segments.get(s, 0)}" for s, _ in SEGMENTS))
    for note in report.notes:
        print(f"note: {note}")
    print(f"\nreport: {os.path.join(args.out, 'report.md')} (+ monthly, cohorts, products, discounts, customers CSV)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
