import unittest
from tests import test_tvw_api as fixtures


class SensoryPreviewTests(unittest.TestCase):
    setUp = fixtures.TVWApiTests.setUp
    tearDown = fixtures.TVWApiTests.tearDown

    def test_member_preview_is_read_only_and_not_cached(self):
        path = "/sensory-lab/preview"
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertIn(b"IMPORTED REFERENCE", response.data)
        self.assertIn(b"sessionStorage", response.data)
        self.assertNotIn(b"localStorage", response.data)
        self.assertEqual(self.client.post(path).status_code, 405)
        with self.client.session_transaction() as session:
            token = session["sensory_preview_token"]
        self.assertIn(token.encode(), self.client.get(path).data)
        with self.client.session_transaction() as session:
            session.clear()
        self.assertIn(self.client.get(path).status_code, (302, 303, 401, 403))
        with self.client.session_transaction() as session:
            session.clear()
            session.update(user_id=2, username="Old Goat", role="Old Goat")
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(token.encode(), response.data)

    def test_flavour_detail_links_to_exact_preview(self):
        response = self.client.get("/flavours/1")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="sensory-lab-entry"', response.data)
        self.assertIn(b'/sensory-lab/preview?flavour_id=1', response.data)
        self.assertLess(response.data.index(b'id="sensory-lab-entry"'),
                        response.data.index(b'id="my-notebook"'))
        preview = self.client.get("/sensory-lab/preview?flavour_id=1")
        self.assertEqual(preview.status_code, 200)
        self.assertIn(b'"id": "catalogue-1"', preview.data)
        self.assertIn(b'Vanilla', preview.data)
        self.assertIn(b'href="/flavours/1"', preview.data)
        self.assertEqual(self.client.get("/sensory-lab/preview?flavour_id=99999999").status_code, 404)
        self.assertEqual(self.client.get("/sensory-lab/preview?flavour_id=invalid").status_code, 404)
