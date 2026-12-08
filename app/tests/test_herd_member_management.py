import unittest
from unittest.mock import patch
from db import get_db
from services import achievement_service, member_directory_service, mixer_rank_service
from tests import test_tvw_api as base


class HerdMemberManagementTests(unittest.TestCase):
    setUp = base.TVWApiTests.setUp
    tearDown = base.TVWApiTests.tearDown

    def sign_in(self, uid, username, role):
        with self.client.session_transaction() as sess:
            sess.clear()
            sess.update(user_id=uid, username=username, role=role)

    def test_herd_search_and_privacy(self):
        with base.flask_app.app_context():
            db = get_db()
            db.execute("UPDATE users SET email='private@example.test' WHERE id=1")
            db.execute("INSERT INTO user_profiles(user_id,display_name,bio) VALUES(1,'Display Name','Bio')")
            db.execute("UPDATE users SET is_banned=1 WHERE id=2")
            db.commit()
        response = self.client.get("/herd")
        self.assertEqual(response.status_code,200)
        self.assertIn(b"Display Name",response.data)
        self.assertNotIn(b"private@example.test",response.data)
        self.assertNotIn(b"Old Goat",response.data)
        self.assertNotIn(b"Human Search Engine",response.data)
        self.assertIn(b"View profile",response.data)
        self.assertIn("no-store",response.headers["Cache-Control"])
        self.assertNotIn(b"Display Name",self.client.get("/herd?search=private@example.test").data)
        self.assertIn(b"Display Name",self.client.get("/herd?search=Display").data)
        with self.client.session_transaction() as sess:
            sess.clear()
        self.assertEqual(self.client.get("/herd").status_code,302)

    def test_founder_grant_from_member_page(self):
        with patch.dict("os.environ",{"TVW_FOUNDER_USER_ID":"2"}):
            self.assertEqual(self.client.get("/admin/users").status_code,403)
            self.assertNotIn(b"Appoint to Founding Herd",self.client.get("/profile/Old%20Goat").data)
            self.sign_in(2,"Old Goat","Old Goat")
            listing = self.client.get("/admin/users")
            self.assertEqual(listing.status_code,200)
            self.assertIn(b"Mixer rank / XP",listing.data)
            self.assertIn(b"/profile/member1",listing.data)
            detail = self.client.get("/admin/users/1")
            self.assertEqual(detail.status_code,200)
            self.assertIn(b"Appoint to Founding Herd",detail.data)
            with self.client.session_transaction() as sess:
                token = sess["profile_token"]
            form = dict(action="grant-achievement",achievement_key="founding-herd",profile_token=token)
            self.assertEqual(self.client.post("/profile/member1",data=form).status_code,303)
            with base.flask_app.app_context():
                self.assertEqual(get_db().execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0],0)
            form["confirm_herd"]="1"
            self.assertEqual(self.client.post("/profile/member1",data=dict(form,profile_token="bad")).status_code,403)
            self.assertEqual(self.client.post("/profile/member1",data=form).status_code,303)
            self.assertEqual(self.client.post("/profile/member1",data=form).status_code,303)
            self.assertIn(b"No. 001",self.client.get("/admin/users/1").data)
            self.assertIn(b"No. 001",self.client.get("/herd").data)
            with base.flask_app.app_context():
                self.assertEqual(get_db().execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0],1)
                self.assertEqual(get_db().execute("SELECT role FROM users WHERE id=1").fetchone()[0],"member")
                get_db().execute("UPDATE users SET role='admin' WHERE id=1")
                get_db().commit()
            self.sign_in(1,"member1","admin")
            self.assertNotIn(b"Founder achievement controls",self.client.get("/admin/users/2").data)
            self.client.get("/profile/Old%20Goat")
            with self.client.session_transaction() as sess:
                form["profile_token"]=sess["profile_token"]
            self.assertEqual(self.client.post("/profile/Old%20Goat",data=form).status_code,403)

    def test_forgetful_bastard_is_privately_awarded_by_founder(self):
        key = "forgetful-bastard"
        award_option = b'value="forgetful-bastard"'
        with patch.dict("os.environ", {"TVW_FOUNDER_USER_ID": "2"}):
            self.assertNotIn(b"The Forgetful Bastard", self.client.get("/profile/member1").data)
            with base.flask_app.app_context(), self.assertRaises(PermissionError):
                achievement_service.grant(1, 1, key)

            self.sign_in(2, "Old Goat", "Old Goat")
            self.assertEqual(self.client.post("/admin/users/1/reset-password", data={
                "new_password": "Test-temporary-pass",
                "confirm_password": "Test-temporary-pass",
                "reason": "Security reset",
            }).status_code, 302)
            with base.flask_app.app_context():
                db = get_db()
                self.assertIsNone(db.execute(
                    "SELECT 1 FROM achievement_unlocks WHERE user_id=1 AND achievement_key=?", (key,)
                ).fetchone())
                public_count = member_directory_service.annotate([{"id": 1}])[0]["achievement_count"]
                initial_xp = mixer_rank_service.progress(1)["xp"]

            self.assertIn(award_option, self.client.get("/admin/users/1").data)
            with self.client.session_transaction() as sess:
                token = sess["profile_token"]
            self.assertEqual(self.client.post("/profile/member1", data={
                "action": "grant-achievement", "achievement_key": key, "profile_token": token,
            }).status_code, 303)
            self.assertNotIn(b"The Forgetful Bastard", self.client.get("/profile/member1").data)
            with base.flask_app.app_context():
                self.assertEqual(member_directory_service.annotate([{"id": 1}])[0]["achievement_count"],
                                 public_count)

            self.sign_in(1, "member1", "member")
            self.assertEqual(self.client.post("/change-password", data={
                "current_password": "Test-temporary-pass", "new_password": "Test-replacement-pass",
                "confirm_password": "Test-replacement-pass",
            }).status_code, 302)
            profile = self.client.get("/profile/member1")
            self.assertIn(b"The Forgetful Bastard", profile.data)
            self.assertIn(b"We trusted you with one fucking password.", profile.data)
            self.assertIn(b"Welcome back, you forgetful bastard.", profile.data)
            self.assertNotIn(award_option, profile.data)
            with base.flask_app.app_context():
                self.assertEqual(mixer_rank_service.progress(1)["xp"], initial_xp)
                self.assertFalse(achievement_service.grant(2, 1, key))
