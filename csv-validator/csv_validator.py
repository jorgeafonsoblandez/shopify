#!/usr/bin/env python3
"""Check a Shopify product CSV before you import it. Standard library only.

Finds the problems that make Shopify reject rows or import them wrong, and
reports each with its line number: encoding and quoting errors, unknown or
clashing columns, handles split across the file, rows without product data,
invalid values (status, true/false, inventory policy, weight unit, prices),
missing inventory fields, duplicate or blank option values, bad image URLs,
and Shopify's documented limits (3 options, 250 images, 250 tags, 20 barcodes,
SEO title and description lengths).

Accepts the current header names ("URL handle", "Price") and the older ones
("Handle", "Variant Price"), which Shopify still imports.

Usage:
    python csv_validator.py products.csv
    python csv_validator.py products.csv --strict   # warnings also fail
Exit code: 0 no errors, 1 errors found (or warnings with --strict), 2 file unreadable.
"""

from __future__ import annotations

import argparse
import csv
import re
import sys
from collections import Counter
from dataclasses import dataclass

# Canonical key -> header names Shopify accepts (current first, older after).
COLUMNS = {
    "title": ["Title"],
    "handle": ["URL handle", "Handle"],
    "description": ["Description", "Body (HTML)"],
    "vendor": ["Vendor"],
    "category": ["Product category"],
    "type": ["Type"],
    "tags": ["Tags"],
    "collection": ["Collection", "Category"],  # Shopify imports "Category" as Collection
    "published": ["Published on online store", "Published"],
    "status": ["Status"],
    "sku": ["SKU", "Variant SKU"],
    "barcodes": ["Barcodes", "Variant Barcodes"],
    "barcode_old": ["Barcode", "Variant Barcode"],
    "option1_name": ["Option1 name"],
    "option1_value": ["Option1 value"],
    "option2_name": ["Option2 name"],
    "option2_value": ["Option2 value"],
    "option3_name": ["Option3 name"],
    "option3_value": ["Option3 value"],
    "price": ["Price", "Variant Price"],
    "compare": ["Compare-at price", "Variant Compare At Price", "Variant Compare-at Price"],
    "cost": ["Cost per item"],
    "taxable": ["Charge tax", "Variant Taxable"],
    "tracker": ["Inventory tracker", "Variant Inventory Tracker"],
    "quantity": ["Inventory quantity", "Variant Inventory Qty"],
    "policy": ["Continue selling when out of stock", "Variant Inventory Policy"],
    "grams": ["Weight value (grams)", "Variant Grams"],
    "weight_unit": ["Weight unit for display", "Variant Weight Unit"],
    "packed_length": ["Packed product length"],
    "packed_width": ["Packed product width"],
    "packed_height": ["Packed product height"],
    "packed_unit": ["Packed product dimension unit"],
    "requires_shipping": ["Requires shipping", "Variant Requires Shipping"],
    "fulfillment": ["Fulfillment service", "Variant Fulfillment Service"],
    "image_src": ["Product image URL", "Image Src"],
    "image_position": ["Image position"],
    "image_alt": ["Image alt text"],
    "variant_image": ["Variant image URL", "Variant Image"],
    "gift_card": ["Gift card"],
    "seo_title": ["SEO title"],
    "seo_description": ["SEO description"],
}

# Headers Shopify knows that this tool does not check.
OTHER_KNOWN = [
    r"option[123] linked ?to", r"(variant )?tax code", r"unit price .*", r"google shopping / .*",
    r".*\bproduct\.metafields\..*", r".*\bvariant\.metafields\..*", r"(price|compare-at price|included) / .*",
    r"variant weight",
]

LIMITS = {"options": 3, "images": 250, "tags": 250, "barcodes": 20, "variants": 2048,
          "seo_title": 70, "seo_description": 320, "image_alt": 512, "collection": 255}

BOOLEAN = {"true", "false"}
STATUS = {"active", "draft", "archived"}
POLICY = {"deny", "continue"}
TRACKERS = {"shopify", "shipwire", "amazon_marketplace_web"}
WEIGHT_UNITS = {"g", "kg", "lb", "oz"}
DIMENSION_UNITS = {"cm", "in"}
NUMBER = re.compile(r"\d+(\.\d+)?")
VARIANT_KEYS = ("option1_value", "option2_value", "option3_value", "sku", "price", "compare", "quantity", "grams")
PACKED = ("packed_length", "packed_width", "packed_height", "packed_unit")


def norm(header: str) -> str:
    return " ".join(header.replace("﻿", "").split()).lower()


HEADER_KEYS = {norm(name): key for key, names in COLUMNS.items() for name in names}


@dataclass(frozen=True)
class Finding:
    line: int
    level: str  # "error" or "warning"
    message: str


def slugify(title: str) -> str:
    return re.sub(r"[^\w]+", "-", title.lower(), flags=re.UNICODE).strip("-_")


class Validator:
    def __init__(self) -> None:
        self.findings: list[Finding] = []
        self.products = 0
        self.variants = 0

    def error(self, line: int, message: str) -> None:
        self.findings.append(Finding(line, "error", message))

    def warn(self, line: int, message: str) -> None:
        self.findings.append(Finding(line, "warning", message))

    # ---- file and header ----

    def decode(self, data: bytes) -> str:
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            line = data[: exc.start].count(b"\n") + 1
            self.error(line, "file is not UTF-8 (Shopify shows 'Illegal quoting' or garbled text). "
                             "Save it as 'CSV UTF-8'.")
            return data.decode("cp1252", errors="replace")

    def read_header(self, header: list[str]) -> dict[str, int]:
        index: dict[str, int] = {}
        seen: dict[str, int] = {}
        for i, raw in enumerate(header):
            name = norm(raw)
            if not name:
                continue
            if name in seen:
                self.error(1, f"column '{raw.strip()}' appears twice")
                continue
            seen[name] = i
            key = HEADER_KEYS.get(name)
            if key:
                if key in index:
                    self.error(1, f"columns '{header[index[key]].strip()}' and '{raw.strip()}' mean the same thing; "
                                  "keep one")
                else:
                    index[key] = i
            elif not any(re.fullmatch(p, name) for p in OTHER_KNOWN):
                self.warn(1, f"unknown column '{raw.strip()}': Shopify will ask you to match it, or ignore it")
        if "title" not in index:
            self.error(1, "no Title column: Shopify needs it for every product")
        if "barcodes" in index and "barcode_old" in index:
            self.error(1, "file has both 'Barcode' and 'Barcodes' columns: Shopify rejects it. Keep 'Barcodes'.")
        for n in (1, 2, 3):
            if f"option{n}_value" in index and f"option{n}_name" not in index:
                self.error(1, f"'Option{n} value' column without 'Option{n} name'")
        if any(k in index for k in ("sku", "grams", "price")) and "option1_value" not in index:
            self.warn(1, "variant columns without 'Option1 name'/'Option1 value': when updating, Shopify deletes "
                         "existing variants and creates a default one")
        return index

    # ---- rows ----

    def validate(self, data: bytes) -> None:
        text = self.decode(data)
        reader = csv.reader(text.splitlines(keepends=True), strict=True)
        try:
            header = next(reader)
        except StopIteration:
            self.error(1, "file is empty")
            return
        except csv.Error as exc:
            self.error(1, f"cannot read header: {exc}")
            return
        index = self.read_header(header)

        rows: list[tuple[int, dict[str, str]]] = []
        start = reader.line_num + 1
        try:
            for raw in reader:
                if any(cell.strip() for cell in raw):
                    row = {key: raw[i].strip() if i < len(raw) else "" for key, i in index.items()}
                    rows.append((start, row))
                start = reader.line_num + 1
        except csv.Error as exc:
            self.error(start, f"broken quoting ({exc}). Often smart quotes or a stray \" from Excel; "
                              "rows after this were not checked")

        self.check_products(rows, has_handle="handle" in index, has_status="status" in index,
                            has_fulfillment="fulfillment" in index)

    def check_products(self, rows, has_handle: bool, has_status: bool, has_fulfillment: bool) -> None:
        # (handle, handle came from the Title, rows)
        groups: list[tuple[str, bool, list[tuple[int, dict[str, str]]]]] = []
        for line, row in rows:
            handle = row.get("handle", "")
            if not handle:
                if not row.get("title"):
                    self.error(line, "no URL handle and no Title: Shopify can't tell which product this row is for")
                    continue
                groups.append((slugify(row["title"]), True, [(line, row)]))
            elif groups and groups[-1][0] == handle and not groups[-1][1]:
                groups[-1][2].append((line, row))
            else:
                groups.append((handle, False, [(line, row)]))

        first_line: dict[str, int] = {}
        for handle, derived, group in groups:
            line = group[0][0]
            if handle in first_line:
                if derived:
                    self.warn(line, f"same Title as line {first_line[handle]}: this becomes a second product. "
                                    "If it is a variant of the same product, give both rows the same URL handle")
                else:
                    self.error(line, f"handle '{handle}' already used on line {first_line[handle]}: Shopify "
                                     "ignores these rows. Keep all rows of a product together, one handle each")
                    continue
            else:
                first_line[handle] = line
            self.products += 1
            self.check_product(handle, group, has_status, has_fulfillment)

    def check_product(self, handle, group, has_status: bool, has_fulfillment: bool) -> None:
        first_line, first = group[0]
        if " " in handle:
            self.error(first_line, f"handle '{handle}' has spaces: use letters, numbers and dashes")
        elif not re.fullmatch(r"[^\W_]+(?:-[^\W_]+)*", handle) or handle != handle.lower():
            self.warn(first_line, f"handle '{handle}': Shopify expects lowercase letters, numbers and dashes")
        if not first.get("title"):
            self.error(first_line, f"'{handle}': first row has no Title, so Shopify ignores the product "
                                   "('did not contain product data')")
        if has_status:
            status = first.get("status", "")
            if not status:
                self.error(first_line, f"'{handle}': Status is blank. If the column is there it needs a value "
                                       "(active, draft or archived)")
            elif status.lower() not in STATUS:
                self.error(first_line, f"'{handle}': Status '{status}' must be active, draft or archived")
        tags = [t for t in first.get("tags", "").split(",") if t.strip()]
        if len(tags) > LIMITS["tags"]:
            self.error(first_line, f"'{handle}': {len(tags)} tags, Shopify allows {LIMITS['tags']}")
        self.check_length(first_line, first, "collection", "Collection", error=True)
        self.check_length(first_line, first, "seo_title", "SEO title")
        self.check_length(first_line, first, "seo_description", "SEO description")

        names = [first.get(f"option{n}_name", "") for n in (1, 2, 3)]
        combos: dict[tuple[str, ...], int] = {}
        variants = images = 0

        for line, row in group:
            for key in ("published", "taxable", "requires_shipping", "gift_card"):
                self.check_choice(line, row, key, BOOLEAN)
            self.check_choice(line, row, "policy", POLICY)
            self.check_choice(line, row, "weight_unit", WEIGHT_UNITS)
            self.check_choice(line, row, "packed_unit", DIMENSION_UNITS)
            for key, label in (("price", "Price"), ("compare", "Compare-at price"), ("cost", "Cost per item")):
                value = row.get(key, "")
                if value and not NUMBER.fullmatch(value):
                    self.error(line, f"{label} '{value}' must be a plain number like 9.99 (no currency or commas)")
            for key, label in (("image_src", "Image URL"), ("variant_image", "Variant image URL")):
                url = row.get(key, "")
                if url:
                    if not url.lower().startswith(("http://", "https://")):
                        self.error(line, f"{label} '{url}' must start with https://")
                    elif re.search(r"_(thumb|small|medium)\.\w+(\?|$)", url.lower()):
                        self.warn(line, f"{label} '{url}' is a resized copy (_thumb/_small/_medium); "
                                        "use the full-size file")
            if row.get("image_src"):
                images += 1
            position = row.get("image_position", "")
            if position and not (position.isdigit() and int(position) > 0):
                self.error(line, f"Image position '{position}' must be 1, 2, 3...")
            self.check_length(line, row, "image_alt", "Image alt text", error=True)
            barcodes = [b for b in re.split(r"(?<!\\);", row.get("barcodes", "")) if b.strip()]
            if len(barcodes) > LIMITS["barcodes"]:
                self.error(line, f"{len(barcodes)} barcodes, Shopify allows {LIMITS['barcodes']}")
            if line != first_line and row.get("title") and row.get("title") != first.get("title"):
                self.warn(line, f"'{handle}': a different Title on a later row is ignored; "
                                "Shopify uses the first row's")

            if not any(row.get(k) for k in VARIANT_KEYS) and line != first_line:
                continue  # image-only row
            variants += 1
            self.check_variant(line, row, handle, names, combos, has_fulfillment)

        self.variants += variants
        if images > LIMITS["images"]:
            self.error(first_line, f"'{handle}': {images} images, Shopify allows {LIMITS['images']}")
        if variants > LIMITS["variants"]:
            self.error(first_line, f"'{handle}': {variants} variants, Shopify allows {LIMITS['variants']}")
        if variants > 1 and not names[0]:
            self.error(first_line, f"'{handle}': {variants} variants but no Option1 name on the first row")

    def check_variant(self, line, row, handle, names, combos, has_fulfillment: bool) -> None:
        values = []
        for n, name in enumerate(names, start=1):
            value = row.get(f"option{n}_value", "")
            if name and not value:
                self.error(line, f"'{handle}': Option{n} value is blank but the product has option '{name}'")
            elif value and not name:
                self.error(line, f"'{handle}': Option{n} value '{value}' but no Option{n} name on the first row")
            values.append(value.lower())
        key = tuple(values)
        if any(values):
            if key in combos:
                shown = " / ".join(v for v in (row.get(f"option{n}_value", "") for n in (1, 2, 3)) if v)
                self.error(line, f"'{handle}': variant '{shown}' repeats line {combos[key]} "
                                 "(Shopify: 'options are not unique')")
            else:
                combos[key] = line

        price, compare = row.get("price", ""), row.get("compare", "")
        if not price and "price" in row:
            self.warn(line, f"'{handle}': Price is blank (imports as 0.00, or fails with 'price can't be blank')")
        if NUMBER.fullmatch(price or "x") and NUMBER.fullmatch(compare or "x") and float(compare) <= float(price):
            self.warn(line, f"'{handle}': Compare-at price {compare} is not above Price {price}, so no sale shows")

        tracker = row.get("tracker", "").lower()
        if tracker and tracker not in TRACKERS:
            self.error(line, f"Inventory tracker '{row['tracker']}' must be shopify, shipwire, "
                             "amazon_marketplace_web or blank")
        quantity = row.get("quantity", "")
        if quantity and not re.fullmatch(r"-?\d+", quantity):
            self.error(line, f"Inventory quantity '{quantity}' is not a whole number")
        elif tracker == "shopify" and "quantity" in row and not quantity:
            self.error(line, f"'{handle}': Inventory quantity is blank while Shopify tracks inventory")
        fulfillment = row.get("fulfillment", "")
        if has_fulfillment and not fulfillment:
            self.error(line, f"'{handle}': Fulfillment service is blank (Shopify: \"can't be blank\"). Use manual")
        elif fulfillment and not re.fullmatch(r"[a-z0-9]+(?:[-_][a-z0-9]+)*", fulfillment):
            self.error(line, f"Fulfillment service '{fulfillment}' must be manual or a service handle "
                             "(lowercase, dashes)")
        grams = row.get("grams", "")
        if grams and not grams.isdigit():
            self.error(line, f"Weight value (grams) '{grams}' must be whole grams, e.g. 5125 for 5.125 kg")
        packed = [k for k in PACKED if row.get(k)]
        if packed and len(packed) < len(PACKED):
            self.error(line, f"'{handle}': fill all four packed product columns (length, width, height, unit) "
                             "or none")
        for key in PACKED[:3]:
            value = row.get(key, "")
            if value and not NUMBER.fullmatch(value):
                self.error(line, f"{key.replace('_', ' ').capitalize()} '{value}' must be a number")

    def check_choice(self, line: int, row: dict[str, str], key: str, allowed: set[str]) -> None:
        value = row.get(key, "")
        if value and value.lower() not in allowed:
            label = COLUMNS[key][0]
            self.error(line, f"{label} '{value}' must be one of: {', '.join(sorted(allowed))}")

    def check_length(self, line: int, row: dict[str, str], key: str, label: str, error: bool = False) -> None:
        value = row.get(key, "")
        limit = LIMITS[key]
        if len(value) > limit:
            message = f"{label} is {len(value)} characters, Shopify's limit is {limit}"
            (self.error if error else self.warn)(line, message)


def validate_file(path: str) -> Validator:
    with open(path, "rb") as fh:
        data = fh.read()
    validator = Validator()
    validator.validate(data)
    return validator


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a Shopify product CSV before importing it.")
    ap.add_argument("file", help="product CSV file")
    ap.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    ap.add_argument("--errors-only", action="store_true", help="hide warnings")
    args = ap.parse_args(argv)

    try:
        result = validate_file(args.file)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    shown = [f for f in result.findings if not (args.errors_only and f.level == "warning")]
    for f in sorted(shown, key=lambda f: (f.line, f.level != "error")):
        print(f"line {f.line}: {f.level}: {f.message}")
    counts = Counter(f.level for f in result.findings)
    print(f"\n{result.products} products, {result.variants} variants: "
          f"{counts['error']} errors, {counts['warning']} warnings")
    if counts["error"] or (args.strict and counts["warning"]):
        return 1
    print("ready to import" if not counts["warning"] else "no errors; check the warnings before importing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
