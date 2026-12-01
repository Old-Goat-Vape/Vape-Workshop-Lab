"""Structured tasting observations and private, evidence-backed recipe context."""
import json
from datetime import date

from config.catalogue_identity import visible_flavour_sql
from db import get_db
from flask import has_app_context
from services import sensory_vocabulary as vocab
from services.sensory_modifiers import MODIFIER_GROUPS, MODIFIER_LABELS, DESCRIPTOR_INTENSITY

# IDs are persisted. Labels and presentation can evolve independently.
LEGACY_DESCRIPTOR_GROUPS = (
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
LEGACY_LABELS = {
    key: title
    for family_id, label, notes in LEGACY_DESCRIPTOR_GROUPS
    for key, title in ((family_id, label), *notes)
}
DESCRIPTOR_LABELS = {**vocab.LABELS, **LEGACY_LABELS}
LEGACY_ONLY = {key: label for key, label in LEGACY_LABELS.items() if key not in vocab.LABELS}
WHEEL_SECTORS = vocab.WHEEL_SECTORS
DESCRIPTOR_CHILDREN = vocab.CHILDREN
# Retain a flat projection for any callers of the original service interface.
DESCRIPTOR_GROUPS = tuple((key, label, tuple(vocab.CHILDREN.get(key, ())))
                          for key, label, _ in vocab.FAMILIES)
DIMENSIONS = (
    ("sweetness", "Sweetness"), ("tartness", "Tartness"), ("bitterness", "Bitterness"),
    ("saltiness", "Saltiness"), ("savouriness", "Savouriness"),
    ("body", "Body"), ("drying", "Drying"), ("cooling", "Cooling"), ("warming", "Warming"),
    ("persistence", "How long the flavour lingers"), ("balance", "Balance"),
    ("authenticity", "True to the label"), ("enjoyment", "Enjoyment"),
)
LEVELS = {str(n): name for n, name in enumerate(("None", "Low", "Medium", "High", "Very high"))}
TEXT_FIELDS = (("aroma", "Aroma"), ("finish", "Finish"), ("off_notes", "Off-notes"))


def vocabulary_snapshot():
    """Use persisted community additions in requests; keep pure vocabulary tests usable."""
    from services import sensory_suggestion_service as suggestions
    nodes = suggestions.current_nodes() if has_app_context() else vocab.NODES
    labels = {key: label for key,label,_,_ in nodes}
    labels.update(LEGACY_LABELS)
    parents = {key: parent for key,_,parent,_ in nodes if parent is not None}
    children = {}
    for key,label,parent,_ in nodes:
        children.setdefault(parent, []).append((key,label))
    return labels, parents, children

def descriptor_children():
    return vocabulary_snapshot()[2]

def _read_descriptor_details(form):
    raw = form.get("descriptor_details_json", "")
    if not raw:
        return {}
    if not isinstance(raw, str) or len(raw) > 100000:
        raise ValueError("Descriptor details are too large.")
    try:
        result = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Invalid descriptor details.") from None
    if not isinstance(result, dict):
        raise ValueError("Invalid descriptor details.")
    return result


def _validate_details(raw, selected, labels):
    result = {}
    for key, detail in raw.items():
        if key not in labels:
            raise ValueError("Choose a valid descriptor for its details.")
        if key not in selected:
            continue  # Removing a descriptor removes its attached details.
        if not isinstance(detail, dict):
            raise ValueError("Invalid descriptor details.")
        intensity = detail.get("intensity")
        mods = detail.get("modifier_ids", [])
        if intensity is not None and (type(intensity) is not int or str(intensity) not in DESCRIPTOR_INTENSITY):
            raise ValueError("Choose a valid descriptor intensity.")
        if not isinstance(mods, list) or any(not isinstance(m, str) or m not in MODIFIER_LABELS for m in mods):
            raise ValueError("Choose modifiers from the shared library.")
        item = {}
        if intensity is not None:
            item["intensity"] = intensity
        if mods:
            item["modifier_ids"] = [m for m in MODIFIER_LABELS if m in mods]
        if item:
            result[key] = item
    return result


def form_values(form):
    result = {**form.to_dict(), "descriptor_ids": form.getlist("descriptor_ids")}
    # Keep valid detail fields on an unrelated form error, without echoing malformed JSON.
    try:
        labels, _, _ = vocabulary_snapshot()
        raw = _read_descriptor_details(form)
        result["descriptor_details"] = _validate_details(raw, set(result["descriptor_ids"]), labels)
    except ValueError:
        result["descriptor_details"] = {}
    return result


def parse(form):
    descriptors = form.getlist("descriptor_ids") if hasattr(form, "getlist") else form.get("descriptor_ids", ())
    if isinstance(descriptors, str):
        descriptors = [descriptors]
    labels, parents, _ = vocabulary_snapshot()
    if any(key not in labels for key in descriptors):
        raise ValueError("Choose flavour descriptors from the wheel.")
    selected = set(descriptors)
    details = _validate_details(_read_descriptor_details(form), selected, labels)
    # Selecting a specific note is enough to record its family.
    specific_families = set()
    roots = {key for key, _, _ in vocab.FAMILIES}
    # Only suppress a general family when a more specific selection is present.
    # Do not infer relationships from dotted IDs: old IDs can move between families.
    for key in selected:
        parent = parents.get(key)
        while parent is not None:
            if parent in roots:
                specific_families.add(parent)
            parent = parents.get(parent)
    data = {
        "version": vocab.VOCABULARY_VERSION,
        "descriptor_ids": [key for key in labels if key in selected and (key not in specific_families or key in details)],
    }
    if details:
        data["descriptor_details"] = details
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
    labels, _, _ = vocabulary_snapshot()
    return [labels[key] for key in data.get("descriptor_ids", ()) if key in labels]


def private_descriptor_details(data):
    """Private display only; community snapshots retain their existing plain descriptor labels."""
    labels, _, _ = vocabulary_snapshot()
    result = []
    for key in data.get("descriptor_ids", []):
        detail = data.get("descriptor_details", {}).get(key, {})
        if key in labels and detail:
            parts = [MODIFIER_LABELS[m] for m in detail.get("modifier_ids", []) if m in MODIFIER_LABELS]
            intensity = DESCRIPTOR_INTENSITY.get(str(detail.get("intensity")))
            if intensity:
                parts.append("Intensity: " + intensity)
            if parts:
                result.append(labels[key] + " — " + ", ".join(parts))
    return result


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
