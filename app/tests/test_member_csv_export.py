import csv
import io
import unittest

from db import get_db
from tests import test_recipe_builder_create as base


class MemberCSVExportTests(unittest.TestCase):
    setUp = base.RecipeBuilderCreateTests.setUp
    tearDown = base.RecipeBuilderCreateTests.tearDown
    _login = base.RecipeBuilderCreateTests._login

    def download(self, section):
        response = self.client.get(f"/{section}/export.csv")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "text/csv")
        self.assertIn(f"attachment; filename=tvw-{section}.csv", response.headers["Content-Disposition"])
        self.assertEqual(response.headers["Cache-Control"], "private, no-store")
        text = response.data.decode("utf-8-sig")
        return list(csv.DictReader(io.StringIO(text, newline="")))

    def test_exports_require_login_and_show_empty_headers(self):
        for section in ("recipes", "flavours"):
            self.assertEqual(self.client.get(f"/{section}/export.csv").status_code, 302)
        self._login(1, "member1", "member")
        for section in ("recipes", "flavours"):
            page = self.client.get(f"/{section}")
            self.assertIn(f'/{section}/export.csv'.encode(), page.data)
            self.assertEqual(self.download(section), [])

    def test_recipe_export_keeps_own_versions_ingredients_and_notes_only(self):
        with base.flask_app.app_context():
            db = get_db()
            db.executemany(
                "INSERT INTO recipes(id,name,created_by,visibility,current_version_id) VALUES(?,?,?,?,?)",
                [(10, "Éclair, vanilla", 1, "private", 21), (11, "Other owner's recipe", 2, "public", None),
                 (12, "Empty draft", 1, "private", None)],
            )
            db.executemany(
                "INSERT INTO recipe_versions(id,recipe_id,version_number,notes) VALUES(?,?,?,?)",
                [(20, 10, "1.0", "Original"), (21, 10, "1.1", 'New line\nHas "quotes"'), (22, 11, "1.0", "Other notes")],
            )
            db.executemany("INSERT INTO recipe_items(version_id,ingredient_id,amount_percent) VALUES(?,?,?)",
                           [(20, 101, 2), (21, 101, 3), (21, 102, 1.5)])
            db.execute("INSERT INTO recipe_private_notebooks VALUES (10,1,'My note'),(10,2,'Someone else''s note')")
            db.execute("INSERT INTO recipe_stories(version_id,steep_days) VALUES(21,0)")
            db.execute("INSERT INTO recipe_tags(recipe_id,tag) VALUES(10,'dessert')")
            db.commit()
        self._login(1, "member1", "member")
        data = self.download("recipes")
        self.assertEqual([row["recipe_id"] for row in data], ["10", "10", "10", "12"])
        self.assertEqual([row["version"] for row in data], ["1.0", "1.1", "1.1", ""])
        self.assertEqual([row["is_current"] for row in data], ["0", "1", "1", ""])
        self.assertEqual(data[1]["recipe_name"], "Éclair, vanilla")
        self.assertEqual(data[1]["recipe_notes"], 'New line\nHas "quotes"')
        self.assertEqual(data[1]["private_notes"], "My note")
        self.assertEqual(data[1]["steep_days"], "0")
        self.assertEqual(data[1]["tags_json"], '["dessert"]')
        self.assertEqual((data[2]["ingredient_brand"], data[2]["ingredient_name"], data[2]["ingredient_percent"]),
                         ("Test", "Cream", "1.5"))
        self._login(3, "Old Goat", "Old Goat")
        self.assertEqual(self.download("recipes"), [])

    def test_flavour_export_captures_history_own_reviews_and_reference_attribution(self):
        with base.flask_app.app_context():
            db = get_db()
            db.executemany(
                "INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(?,'Test',?,'Flavor',?)",
                [(31, "Vanilla V2", 101), (32, "Cream", 102)],
            )
            db.execute("INSERT INTO flavour_private_notebooks(user_id,flavour_id,notes) VALUES(1,31,'=My note'),(2,31,'Other user')")
            db.execute("INSERT INTO flavour_notes(flavour_id,author_user_id,note) VALUES(31,1,'My shared note'),(31,2,'Other shared note')")
            db.execute("INSERT INTO flavour_reviews(flavour_id,author_user_id,rating,review,steep_days) VALUES(31,1,4,'My review',0),(32,2,5,'Other review',4)")
            db.execute("INSERT INTO user_stash_items(user_id,flavour_id,quantity_ml) VALUES(1,31,NULL),(1,32,0),(2,31,12)")
            db.execute("INSERT INTO flavour_tasting_tests(id,user_id,flavour_id,kind,percentage,pg_percent) VALUES(41,1,31,'single',2.5,30),(42,2,31,'single',1,50)")
            db.execute("INSERT INTO flavour_tasting_observations(test_id,age_days,strength,impressions) VALUES(41,0,'weak','Early'),(41,7,'balanced','Later'),(42,2,'strong','Other tasting')")
            db.execute("""INSERT INTO expert_flavour_reviews
                (source_key,reviewer,manufacturer,flavour_name,source_url,review_text,flavour_id,match_status,match_brand)
                VALUES('source-1','Sample reviewer','Test','Vanilla V2','https://example.com/review','Reference body',31,'matched','Test')""")
            db.commit()
        self._login(1, "member1", "member")
        rows = self.download("flavours")
        by_type = {}
        for row in rows:
            by_type.setdefault(row["record_type"], []).append(row)
        stash = {row["flavour_id"]: row for row in by_type["stash"]}
        self.assertEqual((stash["31"]["quantity"], stash["31"]["quantity_status"]), ("", "unknown"))
        self.assertEqual((stash["32"]["quantity"], stash["32"]["quantity_status"]), ("0.0", "known"))
        self.assertEqual([row["notes"] for row in by_type["notebook"]], ["'=My note"])
        self.assertEqual([row["notes"] for row in by_type["community_note"]], ["My shared note"])
        review = by_type["personal_review"][0]
        self.assertEqual((review["notes"], review["rating"], review["steep_days"]), ("My review", "4.0", "0"))
        observations = by_type["tasting_observation"]
        self.assertEqual([(r["test_id"], r["test_percent"], r["steep_days"], r["notes"]) for r in observations],
                         [("41", "2.5", "0", "Early"), ("41", "2.5", "7", "Later")])
        self.assertTrue(all(r["recorded_at"] and r["flavour_name"] == "Vanilla V2" for r in observations))
        reference = by_type["reference_review"][0]
        self.assertEqual((reference["reviewer"], reference["source_url"], reference["notes"]),
                         ("Sample reviewer", "https://example.com/review", ""))
        self._login(3, "Old Goat", "Old Goat")
        self.assertEqual(self.download("flavours"), [])
