"""Structured tasting observations and private, evidence-backed recipe context."""
import json
from datetime import date

from config.catalogue_identity import visible_flavour_sql
from db import get_db

# IDs are persisted. Labels and presentation can evolve independently.
DESCRIPTOR_GROUPS = (
    ("fruit", "Fruit", (
        ("fruit.citrus", "Citrus"),
        ("fruit.berry", "Berry"),
        ("fruit.orchard", "Orchard"),
        ("fruit.tropical", "Tropical"),
    )),
    ("sweet_candy", "Sweet & Candy", (
        ("sweet_candy.candy", "Candy"),
        ("sweet_candy.honey", "Honey"),
        ("sweet_candy.caramel", "Caramel"),
        ("sweet_candy.syrup", "Syrup"),
    )),
    ("bakery_grain", "Bakery & Grain", (
        ("bakery_grain.biscuit", "Biscuit"),
        ("bakery_grain.cake", "Cake"),
        ("bakery_grain.pastry", "Pastry"),
        ("bakery_grain.cereal", "Cereal"),
    )),
    ("cream_dairy", "Cream & Dairy", (
        ("cream_dairy.cream", "Cream"),
        ("cream_dairy.custard", "Custard"),
        ("cream_dairy.milk", "Milk"),
        ("cream_dairy.butter", "Butter"),
    )),
    ("nuts_seeds", "Nuts & Seeds", (
        ("nuts_seeds.almond", "Almond"),
        ("nuts_seeds.hazelnut", "Hazelnut"),
        ("nuts_seeds.peanut", "Peanut"),
        ("nuts_seeds.toasted_nut", "Toasted nut"),
    )),
    ("cocoa_roast", "Cocoa & Roast", (
        ("cocoa_roast.chocolate", "Chocolate"),
        ("cocoa_roast.cocoa", "Cocoa"),
        ("cocoa_roast.coffee", "Coffee"),
        ("cocoa_roast.roasted_grain", "Roasted grain"),
    )),
    ("drinks", "Drinks", (
        ("drinks.cola", "Cola"),
        ("drinks.soda", "Soda"),
        ("drinks.tea", "Tea"),
        ("drinks.cocktail", "Cocktail"),
    )),
    ("botanical_spice", "Botanical & Spice", (
        ("botanical_spice.floral", "Floral"),
        ("botanical_spice.herbal", "Herbal"),
        ("botanical_spice.warm_spice", "Warm spice"),
        ("botanical_spice.anise", "Anise"),
    )),
    ("tobacco_dark", "Tobacco & Dark", (
        ("tobacco_dark.leaf", "Leaf"),
        ("tobacco_dark.cured", "Cured"),
        ("tobacco_dark.smoky", "Smoky"),
        ("tobacco_dark.woody", "Woody"),
    )),
    ("savoury_earthy", "Savoury & Earthy", (
        ("savoury_earthy.saline", "Saline"),
        ("savoury_earthy.mushroom", "Mushroom"),
        ("savoury_earthy.vegetal", "Vegetal"),
        ("savoury_earthy.mineral", "Mineral"),
    )),
)
DESCRIPTOR_LABELS = {
    key: title
    for family_id, label, notes in DESCRIPTOR_GROUPS
    for key, title in ((family_id, label), *notes)
}
DIMENSIONS = (
    ("sweetness", "Sweetness"), ("tartness", "Tartness"), ("bitterness", "Bitterness"),
    ("saltiness", "Saltiness"), ("savouriness", "Savouriness"),
    ("body", "Body"), ("drying", "Drying"), ("cooling", "Cooling"), ("warming", "Warming"),
    ("persistence", "How long the flavour lingers"), ("balance", "Balance"),
    ("authenticity", "True to the label"), ("enjoyment", "Enjoyment"),
)
LEVELS = {str(n): name for n, name in enumerate(("None", "Low", "Medium", "High", "Very high"))}
TEXT_FIELDS = (("aroma", "Aroma"), ("finish", "Finish"), ("off_notes", "Off-notes"))


def form_values(form):
    return {**form.to_dict(), "descriptor_ids": form.getlist("descriptor_ids")}


def parse(form):
    descriptors = form.getlist("descriptor_ids") if hasattr(form, "getlist") else form.get("descriptor_ids", ())
    if isinstance(descriptors, str):
        descriptors = [descriptors]
    if any(key not in DESCRIPTOR_LABELS for key in descriptors):
        raise ValueError("Choose flavour descriptors from the wheel.")
    selected = set(descriptors)
    # Selecting a specific note is enough to record its family.
    specific_families = {key.split(".")[0] for key in selected if "." in key}
    data = {
        "version": 1,
        "descriptor_ids": [key for key in DESCRIPTOR_LABELS if key in selected and key not in specific_families],
    }
    for key, label in DIMENSIONS:
        raw = form.get(key, "").strip()
        if raw:
            if raw not in LEVELS:
                raise ValueError(f"Choose a valid level for {label.lower()}.")
            data[key] = int(raw)
    for key, label in TEXT_FIELDS:
        value = form.get(key, "").strip()
        if len(value) > 300:
            raise ValueError(f"Keep {label.lower()} to 300 characters or fewer.")
        if value:
            data[key] = value
    tasted_on = form.get("tasted_on", "").strip()
    if tasted_on:
        try:
            if date.fromisoformat(tasted_on).isoformat() != tasted_on:
                raise ValueError
        except ValueError:
            raise ValueError("Enter a valid tasting date.") from None
    return tasted_on or None, json.dumps(data) if len(data) > 2 or data["descriptor_ids"] else "{}"


def descriptor_labels(data):
    return [DESCRIPTOR_LABELS[key] for key in data.get("descriptor_ids", ()) if key in DESCRIPTOR_LABELS]


def personal_contributions(user_id, reference_ids):
    """Use the member's latest descriptive single-flavour tasting for each exact ingredient."""
    ids = sorted({rid for rid in reference_ids if type(rid) is int and rid > 0})
    if not user_id or not ids:
        return {}
    db = get_db()
    result = {}
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        marks = ",".join("?" for _ in batch)
        for row in db.execute(f"""
            SELECT f.source_flavor_ref_id AS reference_id, t.percentage, o.age_days, o.sensory_json
            FROM flavour_tasting_tests t
            JOIN flavours f ON f.id = t.flavour_id
            JOIN flavour_tasting_observations o ON o.test_id = t.id
            WHERE t.user_id = ? AND t.kind = 'single'
              AND f.source_flavor_ref_id IN ({marks})
              AND {visible_flavour_sql('f')}
              AND o.sensory_json <> '{{}}'
            ORDER BY COALESCE(o.tasted_on, SUBSTR(o.created_at, 1, 10)) DESC, o.id DESC
        """, (user_id, *batch)):
            ref = row["reference_id"]
            if ref in result:
                continue
            labels = descriptor_labels(json.loads(row["sensory_json"]))
            if labels:
                result[ref] = (
                    f"Possible contribution: {', '.join(labels[:4])} notes. "
                    f"From your single-flavour test at {row['percentage']:g}% on steep day {row['age_days']}."
                )
    return result
