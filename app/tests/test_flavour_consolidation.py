import io
import unittest

from bs4 import BeautifulSoup

from db import get_db
from services.recipe_cost_calculator_service import resolve_ingredients_for_costing
from tests import test_recipe_builder_create as base


class FlavourConsolidationTests(unittest.TestCase):
    setUp = base.RecipeBuilderCreateTests.setUp
    tearDown = base.RecipeBuilderCreateTests.tearDown
    _login = base.RecipeBuilderCreateTests._login
    path = "/admin/flavours/merge/1/2"

    def seed(self):
        with base.flask_app.app_context():
            db = get_db()
            db.execute("UPDATE flavor_reference SET price_per_ml=2.5,source='Vendor A' WHERE id=101")
            db.executemany("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(?, 'Test', ?, 'Flavor', ?)",
                           [(1, "Vannila", 101), (2, "Vanilla", 102)])
            db.execute("INSERT INTO recipes(id,name,created_by,current_version_id) VALUES(201,'Custard',1,202)")
            db.execute("INSERT INTO recipe_versions(id,recipe_id,version_number) VALUES(202,201,'1')")
            db.execute("INSERT INTO recipe_items(version_id,ingredient_id,amount_percent) VALUES(202,101,3),(202,102,2)")
            db.execute("INSERT INTO user_stash_items(id,user_id,flavour_id,quantity_ml,is_favorite,last_used_at) VALUES "
                       "(11,1,1,3,1,'2026-11-02'),(12,1,2,7,0,'2026-11-03'),(13,2,1,NULL,0,NULL),(14,2,2,NULL,0,NULL)")
            db.execute("INSERT INTO stash_transactions(stash_item_id,tx_type,delta_ml) VALUES(11,'added',3),(12,'added',7)")
            db.execute("INSERT INTO library_items(reference_id,current_stock,cost_per_unit,notes) VALUES(101,8,3,'First lot'),(102,5,4,'Second lot')")
            db.execute("INSERT INTO flavour_private_notebooks(user_id,flavour_id,notes) VALUES(1,1,'First private note'),(1,2,'Second private note')")
            db.execute("INSERT INTO flavour_notes(flavour_id,author_user_id,note) VALUES(1,1,'Community note')")
            db.execute("INSERT INTO flavour_reviews(flavour_id,author_user_id,rating,review) VALUES(1,1,4,'Personal review')")
            db.execute("INSERT INTO flavour_tasting_tests(id,user_id,flavour_id,kind,percentage) VALUES(41,1,1,'single',2.5)")
            db.execute("INSERT INTO flavour_tasting_observations(test_id,age_days,strength,impressions) VALUES(41,0,'weak','Early'),(41,7,'balanced','Later')")
            db.execute("INSERT INTO flavour_purchase_purposes(user_id,flavour_id,notes) VALUES(1,1,'Purchase reminder')")
            db.execute("""INSERT INTO expert_flavour_reviews
                (source_key,reviewer,manufacturer,flavour_name,source_url,review_text,flavour_id,match_status,match_brand)
                VALUES('source-1','Reviewer','Test','Vannila','https://example.com/review','Review body',1,'matched','Test')""")
            db.execute("INSERT INTO flavour_requests(brand,name,identity_key,status,flavour_id) VALUES('Test','Alternate Vanilla','legacy','matched',1)")
            db.execute("INSERT INTO recipe_cost_ingredient_overrides(recipe_id,version_id,ingredient_id,catalogue_reference_id) VALUES(201,202,101,101)")
            db.commit()
        self._login(3, "Old Goat", "Old Goat")

    def confirm(self, keep_id=None):
        preview = self.client.get(self.path)
        self.assertEqual(preview.status_code, 200)
        page = BeautifulSoup(preview.data, "html.parser")
        self.assertIn("Tasting tests", page.get_text())
        token = page.select_one('input[name="merge_token"]')["value"]
        choices = page.select('input[name="keep_flavour_id"]')
        self.assertEqual([choice["value"] for choice in choices], ["1", "2"])
        default = next(choice["value"] for choice in choices if choice.has_attr("checked"))
        self.assertEqual(default, "2")
        return self.client.post(self.path, data={
            "action": "execute_merge", "confirm_merge": "1", "merge_token": token,
            "keep_flavour_id": default if keep_id is None else keep_id,
        }, follow_redirects=True)

    def test_merge_unifies_records_under_target_and_keeps_history(self):
        self.seed()
        picker = self.client.get("/admin/flavours/merge/pick?source=1&search=Vanilla")
        self.assertIn(self.path.encode(), picker.data)
        self.assertEqual(self.client.post(self.path, data={"action": "execute_merge", "confirm_merge": "1"}).status_code, 403)
        response = self.confirm()
        self.assertIn(b"Linked records are now under the kept flavour", response.data)
        self.assertEqual(self.client.get("/flavours/1").headers["Location"], "/flavours/2?return_to=")
        flavour = self.client.get("/flavours/2")
        self.assertIn(b"Supplier records from merged entries", flavour.data)
        self.assertIn(b"Vendor A", flavour.data)
        self.assertIn(b"/flavours/2", self.client.get("/flavours?search=Vannila").data)
        with base.flask_app.app_context():
            db = get_db()
            item = db.execute("SELECT ingredient_id, amount_percent FROM recipe_items WHERE version_id=202").fetchone()
            self.assertEqual(tuple(item), (102, 5))
            self.assertEqual([tuple(row) for row in db.execute("SELECT flavour_id,quantity_ml,is_favorite FROM user_stash_items ORDER BY user_id")],
                             [(2, 10, 1), (2, None, 0)])
            self.assertEqual([row[0] for row in db.execute("SELECT stash_item_id FROM stash_transactions ORDER BY id")], [12, 12])
            stock = db.execute("SELECT reference_id,current_stock,cost_per_unit,notes FROM library_items ORDER BY id")
            self.assertEqual([tuple(row) for row in stock], [(102, 8, 3, "First lot"), (102, 5, 4, "Second lot")])
            for table in ("flavour_notes", "flavour_reviews", "expert_flavour_reviews", "flavour_tasting_tests",
                          "flavour_purchase_purposes", "flavour_requests", "flavour_private_notebooks"):
                self.assertEqual([row[0] for row in db.execute(f"SELECT flavour_id FROM {table} WHERE flavour_id IN (1,2)")], [2])
            notes = db.execute("SELECT notes FROM flavour_private_notebooks").fetchone()[0]
            self.assertIn("First private note", notes)
            self.assertIn("Second private note", notes)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM flavour_tasting_observations WHERE test_id=41").fetchone()[0], 2)
            self.assertEqual(tuple(db.execute("SELECT active,price_per_ml,source FROM flavor_reference WHERE id=101").fetchone()),
                             (0, 2.5, "Vendor A"))
            costs = resolve_ingredients_for_costing(recipe_id=201, version_id=202, raw_ingredients=[
                {"ingredient_id": 102, "brand": "Test", "name": "Vanilla"},
            ])
            self.assertEqual((costs[0]["resolved_catalogue_id"], costs[0]["price_per_ml"]), (101, 2.5))

        self._login(1, "member1", "member")
        self.assertNotIn(b"Vendor A", self.client.get("/flavours/2").data)
        preview = self.client.post("/imports", data={
            "action": "preview", "file": (io.BytesIO(b"brand,flavour,quantity_ml\nTest,Vannila,99\n"), "stash.csv"),
        })
        self.assertIn(b"Saved quantity kept", preview.data)

    def test_merge_returns_to_filtered_cleanup_list(self):
        self.seed()
        cleanup = "/admin/flavours/cleanup"
        original = self.client.get(cleanup, query_string={"search": "Vannila", "manufacturer": "Test", "view": "active"})
        pick_url = BeautifulSoup(original.data, "html.parser").find("a", string="Find a match")["href"]
        picker = self.client.get(pick_url + "&search=Vanilla")
        compare_url = BeautifulSoup(picker.data, "html.parser").select_one('a[href^="/admin/flavours/merge/1/2"]')["href"]
        token = BeautifulSoup(self.client.get(compare_url).data, "html.parser").select_one('input[name="merge_token"]')["value"]
        result = self.client.post(compare_url, data={
            "action": "execute_merge", "confirm_merge": "1", "merge_token": token,
        })
        self.assertEqual(result.headers["Location"], cleanup + "?search=Vannila&manufacturer=Test&view=active&page=1")
        last_page = self.client.get(cleanup, query_string={"page": 2, "view": "active"})
        self.assertEqual(last_page.status_code, 302)
        self.assertIn("page=1", last_page.headers["Location"])

    def test_can_keep_either_entry_without_swapping_comparison(self):
        self.seed()
        self.assertEqual(self.confirm(keep_id="999").status_code, 400)
        response = self.confirm(keep_id="1")
        self.assertIn(b"Linked records are now under the kept flavour", response.data)
        with base.flask_app.app_context():
            db = get_db()
            aliases = db.execute("SELECT id,merged_into_flavour_id FROM flavours ORDER BY id")
            self.assertEqual([tuple(row) for row in aliases], [(1, None), (2, 1)])
            recipe_item = db.execute("SELECT ingredient_id,amount_percent FROM recipe_items WHERE version_id=202").fetchone()
            self.assertEqual(tuple(recipe_item), (101, 5))

    def test_conflicting_cost_overrides_stop_merge(self):
        self.seed()
        with base.flask_app.app_context():
            db = get_db()
            db.execute("""INSERT INTO recipe_cost_ingredient_overrides
                (recipe_id,version_id,ingredient_id,catalogue_reference_id) VALUES(201,202,102,102)""")
            db.commit()
        self.assertIn(b"conflicting costing overrides", self.confirm().data)
        with base.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recipe_items WHERE version_id=202").fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM flavour_private_notebooks").fetchone()[0], 2)
            self.assertIsNone(db.execute("SELECT merged_into_flavour_id FROM flavours WHERE id=1").fetchone()[0])
