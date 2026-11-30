import unittest

from bs4 import BeautifulSoup

from db import get_db
from models import recipes_repo
from tests import test_tvw_api as fixtures


class FlavourRequestTests(unittest.TestCase):
    setUp = fixtures.TVWApiTests.setUp
    tearDown = fixtures.TVWApiTests.tearDown
    member_path = "/flavours/request"
    queue_path = "/admin/flavours/requests"

    def login(self, user_id, username, role):
        with self.client.session_transaction() as session:
            session.clear()
            session.update(user_id=user_id, username=username, role=role)

    def token(self, path, field):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.data, "html.parser").select_one(f'input[name="{field}"]')["value"]

    def submit(self, brand="Test", name="Lingonberry", **fields):
        form = {"brand": brand, "name": name, "request_token": self.token(self.member_path, "request_token")}
        form.update(fields)
        return self.client.post(self.member_path, data=form, follow_redirects=True)

    def review(self, request_id, action, **fields):
        path = f"{self.queue_path}/{request_id}"
        form = {"action": action, "review_token": self.token(path, "review_token")}
        form.update(fields)
        return self.client.post(path, data=form, follow_redirects=True)

    def test_member_requests_notify_admin_and_only_approval_changes_catalogue(self):
        self.assertIn(self.member_path.encode(), self.client.get("/flavours").data)
        self.assertIn(b'value="Lingonberry"', self.client.get(self.member_path + "?name=Lingonberry").data)
        self.assertIn(b"Flavour request sent", self.submit(product_url="https://example.com/lingonberry").data)
        self.assertIn(b"already awaiting review", self.submit(name="lingonberry").data)

        self.assertEqual(self.client.get(self.queue_path).status_code, 403)
        self.assertEqual(self.client.post(self.queue_path + "/1", data={"action": "add"}).status_code, 403)
        self.assertNotIn(b"flavourRequestNotice", self.client.get("/community").data)
        with fixtures.flask_app.app_context():
            self.assertEqual(recipes_repo.search_flavour_reference_for_builder(query="Lingonberry"), [])
            self.assertEqual(recipes_repo.fetch_tvw_flavours(search="Lingonberry")[1], 0)
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM flavour_requests").fetchone()[0], 1)

        self.login(2, "Old Goat", "Old Goat")
        self.assertIn(b"1 flavour request awaiting review", self.client.get("/community").data)
        self.assertIn(b"Lingonberry", self.client.get(self.queue_path).data)
        self.assertEqual(self.client.post(self.queue_path + "/1", data={"action": "add"}).status_code, 403)
        self.assertIn(b"No flavour requests awaiting review", self.review(1, "add").data)
        self.assertNotIn(b"flavourRequestNotice", self.client.get("/community").data)
        self.assertIn(b"Added to catalogue", self.client.get(self.queue_path + "/1").data)

        with fixtures.flask_app.app_context():
            db = get_db()
            library, total = recipes_repo.fetch_tvw_flavours(search="Lingonberry")
            self.assertEqual(total, 1)
            builder = recipes_repo.search_flavour_reference_for_builder(query="Lingonberry")
            self.assertEqual(library[0]["source_flavor_ref_id"], builder[0]["id"])
            self.assertEqual(db.execute("SELECT status, reviewed_by FROM flavour_requests").fetchone()[:], ("added", 2))
            self.assertIsNotNone(db.execute("SELECT id FROM tvw_admin_audit_logs WHERE action='flavour_request_added'").fetchone())

        self.login(1, "member1", "member")
        self.assertIn(b"Added to catalogue", self.client.get(self.member_path).data)

    def test_existing_flavour_can_be_matched_without_copying_it(self):
        self.assertIn(b"Flavour request sent", self.submit(name="Vanilla").data)
        self.login(2, "Old Goat", "Old Goat")
        self.assertIn(b"Choose an existing visible flavour", self.review(1, "match", flavour_id=999).data)
        self.assertIn(b"already in the catalogue", self.review(1, "add").data)
        self.assertIn(b"No flavour requests awaiting review", self.review(1, "match", flavour_id=1).data)
        with fixtures.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT status, flavour_id FROM flavour_requests").fetchone()[:], ("matched", 1))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM flavours").fetchone()[0], 1)

    def test_decline_and_reject_unsafe_product_links(self):
        self.assertEqual(self.client.post(self.member_path, data={"brand": "Test", "name": "x"}).status_code, 403)
        response = self.submit(product_url="javascript:alert(1)")
        self.assertEqual(response.status_code, 400)
        self.assertIn(b"valid HTTP or HTTPS product link", response.data)
        self.assertIn(b"Flavour request sent", self.submit(brand="OXVA", name="Replacement pods").data)
        self.login(2, "Old Goat", "Old Goat")
        self.assertIn(b"Only flavour concentrates", self.review(1, "add").data)
        self.assertIn(b"No flavour requests awaiting review", self.review(1, "decline").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT status FROM flavour_requests").fetchone()[0], "declined")
            self.assertEqual(db.execute("SELECT COUNT(*) FROM flavours").fetchone()[0], 1)

    def test_review_search_ranks_exact_alias_and_reaches_every_result(self):
        self.assertIn(b"Flavour request sent", self.submit(brand="FLV", name="Cream").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            db.executemany(
                "INSERT INTO flavours (brand, canonical_name, category) VALUES ('Test', ?, 'Flavor')",
                [(f"Almond Cream {number:02}",) for number in range(25)],
            )
            db.execute("INSERT INTO flavours (id, brand, canonical_name, category) VALUES (100, 'Flavorah', 'Cream', 'Flavor')")
            db.execute(
                "INSERT INTO flavours (brand, canonical_name, category, is_hidden) VALUES ('Test', 'Hidden Cream', 'Flavor', 1)"
            )
            db.commit()

        self.login(2, "Old Goat", "Old Goat")
        path = self.queue_path + "/1"
        first = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertEqual(first.select_one("#requestMatchSearch")["value"], "Cream")
        self.assertIn("Showing 1–20 of 26 matches", first.get_text(" ", strip=True))
        first_choice = first.select_one('input[name="flavour_id"]')
        self.assertEqual(first_choice["value"], "100")
        self.assertIn("Exact match", first_choice.parent.get_text(" ", strip=True))

        next_link = first.select_one('nav[aria-label="Catalogue search pages"] a')
        second = BeautifulSoup(self.client.get(next_link["href"]).data, "html.parser")
        self.assertIn("Showing 21–26 of 26 matches", second.get_text(" ", strip=True))
        all_choices = first.select('input[name="flavour_id"]') + second.select('input[name="flavour_id"]')
        self.assertEqual(len({choice["value"] for choice in all_choices}), 26)

        narrowed = BeautifulSoup(self.client.get(path, query_string={"search": "Flavorah Cream"}).data, "html.parser")
        self.assertEqual([choice["value"] for choice in narrowed.select('input[name="flavour_id"]')], ["100"])
        empty = self.client.get(path, query_string={"search": "watermelon"})
        self.assertIn(b"No visible catalogue flavours", empty.data)
        self.assertIn(b"No flavour requests awaiting review", self.review(1, "match", flavour_id=100).data)

    def test_approve_reuses_an_existing_silverline_reference_without_a_catalogue_row(self):
        self.assertIn(b"Flavour request sent", self.submit(brand="CAP", name="Cinnamon Sugar (Silverline)").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO flavor_reference(id,brand,name,category,active) VALUES(555,'CAP (SL)','Cinnamon Sugar','Flavor',1)")
            db.commit()
            reference_count = db.execute("SELECT COUNT(*) FROM flavor_reference").fetchone()[0]
            db.execute("UPDATE flavour_requests SET identity_key = 'legacy-silverline-key' WHERE id = 1")
            db.commit()

        duplicate = self.submit(brand="CAP (SL)", name="Cinnamon Sugar")
        self.assertIn(b"already awaiting review", duplicate.data)
        self.login(2, "Old Goat", "Old Goat")
        page = self.client.get(self.queue_path + "/1")
        self.assertIn(b"Ingredient reference #555 already exists", page.data)
        self.assertIn(b"Approve using existing reference", page.data)
        self.assertIn(b"No flavour requests awaiting review", self.review(1, "add").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM flavor_reference").fetchone()[0], reference_count)
            row = db.execute("""SELECT f.brand, f.canonical_name, f.source_flavor_ref_id, r.status
                FROM flavour_requests r JOIN flavours f ON f.id = r.flavour_id""").fetchone()
            self.assertEqual(tuple(row), ("CAP (SL)", "Cinnamon Sugar", 555, "added"))

    def test_reference_identity_exposes_linked_match_and_hidden_row_stays_moderated(self):
        self.assertIn(b"Flavour request sent", self.submit(brand="CAP", name="Cinnamon Sugar (Silverline)").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO flavor_reference(id,brand,name,category,active) VALUES(555,'CAP (SL)','Cinnamon Sugar','Flavor',1)")
            db.execute("""INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id,is_hidden)
                VALUES(556,'CAP (SL)','Legacy Display Label','Flavor',555,1)""")
            db.commit()

        self.login(2, "Old Goat", "Old Goat")
        hidden = BeautifulSoup(self.client.get(self.queue_path + "/1").data, "html.parser")
        self.assertIsNone(hidden.select_one('button[value="add"]'))
        self.assertIsNone(hidden.select_one('input[value="556"]'))
        self.assertIn("needs moderation", hidden.get_text(" ", strip=True))
        self.assertIn("Legacy Display Label", hidden.get_text(" ", strip=True))
        self.assertIn(b"An existing entry blocks approval", self.review(1, "add").data)
        with fixtures.flask_app.app_context():
            db = get_db()
            db.execute("UPDATE flavours SET is_hidden=0 WHERE id=556")
            db.commit()
        visible = BeautifulSoup(self.client.get(self.queue_path + "/1").data, "html.parser")
        exact = visible.select_one('input[name="flavour_id"][value="556"]')
        self.assertIn("Exact match", exact.parent.get_text(" ", strip=True))
        self.assertIsNone(visible.select_one('button[value="add"]'))
        self.assertIn(b"No flavour requests awaiting review", self.review(1, "match", flavour_id=556).data)
