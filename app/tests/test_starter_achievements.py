import unittest
from unittest.mock import patch

from db import get_db
from services import achievement_service as achievements
from services import batch_steeping_service
from tests import test_tvw_api as base
from tests.test_recipe_builder_create import _valid_create_form


class StarterAchievementTests(unittest.TestCase):
    setUp = base.TVWApiTests.setUp
    tearDown = base.TVWApiTests.tearDown

    def quick_mix(self, *, record=False):
        payload = {"recipe_id": 1, "version_id": 1, "mode": "preview"}
        response = self.client.post("/api/mix/quick", json=payload)
        self.assertEqual(response.status_code, 200)
        if record:
            payload.update(mode="mixed", batch_key=response.json["batch_key"])
            response = self.client.post("/api/mix/quick", json=payload)
            self.assertEqual(response.status_code, 200)
        return payload

    def test_completed_batches_and_existing_profile_flow(self):
        self.quick_mix()
        profile = self.client.get("/profile/member1")
        self.assertIn(b"First Mix", profile.data)
        with base.flask_app.app_context():
            self.assertEqual({a["key"] for a in achievements.cabinet(1)["earned"]},
                             {"first-recipe", "out-in-the-open"})
        first_batch = self.quick_mix(record=True)
        self.assertEqual(self.client.post("/api/mix/quick", json=first_batch).status_code, 200)
        with base.flask_app.app_context():
            db = get_db()
            batch_id = db.execute("SELECT id FROM mix_sessions WHERE user_id=1").fetchone()[0]
            batch_steeping_service.add_tasting(batch_id, 1, "Needs a longer steep.", "needs_longer")
            db.execute("INSERT INTO user_stash_items(user_id,flavour_id) VALUES(1,1)")
            db.execute("""INSERT INTO flavor_reference (id,brand,name,category,density,active)
                VALUES (102,'Test','Cream','Flavor',1.02,1)""")
            db.commit()
            self.assertEqual(set(achievements.refresh(1)), {"first-mix", "bench-notes", "stocking-the-shelf"})
        self.quick_mix(record=True)
        self.assertEqual(self.client.post("/recipes/save", data=_valid_create_form(
            recipe_id="1", status="help", visibility="public")).status_code, 302)
        self.assertEqual(self.client.post("/recipes/save", data=_valid_create_form(
            recipe_id="1", status="ready", visibility="public")).status_code, 302)
        with base.flask_app.app_context():
            self.assertEqual(set(achievements.refresh(1)), {"back-for-seconds", "version-two", "second-opinion"})
            self.assertFalse(achievements.refresh(1))

        with self.client.session_transaction() as session:
            session.clear()
            session.update(user_id=2, username="Old Goat", role="Old Goat")
        self.quick_mix(record=True)
        with base.flask_app.app_context():
            self.assertEqual(achievements.refresh(1), ["someone-mixed-your-shit"])
            with patch.dict("os.environ", {"TVW_FOUNDER_USER_ID": "2"}):
                self.assertFalse(achievements.grant(2, 2, "first-recipe"))

    def test_guide_attempts_and_reference_recipes_do_not_qualify(self):
        with base.flask_app.app_context():
            db = get_db()
            db.execute("UPDATE recipes SET library_type='reference' WHERE id=1")
            mix_id = db.execute("""INSERT INTO mix_sessions(user_id,recipe_version_id,mode,completed_at)
                VALUES(1,1,'guided',CURRENT_TIMESTAMP)""").lastrowid
            db.execute("""INSERT INTO mix_session_steps(mix_session_id,step_no,step_type)
                VALUES(?,1,'ingredient')""", (mix_id,))
            db.commit()
            self.assertFalse(achievements.refresh(1))
            db.execute("UPDATE mix_session_steps SET completed_at=CURRENT_TIMESTAMP WHERE mix_session_id=?", (mix_id,))
            db.commit()
            self.assertEqual(achievements.refresh(1), ["first-mix"])
