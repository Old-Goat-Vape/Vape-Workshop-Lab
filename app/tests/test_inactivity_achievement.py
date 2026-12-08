import unittest
from unittest.mock import patch
from db import get_db
from services import achievement_service as svc, mixer_rank_service as ranks
from tests import test_tvw_api as base


class InactivityAchievementTests(unittest.TestCase):
    setUp = base.TVWApiTests.setUp
    tearDown = base.TVWApiTests.tearDown

    def member(self, db, days=31, username="idle-mixer", role="member", status="Active"):
        return db.execute("""INSERT INTO users(username,password_hash,role,status,created_at)
            VALUES(?,'x',?,?,DATETIME('now',?))""",
            (username,role,status,f"-{days} days")).lastrowid

    def test_age_secret_permanence_and_no_xp(self):
        with base.flask_app.app_context():
            db = get_db()
            uid = self.member(db, 29)
            db.commit()
            self.assertNotIn(svc.INACTIVITY_BADGE, svc.refresh(uid))
            self.assertNotIn(svc.INACTIVITY_BADGE, [a["key"] for a in svc.cabinet(uid,own=True)["locked"]])
            db.execute("UPDATE users SET created_at=DATETIME('now','-30 days') WHERE id=?", (uid,))
            db.commit()
            self.assertIn(svc.INACTIVITY_BADGE, svc.refresh(uid))
            self.assertEqual(ranks.progress(uid)["xp"],0)
            self.assertEqual(svc.refresh(uid),[])
            self.assertIn(svc.INACTIVITY_BADGE,[a["key"] for a in svc.cabinet(uid,own=True)["earned"]])
            self.assertNotIn(svc.INACTIVITY_BADGE,[a["key"] for a in svc.cabinet(uid)["earned"]])
            db.execute("INSERT INTO recipe_likes(recipe_id,user_id) VALUES(1,?)",(uid,))
            db.commit()
            self.assertEqual(svc.refresh(uid),[])
            self.assertIn(svc.INACTIVITY_BADGE,[a["key"] for a in svc.cabinet(uid,own=True)["earned"]])
            db.executescript(svc.SCHEMA)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM achievement_unlocks WHERE user_id=? AND achievement_key=?",(uid,svc.INACTIVITY_BADGE)).fetchone()[0],1)

    def test_real_activity_disqualifies(self):
        with base.flask_app.app_context():
            db = get_db()
            statements = [
                "INSERT INTO recipes(name,created_by) VALUES('Private recipe',?)",
                "INSERT INTO mix_sessions(user_id,recipe_version_id,mode) VALUES(?,1,'guided')",
                "INSERT INTO mix_history(user_id) VALUES(?)",
                "INSERT INTO recipe_feedback(recipe_id,author_user_id,body) VALUES(1,?,'Helpful')",
                "INSERT INTO flavour_notes(flavour_id,author_user_id,note) VALUES(1,?,'Note')",
                "INSERT INTO flavour_reviews(flavour_id,author_user_id,review) VALUES(1,?,'Review')",
                "INSERT INTO recipe_likes(recipe_id,user_id) VALUES(1,?)",
                "INSERT INTO recipe_favorites(recipe_id,user_id) VALUES(1,?)",
                "INSERT INTO recipe_ratings(recipe_id,user_id,rating) VALUES(1,?,4)",
                "INSERT INTO user_stash_items(flavour_id,user_id) VALUES(1,?)",
                "INSERT INTO flavour_private_notebooks(flavour_id,user_id,notes) VALUES(1,?,'Note')",
                "INSERT INTO recipe_private_notebooks(recipe_id,user_id,notes) VALUES(1,?,'Note')",
                "INSERT INTO mixer_xp_events(user_id,event_key,xp) VALUES(?,'safety-assessment-v1',50)",
            ]
            for index, sql in enumerate(statements):
                with self.subTest(sql=sql):
                    uid = self.member(db,username=f"active-{index}")
                    db.execute(sql,(uid,))
                    db.commit()
                    self.assertNotIn(svc.INACTIVITY_BADGE,svc.refresh(uid))

    def test_ineligible_and_missing_date(self):
        with base.flask_app.app_context():
            db = get_db()
            ids = [self.member(db,username=n,role=r,status=s) for n,r,s in [
                ("guest","member","Active"),("robot","bot","Active"),
                ("tvw_admin","admin","Active"),("Santa's Little Helper","Old Goat","Active"),
                ("developer","development","Active"),("inactive","member","Inactive")]]
            for name,flag in [("banned","is_banned"),("suspended","is_suspended")]:
                uid=self.member(db,username=name)
                db.execute(f"UPDATE users SET {flag}=1 WHERE id=?",(uid,))
                ids.append(uid)
            uid=self.member(db,username="no-date")
            db.execute("UPDATE users SET created_at=NULL WHERE id=?",(uid,))
            ids.append(uid)
            db.commit()
            for uid in ids:
                self.assertNotIn(svc.INACTIVITY_BADGE,svc.refresh(uid))

    def test_profile_owner_only_and_founder_cannot_grant(self):
        with base.flask_app.app_context():
            db=get_db()
            uid=self.member(db)
            db.commit()
        self.assertNotIn(b"The Fuck-All Goat",self.client.get("/profile/idle-mixer").data)
        with patch.dict("os.environ",{"TVW_FOUNDER_USER_ID":"2"}):
            with base.flask_app.app_context():
                self.assertFalse(svc.grant(2,uid,svc.INACTIVITY_BADGE))
                self.assertEqual(next(d for d in svc.definitions(2) if d["key"]==svc.INACTIVITY_BADGE)["metric"],"inactivity")
            with self.client.session_transaction() as sess:
                sess.clear()
                sess.update(user_id=2,username="Old Goat",role="Old Goat")
            page=self.client.get("/profile/idle-mixer")
            self.assertNotIn(b"The Fuck-All Goat",page.data)
            self.assertNotIn(b'value="fuck-all-goat"',page.data)
            with self.client.session_transaction() as sess:
                sess.clear()
                sess.update(user_id=uid,username="idle-mixer",role="member")
            page=self.client.get("/profile/idle-mixer")
            self.assertEqual(page.status_code,200)
            self.assertIn(b"The Fuck-All Goat",page.data)
            self.assertIn(b"New achievement unlocked",page.data)
            self.assertNotIn(b'value="fuck-all-goat"',page.data)
            self.assertNotIn(b"New achievement unlocked",self.client.get("/profile/idle-mixer").data)
            with self.client.session_transaction() as sess:
                sess.clear()
                sess.update(user_id=2,username="Old Goat",role="Old Goat")
            self.assertNotIn(b"The Fuck-All Goat",self.client.get("/profile/idle-mixer").data)
            with base.flask_app.app_context():
                with self.assertRaises(ValueError):
                    svc.save_pins(uid, [svc.INACTIVITY_BADGE])

    def test_retired_badge_not_awarded(self):
        with patch.dict("os.environ",{"TVW_FOUNDER_USER_ID":"2"}):
            with base.flask_app.app_context():
                db=get_db()
                uid=self.member(db)
                db.commit()
                svc.retire(2,svc.INACTIVITY_BADGE)
                self.assertNotIn(svc.INACTIVITY_BADGE,svc.refresh(uid))
                db.executescript(svc.SCHEMA)
                self.assertNotIn(svc.INACTIVITY_BADGE,svc.refresh(uid))
