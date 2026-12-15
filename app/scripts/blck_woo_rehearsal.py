"""Disk-backed, read-only-source WooCommerce concentrate rehearsal."""
import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from config.catalogue_identity import register_catalogue_functions
from scripts.blck_migration_probe import snapshot,compare
from scrapers.blck_scraper import scrape_vc_flavors

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",required=True)
    parser.add_argument("--load-feed",required=True)
    args=parser.parse_args()
    feed=json.loads(Path(args.load_feed).read_text())
    uri=Path(args.db).resolve(strict=True).as_uri()+"?mode=ro"
    with tempfile.TemporaryDirectory(prefix="tvw-woo-rehearsal-") as folder:
        with sqlite3.connect(uri,uri=True,timeout=30) as source, sqlite3.connect(str(Path(folder)/"test.db")) as test:
            source.execute("PRAGMA query_only=ON")
            source.backup(test)
            test.row_factory=sqlite3.Row
            register_catalogue_functions(test)
            test.execute("PRAGMA foreign_keys=ON")
            before=snapshot(test)
            fk_before={tuple(r) for r in test.execute("PRAGMA foreign_key_check")}
            first=scrape_vc_flavors(test,feed=feed)
            if first['status']=='error':
                raise ValueError(first['message'])
            after=snapshot(test)
            second=scrape_vc_flavors(test,feed=feed)
            if second['status']=='error':
                raise ValueError(second['message'])
            repeat=compare(after,snapshot(test))
            diff=compare(before,after)
            integrity=test.execute("PRAGMA quick_check").fetchone()[0]
            new_fk=len({tuple(r) for r in test.execute("PRAGMA foreign_key_check")}-fk_before)
            checks=("flavour_ids_added","existing_flavour_identity_changes","new_duplicate_identity_groups","existing_variant_identity_changes","protected_tables_changed")
            ok=(not any(diff[k] or repeat[k] for k in checks)
                and repeat["price_history_rows_added"]==0
                and repeat["variants_before"]==repeat["variants_after"]
                and not new_fk and integrity=="ok")
            print(json.dumps({"sandbox_checks_passed":bool(ok),"first_import":first,
                "changes":diff,"repeat_import":second,"repeat_changes":repeat,
                "new_foreign_key_violations":new_fk,"integrity_check":integrity,
                "scope":"Live entry point on copy; stale concentrate offers retired, other categories and canonical costing unchanged; not deployment approval."},indent=2))
            return 0 if ok else 1

if __name__=="__main__":
    raise SystemExit(main())
