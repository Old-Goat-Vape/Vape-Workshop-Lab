"""Connect job requirements to verified supplier documents and catalogue variants."""

from collections import defaultdict
from decimal import Decimal, ROUND_CEILING
import re

from db import get_db
from services import production_job_service, supplier_prices
from services.supplier_product_identity import bottle_identity, bottle_key, nicotine_key


def buying_needs(inventory, recipes, nicotine_kind):
    nicotine_recipes = defaultdict(list)
    for recipe in recipes:
        if float(recipe.get("mix_target_nic_mg_ml") or 0) > 0:
            spec = (str(recipe.get("mix_nicotine_carrier") or "PG").upper(),
                    Decimal(str(recipe.get("mix_nic_base_mg_ml") or 100)).normalize())
            nicotine_recipes[spec].append(recipe)
    spec = next(iter(nicotine_recipes)) if len(nicotine_recipes) == 1 else None
    key = nicotine_key(nicotine_kind, *spec) if spec else ""
    needs = []
    for row in inventory:
        if row["still_to_buy_ml"] <= 0:
            continue
        kind = row["ingredient_type"]
        label = row["display_name"]
        identity = row["ingredient_id"]
        if kind in {"vg", "pg"}:
            identity = kind
        elif kind == "nicotine":
            identity = key or None
            if key:
                label = f"{nicotine_kind.title()} nicotine · {spec[1]:f} mg/ml · {spec[0]}"
        needs.append(supplier_prices.shopping_need(
            key=identity, label=label, quantity=row["still_to_buy_ml"], row_id=row["id"],
        ))

    bottles = defaultdict(Decimal)
    for recipe in recipes:
        size = Decimal(str(recipe["target_bottle_size_ml"])).normalize()
        remaining = Decimal(str(recipe["target_bottle_count"])) - Decimal(str(recipe.get("completed_bottles") or 0))
        bottles[size] += max(remaining, Decimal(0))
    for size, count in sorted(bottles.items()):
        if count > 0:
            needs.append(supplier_prices.shopping_need(
                key=bottle_key(size), label=f"{size:f} ml bottles", quantity=count.to_integral_value(rounding=ROUND_CEILING),
                row_id=None, unit="each",
            ))

    open_nicotine = sum(row["still_to_buy_ml"] for row in inventory if row["ingredient_type"] == "nicotine")
    mixed = open_nicotine > 0 and len(nicotine_recipes) > 1
    specifications = []
    catalogue_needs = []
    if mixed or (open_nicotine > 0 and spec and not key):
        for (carrier, strength), group in sorted(nicotine_recipes.items()):
            quantity = open_nicotine
            if mixed:
                quantity = sum(production_job_service.job_recipe_mix_totals(recipe).get("nicotine_ml") or 0
                               for recipe in group)
            if quantity <= 0:
                continue
            if mixed:
                specifications.append({"carrier": carrier, "strength": strength, "quantity": quantity})
            for kind in ("freebase", "salt"):
                catalogue_needs.append(supplier_prices.shopping_need(
                    key=nicotine_key(kind, carrier, strength),
                    label=f"{kind.title()} nicotine · {strength:f} mg/ml · {carrier}",
                    quantity=quantity, row_id=None,
                ))
    return needs, {
        "spec": spec if open_nicotine else None, "mixed": mixed,
        "specifications": specifications, "catalogue_needs": catalogue_needs,
    }


def catalogue_prices(needs):
    """Return a retail reference for bottle or nicotine needs. Delivery is unknown."""
    relevant = {
        need["key"]: need for need in needs
        if isinstance(need["key"], str) and need["key"].startswith(("bottle:", "nicotine:"))
    }
    if not relevant:
        return []
    rows = get_db().execute(
        """SELECT product_title, variant_title, option1, option2, option3, pack_volume_ml,
                  carrier, nicotine_type, nicotine_strength_mg_ml, pack_price, last_scraped
           FROM blck_product_variants WHERE source = 'BLCK' AND available = 1 AND pack_price > 0
               AND (nicotine_strength_mg_ml IS NOT NULL OR lower(product_title) LIKE '%bottle%')
           ORDER BY last_scraped DESC"""
    )
    choices = {}
    for row in rows:
        texts = [row[field] for field in ("product_title", "variant_title", "option1", "option2", "option3")]
        label = " ".join(str(text or "") for text in texts)
        if row["nicotine_strength_mg_ml"]:
            if row["nicotine_type"] == "freebase" and not re.search(r"\b(?:free\s*base|gold[ -]nic)\b", label, re.I):
                continue
            key = nicotine_key(row["nicotine_type"], row["carrier"], row["nicotine_strength_mg_ml"])
            pack = Decimal(str(row["pack_volume_ml"] or 0))
        else:
            key = bottle_identity(*texts)
            count = re.search(r"\b(?:pack of\s+(\d+)|(\d+)\s*(?:-\s*)?(?:packs?|pcs|pieces|bottles))\b", label, re.I)
            if not count and re.search(r"\b(?:pack|case|box|bundle|sets?)\b", label, re.I):
                continue
            pack = Decimal(next(group for group in count.groups() if group)) if count else Decimal(1)
        if key not in relevant or pack <= 0:
            continue
        need = relevant[key]
        count = int((need["quantity"] / pack).to_integral_value(rounding=ROUND_CEILING))
        total = supplier_prices.cents(Decimal(str(row["pack_price"])) * count)
        if key not in choices or total < choices[key]["total"]:
            choices[key] = {
                "need": need, "title": row["product_title"], "variant": row["variant_title"],
                "pack": pack, "pack_price": Decimal(str(row["pack_price"])), "count": count, "total": total, "dated": (row["last_scraped"] or "")[:10],
            }
    return [choices[key] for key in relevant if key in choices]
