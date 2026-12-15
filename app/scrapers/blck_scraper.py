"""BLCK WooCommerce entry point; legacy Shopify helper retained for offline regression fixtures."""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from urllib.parse import urlsplit
from math import isfinite
from typing import Any, Dict, List, Optional

import requests

from config.catalogue_identity import canonical_item, find_reference, reference_identity_index
from config.reference_category_infer import merge_category_bucket
from db import sqlite_retry
from scrapers.blck_variant_normalize import normalize_variant_fields
from scrapers.safe_print import safe_print

# Single public storefront origin; supplier identity remains BLCK.
BLCK_ORIGIN = 'https://blckflavour.co.za'
BLCK_HOSTS = {'blckflavour.co.za', 'www.blckflavour.co.za'}



def _upsert_variant(db, *, product: Dict[str, Any], variant: Dict[str, Any], now: str) -> Dict[str, Any]:
    product_id = str(product.get("id") or "")
    variant_id = str(variant.get("id") or "")
    title = str(product.get("title") or "")
    vendor = str(product.get("vendor") or "")
    handle = str(product.get("handle") or "")
    product_type = str(product.get("product_type") or "")
    variant_title = str(variant.get("title") or "")
    option1 = str(variant.get("option1") or "")
    option2 = str(variant.get("option2") or "")
    option3 = str(variant.get("option3") or "")
    sku = str(variant.get("sku") or "") or None
    available = 1 if variant.get("available", True) else 0
    try:
        pack_price = float(variant.get("price") or 0.0)
    except (TypeError, ValueError):
        pack_price = 0.0

    fields = normalize_variant_fields(
        product_title=title,
        vendor=vendor,
        variant_title=variant_title,
        option1=option1,
        option2=option2,
        option3=option3,
    )
    volume = fields.get("pack_volume_ml")
    price_per_ml = (pack_price / float(volume)) if volume and float(volume) > 0 else 0.0
    product_url = f"{BLCK_ORIGIN}/products/{handle}" if handle else None

    existing = db.execute(
        """
        SELECT pack_price, price_per_ml FROM blck_product_variants
        WHERE source = 'BLCK' AND source_variant_id = ?
        """,
        (variant_id,),
    ).fetchone()

    db.execute(
        """
        INSERT INTO blck_product_variants (
            source, source_product_id, source_variant_id,
            product_title, variant_title, handle, vendor, product_type,
            option1, option2, option3, sku, available,
            pack_volume_ml, nicotine_strength_mg_ml, carrier, nicotine_type,
            pack_price, price_per_ml, product_url, last_scraped, updated_at
        ) VALUES (
            'BLCK', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
        )
        ON CONFLICT(source, source_variant_id) DO UPDATE SET
            source_product_id = excluded.source_product_id,
            product_title = excluded.product_title,
            variant_title = excluded.variant_title,
            handle = excluded.handle,
            vendor = excluded.vendor,
            product_type = excluded.product_type,
            option1 = excluded.option1,
            option2 = excluded.option2,
            option3 = excluded.option3,
            sku = excluded.sku,
            available = excluded.available,
            pack_volume_ml = excluded.pack_volume_ml,
            nicotine_strength_mg_ml = excluded.nicotine_strength_mg_ml,
            carrier = excluded.carrier,
            nicotine_type = excluded.nicotine_type,
            pack_price = excluded.pack_price,
            price_per_ml = excluded.price_per_ml,
            product_url = excluded.product_url,
            last_scraped = excluded.last_scraped,
            updated_at = excluded.updated_at
        """,
        (
            product_id,
            variant_id,
            title,
            variant_title,
            handle,
            vendor,
            product_type,
            option1 or None,
            option2 or None,
            option3 or None,
            sku,
            available,
            volume,
            fields.get("nicotine_strength_mg_ml"),
            fields.get("carrier"),
            fields.get("nicotine_type"),
            pack_price,
            price_per_ml,
            product_url,
            now,
            now,
        ),
    )

    price_changed = True
    if existing is not None:
        try:
            price_changed = abs(float(existing["pack_price"] or 0) - pack_price) > 0.0001
        except Exception:
            price_changed = True
    if price_changed:
        db.execute(
            """
            INSERT INTO blck_variant_price_history
                (source, source_variant_id, pack_price, price_per_ml, available, recorded_at)
            VALUES ('BLCK', ?, ?, ?, ?, ?)
            """,
            (variant_id, pack_price, price_per_ml, available, now),
        )

    return {
        "source_variant_id": variant_id,
        "pack_price": pack_price,
        "price_per_ml": price_per_ml,
        "pack_volume_ml": volume,
        "price_changed": price_changed,
    }


def _upsert_flavour_reference_from_primary_variant(
    db,
    *,
    product: Dict[str, Any],
    category: str,
    now: str,
    added: List[str],
    updated: List[str],
    identity_index: Optional[Dict[str, int]] = None,
) -> None:
    """Keep legacy flavour_reference catalogue for concentrates (first volumetric variant preferred)."""
    variants = product.get("variants") or []
    if not variants:
        return
    title = str(product.get("title") or "")
    vendor = str(product.get("vendor") or "Unknown")
    handle = str(product.get("handle") or "")
    title_lower = title.lower()

    # Prefer a variant with explicit volume; else first variant.
    chosen = None
    for v in variants:
        fields = normalize_variant_fields(
            product_title=title,
            vendor=vendor,
            variant_title=str(v.get("title") or ""),
            option1=str(v.get("option1") or ""),
            option2=str(v.get("option2") or ""),
            option3=str(v.get("option3") or ""),
        )
        if fields.get("pack_volume_ml"):
            chosen = (v, fields)
            break
    if chosen is None:
        v0 = variants[0]
        fields = normalize_variant_fields(
            product_title=title,
            vendor=vendor,
            variant_title=str(v0.get("title") or ""),
            option1=str(v0.get("option1") or ""),
            option2=str(v0.get("option2") or ""),
            option3=str(v0.get("option3") or ""),
        )
        chosen = (v0, fields)

    variant, fields = chosen
    try:
        pack_price = float(variant.get("price") or 0.0)
    except (TypeError, ValueError):
        pack_price = 0.0
    volume = float(fields.get("pack_volume_ml") or 10.0)
    # Title-level volume fallback (legacy behaviour for concentrates without size options)
    if not fields.get("pack_volume_ml"):
        vol_match = re.search(r"(\d+)\s*(ml|l)\b", title_lower)
        if vol_match:
            num = float(vol_match.group(1))
            unit = vol_match.group(2)
            volume = num * 1000 if unit == "l" else num
    price_per_ml = pack_price / volume if volume > 0 else 0.0
    full_url = f"{BLCK_ORIGIN}/products/{handle}"
    clean_name = title.replace(vendor, "").strip() or title
    canon_brand, clean_name, identity = canonical_item(str(vendor or ""), str(clean_name or ""), category)

    existing_id = identity_index.get(identity) if identity_index is not None else find_reference(db, brand=canon_brand, name=clean_name, category=category)
    existing = db.execute(
        "SELECT id, price_per_ml FROM flavor_reference WHERE id = ?",
        (existing_id,),
    ).fetchone()
    if existing:
        if abs(float(existing["price_per_ml"] or 0) - price_per_ml) > 0.01:
            db.execute(
                """
                INSERT INTO audit_logs (actor_id, action, target_table, target_id, details)
                VALUES (NULL, 'PRICE_UPDATE', 'flavor_reference', ?, ?)
                """,
                (
                    existing["id"],
                    f"Price Shift: R{float(existing['price_per_ml'] or 0):.4f} -> R{price_per_ml:.4f}/ml",
                ),
            )
        db.execute(
            """
            UPDATE flavor_reference
            SET category=?, price_per_ml=?, url=?, last_scraped=?, active=1,
                price_raw=?, unit_size_ml=?
            WHERE id=?
            """,
            (category, price_per_ml, full_url, now, pack_price, volume, existing["id"]),
        )
        updated.append(clean_name)
    else:
        cur = db.execute(
            """
            INSERT INTO flavor_reference
                (brand, name, source, category, price_per_ml, url, last_scraped, active, price_raw, unit_size_ml)
            VALUES (?, ?, 'BLCK', ?, ?, ?, ?, 1, ?, ?)
            """,
            (canon_brand, clean_name, category, price_per_ml, full_url, now, pack_price, volume),
        )
        if identity_index is not None:
            identity_index[identity] = int(cur.lastrowid)
        added.append(clean_name)


def _scrape_shopify_fixture(db, limit_pages=30, *, fetch=None):
    db.row_factory = sqlite3.Row

    added = 0
    updated = 0
    variants_upserted = 0
    variants_price_changed = 0
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # Legacy manual rows remain in DB for library history but are no longer
    # re-injected with hard-coded Rand prices (canonical costing uses Shopify variants).
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
    safe_print("[BLCK] Syncing catalog + variants...")

    # Fetch and validate all requested pages before writing any catalogue data.
    fetch = fetch or requests.get
    pages = []
    identity_comparison = {}
    seen_products, seen_variants = set(), set()
    complete = False
    errors = []
    def report(status, canonical=None):
        return {"status": status, "added": added, "updated": updated,
                "variants_upserted": variants_upserted,
                "variants_price_changed": variants_price_changed,
                "pages_fetched": len(pages), "catalogue_complete": complete,
                "errors": errors, "canonical": canonical or {},
                "identity_comparison": identity_comparison}

    try:
        for page in range(1, limit_pages + 1):
            url = f"{BLCK_ORIGIN}/products.json?limit=250&page={page}"
            res = fetch(url, headers=headers, timeout=20)
            res.raise_for_status()
            if urlsplit(res.url).scheme != "https" or urlsplit(res.url).hostname not in BLCK_HOSTS:
                raise ValueError("Catalogue redirected outside the expected storefront")
            payload = res.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("products"), list):
                raise ValueError("Expected a Shopify products array")
            products_data = payload["products"]
            if not products_data:
                if not pages:
                    raise ValueError("Empty first catalogue page")
                complete = True
                break
            for p in products_data:
                if not isinstance(p, dict) or not p.get("id") or not p.get("handle") or not p.get("title"):
                    raise ValueError("Missing product identity")
                pid = str(p["id"])
                if pid in seen_products:
                    raise ValueError("Duplicate product ID in catalogue pagination")
                seen_products.add(pid)
                variants = p.get("variants")
                if not isinstance(variants, list) or not variants:
                    raise ValueError("Missing product variants")
                for v in variants:
                    if not isinstance(v, dict) or not v.get("id") or "price" not in v or not isinstance(v.get("available"), bool):
                        raise ValueError("Incomplete variant data")
                    vid = str(v["id"])
                    if vid in seen_variants:
                        raise ValueError("Duplicate variant ID in catalogue pagination")
                    seen_variants.add(vid)
                    price = float(v["price"])
                    if not isfinite(price) or price < 0:
                        raise ValueError("Invalid variant price")
            pages.append(products_data)
        # An existing catalogue must share known identifiers. Reject a domain
        # migration which appears to be a different Shopify store or ID namespace.
        old = db.execute("""SELECT DISTINCT source_product_id,source_variant_id,handle,
            variant_title, option1, option2, option3, available
            FROM blck_product_variants WHERE source='BLCK'""").fetchall()
        old_products = {str(row["source_product_id"]) for row in old}
        old_variants = {str(row["source_variant_id"]) for row in old}
        identity_comparison.update({
            "existing_products": len(old_products),
            "incoming_products": len(seen_products),
            "matched_products": len(old_products & seen_products),
            "new_products": len(seen_products - old_products),
            "missing_products": len(old_products - seen_products),
            "existing_variants": len(old_variants),
            "incoming_variants": len(seen_variants),
            "matched_variants": len(old_variants & seen_variants),
            "new_variants": len(seen_variants - old_variants),
            "missing_variants": len(old_variants - seen_variants),
            "previously_available_missing_variants": sum(
                int(row["available"] or 0) == 1 and str(row["source_variant_id"]) not in seen_variants for row in old),
            "missing_variant_id_sample": sorted(old_variants - seen_variants)[:20],
        })
        if old:
            old_handles = {}
            for row in old:
                if row["handle"]:
                    old_handles.setdefault(row["handle"],set()).add(str(row["source_product_id"]))
            if not (old_products & seen_products) or not (old_variants & seen_variants):
                raise ValueError("No existing product/variant ID overlap; migration requires reconciliation")
            old_by_variant = {str(row["source_variant_id"]): row for row in old}
            def signature(row):
                return tuple(" ".join(str(row.get(k) or "").casefold().split())
                             for k in ("variant_title", "option1", "option2", "option3"))
            old_signatures = {}
            for row in old:
                sig = signature(dict(row))
                if any(sig):
                    old_signatures.setdefault((str(row["source_product_id"]), sig), set()).add(str(row["source_variant_id"]))
            for products_data in pages:
                for p in products_data:
                    if p["handle"] in old_handles and str(p["id"]) not in old_handles[p["handle"]]:
                        raise ValueError("Known product handle has a different ID; migration requires reconciliation")
                    for v in p["variants"]:
                        vid = str(v["id"])
                        previous = old_by_variant.get(vid)
                        if previous is not None and str(previous["source_product_id"]) != str(p["id"]):
                            raise ValueError("Known variant ID moved to a different product")
                        sig = signature({"variant_title":v.get("title"), **v})
                        known = old_signatures.get((str(p["id"]), sig), set())
                        if known and vid not in known:
                            raise ValueError("Known product option has a different variant ID; migration requires reconciliation")
        if not complete:
            raise ValueError("Page limit reached before catalogue end; no catalogue writes performed")
    except Exception as exc:
        errors.append(f"Catalogue validation failed: {exc}")
        safe_print(f"[BLCK] {errors[-1]}")
        return report("error")

    for page, products_data in enumerate(pages,1):

        def write_page() -> None:
            nonlocal added, updated, variants_upserted, variants_price_changed
            db.execute("BEGIN IMMEDIATE")
            try:
                identity_index = reference_identity_index(db)
                for p in products_data:
                    title = p.get("title", "")
                    vendor = p.get("vendor", "Unknown")
                    p_type = str(p.get("product_type", "") or "").lower()

                    category = merge_category_bucket(vendor, title, "Flavor", 0)

                    # Persist EVERY Shopify variant (source of truth for pack pricing).
                    for v in p.get("variants") or []:
                        meta = _upsert_variant(db, product=p, variant=v, now=now)
                        variants_upserted += 1
                        if meta.get("price_changed"):
                            variants_price_changed += 1

                    # Skip hardware / finished e-liquid from concentrate catalogue rows.
                    if any(x in p_type for x in ["mod", "kit", "tank", "coil", "e-liquid", "merchandise"]):
                        continue
                    # Base/Nicotine multi-variant parents: do not collapse to a single flavor_reference price.
                    if category in {"Base", "Nicotine"}:
                        continue

                    a_names: List[str] = []
                    u_names: List[str] = []
                    _upsert_flavour_reference_from_primary_variant(
                        db, product=p, category=category, now=now, added=a_names, updated=u_names,
                        identity_index=identity_index,
                    )
                    added += len(a_names)
                    updated += len(u_names)

                db.commit()
            except Exception:
                db.rollback()
                raise

        try:
            sqlite_retry(write_page, attempts=12, base_delay_s=0.05)
        except Exception as e:
            errors.append(f"Write error on page {page}: {e}")
            safe_print(f"[BLCK] {errors[-1]}")
            return report("partial" if page > 1 else "error")

    canonical = {}
    try:
        from services.blck_canonical_costing_service import sync_canonical_bindings

        canonical = sync_canonical_bindings(db)
    except Exception as exc:
        db.rollback()
        errors.append(f"Canonical binding sync failed: {exc}")
        safe_print(f"[BLCK] {errors[-1]}")
        return report("partial")

    safe_print(
        f"[BLCK] Done. flavour added={added} updated={updated} "
        f"variants_upserted={variants_upserted} price_changes={variants_price_changed}"
    )
    return report("success", canonical)


def scrape_vc_flavors(db, limit_pages=30, *, session=None, feed=None, time_budget_s=80, progress=None):
    """Refresh existing, verified concentrate identities from the WooCommerce store.

    No fallback to Shopify. Fetch both complete collections before starting the
    database transaction. A partial scope must be reported as such.
    """
    from time import monotonic
    from scrapers.blck_woocommerce import fetch_collection
    from services.blck_woo_rehearsal import rehearse, FeedValidationError
    db.row_factory = sqlite3.Row
    stage='download_parents'
    try:
        if feed is None:
            deadline = monotonic() + time_budget_s
            if session is None:
                with requests.Session() as client:
                    parents = fetch_collection(client,max_pages=limit_pages,deadline=deadline,on_page=progress)
                    stage='download_variations'
                    variants = fetch_collection(client,variations=True,max_pages=limit_pages,deadline=deadline,on_page=progress)
            else:
                parents = fetch_collection(session,max_pages=limit_pages,deadline=deadline,on_page=progress)
                stage='download_variations'
                variants = fetch_collection(session,variations=True,max_pages=limit_pages,deadline=deadline,on_page=progress)
            feed = {"parents":parents,"variations":variants}
        stage='apply_matched_concentrates'
        if progress:
            progress({'stage':stage,'parent_records':len(feed['parents']),'variation_records':len(feed['variations'])})
        report = rehearse(db,feed,retire_stale=True,allow_isolated_rejections=True)
    except Exception as exc:
        diagnostics=exc.diagnostics if isinstance(exc,FeedValidationError) else {}
        return {"status":"error","platform":"woocommerce","added":0,"updated":0,
                "errors":1,"fatal_stage":stage,"message":str(exc),"error_message":str(exc),
                "fetched":diagnostics.get("concentrates_parsed",0),**diagnostics}
    return {"status":"partial","platform":"woocommerce","added":0,
            "updated":report.get("references_updated",0),
            "skipped":report["quarantined_conflicts"]+report["quarantined_candidates"]+report["concentrates_rejected"],
            "fetched":report["concentrates_parsed"],
            "errors":0,**report,
            "message":("Matched concentrate offers refreshed. "
                + (f"{report['concentrates_rejected']} rejected products quarantined; stale-offer retirement deferred. " if report["concentrates_rejected"] else "")
                + "Unresolved identities and new candidates quarantined. Other categories and canonical base/nicotine prices remain historical and were not refreshed."),
            "scope":"concentrates_only","canonical_costing_refreshed":False}
