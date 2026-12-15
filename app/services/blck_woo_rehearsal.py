"""Transactional matched-concentrate import, shared by rehearsal and live scraper.

No flavour_reference inserts, renames or deletions. Unresolved identity groups,
new candidates and other supplier categories are not refreshed.
"""
from datetime import datetime
from math import isfinite
from collections import Counter

from scrapers.blck_woocommerce import build_concentrate_report


def write_matched_concentrates(db, plan):
    """Caller owns the transaction; only approved existing identity targets."""
    targets = [p["reference_id"] for p in plan]
    if len(targets) != len(set(targets)):
        raise ValueError("Multiple incoming products target one reference; review required")
    seen = set()
    now = datetime.now().isoformat(sep=" ",timespec="seconds")
    counts = Counter()
    for product in plan:
        ref = product["reference_id"]
        row = db.execute("SELECT id,active FROM flavor_reference WHERE id=?", (ref,)).fetchone()
        if not row or row["active"] == 0:
            raise ValueError("Reference is missing or inactive")
        for v in product["variants"]:
            vid = v["source_variant_id"]
            if not vid.startswith("woo:") or vid in seen:
                raise ValueError("Invalid or duplicate WooCommerce variant ID")
            seen.add(vid)
            pid = v["source_product_id"]
            if not pid.startswith("woo:") or pid != product["source_product_id"]:
                raise ValueError("Invalid WooCommerce parent ID")
            volume,price,rate = map(float,(v["pack_volume_ml"],v["pack_price"],v["price_per_ml"]))
            if not all(isfinite(x) for x in (volume,price,rate)) or volume <= 0 or price < 0 or rate < 0:
                raise ValueError("Invalid normalized offer")
            old = db.execute("""SELECT source_product_id,pack_price,price_per_ml,available
                FROM blck_product_variants WHERE source='BLCK' AND source_variant_id=?""",(vid,)).fetchone()
            if old and old["source_product_id"] != pid:
                raise ValueError("Existing WooCommerce offer moved between parents")
            available=int(v["available"])
            size=f"{volume:g}ml"
            db.execute("""INSERT INTO blck_product_variants
                (source,source_product_id,source_variant_id,product_title,variant_title,
                 vendor,product_type,option1,sku,available,pack_volume_ml,pack_price,
                 price_per_ml,product_url,last_scraped,updated_at)
                VALUES ('BLCK',?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source,source_variant_id) DO UPDATE SET
                product_title=excluded.product_title,variant_title=excluded.variant_title,
                vendor=excluded.vendor,product_type=excluded.product_type,option1=excluded.option1,
                sku=excluded.sku,available=excluded.available,pack_volume_ml=excluded.pack_volume_ml,
                pack_price=excluded.pack_price,price_per_ml=excluded.price_per_ml,
                product_url=excluded.product_url,last_scraped=excluded.last_scraped,updated_at=excluded.updated_at""",
                (pid,vid,product["name"],size,product["brand"],"flavour concentrate",size,
                 v["sku"],available,volume,price,rate,v["product_url"],now,now))
            if old is None or abs(float(old["pack_price"] or 0)-price)>0.0001 or abs(float(old["price_per_ml"] or 0)-rate)>0.0001 or old["available"] != available:
                db.execute("""INSERT INTO blck_variant_price_history
                    (source,source_variant_id,pack_price,price_per_ml,available,recorded_at)
                    VALUES ('BLCK',?,?,?,?,?)""",(vid,price,rate,available,now))
                counts["history_added"]+=1
            counts["variants_upserted"]+=1
        # Smallest available positive-price pack, never assume a volume.
        eligible=[v for v in product["variants"] if v["available"] and v["pack_price"]>0]
        if eligible:
            chosen=min(eligible,key=lambda v:v["pack_volume_ml"])
            db.execute("""UPDATE flavor_reference SET price_per_ml=?,price_raw=?,unit_size_ml=?,url=?,last_scraped=?
                WHERE id=?""",(float(chosen["price_per_ml"]),float(chosen["pack_price"]),
                float(chosen["pack_volume_ml"]),product["product_url"],now,ref))
            counts["references_updated"]+=1
        else:
            counts["references_without_current_offer"]+=1
    return dict(counts)


def retire_stale_concentrate_offers(db,plan):
    """Retain old rows and history; do not advertise unverified concentrate offers."""
    from services.blck_supplier_catalogue import supplier_category
    incoming={v["source_variant_id"] for p in plan for v in p["variants"]}
    now=datetime.now().isoformat(sep=" ",timespec="seconds")
    retired=0
    for row in db.execute("SELECT * FROM blck_product_variants WHERE source='BLCK' AND available=1").fetchall():
        if row["source_variant_id"] in incoming:
            continue
        if row["source_variant_id"].startswith("woo:") or supplier_category(row)=="Flavor":
            db.execute("UPDATE blck_product_variants SET available=0,updated_at=? WHERE source='BLCK' AND source_variant_id=?",(now,row["source_variant_id"]))
            db.execute("""INSERT INTO blck_variant_price_history
                (source,source_variant_id,pack_price,price_per_ml,available,recorded_at)
                VALUES ('BLCK',?,?,?,0,?)""",(row["source_variant_id"],row["pack_price"] or 0,row["price_per_ml"] or 0,now))
            retired+=1
    return retired


class FeedValidationError(ValueError):
    def __init__(self, message, diagnostics):
        self.diagnostics=diagnostics
        super().__init__(message)


def feed_diagnostics(report):
    """Small JSON-safe summary; no internal DB contents or Decimal write plan."""
    reasons=Counter(row["reason"] for row in report["rejected"])
    return {"parent_records":report["parent_records"],"variation_records":report["variation_records"],
            "concentrates_parsed":report["concentrates_parsed"],
            "concentrates_rejected":report["concentrates_rejected"],
            "orphan_variation_count":report["orphan_variation_count"],
            "orphan_variation_sample":report["orphan_variation_sample"],
            "rejection_counts":dict(reasons),"rejected_sample":report["rejected"][:20]}


def rehearse(db,feed,*,retire_stale=False,allow_isolated_rejections=False):
    # Resolve identities against the same locked snapshot that will be written.
    db.execute("BEGIN IMMEDIATE")
    try:
        report=build_concentrate_report(feed["parents"],feed["variations"],db,include_plan=True)
        diagnostics=feed_diagnostics(report)
        rejected=report["concentrates_rejected"]
        parsed=report["concentrates_parsed"]
        # A small number of product-specific errors may be isolated. A structural
        # failure, broad normalization failure or empty concentrate feed is fatal.
        isolated=allow_isolated_rejections and rejected <= 10 and rejected*100 <= parsed+rejected
        if report["orphan_variation_count"] or not parsed or (rejected and not isolated):
            raise FeedValidationError(
                f"Feed validation failed: {parsed} parsed, {rejected} rejected, "
                f"{report['orphan_variation_count']} orphan variations; no writes. "
                f"Reasons: {diagnostics['rejection_counts']}",diagnostics)
        plan=report.pop("write_plan")
        if not plan:
            raise FeedValidationError("No verified existing matches; no writes",diagnostics)
        result=write_matched_concentrates(db,plan)
        if retire_stale and not rejected:
            result["stale_concentrate_offers_retired"]=retire_stale_concentrate_offers(db,plan)
        else:
            result["stale_concentrate_offers_retired"]=0
        result["retirement_deferred_due_to_rejections"]=bool(retire_stale and rejected)
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {"matched":len(plan),"quarantined_conflicts":report["ambiguous_concentrates"],
            "quarantined_candidates":report["potential_new_flavours"],**diagnostics,**result}
