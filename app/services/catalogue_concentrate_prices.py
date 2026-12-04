"""Catalogue concentrate prices shared by Lab inventory and job estimates."""

from decimal import Decimal, InvalidOperation
import re

from config.catalogue_identity import canonical_item
from config.canonical_library_brands import canonical_library_brand
from config.reference_category_infer import merge_category_bucket
from services.supplier_quote_parser import concentrate_name


_PRICING_ALIASES = {
    ("CAP", "fizz pop enhancer"): "Fizz Pop",
    ("CAP", "sugar cookie v1"): "Sugar Cookie",
}


def pricing_identity(brand, name, category="Flavor"):
    """Use verified retailer names without changing catalogue or recipe identities."""
    maker, clean, key = canonical_item(brand, name, category)
    alias = _PRICING_ALIASES.get((maker, clean.casefold()))
    return canonical_item(maker, alias, category)[2] if alias else key


def price_number(value, default=None):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default
    return number if number.is_finite() and number >= 0 else default


def catalogue_source(entry):
    entry = dict(entry)
    return " · ".join(
        part for part in (entry.get("source") or "Catalogue", (entry.get("last_scraped") or "")[:10]) if part
    )


def scraped_concentrates(db):
    """Keep the latest price for an exact manufacturer and formulation."""
    rates = {}
    flavorah_rates = {}
    for row in db.execute(
        """SELECT product_title, variant_title, vendor, price_per_ml, last_scraped
           FROM blck_product_variants
           WHERE source = 'BLCK' AND available = 1 AND price_per_ml > 0
             AND nicotine_strength_mg_ml IS NULL
           ORDER BY last_scraped DESC, pack_volume_ml ASC, id"""
    ):
        # Pack format is irrelevant to identity. Keep formulation markers,
        # including strength percentages and Capella's product series.
        title = re.sub(r"\s+-\s+\d+(?:\.\d+)?\s*(?:ml|l)\s*$", "", row["product_title"] or "", flags=re.I)
        vendor = row["vendor"] or ""
        # BLCK's older and newer parenthetical maker labels for Super Aromas.
        title = re.sub(r"\((?:S|SSA)\s*/\s*SUPA\)\s*$", "(SSA)", title, flags=re.I)
        brand, name = concentrate_name(title, vendor)
        if vendor and brand == vendor.upper() and title.casefold().startswith(vendor.casefold() + " "):
            brand, name = concentrate_name(title[len(vendor):].strip(), vendor)
        series = re.search(r"\b(SL|ES|Silver\s*Line|Euro\s*Series)\b", row["variant_title"] or "", re.I)
        if brand == "CAP" and series and canonical_item(brand, name)[0] == "CAP":
            name = f"{name} {series[0]}"
        if merge_category_bucket(brand, name, "Flavor", 0) != "Flavor":
            continue
        key = pricing_identity(brand, name)
        rate = price_number(row["price_per_ml"])
        if key and rate:
            date = (row["last_scraped"] or "")[:10]
            rates.setdefault(key, (rate, f"BLCK catalogue · {date}".rstrip(" ·")))
            if canonical_library_brand(brand, name) == "FLV":
                flavorah_rates.setdefault(key, rate)
    return rates, flavorah_rates


def get_concentrate_catalogue(db):
    by_id, priced_by_identity = {}, {}
    for entry in db.execute(
        """SELECT id, name, brand, category, price_per_ml, source, last_scraped, active
           FROM flavor_reference WHERE lower(category) IN ('flavor', 'flavour')
           ORDER BY last_scraped DESC, id"""
    ):
        identity = pricing_identity(entry["brand"], entry["name"], entry["category"])
        by_id[entry["id"]] = (entry, identity)
        if entry["active"] and identity and price_number(entry["price_per_ml"]):
            priced_by_identity.setdefault(identity, entry)
    return by_id, priced_by_identity


def reference_price(entry, identity, priced_by_identity, scraped):
    """Prefer a priced linked reference, then an exact catalogue or scraped match."""
    if not entry or not entry["active"] or not price_number(entry["price_per_ml"]):
        entry = priced_by_identity.get(identity)
    if entry:
        return price_number(entry["price_per_ml"]), catalogue_source(entry)
    return scraped.get(identity, (None, ""))
