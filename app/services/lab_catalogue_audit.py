"""Read-only checks for the reference catalogue used by the Lab."""

from collections import Counter
from html import unescape
from math import isclose

from config.blck_canonical_purchases import purchases_by_role
from config.catalogue_product_policy import product_kind
from config.reference_category_infer import merge_category_bucket
from scrapers.blck_variant_normalize import parse_pack_volume_ml, variant_matches_criteria
from services.catalogue_concentrate_prices import get_concentrate_catalogue, price_number, reference_price, scraped_concentrates


def _price_issues(rate, pack_price, volume, *, require_pack):
    if not rate:
        return ["missing_price"]
    if not pack_price or not volume:
        return ["price_without_pack_evidence"] if require_pack else []
    expected = pack_price / volume
    return [] if isclose(rate, expected, rel_tol=0.005, abs_tol=0.0001) else ["pack_price_mismatch"]


def audit_lab_catalogue(db):
    references, priced = get_concentrate_catalogue(db)
    scraped, _ = scraped_concentrates(db)
    category_counts, issue_counts = Counter(), Counter()
    stock_counts = Counter()
    findings = []
    rows = db.execute(
        """SELECT r.*, COALESCE(stock.lots, 0) AS stock_lots,
                  COALESCE(references_in_recipes.versions, 0) AS recipe_versions
           FROM flavor_reference r
           LEFT JOIN (SELECT reference_id, COUNT(*) AS lots FROM library_items
                      WHERE active = 1 GROUP BY reference_id) stock ON stock.reference_id = r.id
           LEFT JOIN (SELECT ingredient_id, COUNT(DISTINCT version_id) AS versions FROM recipe_items
                      GROUP BY ingredient_id) references_in_recipes ON references_in_recipes.ingredient_id = r.id
           WHERE r.active = 1
           ORDER BY CASE r.category WHEN 'Base' THEN 0 WHEN 'Nicotine' THEN 1 ELSE 2 END,
                    r.category, r.brand, r.name, r.id"""
    )
    for row in rows:
        category = row["category"] or "Uncategorised"
        category_counts[category] += 1
        stock_counts[category] += bool(row["stock_lots"])
        kind = product_kind(row["brand"], row["name"])
        proposed = merge_category_bucket(row["brand"], row["name"], category, row["is_nicotine"])
        issues = ["category_mismatch"] if category != proposed else []
        if category in {"Base", "Nicotine", "Flavor"} and kind in {
            "Finished Liquid", "Hardware", "Fragrance", "Other Chemical", "Pending Verification", "Powder Additive"
        }:
            issues.append("check_lab_eligibility")

        rate = price_number(row["price_per_ml"])
        source = row["source"]
        if not rate and row["id"] in references:
            entry, key = references[row["id"]]
            rate, source = reference_price(entry, key, priced, scraped)
            if rate:
                issues.append("catalogue_fallback_available")
        if category in {"Base", "Nicotine"}:
            unit_size = price_number(row["unit_size_ml"])
            issues.extend(_price_issues(rate, price_number(row["price_raw"]), unit_size, require_pack=True))
            if str(row["source"] or "").upper() == "BLCK" and unit_size == 10 and parse_pack_volume_ml(row["name"]) is None:
                issues.append("verify_legacy_pack_size")
        elif category == "Hardware":
            if not price_number(row["price_raw"]):
                issues.append("missing_pack_price")
        elif not rate or row["price_per_ml"]:
            issues.extend(_price_issues(rate, price_number(row["price_raw"]), price_number(row["unit_size_ml"]),
                                        require_pack=False))

        if issues:
            issue_counts.update(issues)
            findings.append(dict(reference_id=row["id"], brand=row["brand"], name=unescape(row["name"]),
                                 category=category, suggested_category=proposed, product_kind=kind,
                                 stock_lots=row["stock_lots"], recipe_versions=row["recipe_versions"],
                                 price_per_ml=float(rate) if rate and category != "Hardware" else None,
                                 pack_price=row["price_raw"], pack_volume_ml=row["unit_size_ml"],
                                 price_source=source, issues=issues))

    variants = db.execute(
        """SELECT * FROM blck_product_variants WHERE source = 'BLCK' AND available = 1 ORDER BY id"""
    )
    variant_findings, by_variant = [], {}
    for row in variants:
        by_variant[row["source_variant_id"]] = dict(row)
        kind = merge_category_bucket(row["vendor"], row["product_title"], "Flavor", 0)
        rate, pack, amount = map(price_number, (row["price_per_ml"], row["pack_price"], row["pack_volume_ml"]))
        if kind == "Hardware" or product_kind(row["vendor"], row["product_title"]) == "Finished Liquid":
            issues = [] if pack else ["missing_pack_price"]
        else:
            issues = _price_issues(rate, pack, amount, require_pack=kind in {"Base", "Nicotine"})
        if kind == "Nicotine" and (not row["nicotine_type"] or not row["carrier"] or not row["nicotine_strength_mg_ml"]):
            issues.append("incomplete_nicotine_spec")
        if issues:
            variant_findings.append(dict(variant_id=row["source_variant_id"], title=row["product_title"],
                                         variant=row["variant_title"], issues=issues))

    specs = purchases_by_role()
    purchasing_roles = {role: dict(variant_id=None, configured_status="missing", verified=False) for role in specs}
    for saved in db.execute("SELECT role, source_variant_id, status FROM costing_canonical_variants"):
        role = saved["role"]
        spec = specs.get(role)
        variant = by_variant.get(saved["source_variant_id"])
        if not spec:
            continue
        criteria = spec["match"]
        title_matches = variant and any(token.casefold() in (variant["product_title"] or "").casefold()
                                        for token in criteria["product_title_contains"])
        valid = bool(title_matches and variant_matches_criteria(
            variant, **{key: value for key, value in criteria.items() if key != "product_title_contains"}
        ) and not _price_issues(*map(price_number, (variant["price_per_ml"], variant["pack_price"],
                                                    variant["pack_volume_ml"])), require_pack=True))
        verified = valid and saved["status"] == "active"
        purchasing_roles[role] = dict(
            variant_id=saved["source_variant_id"], configured_status=saved["status"], verified=verified,
            label=spec["label"], pack_ml=variant["pack_volume_ml"] if verified else None,
            pack_price=variant["pack_price"] if verified else None,
            price_per_ml=variant["price_per_ml"] if verified else None,
            last_scraped=variant["last_scraped"] if verified else None,
        )

    bulk_stock = [dict(row) for row in db.execute("SELECT name, current_stock, unit FROM global_stock ORDER BY name")]
    return dict(active_references=sum(category_counts.values()), categories=dict(category_counts),
                references_with_stock_rows=dict(stock_counts), reference_issue_counts=dict(issue_counts),
                findings=findings, available_blck_variants=len(by_variant), variant_findings=variant_findings,
                canonical_purchases=purchasing_roles, bulk_stock=bulk_stock)
