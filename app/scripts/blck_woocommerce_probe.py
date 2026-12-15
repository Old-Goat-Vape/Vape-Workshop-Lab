"""Compare the new public BLCK catalogue with the existing library, read-only."""
from __future__ import annotations
import argparse
import json
import sqlite3
import sys
from pathlib import Path
import requests
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from scrapers.blck_woocommerce import fetch_collection, build_concentrate_report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--db",required=True)
    p.add_argument("--full",action="store_true",help="Include every rejected product")
    source=p.add_mutually_exclusive_group()
    source.add_argument("--save-feed",type=Path,help="Save public product data locally; refuse overwrite")
    source.add_argument("--load-feed",type=Path,help="Reuse previously saved public product data; no network")
    args=p.parse_args()
    uri=Path(args.db).resolve(strict=True).as_uri()+"?mode=ro"
    if args.load_feed:
        feed=json.loads(args.load_feed.read_text(encoding="utf-8"))
        parents,variations=feed["parents"],feed["variations"]
    else:
        with requests.Session() as session:
            parents=fetch_collection(session)
            variations=fetch_collection(session,variations=True)
        if args.save_feed:
            from datetime import datetime,timezone
            with args.save_feed.open("x",encoding="utf-8") as dest:
                json.dump({"captured_at":datetime.now(timezone.utc).isoformat(),
                           "parents":parents,"variations":variations},dest,ensure_ascii=False)
    with sqlite3.connect(uri,uri=True,timeout=30) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        report=build_concentrate_report(parents,variations,db)
    if not args.full:
        from collections import Counter
        rejected = report.pop("rejected")
        report["rejection_counts"] = dict(Counter(x["reason"] for x in rejected))
        report["rejected_sample"] = rejected[:5]
        conflicts = Counter((tuple(x["structured_brands"]),x["title_suffix"])
                            for x in rejected if x["reason"]=="Manufacturer suffix conflicts with structured brand")
        report["manufacturer_conflict_groups"] = [
            {"structured_brands":list(brands),"title_suffix":suffix,"count":count}
            for (brands,suffix),count in sorted(conflicts.items(),key=lambda item:(-item[1],item[0]))
        ]
        report.pop("potential_new_sample",None)
        report["legacy_alias_match_details"] = report["legacy_alias_match_details"][:5]
        report["ambiguous_sample"] = report["ambiguous_sample"][:3]
        details=report.pop("identity_conflict_details")
        report["identity_conflict_counts"]=dict(Counter(x["reason"] for x in details))
        report["identity_conflict_sample"]=details[:3]
        report["catalogue_resolution_details"]=report["catalogue_resolution_details"][:2]
        report.pop("legacy_brand_examples",None)
        review=report.pop("candidate_review")
        report["candidate_review"]=[
            {"product":f'{x["brand"]} {x["name"]}',"id":x["product_id"],
             "similar":[f'{r["brand"]} {r["name"]} (ref {r["id"]})' for r in x["similar_existing"]]}
            for x in review]
    print(json.dumps(report,indent=2,default=str))
    return 0

if __name__=="__main__":
    raise SystemExit(main())
