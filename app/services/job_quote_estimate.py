"""Pre-purchase job costing from locked recipes and catalogue prices."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation

from config.catalogue_identity import canonical_item
from db import get_db
from services import blck_canonical_costing_service, job_supplier_prices, production_job_service, supplier_prices
from services.supplier_product_identity import bottle_key, nicotine_key


def _number(value, default=None):
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default
    return number if number.is_finite() and number >= 0 else default


def quote_input(value, *, maximum):
    if not value:
        return None
    amount = _number(value)
    if amount is None or amount > maximum:
        raise ValueError("Enter a valid non-negative markup and extra cost.")
    return amount


def estimate_job(job, recipes, inventory, *, nicotine_kind=None, markup=None, extras=None, rates=None):
    """Price job consumption independently of supplier purchasing and recorded costs."""
    db = get_db()
    rows = []
    missing = 0

    def add(key, label, quantity, unit, rate, source):
        nonlocal missing
        quantity = _number(quantity, Decimal(0))
        if not quantity:
            return
        manual = (rates or {}).get(key)
        if manual is not None:
            rate, source = manual, "Entered for this estimate"
        if rate is None:
            amount = None
            missing += 1
        else:
            amount = supplier_prices.cents(quantity * rate)
        rows.append(dict(key=key, label=label, quantity=quantity, unit=unit, rate=rate,
                         source=source, amount=amount, editable=amount is None or manual is not None))

    if not recipes:
        return dict(rows=[], total=0, missing=0, per_bottle=None, client_price=None)

    flavours = {}
    by_identity = defaultdict(list)
    for entry in db.execute(
        """SELECT id, name, brand, category, price_per_ml, source, last_scraped
           FROM flavor_reference WHERE active = 1 AND category = 'Flavor' AND price_per_ml > 0"""
    ):
        flavours[entry["id"]] = entry
        key = canonical_item(entry["brand"], entry["name"], entry["category"])[2]
        if key:
            by_identity[key].append(entry)

    base = blck_canonical_costing_service.get_canonical_costing_snapshot()["roles"]
    for line in inventory:
        kind = line["ingredient_type"]
        if kind == "nicotine":
            continue
        rate, source = None, ""
        if kind in {"vg", "pg"}:
            variant = base.get(kind) or {}
            if variant.get("status") == "active":
                rate = _number(variant.get("price_per_ml"))
                source = f"BLCK · {(variant.get('last_scraped') or '')[:10]}".rstrip(" ·")
        elif kind == "flavor":
            entry = flavours.get(line["ingredient_id"])
            if not entry:
                original = db.execute(
                    "SELECT name, brand, category FROM flavor_reference WHERE id = ?", (line["ingredient_id"],)
                ).fetchone()
                if original:
                    matches = by_identity[canonical_item(original["brand"], original["name"], original["category"])[2]]
                    if len(matches) == 1:
                        entry = matches[0]
            if entry:
                rate = _number(entry["price_per_ml"])
                source = " · ".join(x for x in (entry["source"] or "Catalogue", (entry["last_scraped"] or "")[:10]) if x)
        add(f'ingredient-{line["id"]}', line["display_name"], line["required_ml"], "ml", rate or None, source)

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
        if choices:
            price = min(choices, key=lambda option: option["pack_price"] / option["pack"])
            source = f"BLCK · {price['title']} · {price['dated']}".rstrip(" ·")
            if not nicotine_kind:
                source += " · type assumed for costing"
            add(rate_key, label, quantity, "ml", price["pack_price"] / price["pack"], source)
        else:
            add(rate_key, label, quantity, "ml", None, "")

    for size, count in sorted(bottles.items()):
        override = _number(job.get("bottle_cost_override"))
        price = variants.get(bottle_key(size))
        if override is not None:
            rate, source = override, "Job packaging rate"
        elif price:
            rate = price["pack_price"] / price["pack"]
            source = f"BLCK · {price['title']} · {price['dated']}".rstrip(" ·")
        else:
            rate, source = Decimal(5), "Default packaging allowance"
        add(f"bottle-{size:f}", f"{size:f} ml bottles", count, "each", rate, source)

    total_bottles = sum(bottles.values())
    label_rate = _number(job.get("label_cost_override"))
    add("labels", "Labels", total_bottles, "each", Decimal(4) if label_rate is None else label_rate,
        "Default label allowance" if label_rate is None else "Job packaging rate")
    if extras:
        add("extras", "Labour, delivery and other allowance", Decimal(1), "job", extras, "Entered for this estimate")

    total = sum(row["amount"] or 0 for row in rows)
    per_bottle = supplier_prices.cents(Decimal(total) / 100 / total_bottles) if total_bottles and not missing else None
    price = supplier_prices.cents(Decimal(total) / 100 * (1 + markup / 100)) if markup is not None and not missing else None
    return dict(rows=rows, total=total, missing=missing, per_bottle=per_bottle, client_price=price)
