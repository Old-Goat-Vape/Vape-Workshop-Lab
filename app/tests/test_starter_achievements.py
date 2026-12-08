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


class WorkshopMilestoneTests(unittest.TestCase):
    setUp = base.TVWApiTests.setUp
    tearDown = base.TVWApiTests.tearDown

    def sign_in(self, user_id):
        username = {1: "member1", 2: "Old Goat"}.get(user_id, f"peer-{user_id}")
        with self.client.session_transaction() as session:
            session.clear()
            session.update(user_id=user_id, username=username, role="member")

    def seed_peers(self, db):
        db.executemany("INSERT INTO users(id,username,password_hash,role) VALUES(?,?,'x','member')",
                       [(uid, f"peer-{uid}") for uid in range(3, 7)])
        db.commit()

    def earned(self, user_id):
        achievements.refresh(user_id)
        return {a["key"] for a in achievements.cabinet(user_id, own=True)["earned"]}

    def test_mix_recipe_and_review_milestones_use_distinct_records(self):
        with base.flask_app.app_context():
            db = get_db()
            self.seed_peers(db)
            for rid in range(2, 11):
                db.execute("""INSERT INTO recipes(id,name,created_by,visibility,library_type)
                    VALUES(?, 'Original', 1, 'private', 'personal')""", (rid,))
                db.execute("INSERT INTO recipe_versions(id,recipe_id,version_number) VALUES(?,?,'1')", (rid, rid))
            db.executemany("""INSERT INTO mix_sessions(user_id,recipe_version_id,mode,completed_at)
                VALUES(1,?,'guided',CURRENT_TIMESTAMP)""", [(i,) for i in range(1, 10)] + [(1,)])
            db.executemany("""INSERT INTO mix_sessions(user_id,recipe_version_id,mode,completed_at)
                VALUES(?,1,'guided',CURRENT_TIMESTAMP)""", [(2,), (2,), (3,), (4,), (5,)])
            db.executemany("INSERT INTO flavours(id,canonical_name) VALUES(?,?)",
                           [(i, f"Biscuit {i}" if i <= 4 else f"Flavour {i}") for i in range(2, 11)])
            db.executemany("""INSERT INTO flavour_reviews(flavour_id,author_user_id,review)
                VALUES(?,1,'Tasting notes')""", [(i,) for i in range(1, 10)] + [(1,)])
            db.execute("UPDATE flavour_reviews SET is_hidden=1 WHERE flavour_id=4")
            db.commit()
            initial = self.earned(1)
            self.assertTrue({"the-recipe-goblin", "it-tastes-like-what"} <= initial)
            self.assertTrue({"i-can-stop-at-ten", "that-shit-has-legs", "the-flavour-gobshite",
                             "the-biscuit-incident"}.isdisjoint(initial))
            self.assertIn("fuck-it-ill-mix-yours", self.earned(2))
            db.execute("""INSERT INTO mix_sessions(user_id,recipe_version_id,mode,completed_at)
                VALUES(1,10,'guided',CURRENT_TIMESTAMP),(6,1,'guided',CURRENT_TIMESTAMP)""")
            db.execute("INSERT INTO flavour_reviews(flavour_id,author_user_id,review) VALUES(10,1,'Tasting notes')")
            db.execute("UPDATE flavour_reviews SET is_hidden=0 WHERE flavour_id=4")
            db.commit()
            self.assertTrue({"i-can-stop-at-ten", "that-shit-has-legs", "the-flavour-gobshite",
                             "the-biscuit-incident"} <= self.earned(1))

    def test_tasting_transitions_versions_and_flavour_gap(self):
        with base.flask_app.app_context():
            db = get_db()
            db.executemany("INSERT INTO recipe_versions(id,recipe_id,version_number) VALUES(?,1,?)",
                           [(2, '2'), (3, '3')])
            db.executemany("INSERT INTO recipe_items(version_id,ingredient_id,amount_percent) VALUES(?,101,5)",
                           [(2,), (3,)])
            db.executemany("""INSERT INTO mix_sessions(id,user_id,recipe_version_id,mode,completed_at)
                VALUES(?,1,?,'guided',?)""", [
                    (1, 1, "2026-01-01 00:00:00"), (2, 2, "2026-03-01 00:00:00"),
                    (3, 3, "2026-04-02 00:00:00"),
                ])
            db.executemany("INSERT INTO batch_steeping(session_id) VALUES(?)", [(1,), (2,), (3,)])
            db.executemany("""INSERT INTO batch_tastings(session_id,tasted_at,age_days,readiness,notes)
                VALUES(?,?,?,?,'Tasting notes')""", [
                    (1, "2026-01-02", 1, "needs_longer"),
                    (1, "2026-01-02", 1, "about_right"),
                    (2, "2026-03-02", 1, "about_right"),
                    (3, "2026-04-03", 1, "about_right"),
                ])
            db.commit()
            initial = self.earned(1)
            self.assertIn("fuck-around-and-find-out", initial)
            self.assertTrue({"the-stash-archaeologist", "it-grew-on-me", "schrodingers-custard",
                             "the-long-fucking-wait"}.isdisjoint(initial))
            db.executemany("""INSERT INTO batch_tastings(session_id,tasted_at,age_days,readiness,notes)
                VALUES(1,?,?,?,'Tasting notes')""", [
                    ("2026-01-15", 14, "needs_longer"), ("2026-02-01", 31, "about_right"),
                ])
            db.execute("""INSERT INTO mix_sessions(user_id,recipe_version_id,mode,completed_at)
                VALUES(1,3,'guided','2026-08-01 00:00:00')""")
            db.commit()
            self.assertTrue({"the-stash-archaeologist", "it-grew-on-me", "schrodingers-custard",
                             "the-long-fucking-wait"} <= self.earned(1))

    def test_helpful_reply_requires_recipe_owner_and_distinct_helped_members(self):
        with base.flask_app.app_context():
            db = get_db()
            self.seed_peers(db)
            db.executemany("""INSERT INTO recipes(id,name,created_by,visibility,status)
                VALUES(?, 'Help request', ?, 'public', ?)""",
                [(uid, uid, "WIP" if uid == 3 else "HELP") for uid in range(3, 6)])
            db.execute("UPDATE recipes SET status='HELP' WHERE id=1")
            db.commit()
        self.sign_in(2)
        early = self.client.post("/api/recipes/3/feedback", json={"body": "Before the request"})
        self.assertEqual(early.status_code, 201)
        with base.flask_app.app_context():
            db = get_db()
            db.execute("UPDATE recipes SET status='HELP' WHERE id=3")
            db.commit()
        for rid in range(3, 6):
            path = f"/api/recipes/{rid}/feedback"
            reply = self.client.post(path, json={"body": "A suggestion for your mix"})
            self.assertEqual(reply.status_code, 201)
            url = f"{path}/{reply.json['feedback_id']}/helpful"
            self.assertEqual(self.client.post(url, json={"helpful": True}).status_code, 403)
            self.sign_in(rid)
            rows = self.client.get(path).json["items"]
            self.assertTrue(rows[0]["can_mark_helpful"])
            if rid == 3:
                self.assertFalse(rows[1]["can_mark_helpful"])
                self.assertEqual(self.client.post(
                    f"{path}/{early.json['feedback_id']}/helpful", json={"helpful": True},
                ).status_code, 403)
                with base.flask_app.app_context():
                    db = get_db()
                    db.execute("UPDATE recipes SET status='READY' WHERE id=3")
                    db.commit()
            self.assertEqual(self.client.post(url, json={"helpful": True}).status_code, 200)
            self.assertEqual(self.client.post(url, json={"helpful": True}).status_code, 200)
            self.assertEqual(self.client.post(url, json={"helpful": False}).status_code, 200)
            self.assertFalse(self.client.get(path).json["items"][0]["marked_helpful"])
            self.assertEqual(self.client.post(url, json={"helpful": True}).status_code, 200)
            self.assertTrue(self.client.get(path).json["items"][0]["marked_helpful"])
            with base.flask_app.app_context():
                self.assertIn("i-owe-you-a-beer", self.earned(rid))
                if rid < 5:
                    self.assertNotIn("saved-my-batch", self.earned(2))
            self.sign_in(2)
        for uid in (2, 3, 4):
            self.sign_in(uid)
            self.assertEqual(self.client.post("/api/recipes/1/feedback",
                                             json={"body": f"Reply from {uid}"}).status_code, 201)
        with base.flask_app.app_context():
            self.assertIn("saved-my-batch", self.earned(2))
            self.assertIn("a-second-opinion-was-a-mistake", self.earned(1))
            self.assertNotIn("schrodingers-custard",
                             {a["key"] for a in achievements.cabinet(1, own=True)["locked"]})
