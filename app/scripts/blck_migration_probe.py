"""Read-only production snapshot + two identical BLCK imports into RAM.

No Flask app startup, no production writes. Output contains aggregate counts
and public supplier identifiers only, never recipe content or user data.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from config.catalogue_identity import canonical_item, register_catalogue_functions
from scrapers import blck_scraper

WRITABLE = {"flavor_reference", "blck_product_variants", "blck_variant_price_history",
            "costing_canonical_variants", "audit_logs"}

def snapshot(db):
    protected = {}
    for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
        if name in WRITABLE:
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        rows = sorted(hashlib.sha256(repr(tuple(row)).encode()).hexdigest()
                      for row in db.execute("SELECT * FROM " + quoted))
        protected[name] = (len(rows), hashlib.sha256("".join(rows).encode()).hexdigest())
    flavours = {row["id"]: (row["brand"], row["name"]) for row in
                db.execute("SELECT id,brand,name FROM flavor_reference")}
    identities = {}
    for row in db.execute("SELECT id,brand,name,category FROM flavor_reference"):
        key = canonical_item(row["brand"] or "", row["name"] or "", row["category"] or "Flavor")[2]
        identities.setdefault(key, set()).add(row["id"])
    variants = {row["source_variant_id"]: row["source_product_id"] for row in
                db.execute("SELECT source_variant_id,source_product_id FROM blck_product_variants WHERE source='BLCK'")}
    history = db.execute("SELECT COUNT(*) FROM blck_variant_price_history").fetchone()[0]
    return protected, flavours, identities, variants, history

def compare(before, after):
    bp,bf,bi,bv,bh = before
    ap,af,ai,av,ah = after
    return {
        "flavours_before":len(bf), "flavours_after":len(af),
        "flavour_ids_added":len(af.keys()-bf.keys()),
        "existing_flavour_identity_changes":sum(af.get(k)!=v for k,v in bf.items()),
        "new_duplicate_identity_groups":sum(len(ids)>1 and not ids.issubset(bi.get(key,set()))
                                            for key,ids in ai.items()),
        "variants_before":len(bv), "variants_after":len(av),
        "existing_variant_identity_changes":sum(av.get(k)!=v for k,v in bv.items()),
        "price_history_rows_added":ah-bh,
        "protected_tables_changed":sorted(k for k in bp.keys()|ap.keys() if bp.get(k)!=ap.get(k)),
        "protected_tables_checked":len(bp),
    }

def dry_run(source, *, fetch=None, limit_pages=30):
    # SQLite backup provides a consistent snapshot even on a WAL database.
    # Every scraper write goes exclusively into this in-memory connection.
    sandbox = sqlite3.connect(":memory:")
    sandbox.row_factory = sqlite3.Row
    try:
        source.backup(sandbox)
        register_catalogue_functions(sandbox)
        sandbox.execute("PRAGMA foreign_keys=ON")
        before = snapshot(sandbox)
        baseline_fk = {tuple(r) for r in sandbox.execute("PRAGMA foreign_key_check")}
        cached = {}
        def replay(url, **kwargs):
            if url not in cached:
                cached[url] = (fetch or blck_scraper.requests.get)(url, **kwargs)
            return cached[url]
        first = blck_scraper._scrape_shopify_fixture(sandbox,limit_pages=limit_pages,fetch=replay)
        after = snapshot(sandbox)
        second = None
        repeat = None
        if first["status"] == "success":
            second = blck_scraper._scrape_shopify_fixture(sandbox,limit_pages=limit_pages,fetch=replay)
            repeat = compare(after,snapshot(sandbox))
        diff = compare(before,after)
        new_fk = len({tuple(r) for r in sandbox.execute("PRAGMA foreign_key_check")} - baseline_fk)
        checks = ("existing_flavour_identity_changes","new_duplicate_identity_groups",
                  "existing_variant_identity_changes","protected_tables_changed")
        ok = (first["status"]=="success" and second is not None and second["status"]=="success"
              and not any(diff[k] for k in checks)
              and repeat is not None and not any(repeat[k] for k in checks)
              and repeat["flavour_ids_added"]==0
              and repeat["variants_before"]==repeat["variants_after"]
              and repeat["price_history_rows_added"]==0 and new_fk==0)
        return {"sandbox_checks_passed":bool(ok),"first_import":first,
                "before_after":diff,"repeat_import":second,"repeat_comparison":repeat,
                "new_foreign_key_violations":new_fk,
                "integrity_check":sandbox.execute("PRAGMA quick_check").fetchone()[0],
                "note":"Missing supplier variants are reported, not removed or marked unavailable; manual migration review required."}
    finally:
        sandbox.close()

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True,help="Path to existing SQLite database (read only)")
    args = parser.parse_args()
    uri = Path(args.db).resolve(strict=True).as_uri()+"?mode=ro"
    with sqlite3.connect(uri,uri=True,timeout=30) as source:
        source.execute("PRAGMA query_only=ON")
        report = dry_run(source)
    print(json.dumps(report,indent=2,default=str))
    return 0 if report["sandbox_checks_passed"] and report["integrity_check"]=="ok" else 1

if __name__=="__main__":
    raise SystemExit(main())
