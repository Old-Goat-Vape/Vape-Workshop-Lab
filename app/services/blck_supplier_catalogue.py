"""Browse saved BLCK offers by product family and exact pack variant."""

from html import unescape
import re

from config.catalogue_product_policy import product_kind
from config.reference_category_infer import merge_category_bucket
from scrapers.blck_variant_normalize import parse_pack_volume_ml
from services.catalogue_concentrate_prices import price_number
from services.supplier_product_identity import packaging_count

CATEGORIES = {
    "Flavor": "Flavour concentrates",
    "Base": "Base liquids",
    "Nicotine": "Nicotine & salts",
    "Bottles": "Bottles & packaging",
    "Lab": "Lab equipment",
    "OneShot": "One shots",
    "Liquid": "E-liquids & longfills",
    "Hardware": "Hardware",
    "Other": "Other products",
}


def supplier_category(row):
    vendor, name = row["vendor"] or "", row["product_title"] or ""
    product_type = (row["product_type"] or "").casefold()
    kind = product_kind(vendor, name)
    if re.search(r"\b(?:one[\s-]*shots?)\b", f"{product_type} {name}", re.I):
        return "OneShot"
    if (kind == "Finished Liquid" or re.search(r"e[\s-]*liquid|longfill", product_type)
            or re.search(r"\blongfill\b", name, re.I)):
        return "Liquid"
    if (re.search(r"\bbottles?\b|jerry\s*cans?|^nozzle\b|^screw\s*cap\b", name, re.I)
            and not re.search(r"concentrate|shortfill|pre[\s-]*mix|additives?|nicotine", name, re.I)):
        if re.search(r"\bbottle\s+opener\b", name, re.I):
            return "Lab"
        return "Bottles"
    if (re.search(r"lab (?:equipment|accessories)|starter kit", product_type)
            or re.search(r"\b(?:pipettes?|syringes?|beakers?|funnels?|digital scales?|measuring cylinders?)\b", name, re.I)):
        return "Lab"
    if kind == "Nicotine Product" or row["nicotine_type"] and row["nicotine_strength_mg_ml"]:
        return "Nicotine"
    if kind == "Hardware" or re.search(r"\b(?:hardware|disposables?|devices?|atomizers?|chargers?)\b", product_type):
        return "Hardware"
    if kind in {"Other Chemical", "Fragrance", "Pending Verification"}:
        return "Other"
    category = merge_category_bucket(vendor, name, "Flavor", 0)
    if category in {"Base", "Nicotine", "Hardware"}:
        return category
    if product_type in {"base", "base liquid", "base liquids"}:
        return "Base"
    if ("concentrate" in product_type or "flavour" in product_type or "flavor" in product_type
            or re.search(r"\bconcentrate\b", name, re.I)):
        return "Flavor"
    return "Other"


def catalogue_offers(db, *, category, search, page, page_size, include_nicotine):
    counts = dict.fromkeys(CATEGORIES, 0)
    offers = []
    terms = search.casefold().split()
    for saved in db.execute(
        """SELECT * FROM blck_product_variants WHERE source = 'BLCK' AND available = 1
           ORDER BY product_title COLLATE NOCASE, source_product_id, id"""
    ):
        row = dict(saved)
        group = supplier_category(row)
        if group == "Nicotine" and not include_nicotine:
            continue
        title = unescape(row["product_title"] or "")
        variant = unescape(row["variant_title"] or "").strip()
        options = [unescape(row[key]) for key in ("option1", "option2", "option3") if row[key]]
        if not variant or variant.casefold() == "default title":
            variant = " / ".join(option for option in options if option.casefold() != "default title")
        if terms and not all(term in f"{title} {variant} {row['vendor'] or ''}".casefold() for term in terms):
            continue
        counts[group] += 1
        if category and group != category:
            continue

        price = price_number(row["pack_price"])
        price_rate = unit = quantity = None
        variant_volume = parse_pack_volume_ml(variant, *options) or parse_pack_volume_ml(title)
        if group == "Bottles":
            quantity = packaging_count(title, variant, *options)
            unit = "each"
        elif group in {"Base", "Flavor", "Nicotine", "OneShot", "Liquid"}:
            quantity = variant_volume
            unit = "ml"
        if price and quantity:
            price_rate = price / price_number(quantity)
        offers.append(dict(
            title=title, vendor=row["vendor"], variant=variant, category=group,
            pack_price=price or None, quantity=quantity, unit=unit, price_rate=price_rate,
            bottle_capacity=variant_volume if group == "Bottles" else None,
            strength=row["nicotine_strength_mg_ml"] if group == "Nicotine" else None,
            carrier=row["carrier"] if group == "Nicotine" else None,
            nicotine_type=row["nicotine_type"] if group == "Nicotine" else None,
            dated=(row["last_scraped"] or "")[:10], url=row["product_url"],
        ))
    total = len(offers)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    return dict(categories=CATEGORIES, counts=counts, offers=offers[(page - 1) * page_size:page * page_size],
                total=total, page=page, pages=pages)
