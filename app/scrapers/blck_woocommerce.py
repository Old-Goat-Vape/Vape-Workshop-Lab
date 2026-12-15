"""Read-only WooCommerce BLCK adapter. No database writes or legacy ID guesses."""
from __future__ import annotations
from decimal import Decimal
from html import unescape
import re
from urllib.parse import urlsplit

from config.catalogue_identity import canonical_item

ORIGIN = "https://blckflavour.co.za"
STORE_API = ORIGIN + "/wp-json/wc/store/v1/products"

def _text(value):
    return " ".join(unescape(str(value or "")).split())

def _id(value):
    if type(value) is not int or value <= 0:
        raise ValueError("Invalid WooCommerce ID")
    return value

def _price(row):
    p = row.get("prices") or {}
    if p.get("currency_code") != "ZAR" or p.get("currency_minor_unit") != 2:
        raise ValueError("Unexpected currency or minor unit")
    raw = p.get("price")
    if not isinstance(raw, str) or not re.fullmatch(r"[0-9]+", raw):
        raise ValueError("Invalid price in minor units")
    return Decimal(raw) / 100

def _url(row):
    url = row.get("permalink") or ""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname not in {"blckflavour.co.za","www.blckflavour.co.za"}:
        raise ValueError("Unexpected product link")
    return url

def _available(row):
    flags = [row.get(k) for k in ("is_in_stock","is_purchasable","is_on_backorder")]
    if any(type(v) is not bool for v in flags):
        raise ValueError("Missing stock/purchasability flags")
    return flags[0] and flags[1] and not flags[2]

def normalize_concentrate(parent, variants):
    """Normalize one explicitly classified concentrate. Fail closed on ambiguous data.

    External identifiers stay in the WooCommerce namespace. SKU is metadata only.
    Prices use Decimal to avoid rounding drift. Only explicit volumetric pack sizes
    are accepted at this stage; non-volumetric or ambiguous products need review.
    """
    pid = _id(parent.get("id"))
    if parent.get("type") not in {"simple","variable"}:
        raise ValueError("Unsupported parent product type")
    categories = {c.get("slug") for c in parent.get("categories", [])}
    if "flavour-concentrate" not in categories:
        raise ValueError("Not explicitly classified as a flavour concentrate")
    brands = {_text(b.get("name")) for b in parent.get("brands", []) if _text(b.get("name"))}
    if len(brands) != 1:
        raise ValueError("Missing or ambiguous manufacturer")
    brand = next(iter(brands))
    title = _text(parent.get("name"))
    if not title:
        raise ValueError("Missing product name")
    # Only strip an explicitly matching trailing manufacturer; never infer from SKU.
    name = re.sub(r"\s*\(\s*" + re.escape(brand) + r"\s*\)\s*$", "", title, flags=re.I)
    name = re.sub(r"\s+Concentrate\s*$", "", name, flags=re.I).strip()
    brand, name, identity = canonical_item(brand, name, "Flavor")
    if not identity:
        raise ValueError("Missing canonical flavour identity")
    product_url = _url(parent)
    declared = parent.get("variations") or []
    if parent["type"] == "variable":
        expected = {}
        for d in declared:
            vid = _id(d.get("id"))
            if vid in expected:
                raise ValueError("Duplicate declared variant")
            values = [_text(a.get("value")) for a in d.get("attributes", [])]
            if not values or any(not v for v in values):
                raise ValueError("Missing variant options")
            expected[vid] = values
        actual = [_id(v.get("id")) for v in variants]
        if not expected or len(actual) != len(set(actual)) or set(actual) != set(expected):
            raise ValueError("Variant set differs from parent declaration")
        rows = [(v,expected[v["id"]]) for v in variants]
    else:
        if declared or variants:
            raise ValueError("Unexpected variations for simple product")
        rows = [(parent,[])]
    packs = []
    for row,options in rows:
        vid = _id(row.get("id"))
        if parent["type"] == "variable":
            if row.get("type") != "variation" or row.get("parent") != pid:
                raise ValueError("Variation belongs to another parent")
            # Parent supplies manufacturer and identity; row supplies pack price.
            if _text(row.get("name")).casefold() != title.casefold():
                raise ValueError("Variant name differs from parent")
            label = _text(row.get("variation"))
            if not label or any(o.casefold() not in label.casefold() for o in options):
                raise ValueError("Variant label differs from declared options")
        else:
            label = title
        # Do not infer 10ml by default. Reject ambiguous sizes.
        size_text = " ".join(options) if options else label
        sizes = set()
        for m in re.finditer(r"(?<![\d.])(\d+(?:\.\d+)?)\s*(ml|litre|liter|l)\b", size_text, re.I):
            sizes.add(Decimal(m.group(1)) * (1 if m.group(2).lower()=="ml" else 1000))
        if len(sizes) != 1 or min(sizes) <= 0:
            raise ValueError("Pack size needs explicit volumetric verification")
        volume = next(iter(sizes))
        price = _price(row)
        packs.append({
            "source_product_id":f"woo:{pid}", "source_variant_id":f"woo:{vid}",
            "sku":_text(row.get("sku")), "variant_title":label,
            "pack_volume_ml":volume, "pack_price":price, "price_per_ml":price/volume,
            "available":_available(row), "product_url":_url(row),
        })
    if len({v["pack_volume_ml"] for v in packs}) != len(packs):
        raise ValueError("Multiple variants with the same size need manual review")
    return {"source":"BLCK","platform":"woocommerce","source_product_id":f"woo:{pid}",
            "brand":brand,"name":name,"identity":identity,"product_url":product_url,
            "parent_sku":_text(parent.get("sku")),"variants":sorted(packs,key=lambda v:v["pack_volume_ml"])}
