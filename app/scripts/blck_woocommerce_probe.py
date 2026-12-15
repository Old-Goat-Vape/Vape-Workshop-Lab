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
    args=p.parse_args()
    uri=Path(args.db).resolve(strict=True).as_uri()+"?mode=ro"
    with requests.Session() as session:
        parents=fetch_collection(session)
        variations=fetch_collection(session,variations=True)
    with sqlite3.connect(uri,uri=True,timeout=30) as db:
        db.row_factory=sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        report=build_concentrate_report(parents,variations,db)
    if not args.full:
        from collections import Counter
        rejected = report.pop("rejected")
        report["rejection_counts"] = dict(Counter(x["reason"] for x in rejected))
        report["rejected_sample"] = rejected[:5]
        report["potential_new_sample"] = report["potential_new_sample"][:8]
        report["ambiguous_sample"] = report["ambiguous_sample"][:5]
    print(json.dumps(report,indent=2,default=str))
    return 0

if __name__=="__main__":
    raise SystemExit(main())
