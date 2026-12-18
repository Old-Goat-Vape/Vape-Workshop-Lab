import csv
import io
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup

from db import get_db
from services import member_import_service as imports
from tests import test_recipe_builder_create as base


def vc_export(*rows, delimiter=";"):
    output = io.StringIO(newline="")
    csv.writer(output).writerow(imports.VC_HEADER)
    writer = csv.writer(output, delimiter=delimiter)
    for source_id, name, flavours, total in rows:
        writer.writerow([
            source_id, name, "2026-01-01 10:00:00", flavours, total, "<p>Note</p>", "2 weeks",
            "", "8", "<p>First</p><p>Second</p>", "2", "", "", '["custard","fruity"]',
        ])
    return output.getvalue().encode()


class MemberImportTests(unittest.TestCase):
    setUp = base.RecipeBuilderCreateTests.setUp
    tearDown = base.RecipeBuilderCreateTests.tearDown
    _login = base.RecipeBuilderCreateTests._login

    def upload(self, data, action, token="", **quantities):
        return self.client.post("/imports", data={
            "file": (io.BytesIO(data), "export.csv"), "action": action, "preview_token": token,
            **quantities,
        })

    def token(self, response):
        self.assertEqual(response.status_code, 200)
        return BeautifulSoup(response.data, "html.parser").select_one("[name=preview_token]")["value"]

    def test_mixed_delimiter_recipe_import_is_private_and_repeatable(self):
        data = vc_export(
            (42, 'My "Custard"', "1, Vanilla, Test, 2\n2, Cream, Test, 1", 3),
            (43, "Needs review", "3, Unknown, Test, 2", 2),
        )
        self.assertEqual(self.upload(data, "preview").status_code, 302)
        self._login(1, "member1", "member")
        self.assertEqual(self.upload(data, "apply").status_code, 400)
        preview = self.upload(data, "preview")
        self.assertIn(b"Catalogue match needed for Test", preview.data)
        self.assertEqual(preview.headers["Cache-Control"], "private, no-store")
        with base.flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM recipes").fetchone()[0], 0)
        result = self.upload(data, "apply", self.token(preview))
        self.assertEqual(result.status_code, 302)
        with base.flask_app.app_context():
            db = get_db()
            recipe = db.execute("SELECT * FROM recipes").fetchone()
            self.assertEqual((recipe["name"], recipe["visibility"], recipe["status"], recipe["created_by"]),
                             ('My "Custard"', "private", "WIP", 1))
            version = db.execute("SELECT * FROM recipe_versions WHERE id=?", (recipe["current_version_id"],)).fetchone()
            self.assertEqual((version["notes"], version["total_flavor_percent"], version["default_nic_mg_ml"]), ("Note", 3, 0))
            self.assertEqual([tuple(r) for r in db.execute("SELECT ingredient_id, amount_percent FROM recipe_items ORDER BY id")],
                             [(101, 2), (102, 1)])
            story = db.execute("SELECT description,steep_days,profiles_json FROM recipe_stories").fetchone()
            self.assertEqual(tuple(story), ("First\nSecond", 14, '["Custard", "Fruit"]'))
        self.assertIn(b"Already imported", self.upload(data, "preview").data)
        self._login(2, "member2", "member")
        private_detail = self.client.get(f"/recipes/{recipe['slug']}", follow_redirects=True)
        self.assertIn(b"This recipe is unavailable.", private_detail.data)
        self.assertNotIn(b"First\nSecond", private_detail.data)
        self.assertIn(b"1 ready to import", self.upload(data, "preview").data)

    def test_comma_delimited_recipes_support_comma_in_flavour_name(self):
        data = vc_export((42, "Recipe", "1, Vanilla, Dark, Test, 2", 2), delimiter=",")
        kind, rows = imports.read_export(data)
        self.assertEqual(kind, "recipes")
        self.assertEqual(rows[0]["ingredients"], [("Test", "Vanilla, Dark", 2)])
        _, rows = imports.read_export(vc_export((42, "Recipe", "1, Vanilla, Test, 2", 5)))
        self.assertIn("disagree", rows[0]["issue"])

    def test_member_stash_conflicts_tampering_and_lab_holdings(self):
        with base.flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(1,'Test','Vanilla','Flavor',101)")
            db.execute("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(2,'Test','Cream','Flavor',102)")
            db.execute("INSERT INTO user_stash_items(user_id,flavour_id,quantity_ml,is_favorite) VALUES(1,1,9,1)")
            db.commit()
        data = b"brand,flavour,quantity_ml\nTest,Vanilla,2\nTest,Cream,4.5\nTest,Unknown,1\n"
        self._login(1, "member1", "member")
        response = self.upload(data, "preview")
        self.assertIn(b"Saved quantity kept", response.data)
        self.assertEqual(self.upload(data.replace(b"4.5", b"5"), "apply", self.token(response)).status_code, 409)
        token = self.token(self.upload(data, "preview"))
        self.assertEqual(self.upload(data, "apply", token).status_code, 302)
        with base.flask_app.app_context():
            db = get_db()
            self.assertEqual([tuple(r) for r in db.execute("SELECT flavour_id,quantity_ml,is_favorite FROM user_stash_items ORDER BY id")],
                             [(1, 9, 1), (2, 4.5, 0)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM library_items").fetchone()[0], 0)
        self._login(3, "Old Goat", "Old Goat")
        response = self.upload(data, "preview")
        self.assertIn(b"shared Lab holdings", response.data)
        self.assertEqual(self.upload(data, "apply", self.token(response)).status_code, 302)
        with base.flask_app.app_context():
            stock = get_db().execute("SELECT reference_id,current_stock FROM library_items ORDER BY reference_id")
            self.assertEqual([tuple(row) for row in stock], [(101, 2), (102, 4.5)])

    def test_sd_stash_imports_unknown_and_measured_quantities(self):
        self._login(1, "member1", "member")
        with base.flask_app.app_context():
            db = get_db()
            db.executemany(
                "INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(?,'Test',?,'Flavor',?)",
                [(1, "Vanilla", 101), (2, "Cream", 102), (3, "Fruit", None), (4, "Chocolate", None)],
            )
            db.commit()
        data = (
            b'Manufacturer,Flavor,"On Hand (ml)",Cost/Bottle,Cost/ml,Location\n'
            b'Test,Vanilla,,12,3,Box\nTest,Cream,7.5,,,\nTest,Fruit,,,,\n'
            b'Test,Chocolate,,,,\n,Brandless,,,,\nTest,Unknown,,,,\n'
        )
        preview = self.upload(data, "preview")
        self.assertIn("1 ready to import · 3 will import with unknown quantities · 2 to skip", preview.text)
        self.assertIn("Manufacturer and flavour name needed", preview.text)
        self.assertIn("Catalogue match needed", preview.text)
        token = self.token(preview)
        invalid = self.upload(data, "apply", token, quantity_0="3.25", quantity_2="-1")
        self.assertEqual(invalid.status_code, 400)
        fields = BeautifulSoup(invalid.data, "html.parser")
        self.assertEqual(fields.select_one('[name="quantity_0"]')["value"], "3.25")
        self.assertEqual(fields.select_one('[name="quantity_2"]')["aria-invalid"], "true")
        with base.flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM user_stash_items").fetchone()[0], 0)
        result = self.upload(data, "apply", token, quantity_0="3.25", quantity_1="99", quantity_2="0", quantity_4="5")
        self.assertEqual(result.status_code, 302)
        with base.flask_app.app_context():
            rows = get_db().execute("SELECT flavour_id,quantity_ml FROM user_stash_items ORDER BY flavour_id")
            self.assertEqual([tuple(row) for row in rows], [(1, 3.25), (2, 7.5), (3, 0), (4, None)])
        self.assertIn('placeholder="Unknown"', self.client.get("/stash").text)
        favorite = self.client.patch("/api/stash", json={"flavour_id": 4, "is_favorite": True})
        self.assertEqual(favorite.status_code, 200)
        with base.flask_app.app_context():
            self.assertIsNone(get_db().execute("SELECT quantity_ml FROM user_stash_items WHERE flavour_id=4").fetchone()[0])
        repeat = self.upload(data, "preview")
        self.assertIn("0 ready to import · 6 to skip", repeat.text)

    def test_sd_stash_imports_unknown_amount_into_linked_lab_without_counting_it_as_stock(self):
        from models import inventory_repo
        from services.what_can_i_make_service import fetch_stash_reference_qty_ml

        self._login(3, "Old Goat", "Old Goat")
        with base.flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(1,'Test','Vanilla','Flavor',101)")
            db.commit()
        data = b'Manufacturer,Flavor,"On Hand (ml)",Cost/Bottle,Cost/ml,Location\nTest,Vanilla,,,,\n'
        token = self.token(self.upload(data, "preview"))
        result = self.upload(data, "apply", token)
        self.assertEqual(result.status_code, 302)
        page = self.client.get("/stash").text
        self.assertIn("Imported 1 stash items. Quantity unknown for 1.", page)
        self.assertIn('placeholder="Unknown"', page)
        with base.flask_app.app_context():
            db = get_db()
            inventory_repo.mark_empty_if_below(reference_id=101)
            row = db.execute("SELECT current_stock,status FROM library_items WHERE reference_id=101").fetchone()
            self.assertEqual(tuple(row), (0, "Quantity unknown"))
            self.assertEqual(fetch_stash_reference_qty_ml(user_id=3, role="Old Goat", username="Old Goat")[0], {})
            db.commit()
        save = self.client.patch("/api/stash", json={"flavour_id": 1, "quantity_ml": 8})
        self.assertEqual(save.status_code, 200)
        self.assertNotIn('placeholder="Unknown"', self.client.get("/stash").text)
        with base.flask_app.app_context():
            row = get_db().execute("SELECT current_stock,status FROM library_items WHERE reference_id=101").fetchone()
            self.assertEqual(tuple(row), (8, "In Use"))

    def test_unmatched_stash_rows_queue_once_and_admin_match_enables_reimport(self):
        from services import flavour_request_service

        self._login(1, "member1", "member")
        data = (
            b'brand,flavour,quantity_ml\n'
            b'Test,Alternate Vanilla,3.5\nTest,Alternate Vanilla,3.5\n,No Brand,4\n'
        )
        preview = self.upload(data, "preview")
        self.assertIn(b"Confirm to send 1 unmatched flavour to admins", preview.data)
        self.assertIn(b"Send flavour requests", preview.data)
        with base.flask_app.app_context():
            self.assertEqual(flavour_request_service.pending_count(), 0)
        result = self.upload(data, "apply", self.token(preview))
        self.assertEqual(result.status_code, 302)
        repeat = self.upload(data, "preview")
        self.assertNotIn(b"Send flavour requests", repeat.data)
        with base.flask_app.app_context():
            db = get_db()
            requests = flavour_request_service.pending_requests(1, 10)
            self.assertEqual(len(requests), 1)
            self.assertEqual((requests[0]["brand"], requests[0]["name"], requests[0]["username"]),
                             ("Test", "Alternate Vanilla", "member1"))
            db.execute("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(1,'Test','Vanilla','Flavor',101)")
            db.commit()
            flavour_request_service.review(requests[0]["id"], 3, "Old Goat", "match", 1)
        single = b'brand,flavour,quantity_ml\nTest,Alternate Vanilla,3.5\n'
        self.assertEqual(self.upload(single, "apply", self.token(self.upload(single, "preview"))).status_code, 302)
        with base.flask_app.app_context():
            row = get_db().execute("SELECT flavour_id,quantity_ml FROM user_stash_items").fetchone()
            self.assertEqual(tuple(row), (1, 3.5))
        self.assertIn(b"Saved quantity kept", self.upload(single, "preview").data)

    def test_recipe_import_deduplicates_unmatched_ingredients_across_formulas(self):
        self._login(1, "member1", "member")
        data = vc_export(
            (42, "First recipe", "1, Unknown, Test, 2", 2),
            (43, "Second recipe", "1, Unknown, Test, 3", 3),
        )
        preview = self.upload(data, "preview")
        self.assertIn(b"Confirm to send 1 unmatched flavour to admins", preview.data)
        self.assertEqual(self.upload(data, "apply", self.token(preview)).status_code, 302)
        with base.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recipes").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM flavour_requests WHERE status='pending'").fetchone()[0], 1)

    def test_stale_preview_does_not_overwrite_stash(self):
        self._login(1, "member1", "member")
        with base.flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(1,'Test','Vanilla','Flavor',101)")
            db.commit()
        data = b"brand,flavour,quantity_ml\nTest,Vanilla,2\n"
        token = self.token(self.upload(data, "preview"))
        with base.flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO user_stash_items(user_id,flavour_id,quantity_ml) VALUES(1,1,9)")
            db.commit()
        self.assertEqual(self.upload(data, "apply", token).status_code, 409)
        with base.flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT quantity_ml FROM user_stash_items").fetchone()[0], 9)


class NativeRoundTripTests(unittest.TestCase):
    setUp=MemberImportTests.setUp
    tearDown=MemberImportTests.tearDown
    _login=MemberImportTests._login
    upload=MemberImportTests.upload
    token=MemberImportTests.token
    def test_export_restore_versions_and_repeat(self):
        self._login(1,"member1","member")
        with base.flask_app.app_context():
            db=get_db()
            db.execute("INSERT INTO recipes(id,name,created_by,visibility,current_version_id) VALUES(10,'Round trip',1,'public',21)")
            db.executemany("""INSERT INTO recipe_versions(id,recipe_id,version_number,notes,target_vg_pg_ratio,total_flavor_percent,default_batch_ml,default_nic_mg_ml,default_nic_base_mg_ml,default_nicotine_carrier)
                VALUES(?,10,?,?,?,?,?,?,?,?)""",[
                (20,"1.0","=original","70/30",2,30,3,100,"PG"),
                (21,"1.1","Second\\nline","60/40",4,60,6,100,"VG")])
            db.executemany("INSERT INTO recipe_items(version_id,ingredient_id,amount_percent) VALUES(?,?,?)",[(20,101,2),(21,101,3),(21,102,1)])
            db.execute("INSERT INTO recipe_private_notebooks VALUES(10,1,'My private note')")
            db.execute("INSERT INTO recipe_stories(version_id,steep_days,short_description,description,profiles_json) VALUES(21,0,'Short','Long','[\"Cream\"]')")
            db.execute("INSERT INTO recipe_tags(recipe_id,tag) VALUES(10,'dessert')")
            db.commit()
        data=self.client.get("/recipes/export.csv").data
        self.assertIn(b"Already imported",self.upload(data,"preview").data)
        self._login(2,"member2","member")
        preview=self.upload(data,"preview")
        self.assertIn(b"1 ready to import",preview.data)
        self.assertEqual(self.upload(data,"apply",self.token(preview)).status_code,302)
        with base.flask_app.app_context():
            db=get_db()
            recipe=db.execute("SELECT * FROM recipes WHERE created_by=2").fetchone()
            self.assertEqual(recipe["visibility"],"private")
            versions=db.execute("SELECT * FROM recipe_versions WHERE recipe_id=? ORDER BY id",(recipe["id"],)).fetchall()
            self.assertEqual([v["version_number"] for v in versions],["1.0","1.1"])
            self.assertEqual(recipe["current_version_id"],versions[1]["id"])
            self.assertEqual(versions[0]["notes"],"=original")
            self.assertEqual((versions[1]["target_vg_pg_ratio"],versions[1]["default_batch_ml"],versions[1]["default_nic_mg_ml"],versions[1]["default_nic_base_mg_ml"],versions[1]["default_nicotine_carrier"]),("60/40",60,6,100,"VG"))
            self.assertEqual([tuple(r) for r in db.execute("SELECT ingredient_id,amount_percent FROM recipe_items WHERE version_id=? ORDER BY id",(versions[1]["id"],))],[(101,3),(102,1)])
            self.assertEqual(db.execute("SELECT notes FROM recipe_private_notebooks WHERE recipe_id=? AND user_id=2",(recipe["id"],)).fetchone()[0],"My private note")
            self.assertEqual(db.execute("SELECT tag FROM recipe_tags WHERE recipe_id=?",(recipe["id"],)).fetchone()[0],"dessert")
        self.assertIn(b"Already imported",self.upload(data,"preview").data)

    def test_large_native_export_can_preview_and_restore(self):
        # Create an actual TVW export with over 2,000 ingredient records and
        # more than 4 MiB, reproducing both previous import ceilings.
        self._login(1, "member1", "member")
        count = 300
        notes = "Synthetic long recipe notebook. " * 75
        with base.flask_app.app_context():
            db = get_db()
            db.executemany("INSERT INTO flavor_reference(id,brand,name,category,density,active) VALUES(?,'Test',?,'Flavor',1.036,1)",
                           [(i, f"Extra {i}") for i in range(103, 109)])
            db.executemany("INSERT INTO recipes(id,name,created_by,visibility,current_version_id) VALUES(?,?,1,'private',?)",
                           [(i, f"Synthetic recipe {i}", i) for i in range(1, count+1)])
            db.executemany("""INSERT INTO recipe_versions(id,recipe_id,version_number,notes,target_vg_pg_ratio,total_flavor_percent,default_batch_ml,default_nic_mg_ml,default_nic_base_mg_ml,default_nicotine_carrier)
                VALUES(?,?,'1.0',?,'70/30',8,60,3,100,'PG')""", [(i, i, notes) for i in range(1, count+1)])
            db.executemany("INSERT INTO recipe_items(version_id,ingredient_id,amount_percent) VALUES(?,?,1)",
                           [(i, flavour) for i in range(1, count+1) for flavour in range(101, 109)])
            db.commit()
        data = self.client.get("/recipes/export.csv").data
        self.assertGreater(len(data), 5 * 1024 * 1024)
        self.assertGreater(len(list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))), imports.MAX_ROWS)
        original = self.upload(data, "preview")
        self.assertEqual(original.status_code, 200)
        self.assertIn(f"0 ready to import · {count} to skip", original.text)
        self._login(2, "member2", "member")
        preview = self.upload(data, "preview")
        self.assertIn(f"{count} ready to import", preview.text)
        self.assertEqual(self.upload(data, "apply", self.token(preview)).status_code, 302)
        with base.flask_app.app_context():
            db = get_db()
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recipes WHERE created_by=2 AND visibility='private'").fetchone()[0], count)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recipe_items i JOIN recipe_versions v ON v.id=i.version_id JOIN recipes r ON r.id=v.recipe_id WHERE r.created_by=2").fetchone()[0], count * 8)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM recipe_versions v JOIN recipes r ON r.id=v.recipe_id WHERE r.created_by=2 AND v.notes=? AND v.target_vg_pg_ratio='70/30'", (notes,)).fetchone()[0], count)

    def test_native_row_limit_counts_only_nonempty_records(self):
        from services.member_csv_export_service import RECIPE_COLUMNS
        out = io.StringIO(newline="")
        writer = csv.DictWriter(out, fieldnames=RECIPE_COLUMNS)
        writer.writeheader()
        writer.writerow({"recipe_id": "1", "recipe_name": "Empty draft"})
        out.write("\r\n\r\n")
        with patch.object(imports, "MAX_NATIVE_ROWS", 1):
            self.assertEqual(len(imports.read_export(out.getvalue().encode())[1]), 1)
            writer.writerow({"recipe_id": "2", "recipe_name": "Another draft"})
            with self.assertRaisesRegex(ValueError, "recipe boundaries"):
                imports.read_export(out.getvalue().encode())

    def test_oversized_upload_reports_413_without_importing(self):
        self._login(1, "member1", "member")
        self.assertIn(b"Maximum CSV file size: 32 MiB", self.client.get("/imports").data)
        with patch.object(imports, "MAX_BYTES", 1024 * 1024):
            data = b"x" * (imports.MAX_BYTES + 1)
            response = self.client.post("/imports", data={"file": (io.BytesIO(data), "large.csv"), "action": "preview"}, headers={"X-TVW-Import-Preview": "1"})
            self.assertEqual(response.status_code, 413)
            self.assertEqual(response.headers["X-TVW-Import-Preview"], "1")
            self.assertIn(b"CSV upload too large", response.data)
            self.assertIn(b"1 MiB", response.data)
        with patch.object(imports, "MAX_REQUEST_BYTES", 1024):
            response = self.client.post("/imports", data={"file": (io.BytesIO(b"x" * 2048), "large.csv"), "action": "preview"}, headers={"X-TVW-Import-Preview": "1"})
            self.assertEqual(response.status_code, 413)
            self.assertIn(b"CSV upload too large", response.data)
        with patch.dict(base.flask_app.config, {"MAX_CONTENT_LENGTH": 1024}):
            response = self.client.post("/imports", data={"file": (io.BytesIO(b"x" * 2048), "large.csv"), "action": "preview"}, headers={"X-TVW-Import-Preview": "1"})
            self.assertEqual(response.status_code, 413)
            self.assertIn("server's request size or form limit", BeautifulSoup(response.data, "html.parser").get_text())
        with base.flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM recipes").fetchone()[0], 0)


class ELRStashTests(unittest.TestCase):
    setUp=MemberImportTests.setUp
    tearDown=MemberImportTests.tearDown
    _login=MemberImportTests._login
    upload=MemberImportTests.upload
    token=MemberImportTests.token

    @staticmethod
    def export(rows, delimiter=";"):
        # Reduced synthetic fixture reproduces the supplied ELR file shape,
        # including CR-CR-LF and embedded line endings, without private notes.
        output=io.StringIO(newline="")
        writer=csv.writer(output,delimiter=delimiter,lineterminator="\r\r\n",quoting=csv.QUOTE_ALL)
        writer.writerow(["Flavor","Single_Percentage","Rate","Cost","Volume","Used in recipes","Note"])
        for name,volume,note in rows:
            writer.writerow([name,"","","",volume,"X",note])
        return output.getvalue().encode("utf-8")

    def test_parse_actual_elr_shape(self):
        for delimiter in (";",","):
            data=self.export([
                ("7 Leaves Ultimate (7 Foglie) (FA)","0.00",""),
                ("Sample (TPA)","","Multi-line; note\r\r\nSecond line"),
                ("Django\u00e2\u0080\u0099s Example (Flavor Jungle)","2.5",""),
                ("No manufacturer","0",""),
                ("Vanilla (CAP (SL))","3",""),
                ("Invalid (FA)","-1",""),
            ],delimiter)
            kind,rows=imports.read_export(data)
            self.assertEqual(kind,"stash")
            self.assertEqual(len(rows),6)
            self.assertEqual(rows[0]["identity"],("FA","7 Leaves Ultimate (7 Foglie)"))
            self.assertEqual(rows[0]["quantity"],0)
            self.assertNotIn("quantity",rows[1])
            self.assertEqual(rows[1]["key"],imports.canonical_item("TFA","Sample")[2])
            self.assertEqual(rows[2]["identity"],("Flavor Jungle","Django\u2019s Example"))
            self.assertEqual(rows[2]["quantity"],2.5)
            self.assertIn("Manufacturer suffix",rows[3]["issue"])
            self.assertEqual(rows[4]["identity"],("CAP (SL)","Vanilla"))
            self.assertIn("issue",rows[5])

    def test_import_preview_preserves_existing_and_unknown(self):
        self._login(1,"member1","member")
        with base.flask_app.app_context():
            db=get_db()
            db.executemany("INSERT INTO flavours(id,brand,canonical_name,category,source_flavor_ref_id) VALUES(?,?,?,?,?)",[
                (1,"Test","Vanilla","Flavor",101),(2,"Test","Cream","Flavor",102),
                (3,"TFA","Example","Flavor",None),(4,"FA","Other","Flavor",None)])
            db.execute("INSERT INTO user_stash_items(user_id,flavour_id,quantity_ml) VALUES(1,1,9)")
            db.commit()
        data=self.export([("Vanilla (Test)","0",""),("Cream (Test)","",""),
                          ("Example (TPA)","0.00",""),("Other (FA)","2.5",""),("No suffix","0","")])
        preview=self.upload(data,"preview")
        self.assertIn(b"2 ready to import",preview.data)
        self.assertIn(b"1 will import with unknown quantities",preview.data)
        self.assertIn(b"Saved quantity kept",preview.data)
        self.assertIn(b"notes are not imported",preview.data)
        self.assertEqual(self.upload(data,"apply",self.token(preview)).status_code,302)
        with base.flask_app.app_context():
            self.assertEqual([tuple(row) for row in get_db().execute("SELECT flavour_id,quantity_ml FROM user_stash_items ORDER BY flavour_id")],[(1,9),(2,None),(3,0),(4,2.5)])
        self.assertIn(b"0 ready to import",self.upload(data,"preview").data)

    def test_blank_physical_lines_do_not_consume_record_limit(self):
        from unittest.mock import patch
        data=self.export([("One (FA)","0",""),("Two (FA)","0",""),("Three (FA)","0","")])
        with patch.object(imports,"MAX_ROWS",3):
            self.assertEqual(len(imports.read_export(data)[1]),3)
