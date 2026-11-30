import unittest
from unittest.mock import patch
from bs4 import BeautifulSoup
from tests import test_catalogue_identity as base
from services import catalogue_cleanup_service as service
from db import get_db

class BulkMergeTests(unittest.TestCase):
    setUp = base.CatalogueConsolidationTests.setUp
    tearDown = base.CatalogueConsolidationTests.tearDown
    seed_duplicates = base.CatalogueConsolidationTests.seed_duplicates

    def test_batch_uses_one_snapshot_and_preserves_aliases(self):
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            plans = service.duplicate_plan(db)
            with patch.object(service, 'duplicate_plan', wraps=service.duplicate_plan) as scan:
                result = service.consolidate_groups(db, plans, actor_user_id=1, actor_role='Master')
            self.assertEqual(scan.call_count, 1)
            self.assertEqual(len(result), 1)
            self.assertEqual(db.execute('SELECT merged_into_flavour_id FROM flavours WHERE id=301').fetchone()[0], 302)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM flavours WHERE id IN (301,302,303)').fetchone()[0], 3)

    def test_reimport_retired_name_reuses_kept_reference(self):
        from config.catalogue_identity import find_reference, canonical_item
        from scrapers.vc_flavours_scraper import build_identity_index, upsert_vc_reference_item
        from scripts.sync_tvw_flavour_reference import _identity_index
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            db.execute("UPDATE flavours SET canonical_name='Old fish label' WHERE id=301")
            db.execute("UPDATE flavor_reference SET name='Old fish label' WHERE id=301")
            from models.tvw_admin_repo import execute_flavour_merge_into
            db.commit()
            execute_flavour_merge_into(source_flavour_id=301, target_flavour_id=302, actor_user_id=1, actor_role='Master')
            before = db.execute('SELECT COUNT(*) FROM flavor_reference').fetchone()[0]
            self.assertEqual(find_reference(db, brand='CAP', name='Old fish label'), 302)
            index = build_identity_index(db)
            for _ in range(2):
                result = upsert_vc_reference_item(db, vc_item={'brand':'CAP','name':'Old fish label','description':'Imported update'}, now_ts='2026-11-30', identity_index=index)
                self.assertEqual(result, 'enriched')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM flavor_reference').fetchone()[0], before)
            key = canonical_item('CAP', 'Old fish label')[2]
            self.assertEqual(_identity_index(db, 'flavours')[key], 302)
            self.assertEqual(_identity_index(db, 'flavor_reference')[key], 302)
            self.assertEqual(db.execute('SELECT active FROM flavor_reference WHERE id=301').fetchone()[0], 0)

    def test_stale_preview_rejected_before_writes(self):
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            plans = service.duplicate_plan(db)
            db.execute("UPDATE flavours SET canonical_name='Different V2' WHERE id=303")
            with self.assertRaises(ValueError):
                service.consolidate_groups(db, plans, actor_user_id=1, actor_role='Master')
            self.assertIsNone(db.execute('SELECT merged_into_flavour_id FROM flavours WHERE id=301').fetchone()[0])

    def test_route_checks_role_token_and_confirmation(self):
        self.assertEqual(self.client.get('/admin/flavours/merge-batch').status_code, 403)
        with self.client.session_transaction() as state:
            state['role'] = 'Old Goat'
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            db.execute("UPDATE users SET role='Old Goat' WHERE id=1")
            db.commit()
        response = self.client.get('/admin/flavours/merge-batch')
        self.assertEqual(response.status_code, 200)
        soup = BeautifulSoup(response.data, 'html.parser')
        group = soup.select_one('[name="group"]')['value']
        token = soup.select_one('[name="batch_token"]')['value']
        self.assertEqual(self.client.post('/admin/flavours/merge-batch', data={'group':group,'confirm':'1'}).status_code, 403)
        response = self.client.post('/admin/flavours/merge-batch', data={'group':group,'batch_token':token,'confirm':'1'}, follow_redirects=True)
        self.assertIn(b'Merged 2 duplicate entries in 1 groups', response.data)
