import unittest
from bs4 import BeautifulSoup
from db import get_db
from services import sensory_profile_service as sensory
from services import sensory_suggestion_service as suggestions
from tests import test_tvw_api as fixtures


class SensorySuggestionTests(unittest.TestCase):
    setUp = fixtures.TVWApiTests.setUp
    tearDown = fixtures.TVWApiTests.tearDown
    member_path = "/flavours/sensory-suggestions"
    admin_path = "/admin/sensory-suggestions"

    def login(self, uid, role):
        with self.client.session_transaction() as session:
            session.clear()
            session.update(user_id=uid, username="Old Goat" if uid == 2 else "member1", role=role)

    def token(self, path, field):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.data, "html.parser").select_one(f'input[name="{field}"]')["value"]

    def submit(self, label="Dry reed", **fields):
        form = dict(parent_id="vegetal.dried", label=label, reason="Distinct dry plant note",
                    request_token=self.token(self.member_path, "request_token"))
        form.update(fields)
        return self.client.post(self.member_path, data=form, follow_redirects=True)

    def review(self, action, **fields):
        form = dict(suggestion_id=1, action=action, review_token=self.token(self.admin_path, "review_token"),
                    label="Dry reed", parent_id="vegetal.dried")
        form.update(fields)
        return self.client.post(self.admin_path, data=form, follow_redirects=True)

    def test_member_suggests_admin_approves_and_wheel_persists_term(self):
        self.assertIn(b"Descriptor suggestion sent", self.submit().data)
        self.assertIn(b"already suggested", self.submit("  dry  REED ").data)
        self.assertNotIn(b"Distinct dry plant note", self.client.get("/flavours/1").data)
        self.assertNotIn(b'value="community.1"', self.client.get("/flavours/1").data)
        self.assertEqual(self.client.get(self.admin_path).status_code, 403)
        self.assertEqual(self.client.post(self.admin_path, data={"action":"add"}).status_code, 403)
        self.login(2,"Old Goat")
        self.assertIn(b"1 sensory descriptor suggestion awaiting review", self.client.get(self.admin_path).data)
        self.assertEqual(self.client.post(self.admin_path, data={"action":"add"}).status_code, 403)
        self.assertIn(b"No suggestions yet", self.client.get(self.member_path).data)
        self.assertIn(b"No sensory descriptor suggestions awaiting review", self.review("add",label="Dried reed").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT status,resolved_id FROM sensory_descriptor_suggestions").fetchone()[:], ("added","community.1"))
            self.assertEqual(sensory.descriptor_labels({"descriptor_ids":["community.1"]}),["Dried reed"])
            self.assertIsNotNone(db.execute("SELECT id FROM tvw_admin_audit_logs WHERE action='sensory_descriptor_added'").fetchone())
        self.login(1,"member")
        self.assertIn(b"Added to wheel", self.client.get(self.member_path).data)
        self.assertIn(b'value="community.1"', self.client.get("/flavours/1").data)
        response = self.client.post("/flavours/1/tests", data=dict(kind="single",percentage="2",age_days="0",
            strength="weak",descriptor_ids=["community.1"],tartness="0"))
        self.assertEqual(response.status_code,302)
        self.assertIn(b"Dried reed",self.client.get("/flavours/1").data)

    def test_validation_matching_and_stale_review(self):
        self.assertEqual(self.client.post(self.member_path,data={"label":"x"}).status_code,403)
        self.assertEqual(self.submit("Hay").status_code,400)
        self.assertEqual(self.submit(parent_id="unknown").status_code,400)
        self.assertEqual(self.submit().status_code,200)
        self.login(2,"Old Goat")
        self.assertIn(b"already exists",self.review("add",label="Hay").data)
        self.assertIn(b"Choose an existing descriptor",self.review("match",target_id="unknown").data)
        self.assertIn(b"No sensory descriptor suggestions awaiting review",self.review("match",target_id="vegetal.dried.hay").data)
        with fixtures.flask_app.app_context():
            db=get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM sensory_approved_descriptors").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT status,resolved_id FROM sensory_descriptor_suggestions").fetchone()[:],("matched","vegetal.dried.hay"))
            with self.assertRaises(ValueError):
                suggestions.review(1,2,"Old Goat","add","vegetal.dried","Dry reed","")
