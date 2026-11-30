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

    def test_active_override_keeps_real_session_snapshot_and_steps(self):
        from services.guided_mix_session_service import create_guided_mix_session, get_guided_session_bundle, complete_guided_step_with_policy
        from models.tvw_admin_repo import execute_flavour_merge_into
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            db.commit()
            sid, _, _ = create_guided_mix_session(user_id=1, recipe_id=1, requested_version_id=1,
                target_ml=30, target_nic_mg_ml=0, nic_base_mg_ml=100, pg_ratio=30, vg_ratio=70, nicotine_carrier='PG')
            before = db.execute('SELECT result_json FROM mix_sessions WHERE id=?',(sid,)).fetchone()[0]
            steps = [tuple(r) for r in db.execute('SELECT * FROM mix_session_steps WHERE mix_session_id=? ORDER BY id',(sid,))]
            with self.assertRaises(ValueError):
                execute_flavour_merge_into(source_flavour_id=301,target_flavour_id=302,actor_user_id=1,actor_role='Master')
            execute_flavour_merge_into(source_flavour_id=301,target_flavour_id=302,actor_user_id=1,actor_role='Master',allow_active_mixes=True)
            self.assertEqual(db.execute('SELECT result_json FROM mix_sessions WHERE id=?',(sid,)).fetchone()[0],before)
            self.assertEqual([tuple(r) for r in db.execute('SELECT * FROM mix_session_steps WHERE mix_session_id=? ORDER BY id',(sid,))],steps)
            bundle = get_guided_session_bundle(session_id=sid, user_id=1)
            self.assertIsNotNone(bundle)
            first = bundle['progress']['current_step_no']
            complete_guided_step_with_policy(session_id=sid, user_id=1, step_no=first)
            self.assertNotEqual(get_guided_session_bundle(session_id=sid,user_id=1)['progress']['current_step_no'], first)
            plans = service.duplicate_plan(db)
            self.assertTrue(any(p['issues'] for p in plans))
            plans = service.duplicate_plan(db, allow_active_mixes=True)
            snapshot = db.execute('SELECT result_json FROM mix_sessions WHERE id=?',(sid,)).fetchone()[0]
            service.consolidate_groups(db, plans, actor_user_id=1, actor_role='Master', allow_active_mixes=True)
            self.assertEqual(db.execute('SELECT result_json FROM mix_sessions WHERE id=?',(sid,)).fetchone()[0],snapshot)
            self.assertTrue(db.execute("SELECT 1 FROM tvw_admin_audit_logs WHERE action='catalogue_active_mix_override'").fetchone())



    def test_legacy_active_mix_cannot_be_forced(self):
        from models.tvw_admin_repo import execute_flavour_merge_into
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            db.execute('UPDATE mix_sessions SET completed_at=NULL WHERE id=1')
            db.commit()
            with self.assertRaisesRegex(ValueError, 'frozen formula'):
                execute_flavour_merge_into(source_flavour_id=301,target_flavour_id=302,actor_user_id=1,actor_role='Master',allow_active_mixes=True)

    def test_cancelled_production_batch_is_not_an_active_merge_blocker(self):
        from models.tvw_admin_repo import execute_flavour_merge_into
        with base.flask_app.app_context():
            db = get_db()
            self.seed_duplicates(db)
            db.execute('UPDATE mix_sessions SET completed_at=NULL WHERE id=1')
            db.execute("INSERT INTO production_jobs(id,name,status) VALUES(1,'Cancelled QA','cancelled')")
            db.execute('INSERT INTO production_job_recipes(id,production_job_id,recipe_id,recipe_version_id,target_bottle_size_ml,target_bottle_count,target_total_ml) VALUES(1,1,1,1,10,1,10)')
            db.execute("INSERT INTO production_job_batches(production_job_id,production_job_recipe_id,guided_mix_session_id,recipe_id,recipe_version_id,target_ml,status) VALUES(1,1,1,1,1,10,'in_progress')")
            db.commit()
            self.assertTrue(service.duplicate_plan(db)[0]['issues'])
            db.execute("UPDATE production_job_batches SET status='cancelled'")
            db.commit()
            self.assertFalse(service.duplicate_plan(db)[0]['issues'])
            before = tuple(db.execute('SELECT * FROM mix_sessions WHERE id=1').fetchone())
            execute_flavour_merge_into(source_flavour_id=301,target_flavour_id=302,actor_user_id=1,actor_role='Master')
            self.assertEqual(tuple(db.execute('SELECT * FROM mix_sessions WHERE id=1').fetchone()),before)
            self.assertEqual(db.execute('SELECT status FROM production_job_batches').fetchone()[0],'cancelled')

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
