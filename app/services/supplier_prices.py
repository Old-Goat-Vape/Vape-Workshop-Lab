"""Reviewed supplier offers shared by Lab shopping and recipe estimates."""
from __future__ import annotations

from collections import defaultdict
from datetime import date
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from hashlib import sha256
import json
import re

from config.catalogue_identity import canonical_item
from db import get_db
from services.supplier_product_identity import description_role, role_label
from services.supplier_quote_parser import Document, money


CENT = Decimal("0.01")


def cents(value: Decimal) -> int:
    return int((value / CENT).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def save_document(document: Document, user_id: int) -> int:
    db = get_db()
    fingerprint = sha256(json.dumps([
        document.supplier, document.channel, document.kind, document.reference, document.dated, str(document.total), document.vat_mode,
        str(document.vat_factor), str(document.delivery), document.linked_reference,
        [(line.description, line.quantity, str(line.total)) for line in document.lines],
    ]).encode()).hexdigest()
    with db:
        cursor = db.execute(
            """
            INSERT OR IGNORE INTO lab_supplier_documents
                (fingerprint, supplier, channel, kind, reference, dated, total,
                 vat_mode, vat_factor, source_delivery, linked_reference, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (fingerprint, document.supplier, document.channel, document.kind, document.reference,
             document.dated, str(document.total), document.vat_mode, str(document.vat_factor),
             str(document.delivery) if document.delivery is not None else None,
             document.linked_reference, user_id),
        )
        if cursor.rowcount == 0:
            saved = db.execute(
                """SELECT id, fingerprint FROM lab_supplier_documents
                   WHERE fingerprint = ? OR (supplier = ? AND reference = ? AND reference <> '')""",
                (fingerprint, document.supplier, document.reference),
            ).fetchone()
            if saved["fingerprint"] != fingerprint:
                raise ValueError("An invoice with this reference already exists with different prices or lines.")
            return saved["id"]
        document_id = cursor.lastrowid
        db.executemany(
            """
            INSERT INTO lab_supplier_offers
                (document_id, description, quantity, pack_size, unit, line_total, brand, name, role)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [(document_id, line.description, line.quantity,
              str(line.pack_size) if line.pack_size is not None else None, line.unit,
              str(line.total), line.brand, line.name, line.role) for line in document.lines],
        )
    return document_id


def documents():
    return get_db().execute(
        """SELECT d.*, (SELECT COUNT(*) FROM lab_supplier_offers o
                          WHERE o.document_id = d.id AND o.reviewed = 1) AS reviewed
           FROM lab_supplier_documents d ORDER BY d.dated DESC, d.id DESC"""
    ).fetchall()


def document_detail(document_id: int):
    db = get_db()
    doc = db.execute("SELECT * FROM lab_supplier_documents WHERE id = ?", (document_id,)).fetchone()
    lines = db.execute(
        """SELECT o.*, r.active AS match_active, trim(COALESCE(r.brand, '') || ' ' || COALESCE(r.name, '')) AS match_label
           FROM lab_supplier_offers o LEFT JOIN flavor_reference r ON r.id = o.reference_id
           WHERE document_id = ? ORDER BY o.id""",
        (document_id,),
    ).fetchall()
    result = []
    for row in lines:
        line = dict(row)
        role = line["role"] or description_role(line["description"], line["unit"], doc["channel"])
        line["role"] = role
        line["role_label"] = role_label(role) if role else ""
        result.append(line)
    return doc, result


def suggest_matches(doc, lines: list[dict]) -> None:
    db = get_db()
    previous = defaultdict(dict)
    for row in db.execute(
        """SELECT o.description, r.id, r.brand, r.name FROM lab_supplier_offers o
           JOIN lab_supplier_documents d ON d.id = o.document_id
           JOIN flavor_reference r ON r.id = o.reference_id AND r.active = 1
           WHERE d.channel = ? AND d.id <> ? AND o.reviewed = 1""",
        (doc["channel"], doc["id"]),
    ):
        previous[row["description"].casefold()][row["id"]] = row

    candidates = defaultdict(list)
    for row in db.execute(
        "SELECT id, brand, name FROM flavor_reference WHERE active = 1 AND category = 'Flavor'"
    ):
        key = canonical_item(row["brand"], row["name"])[2]
        if key:
            candidates[key].append(row)

    for line in lines:
        if line["reviewed"] or line["role"]:
            continue
        prior = previous[line["description"].casefold()]
        key = canonical_item(line["brand"], line["name"])[2]
        matches = list(prior.values()) if prior else candidates[key]
        if len(matches) == 1:
            match = matches[0]
            if line["reference_id"] in (None, match["id"]):
                line["suggestion"] = (match["id"], f'{match["brand"]} {match["name"]}')


def save_review(doc, lines: list[dict], fields) -> None:
    db = get_db()
    vat_mode = doc["vat_mode"]
    vat_factor = doc["vat_factor"]
    if doc["kind"] == "quote":
        vat_mode = fields.get("vat_mode", "unknown")
        if vat_mode not in {"unknown", "included", "added"}:
            raise ValueError("Choose how VAT is shown on the quote.")
        vat_factor = "1"
        if vat_mode == "added":
            rate = money(fields.get("vat_rate") or "")
            if not 0 < rate <= 100:
                raise ValueError("Enter the supplier’s VAT percentage.")
            vat_factor = str(Decimal(1) + rate / 100)
    valid_until = fields.get("valid_until", "")
    if valid_until:
        try:
            valid_until = date.fromisoformat(valid_until).isoformat()
        except ValueError as exc:
            raise ValueError("Enter a valid quote expiry date.") from exc
    delivery = fields.get("delivery", "").strip()
    minimum = money(fields.get("minimum_spend") or "0")
    for_shopping = fields.get("for_shopping") == "1"
    review = []
    for line in lines:
        line_id = line["id"]
        reviewed = fields.get(f"review_{line_id}") == "1"
        reference = fields.get(f"reference_{line_id}", "")
        if reference and not re.fullmatch(r"[1-9]\d{0,17}", reference):
            raise ValueError("Choose an active catalogue item.")
        if reference:
            valid = db.execute(
                "SELECT id, category FROM flavor_reference WHERE id = ? AND active = 1", (reference,)
            ).fetchone()
            if not valid or ((valid["category"] == "Hardware") != (line["unit"] == "each")):
                raise ValueError(f"Check the catalogue item and units for {line['description']}.")
        if reviewed and (not line["pack_size"] or Decimal(line["pack_size"]) <= 0 or
                         not (reference or line["role"]) or vat_mode == "unknown"):
            raise ValueError(f"Confirm VAT, pack size and a catalogue match for {line['description']}.")
        review.append((reference or None, reviewed, line_id, doc["id"]))
    with db:
        db.execute(
            """UPDATE lab_supplier_documents SET vat_mode = ?, vat_factor = ?, delivery = ?, minimum_spend = ?,
                   valid_until = ?, for_shopping = ? WHERE id = ?""",
            (vat_mode, vat_factor, str(money(delivery)) if delivery else None, str(minimum),
             valid_until or None, for_shopping, doc["id"]),
        )
        db.executemany(
            "UPDATE lab_supplier_offers SET reference_id = ?, reviewed = ? WHERE id = ? AND document_id = ?",
            review,
        )


def _identity(reference_id, role=""):
    return role or reference_id


def base_role(name: str, category: str) -> str:
    if category != "Base":
        return ""
    if re.match(r"^(?:VG\b|Vegetable Glycerine\b|Vegetable Glycerin\b)", name, re.I):
        return "vg"
    if re.match(r"^(?:PG\b|Propylene Glycol\b)", name, re.I):
        return "pg"
    return ""


def offers_by_item(*, shopping=False) -> dict:
    result = defaultdict(list)
    rows = get_db().execute(
        """SELECT o.*, d.supplier, d.channel, d.reference, d.dated, d.kind, d.vat_factor,
                  d.delivery, d.minimum_spend, d.linked_reference, d.valid_until, d.for_shopping,
                  r.active AS reference_active
           FROM lab_supplier_offers o JOIN lab_supplier_documents d ON d.id = o.document_id
           LEFT JOIN flavor_reference r ON r.id = o.reference_id
           WHERE o.reviewed = 1 AND d.vat_mode <> 'unknown'
             AND (d.for_shopping = 1 OR ? = 0)
             AND (d.valid_until IS NULL OR d.valid_until >= ?)
           ORDER BY d.dated DESC, d.id DESC, o.id""",
        (shopping, date.today().isoformat()),
    ).fetchall()
    seen = set()
    for row in rows:
        reference = row["reference_id"] if row["reference_active"] else None
        role = row["role"] or description_role(row["description"], row["unit"], row["channel"])
        key = _identity(reference, role)
        if not key:
            continue
        variant = (key, row["channel"], row["pack_size"], row["for_shopping"])
        if not shopping and variant in seen:
            continue
        seen.add(variant)
        offer = dict(row)
        offer["pack_size"] = Decimal(offer["pack_size"])
        offer["pack_price"] = Decimal(offer["line_total"]) * Decimal(offer["vat_factor"]) / offer["quantity"]
        result[key].append(offer)
        if reference and role.startswith(("bottle:", "nicotine:")):
            result[reference].append(offer)
    return result


def best_rate(offers: list[dict]) -> dict | None:
    if not offers:
        return None
    current = [offer for offer in offers if offer["for_shopping"]]
    offer = min(current or offers, key=lambda item: item["pack_price"] / item["pack_size"])
    return {
        "supplier": offer["channel"], "dated": offer["dated"], "kind": offer["kind"],
        "historical": not bool(offer["for_shopping"]), "pack_size": float(offer["pack_size"]), "pack_price": cents(offer["pack_price"]) / 100,
        "price_per_ml": float(offer["pack_price"] / offer["pack_size"]),
    }


def packaging_prices() -> dict:
    """Offer reviewed items as explicit picks for the existing packaging inputs."""
    options = {"bottleCost": [], "labelCost": []}
    seen = set()
    for offers in offers_by_item().values():
        for offer in offers:
            if offer["unit"] != "each" or offer["id"] in seen:
                continue
            seen.add(offer["id"])
            description = offer["description"]
            for term, field in (("bottles?", "bottleCost"), ("labels?", "labelCost")):
                if re.search(rf"\b{term}\b", description, re.I):
                    unit_price = offer["pack_price"] / offer["pack_size"]
                    options[field].append(dict(
                        description=description, channel=offer["channel"], dated=offer["dated"],
                        price=f"{unit_price:.4f}", historical=not bool(offer["for_shopping"]),
                    ))
    return options


def shopping_need(*, key, label, quantity, row_id, unit="ml"):
    # Existing job and stock quantities are SQLite REALs. Drop floating-point
    # subtraction noise before rounding up to whole packs.
    return dict(key=key, label=label, quantity=Decimal(str(round(quantity, 9))), row_id=row_id, unit=unit)


def shopping_plan(needs: list[dict], offers: dict) -> dict:
    """Rank feasible baskets using whole packs, checkout charges and supplier minimums."""
    options = []
    eligible_needs = []
    no_offers = []
    docs = {}
    for need in needs:
        choices = []
        for offer in offers.get(need["key"], []):
            if offer["unit"] != need["unit"]:
                continue
            count = int((need["quantity"] / offer["pack_size"]).to_integral_value(rounding=ROUND_CEILING))
            if count <= 0 or count > offer["quantity"]:
                continue
            amount = count * offer["pack_size"]
            total = cents(count * offer["pack_price"])
            choices.append((offer, count, amount, total))
            docs[offer["document_id"]] = offer
        if choices:
            options.append(choices)
            eligible_needs.append(need)
        else:
            no_offers.append(need)

    doc_ids = list(docs)
    if len(doc_ids) > 12:
        raise ValueError("Too many active documents for one comparison. Narrow the active supplier documents.")
    index = {doc_id: pos for pos, doc_id in enumerate(doc_ids)}
    minimums = [cents(Decimal(docs[doc_id]["minimum_spend"])) for doc_id in doc_ids]
    # The state tracks used checkouts and spend capped at their minimums.
    states = {(0, tuple(0 for _ in doc_ids)): (0, 0, ())}
    for choices in options:
        next_states = {state: (count, cost, (*picked, None))
                       for state, (count, cost, picked) in states.items()}
        for (mask, minimum_spend), (covered, cost, picked) in states.items():
            for choice in choices:
                offer, _, _, line_cost = choice
                pos = index[offer["document_id"]]
                spend = list(minimum_spend)
                spend[pos] = min(minimums[pos], spend[pos] + line_cost)
                key = (mask | (1 << pos), tuple(spend))
                existing = next_states.get(key)
                score = (covered + 1, cost + line_cost)
                if existing is None or (-score[0], score[1]) < (-existing[0], existing[1]):
                    next_states[key] = (*score, (*picked, choice))
        if len(next_states) > 25000:
            raise ValueError("This comparison has too many combinations. Narrow the active supplier documents.")
        states = next_states

    ranked = []
    for (mask, spend), (covered, cost, picked) in states.items():
        active = [docs[doc_id] for pos, doc_id in enumerate(doc_ids) if mask & (1 << pos)]
        if any(spend[pos] < minimums[pos] for pos in range(len(doc_ids)) if mask & (1 << pos)):
            continue
        if len({doc["channel"] for doc in active}) != len(active):
            continue
        references = {(doc["supplier"], doc["reference"]) for doc in active}
        if any(doc["delivery"] is None and doc["linked_reference"] and
               (doc["supplier"], doc["linked_reference"]) not in references for doc in active):
            continue
        fees = [(doc["channel"], None if doc["delivery"] is None else cents(Decimal(doc["delivery"])))
                for doc in active]
        # Linked delivery is included when its parent order is also in the basket.
        fees = [(label, 0 if fee is None and doc["linked_reference"] else fee)
                for (label, fee), doc in zip(fees, active)]
        unknown = sum(fee is None for _, fee in fees)
        subtotal = cost + sum(fee or 0 for _, fee in fees)
        supplier_count = len({doc["supplier"] for doc in active})
        score = (-covered, subtotal, unknown, supplier_count, len(active))
        ranked.append((score, picked, fees, supplier_count))
    ranked.sort(key=lambda item: item[0])

    def present(candidate):
        if candidate is None:
            return None
        (_, subtotal, unknown, _, _), picked, fees, supplier_count = candidate
        lines, missing = [], list(no_offers)
        for need, choice in zip(eligible_needs, picked):
            if choice is None:
                missing.append(need)
                continue
            offer, count, amount, line_cost = choice
            lines.append(dict(need=need, offer=offer, count=count, amount=amount,
                              extra=amount - need["quantity"], total=line_cost))
        return dict(lines=lines, missing=missing, fees=fees, total=subtotal,
                    provisional=bool(unknown), supplier_count=supplier_count)

    best_coverage = ranked[0][0][0]
    return {
        "best": present(ranked[0]),
        "single": present(next((p for p in ranked if p[3] == 1 and -p[0][0] == len(needs)), None)),
        "confirmed": present(next((p for p in ranked if not p[0][2] and p[0][0] == best_coverage), None)),
    }
