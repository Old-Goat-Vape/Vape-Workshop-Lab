"""Retail, discount and gross-margin scenarios for a production job."""

from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR

from db import get_db
from services.job_quote_estimate import quote_input
from services.supplier_prices import cents


MENU = {
    (120, 3): ("Old Goat Originals", "originals_cents"),
    (30, 10): ("Coil Killer", "coil_killer_cents"),
}
DEFAULTS = {"originals_cents": 22000, "coil_killer_cents": 15000, "margin_bp": None}


def price_book():
    row = get_db().execute("SELECT * FROM lab_retail_pricing WHERE id = 1").fetchone()
    return dict(row) if row else DEFAULTS.copy()


def margin_input(value):
    margin = quote_input(value, maximum=Decimal("99.99"), field="target margin percentage")
    return None if margin is None else cents(margin)


def save_price_book(fields):
    originals = quote_input(fields.get("originals"), maximum=1000000, field="Originals retail price")
    coil_killer = quote_input(fields.get("coil_killer"), maximum=1000000, field="Coil Killer retail price")
    if originals is None or coil_killer is None or cents(originals) <= 0 or cents(coil_killer) <= 0:
        raise ValueError("Enter positive retail prices for both ranges.")
    margin = margin_input(fields.get("target_margin"))
    db = get_db()
    with db:
        db.execute(
            """INSERT INTO lab_retail_pricing (id, originals_cents, coil_killer_cents, margin_bp)
               VALUES (1, ?, ?, ?)
               ON CONFLICT(id) DO UPDATE SET originals_cents = excluded.originals_cents,
                 coil_killer_cents = excluded.coil_killer_cents, margin_bp = excluded.margin_bp""",
            (cents(originals), cents(coil_killer), margin),
        )


def _scenario(revenue, cost):
    profit = revenue - cost if cost is not None else None
    margin = Decimal(profit) * 100 / revenue if profit is not None and revenue else None
    return {"revenue": revenue, "profit": profit, "margin": margin}


def price_options(recipes, estimate, book, fields):
    """Use the job's bottle counts and cost basis without changing any selling prices."""
    cost = estimate["total"] if estimate and estimate["rows"] and not estimate["missing"] else None
    quote_total = quote_input(fields.get("quote_total"), maximum=1000000000, field="total selling price")
    discount = quote_input(fields.get("discount"), maximum=100, field="discount percentage")
    target_bp = margin_input(fields.get("target_margin")) if "target_margin" in fields else book["margin_bp"]
    product_lines = []
    for recipe in recipes:
        count = int(recipe["target_bottle_count"])
        size = Decimal(str(recipe["target_bottle_size_ml"]))
        strength = Decimal(str(recipe.get("mix_target_nic_mg_ml") or 0))
        menu = MENU.get((size, strength))
        override = quote_input(fields.get(f'retail_{recipe["id"]}'), maximum=1000000, field="retail price per bottle")
        if override is not None and cents(override) <= 0:
            raise ValueError("Enter a positive retail price per bottle.")
        unit = cents(override) if override is not None else (book[menu[1]] if menu else None)
        product_lines.append({
            "id": recipe["id"], "name": recipe["recipe_name"], "count": count, "unit": unit,
            "size": size, "strength": strength,
            "range": menu[0] if menu else "", "custom": override is not None,
        })

    missing_retail = sum(line["unit"] is None for line in product_lines)
    bottles = sum(line["count"] for line in product_lines)
    retail_revenue = sum(line["count"] * (line["unit"] or 0) for line in product_lines)
    has_retail = bool(product_lines) and not missing_retail
    retail = _scenario(retail_revenue, cost) if has_retail else None
    discounted = None
    if retail and discount is not None:
        retained_fraction = 1 - discount / 100
        discounted = _scenario(cents(Decimal(retail_revenue) / 100 * retained_fraction), cost)

    floor = None
    break_even = cost
    max_discount = None
    shortfall = None
    meets_target = None
    if target_bp is not None and cost is not None:
        # Round the floor up to a whole cent to preserve the requested margin.
        floor = int((Decimal(cost) * 10000 / (10000 - target_bp)).to_integral_value(rounding=ROUND_CEILING))
        if has_retail:
            shortfall = max(floor - retail_revenue, 0)
            if not shortfall and retail_revenue > 0:
                # Round down in percentage points so the displayed discount stays safe.
                max_discount = (Decimal(retail_revenue - max(floor, 1)) * 100 / retail_revenue).quantize(
                    Decimal("0.01"), rounding=ROUND_FLOOR,
                )
        if discounted:
            meets_target = discounted["revenue"] > 0 and discounted["revenue"] >= floor

    unit_floor = (floor + bottles - 1) // bottles if floor is not None and len(product_lines) == 1 and bottles else None
    markup = _scenario(estimate["client_price"], cost) if estimate and estimate["client_price"] is not None else None
    entered = _scenario(cents(quote_total), cost) if quote_total is not None else None
    target_price = _scenario(floor, cost) if floor is not None else None
    basis, headline = next(
        ((label, option) for label, option in (
            ("Your price", entered),
            ("Discounted retail", discounted),
            ("Cost plus markup", markup),
            ("Menu prices", retail),
            ("Price at your target margin", target_price),
        ) if option is not None),
        (None, None),
    )
    return {
        "lines": product_lines, "bottles": bottles, "missing_retail": missing_retail, "retail": retail,
        "discounted": discounted, "target_bp": target_bp, "floor": floor, "max_discount": max_discount,
        "shortfall": shortfall, "meets_target": meets_target, "break_even": break_even, "unit_floor": unit_floor,
        "markup": markup, "headline": headline, "headline_basis": basis,
    }
