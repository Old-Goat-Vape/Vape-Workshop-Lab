"""Integration coverage for XP reconciliation and the real Quick Mix route."""
import unittest
from db import get_db
from services import workshop_xp_service as xp, mixer_rank_service as rank
from tests import test_tvw_api as base


class WorkshopXPTests(unittest.TestCase):
    setUp = base.TVWApiTests.setUp
    tearDown = base.TVWApiTests.tearDown

    def test_historical_original_recipe_and_recorded_batches(self):
        with base.flask_app.app_context():
            db = get_db()
            self.assertEqual(xp.reconcile(db), {1:150})
            self.assertEqual(rank.progress(1)["xp"],150)
            self.assertEqual(xp.reconcile(db), {})
        payload = {"recipe_id":1,"version_id":1,"mode":"preview"}
        preview = self.client.post("/api/mix/quick",json=payload)
        self.assertEqual(preview.status_code,200)
        self.assertIsNone(preview.headers.get("X-Workshop-XP"))
        payload.update(mode="mixed",batch_key=preview.json["batch_key"])
        mixed = self.client.post("/api/mix/quick",json=payload)
        self.assertEqual(mixed.status_code,200)
        self.assertEqual(mixed.headers.get("X-Workshop-XP"),"25")
        self.assertIsNone(self.client.post("/api/mix/quick",json=payload).headers.get("X-Workshop-XP"))
        with base.flask_app.app_context():
            self.assertEqual(rank.progress(1)["xp"],175)
            self.assertEqual(xp.reconcile(),{})

    def test_reviews_likes_and_approvals_permanent(self):
        with base.flask_app.app_context():
            db=get_db()
            xp.reconcile(db)
            db.execute("INSERT INTO flavour_reviews(flavour_id,author_user_id,review) VALUES(1,1,'Original notes')")
            db.execute("INSERT INTO flavour_reviews(flavour_id,author_user_id,review) VALUES(1,1,'Duplicate')")
            db.execute("INSERT INTO recipe_likes(recipe_id,user_id) VALUES(1,2)")
            db.execute("INSERT INTO recipe_likes(recipe_id,user_id) VALUES(1,1)")
            db.commit()
            self.assertEqual(xp.reconcile(db),{1:105})
            db.execute("DELETE FROM recipe_likes")
            db.execute("DELETE FROM flavour_reviews")
            db.commit()
            self.assertEqual(xp.reconcile(db),{})
            self.assertEqual(rank.progress(1)["xp"],255)
            db.execute("INSERT INTO recipe_likes(recipe_id,user_id) VALUES(1,2)")
            db.commit()
            self.assertEqual(xp.reconcile(db),{})

    def test_unfinished_guided_mix_and_reference_recipe(self):
        with base.flask_app.app_context():
            db=get_db()
            db.execute("UPDATE recipes SET library_type='reference' WHERE id=1")
            sid=db.execute("INSERT INTO mix_sessions(user_id,recipe_version_id,mode,completed_at) VALUES(1,1,'guided',CURRENT_TIMESTAMP)").lastrowid
            db.execute("INSERT INTO mix_session_steps(mix_session_id,step_no,step_type) VALUES(?,1,'ingredient')",(sid,))
            db.commit()
            self.assertEqual(xp.reconcile(db),{})
            db.execute("UPDATE mix_session_steps SET completed_at=CURRENT_TIMESTAMP WHERE mix_session_id=?",(sid,))
            db.commit()
            self.assertEqual(xp.reconcile(db),{1:25})
            self.assertEqual(rank.progress(1)["xp"],25)
