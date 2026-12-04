"""Pre-purchase job costing from locked recipes and catalogue prices."""

from collections import defaultdict
from decimal import Decimal
from statistics import median

from config.canonical_library_brands import canonical_library_brand
from db import get_db
from services import blck_canonical_costing_service, job_supplier_prices, production_job_service, supplier_prices
from services.catalogue_concentrate_prices import (
    get_concentrate_catalogue,
    price_number as _number,
    reference_price,
    scraped_concentrates,
)
from services.supplier_product_identity import bottle_key, nicotine_key


def quote_input(value, *, maximum, field="markup or extra cost"):
    if not value:
        return None
    amount = _number(value)
    if amount is None or amount > maximum:
        raise ValueError(f"Enter a valid {field} between 0 and {maximum}.")
    return amount


def _supplier_rate(offers):
    offer = supplier_prices.best_rate(offers)
    if not offer:
        return None, ""
    label = f"{offer['supplier']} · {offer['kind']} {offer['dated']}"
    if offer["historical"]:
        label += " · historical rate"
    return _number(offer["price_per_ml"]), label


def estimate_job(job, recipes, inventory, *, nicotine_kind=None, markup=None, extras=None, labour_per_bottle=None, rates=None, use_supplier=True):
    """Price job consumption independently of supplier purchasing and recorded costs."""
    db = get_db()
    rows = []
    missing = 0
    source_counts = defaultdict(int)

    def add(key, label, quantity, unit, rate, source, basis="catalogue"):
        nonlocal missing
        quantity = _number(quantity, Decimal(0))
        if not quantity:
            return
        manual = (rates or {}).get(key)
        if manual is not None:
            rate, source, basis = manual, "Entered for this estimate", "entered"
        if rate is None:
            amount = None
            missing += 1
        else:
            amount = supplier_prices.cents(quantity * rate)
            source_counts[basis] += 1
        rows.append(dict(key=key, label=label, quantity=quantity, unit=unit, rate=rate, basis=basis,
                         source=source, amount=amount,
                         editable=amount is None or manual is not None or basis == "brand_estimate"))

    if not recipes:
        return dict(rows=[], total=0, missing=0, per_bottle=None, client_price=None, source_counts={})

    flavours, priced_catalogue = get_concentrate_catalogue(db)
    confirmed_offers = supplier_prices.offers_by_item() if use_supplier else {}
    offers_by_identity = defaultdict(list)
    for reference_id, (_, identity) in flavours.items():
        if identity:
            offers_by_identity[identity].extend(confirmed_offers.get(reference_id, ()))

    base = blck_canonical_costing_service.get_canonical_costing_snapshot()["roles"]
    scraped, flavorah_rates = scraped_concentrates(db)
    flavorah_estimate = median(flavorah_rates.values()) if flavorah_rates else None
    sample_size = len(flavorah_rates)
    for line in inventory:
        kind = line["ingredient_type"]
        if kind == "nicotine":
            continue
        rate, source, basis = None, "", "catalogue"
        if kind in {"vg", "pg"}:
            rate, source = _supplier_rate(confirmed_offers.get(kind, ()))
            if rate:
                basis = "supplier"
            else:
                variant = base.get(kind) or {}
                if variant.get("status") == "active":
                    rate = _number(variant.get("price_per_ml"))
                    source = f"BLCK catalogue · {(variant.get('last_scraped') or '')[:10]}".rstrip(" ·")
        elif kind == "flavor":
            original, identity = flavours.get(line["ingredient_id"], (None, None))
            offers = confirmed_offers.get(line["ingredient_id"]) or offers_by_identity.get(identity, ())
            rate, source = _supplier_rate(offers)
            if rate:
                basis = "supplier"
            else:
                rate, source = reference_price(original, identity, priced_catalogue, scraped)
                if not rate and original and flavorah_estimate is not None and canonical_library_brand(original["brand"], original["name"]) == "FLV":
                    rate, basis = flavorah_estimate, "brand_estimate"
                    source = f"BLCK Flavorah estimate · median of {sample_size} {'flavour' if sample_size == 1 else 'flavours'}"
        required = _number(line["required_ml"], Decimal(0))
        shelf_quantity = min(required, _number(line.get("priced_shelf_ml"), Decimal(0)))
        if use_supplier and shelf_quantity and (rate or shelf_quantity >= required):
            shelf_cost = _number(line.get("shelf_cost"), Decimal(0))
            remaining_cost = (required - shelf_quantity) * (rate or Decimal(0))
            rate = (shelf_cost + remaining_cost) / required
            source = f"Shared stock + {source}" if shelf_quantity < required else "Shared stock cost"
            if shelf_quantity >= required:
                basis = "stock"
        add(f'ingredient-{line["id"]}', line["display_name"], required, "ml", rate or None, source, basis)

    bottles = defaultdict(Decimal)
    nicotine = defaultdict(Decimal)
    for recipe in recipes:
        bottles[_number(recipe["target_bottle_size_ml"])] += _number(recipe["target_bottle_count"], Decimal(0))
        if _number(recipe.get("mix_target_nic_mg_ml")):
            carrier = (recipe.get("mix_nicotine_carrier") or "PG").upper()
            strength = _number(recipe.get("mix_nic_base_mg_ml") or 100)
            quantity = production_job_service.job_recipe_mix_totals(recipe).get("nicotine_ml")
            nicotine[(carrier, strength)] += _number(quantity, Decimal(0))

    needs = [
        supplier_prices.shopping_need(key=bottle_key(size), label="", quantity=count, row_id=None, unit="each")
        for size, count in bottles.items()
    ]
    for (carrier, strength), quantity in nicotine.items():
        for kind in ((nicotine_kind,) if nicotine_kind else ("freebase", "salt")):
            key = nicotine_key(kind, carrier, strength)
            if key:
                needs.append(supplier_prices.shopping_need(key=key, label="", quantity=quantity, row_id=None))
    variants = {price["need"]["key"]: price for price in job_supplier_prices.catalogue_prices(needs)}

    for (carrier, strength), quantity in nicotine.items():
        choices = [variants[key] for kind in ("freebase", "salt")
                   if (key := nicotine_key(kind, carrier, strength)) in variants]
        label = f"Nicotine · {strength:f} mg/ml · {carrier}" if strength else f"Nicotine · {carrier}"
        rate_key = f"nicotine-{carrier}-{strength}"
        supplier_choices = [
            (rate, source) for kind in ((nicotine_kind,) if nicotine_kind else ("freebase", "salt"))
            if (match_key := nicotine_key(kind, carrier, strength))
            for rate, source in [_supplier_rate(confirmed_offers.get(match_key, ()))] if rate
        ]
        if supplier_choices:
            rate, source = min(supplier_choices, key=lambda option: option[0])
            if not nicotine_kind:
                source += " · type assumed for costing"
            add(rate_key, label, quantity, "ml", rate, source, "supplier")
        elif choices:
            price = min(choices, key=lambda option: option["pack_price"] / option["pack"])
            source = f"BLCK · {price['title']} · {price['dated']}".rstrip(" ·")
            if not nicotine_kind:
                source += " · type assumed for costing"
            add(rate_key, label, quantity, "ml", price["pack_price"] / price["pack"], source)
        else:
            add(rate_key, label, quantity, "ml", None, "")

    for size, count in sorted(bottles.items()):
        override = _number(job.get("bottle_cost_override"))
        rate, source = _supplier_rate(confirmed_offers.get(bottle_key(size), ()))
        price = variants.get(bottle_key(size))
        basis = "catalogue"
        if override is not None:
            rate, source, basis = override, "Job packaging rate", "entered"
        elif rate:
            basis = "supplier"
        elif price:
            rate = price["pack_price"] / price["pack"]
            source = f"BLCK · {price['title']} · {price['dated']}".rstrip(" ·")
        else:
            rate, source, basis = Decimal(5), "Default packaging allowance", "allowance"
        add(f"bottle-{size:f}", f"{size:f} ml bottles", count, "each", rate, source, basis)

    total_bottles = sum(bottles.values())
    label_rate = _number(job.get("label_cost_override"))
    add("labels", "Labels", total_bottles, "each", Decimal(4) if label_rate is None else label_rate,
        "Default label allowance" if label_rate is None else "Job packaging rate",
        "allowance" if label_rate is None else "entered")
    if labour_per_bottle:
        add("labour", "Labour per bottle", total_bottles, "each", labour_per_bottle, "Entered for this estimate", "entered")
    if extras:
        add("extras", "Fixed delivery and other allowance", Decimal(1), "job", extras, "Entered for this estimate", "entered")

    total = sum(row["amount"] or 0 for row in rows)
    per_bottle = supplier_prices.cents(Decimal(total) / 100 / total_bottles) if total_bottles and not missing else None
    price = supplier_prices.cents(Decimal(total) / 100 * (1 + markup / 100)) if markup is not None and not missing else None
    return dict(rows=rows, total=total, missing=missing, per_bottle=per_bottle, client_price=price,
                source_counts=source_counts)
