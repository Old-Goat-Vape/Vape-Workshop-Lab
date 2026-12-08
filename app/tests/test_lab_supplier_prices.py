"""Supplier document reconciliation, review, costing and shopping."""
from dataclasses import replace
from decimal import Decimal
from io import BytesIO
import unittest
from unittest.mock import patch

from bs4 import BeautifulSoup
from reportlab.pdfgen import canvas

from db import get_db
from services import job_retail_pricing, production_job_service, supplier_prices
from services.recipe_cost_calculator_service import resolve_ingredients_for_costing
from services.supplier_quote_parser import parse_blck_pdf, parse_blck_text, parse_flavour_mill_email
from tests import test_tvw_api as fixtures

flask_app = fixtures.flask_app


EMAIL = """CAP Cucumber (flavor) - 30ml : R95.00
CAP Blueberry Extra Concentrate SL (flavor) - 30ml x2 : R190.00
Chubby PET Bottle Black Transparent 30ml - 50 : R425.00
Total: R710.00"""

B2B = """Tax Invoice
Invoice No. #BB001
Order Date 07-10-2026
Cucumber Concentrate (CAP) - Per ml     x 40      R 3,00      R 120,00
Vegetable Glycerine (VG) - 5 Litre     x 1      R 300,00      R 300,00
AuNic Freebase Nicotine (PG) - 1 Litre / 100mg    x 1    R 100,00    R 100,00
Subtotal     R 520,00
Shipping     R 30,00
Vat          R 78,00
Total Incl. Vat   R 628,00
Blck Flavour
"""

B2C = """Tax Invoice
Invoice No. #002
Order Date 07-10-2026
Shipping: SHIPPING WITH B2B ORDER #BB001
Cucumber Concentrate (CAP) - 10ml    x 3     R 38,00      R 114,00
Subtotal     R 114,00
Shipping     R 0,00
Vat          R 14,87
Total Incl. Vat   R 114,00
Blck Flavour
"""


class SupplierPriceTests(unittest.TestCase):
    def setUp(self):
        from tests.late_blueprint import register_lab_blueprints_for_tests

        fixtures.flask_app.config["TVW_ENABLE_LAB_MODULES"] = True
        register_lab_blueprints_for_tests(
            fixtures.flask_app,
            library=True,
            recipes=True,
            mix=True,
            production_jobs=True,
            supplier_prices=True,
            master_admin=True,
        )
        fixtures.TVWApiTests.setUp(self)

    tearDown = fixtures.TVWApiTests.tearDown

    def _review(self, doc, fields):
        with flask_app.app_context():
            doc_id = supplier_prices.save_document(doc, 2)
            saved, lines = supplier_prices.document_detail(doc_id)
            form_fields = {
                f"review_{line['id']}": "1" for line in lines if line["role"] or line["name"] == "Cucumber"
            }
            for line in lines:
                if line["name"] == "Cucumber":
                    form_fields[f"reference_{line['id']}"] = "101"
            supplier_prices.save_review(saved, lines, {**form_fields, **fields})
            return doc_id

    def test_parser_reconciles_amounts_and_preserves_identities(self):
        b2b, b2c = parse_blck_text(B2B), parse_blck_text(B2C)
        self.assertEqual(b2b.vat_factor, Decimal("1.15"))
        self.assertEqual(b2b.lines[0].name, "Cucumber")
        self.assertEqual(b2b.lines[2].pack_size, Decimal(1000))
        self.assertEqual(b2c.vat_mode, "included")
        self.assertEqual(b2c.linked_reference, "BB001")
        quote = parse_flavour_mill_email(EMAIL, dated="2026-10-12")
        self.assertEqual(quote.total, Decimal(710))
        self.assertEqual((quote.lines[1].quantity, quote.lines[1].pack_size), (2, Decimal(30)))
        self.assertEqual(quote.lines[1].name, "Blueberry Extra SL")
        self.assertEqual((quote.lines[2].quantity, quote.lines[2].unit), (50, "each"))
        with self.assertRaisesRegex(ValueError, "add up"):
            parse_flavour_mill_email(EMAIL.replace("R710", "R711"), dated="2026-10-12")

    def test_pdf_reader_runs_on_pdf_bytes(self):
        stream = BytesIO()
        pdf = canvas.Canvas(stream)
        for index, line in enumerate(B2C.splitlines()):
            pdf.drawString(36, 800 - 16 * index, line)
        pdf.save()
        self.assertEqual(parse_blck_pdf(stream.getvalue()).reference, "002")

    def test_review_and_shopping_use_pack_quantities_and_one_fee(self):
        self._review(parse_blck_text(B2B), {"delivery": "30", "for_shopping": "1"})
        self._review(parse_blck_text(B2C), {"for_shopping": "1"})
        quote = parse_flavour_mill_email(EMAIL, dated="2026-10-12")
        doc_id = self._review(quote, {"vat_mode": "included", "delivery": "0", "for_shopping": "1"})
        with flask_app.app_context():
            self.assertEqual(supplier_prices.save_document(quote, 2), doc_id)
            needs = [
                supplier_prices.shopping_need(key=101, label="Cucumber", quantity=20, row_id=1),
                supplier_prices.shopping_need(key="vg", label="VG", quantity=500, row_id=2),
            ]
            plan = supplier_prices.shopping_plan(needs, supplier_prices.offers_by_item(shopping=True))
            self.assertEqual(plan["best"]["total"], 44400)
            self.assertEqual(plan["best"]["fees"], [("BLCK B2B", 3000)])
            self.assertEqual(plan["single"]["total"], 44400)
            self.assertEqual(plan["best"]["lines"][1]["extra"], 4500)
            plan = supplier_prices.shopping_plan(needs[:1], supplier_prices.offers_by_item(shopping=True))
            self.assertEqual(plan["best"]["total"], 9500)
            self.assertEqual(plan["best"]["lines"][0]["extra"], 10)

    def test_identical_invoice_lines_do_not_merge_distinct_invoice_numbers(self):
        invoice = parse_blck_text(B2B)
        second = replace(invoice, reference="BB999")
        with flask_app.app_context():
            first_id = supplier_prices.save_document(invoice, 2)
            self.assertEqual(supplier_prices.save_document(invoice, 2), first_id)
            self.assertNotEqual(supplier_prices.save_document(second, 2), first_id)

    def test_shopping_uses_exact_pack_boundary_and_shows_confirmed_delivery(self):
        b2b = parse_blck_text(B2B)
        self._review(b2b, {"delivery": "40", "for_shopping": "1"})
        quote = parse_flavour_mill_email(EMAIL, dated="2026-10-12")
        self._review(quote, {"vat_mode": "included", "for_shopping": "1"})
        with flask_app.app_context():
            needs = [
                supplier_prices.shopping_need(key=101, label="Cucumber", quantity=30.000000000000004, row_id=1),
                supplier_prices.shopping_need(key=999, label="Unsupported item", quantity=10, row_id=2),
            ]
            plan = supplier_prices.shopping_plan(needs, supplier_prices.offers_by_item(shopping=True))
            self.assertEqual(plan["best"]["total"], 9500)
            self.assertTrue(plan["best"]["provisional"])
            self.assertEqual(plan["best"]["lines"][0]["count"], 1)
            self.assertEqual(plan["confirmed"]["total"], 14350)
            self.assertEqual(len(plan["confirmed"]["missing"]), 1)

    def test_costs_use_reviewed_rate_and_keep_manual_override(self):
        quote = parse_flavour_mill_email(EMAIL, dated="2026-10-12")
        self._review(quote, {"vat_mode": "included"})
        with flask_app.app_context():
            row = {"ingredient_id": 101, "brand": "CAP", "name": "Cucumber", "amount_percent": 6}
            offers = supplier_prices.offers_by_item()
            kwargs = dict(recipe_id=1, version_id=1, raw_ingredients=[row], catalogue_rows=[], supplier_offers=offers)
            result = resolve_ingredients_for_costing(**kwargs, overrides={})[0]
            self.assertAlmostEqual(result["price_per_ml"], 95 / 30)
            self.assertEqual(result["supplier_price"]["supplier"], "The Flavour Mill")
            self.assertEqual(supplier_prices.offers_by_item(shopping=True), {})
            result = resolve_ingredients_for_costing(**kwargs, overrides={101: {"manual_price_per_ml": 1.25}})[0]
            self.assertEqual(result["price_per_ml"], 1.25)
            self.assertTrue(result["manual_price_active"])

    def test_upload_review_and_access(self):
        with self.client.session_transaction() as state:
            state.update(user_id=1, role="member", username="member1")
        self.assertEqual(self.client.get("/lab/supplier-prices").status_code, 403)
        with self.client.session_transaction() as state:
            state.clear()
            state.update(user_id=2, role="Old Goat", username="Old Goat")
        page = self.client.get("/lab/supplier-prices")
        self.assertEqual(page.status_code, 200)
        token = BeautifulSoup(page.data, "html.parser").select_one('input[name="token"]')["value"]
        fields = {"format": "email", "email": EMAIL, "dated": "2026-10-12"}
        self.assertEqual(self.client.post("/lab/supplier-prices", data=fields).status_code, 403)
        uploaded = self.client.post("/lab/supplier-prices", data={**fields, "token": token})
        self.assertEqual(uploaded.status_code, 302)
        review = self.client.get(uploaded.location)
        self.assertIn(b"R710.00", review.data)
        self.assertIn(b"Save reviewed prices", review.data)
        with flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM lab_supplier_offers").fetchone()[0], 3)

    def test_review_reuses_confirmed_match_and_returns_to_source_job(self):
        invoice = parse_blck_text(B2B)
        self._review(invoice, {})
        with flask_app.app_context():
            job_id = production_job_service.create_job(name="Test run", created_by_user_id=2)
            doc_id = supplier_prices.save_document(replace(invoice, reference="BB002"), 2)
            doc, lines = supplier_prices.document_detail(doc_id)
            supplier_prices.suggest_matches(doc, lines)
            self.assertEqual(lines[0]["suggestion"], (101, "Test Vanilla"))
            self.assertFalse(lines[0]["reviewed"])

        with self.client.session_transaction() as state:
            state.update(user_id=2, role="Old Goat", username="Old Goat")
        listing = self.client.get(f"/lab/supplier-prices?job_id={job_id}")
        self.assertIn(f"/lab/supplier-prices/{doc_id}?job_id={job_id}".encode(), listing.data)
        path = f"/lab/supplier-prices/{doc_id}?job_id={job_id}"
        page = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertIsNotNone(page.select_one('[data-exact-match="101"]'))
        token = page.select_one('input[name="token"]')["value"]
        saved = self.client.post(path, data={"token": token})
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(saved.location, f"/lab/production-jobs/{job_id}?tab=ingredients#compare-suppliers")

    def test_job_bottles_and_nicotine_match_quote_and_scraper_separately(self):
        from services import job_supplier_prices

        invoice = parse_blck_text(B2B.replace(
            "Subtotal     R 520,00",
            "Chubby Gorilla Bottles (Black) - 30ml    x 20    R 5,00    R 100,00\nSubtotal     R 620,00",
        ).replace("R 78,00", "R 93,00").replace("R 628,00", "R 743,00"))
        self._review(invoice, {"delivery": "30", "for_shopping": "1"})
        with flask_app.app_context():
            db = get_db()
            db.executemany(
                """INSERT INTO blck_product_variants
                   (source_product_id, source_variant_id, product_title, variant_title, pack_volume_ml,
                    nicotine_strength_mg_ml, carrier, nicotine_type, pack_price, last_scraped)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '2026-10-12')""",
                [
                    ("10", "10", "Chubby Gorilla Bottles", "30ml / Pack of 10", 30, None, None, None, 70),
                    ("11", "11", "AuNic Freebase Nicotine", "250 ml", 250, 100, "PG", "freebase", 150),
                    ("12", "12", "Test Nicotine Salt", "250 ml", 250, 100, "VG", "salt", 1),
                ],
            )
            db.commit()
            recipes = [{
                "target_bottle_size_ml": 30, "target_bottle_count": 20, "completed_bottles": 5,
                "mix_nicotine_carrier": "PG", "mix_nic_base_mg_ml": 100, "mix_target_nic_mg_ml": 3,
            }]
            inventory = [{
                "id": 1, "ingredient_type": "nicotine", "ingredient_id": None,
                "display_name": "Nicotine (PG)", "still_to_buy_ml": 100,
            }]
            needs, selection = job_supplier_prices.buying_needs(inventory, recipes, None)
            self.assertEqual(selection["spec"], ("PG", Decimal(100)))
            self.assertIsNone(needs[0]["key"])
            needs, _ = job_supplier_prices.buying_needs(inventory, recipes, "freebase")
            plan = supplier_prices.shopping_plan(needs, supplier_prices.offers_by_item(shopping=True))
            self.assertEqual(plan["best"]["missing"], [])
            self.assertEqual(plan["best"]["total"], 23125)
            self.assertEqual(plan["best"]["lines"][1]["need"]["unit"], "each")
            self.assertEqual(plan["best"]["lines"][1]["count"], 15)
            catalogue = job_supplier_prices.catalogue_prices(needs)
            self.assertEqual([item["total"] for item in catalogue], [15000, 14000])

            needs, _ = job_supplier_prices.buying_needs(inventory, recipes, "salt")
            plan = supplier_prices.shopping_plan(needs, supplier_prices.offers_by_item(shopping=True))
            self.assertEqual(len(plan["best"]["missing"]), 1)
            self.assertEqual(len(job_supplier_prices.catalogue_prices(needs)), 1)

            job_id = production_job_service.create_job(name="Bottle and nicotine test", created_by_user_id=2)
            production_job_service.add_recipe_to_job(
                job_id=job_id, recipe_id=1, recipe_version_id=1, target_bottle_size_ml=30,
                target_bottle_count=20, mix_target_nic_mg_ml=3, mix_pg_ratio=30, mix_vg_ratio=70,
                mix_nic_base_mg_ml=100, mix_nicotine_carrier="PG",
            )

        with self.client.session_transaction() as state:
            state.update(user_id=2, role="Old Goat", username="Old Goat")
        view = self.client.get(f"/lab/production-jobs/{job_id}?tab=ingredients&nicotine_kind=freebase")
        self.assertEqual(view.status_code, 200)
        page = BeautifulSoup(view.data, "html.parser")
        self.assertEqual(page.select_one("#job-nicotine-kind option[selected]")["value"], "freebase")
        self.assertIn("BLCK catalogue prices for bottles and nicotine", page.get_text())
        self.assertIn("30 ml bottles", page.get_text())
        self.assertIn("Freebase nicotine · 100 mg/ml · PG", page.get_text())
        self.assertIn(f"/lab/production-jobs/{job_id}?tab=costs&nicotine_kind=freebase", [
            link["href"] for link in page.select("a[href]")
        ])

    def test_mixed_nicotine_keeps_each_catalogue_specification(self):
        from services import job_supplier_prices

        recipes = [
            {
                "target_bottle_size_ml": 30, "target_bottle_count": 2,
                "mix_nicotine_carrier": "PG", "mix_nic_base_mg_ml": 100, "mix_target_nic_mg_ml": 3,
                "test_nicotine_ml": 6,
            },
            {
                "target_bottle_size_ml": 120, "target_bottle_count": 1,
                "mix_nicotine_carrier": "VG", "mix_nic_base_mg_ml": 50, "mix_target_nic_mg_ml": 3,
                "test_nicotine_ml": 12,
            },
        ]
        stock = [{
            "id": 7, "ingredient_type": "nicotine", "ingredient_id": None,
            "display_name": "Nicotine (PG)", "still_to_buy_ml": 18,
        }]
        with patch("services.job_supplier_prices.production_job_service.job_recipe_mix_totals",
                   side_effect=lambda recipe: {"nicotine_ml": recipe["test_nicotine_ml"]}):
            needs, selection = job_supplier_prices.buying_needs(stock, recipes, None)
        self.assertTrue(selection["mixed"])
        self.assertIsNone(needs[0]["key"])
        self.assertEqual(
            [(need["key"], need["quantity"]) for need in selection["catalogue_needs"]],
            [("nicotine:freebase:PG:100", 6), ("nicotine:salt:PG:100", 6),
             ("nicotine:freebase:VG:50", 12), ("nicotine:salt:VG:50", 12)],
        )

    def test_supplier_catalogue_lists_available_packs_without_stock(self):
        with flask_app.app_context():
            db = get_db()
            db.executemany(
                """INSERT INTO blck_product_variants
                   (source_product_id, source_variant_id, vendor, product_title, product_type,
                    variant_title, pack_price, available, nicotine_strength_mg_ml, carrier, nicotine_type)
                   VALUES (?, ?, 'BLCK', ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    ("901", "901", "PG (Propylene Glycol)", "Base", "500 ml", 60, 1, None, None, None),
                    ("901", "902", "PG (Propylene Glycol)", "Base", "5 Litre", 500, 1, None, None, None),
                    ("901", "903", "PG (Propylene Glycol)", "Base", "24 Litre", 1800, 0, None, None, None),
                    ("904", "904", "Gold Nic (Nicotine)", "Base", "100mg/ml PG 1 Litre", 1790, 1, 100, "PG", "freebase"),
                    ("905", "905", "Chubby PET Bottle Clear", "Hardware", "30ml / pack of 10", 65, 1, None, None, None),
                    ("906", "906", "Glass Beaker", "Lab Equipment", "100ml", 35, 1, None, None, None),
                    ("907", "907", "Fruit One Shots", "Flavour", "30ml", 65, 1, None, None, None),
                    ("908", "908", "VG 80ml Shortfill (100ml PET Bottle)", "Base", "Default Title", 25, 1, None, None, None),
                ],
            )
            db.commit()
        with self.client.session_transaction() as state:
            state.update(user_id=2, username="Old Goat", role="Old Goat")

        page = self.client.get("/library")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Supplier catalogue", page.data)
        base = self.client.get("/library?cat=Base&search=propylene")
        self.assertIn(b"2 pack options", base.data)
        self.assertIn(b"R0.1000/ml", base.data)
        self.assertNotIn(b"24 Litre", base.data)
        nic = self.client.get("/library?cat=Nicotine")
        self.assertIn("100 mg/ml · PG · freebase".encode(), nic.data)
        self.assertNotIn(b"Propylene Glycol", nic.data)
        bottles = self.client.get("/library?cat=Bottles")
        self.assertIn(b"30 ml capacity", bottles.data)
        self.assertIn(b"R6.50/each", bottles.data)
        self.assertNotIn(b"Shortfill", bottles.data)
        self.assertNotIn(b"Glass Beaker", bottles.data)
        self.assertIn(b"Glass Beaker", self.client.get("/library?cat=Lab").data)
        self.assertIn(b"Fruit One Shots", self.client.get("/library?cat=OneShot").data)
        with flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM library_items").fetchone()[0], 0)

    def test_catalogue_audit_flags_category_and_pack_errors_without_changing_inventory(self):
        from services.inventory_service import classify_and_parse

        extract = "Banana Type Extract (Natural) (PG Free)"
        self.assertEqual(classify_and_parse(extract, "Apex Flavors")["category"], "Flavor")
        with flask_app.app_context():
            db = get_db()
            db.executemany(
                """INSERT INTO flavor_reference (id, brand, name, category, price_per_ml, price_raw, unit_size_ml)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    (711, "Apex Flavors", extract, "Base", 0, None, None),
                    (712, "AuNic", "Salt Nicotine", "Nicotine", 145, 1450, 1000),
                    (713, "Clyrolinx", "Apple Mint Ice (It’s Nic Salt)", "Nicotine", 1, 30, 30),
                ],
            )
            db.execute("INSERT INTO library_items (reference_id, current_stock) VALUES (711, 30)")
            db.execute(
                """INSERT INTO blck_product_variants
                   (source_product_id, source_variant_id, vendor, product_title, variant_title,
                    pack_volume_ml, pack_price, price_per_ml, available)
                   VALUES ('65596653582', '365087391758', 'BLCK', 'PG (Propylene Glycol)', '5 Litre', 5000, 500, 0.1, 1)"""
            )
            db.execute(
                """INSERT OR REPLACE INTO costing_canonical_variants (role, label, source_variant_id, status)
                   VALUES ('pg', 'PG', '365087391758', 'active')"""
            )
            db.commit()
        with self.client.session_transaction() as session:
            session.update(user_id=2, username="Old Goat", role="Old Goat")
        page = self.client.get("/library/catalogue-audit?cat=Base")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Banana Type Extract", page.data)
        self.assertNotIn(b"Apple Mint Ice", page.data)
        report = self.client.get("/library/catalogue-audit?format=json").get_json()
        findings = {item["reference_id"]: item for item in report["findings"]}
        self.assertTrue(report["canonical_purchases"]["pg"]["verified"])
        self.assertFalse(report["canonical_purchases"]["salt_nic"]["verified"])
        self.assertEqual(findings[711]["suggested_category"], "Flavor")
        self.assertEqual(findings[711]["stock_lots"], 1)
        self.assertIn("pack_price_mismatch", findings[712]["issues"])
        self.assertIn("check_lab_eligibility", findings[713]["issues"])
        with flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT category FROM flavor_reference WHERE id = 711").fetchone()[0], "Base")
        with self.client.session_transaction() as session:
            session.update(user_id=1, username="member1", role="member")
        self.assertNotEqual(self.client.get("/library/catalogue-audit?format=json").status_code, 200)

    def test_shared_inventory_displays_exact_scraped_prices_without_changing_stock_costs(self):
        with flask_app.app_context():
            db = get_db()
            db.executemany(
                "INSERT INTO flavor_reference (id, brand, name, category, source, price_per_ml) VALUES (?, ?, ?, 'Flavor', ?, ?)",
                [(701, "CAP", "Fizz Pop", "Manual", 0), (702, "CAP", "Sugar Cookie V2", "Manual", 0),
                 (703, "CAP", "Coconut", "Manual", 2.5)],
            )
            db.executemany(
                "INSERT INTO library_items (reference_id, current_stock, cost_per_unit) VALUES (?, 100, 1.25)",
                [(701,), (702,), (703,)],
            )
            db.executemany(
                """INSERT INTO blck_product_variants
                   (source_product_id, source_variant_id, vendor, product_title, variant_title,
                    pack_volume_ml, pack_price, price_per_ml, available, last_scraped)
                   VALUES (?, ?, 'CAP', ?, '10ml', 10, ? * 10, ?, ?, '2026-10-07')""",
                [
                    ("701", "701", "Fizz Pop Enhancer Concentrate (CAP)", 3.5, 3.5, 1),
                    ("703", "703", "Fizz Pop Enhancer Concentrate (CAP)", 1.0, 1.0, 0),
                    ("702", "702", "Sugar Cookie V1 Concentrate (CAP)", 4.5, 4.5, 1),
                ],
            )
            db.commit()
        page = self.client.get("/library?view=inventory")
        self.assertEqual(page.status_code, 200)
        rows = BeautifulSoup(page.data, "html.parser").select(".flavor-table tbody tr")
        prices = {row.select("td")[0].select_one("small").get_text(strip=True):
                  row.select("td")[2].get_text(" ", strip=True) for row in rows}
        self.assertEqual(prices["Fizz Pop"], "R 3.50 BLCK catalogue · 2026-10-07")
        self.assertEqual(prices["Sugar Cookie V2"], "No price found")
        self.assertTrue(prices["Coconut"].startswith("R 2.50 Manual"))
        detail = self.client.get("/library/flavor/701/detail?view=inventory").get_json()["item"]
        self.assertEqual(detail["catalogue_price_per_ml"], 3.5)
        self.assertEqual(detail["price_per_ml"], 0)
        with flask_app.app_context():
            paid = get_db().execute("SELECT cost_per_unit FROM library_items WHERE reference_id=701").fetchone()[0]
            self.assertEqual(paid, 1.25)

    def test_job_quote_uses_reviewed_rate_then_exact_scraped_variant(self):
        from services import job_quote_estimate

        quote = parse_flavour_mill_email(EMAIL, dated="2026-10-12")
        self._review(quote, {"vat_mode": "included"})
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE flavor_reference SET brand='CAP', name='Cucumber', price_per_ml=4 WHERE id=101")
            db.execute("INSERT INTO flavor_reference (id, brand, name, category, active) VALUES (102, 'CAP', 'Blueberry Extra SL', 'Flavor', 1)")
            db.executemany(
                """INSERT INTO blck_product_variants
                   (source_product_id, source_variant_id, vendor, product_title, variant_title,
                    pack_volume_ml, pack_price, price_per_ml, available, last_scraped)
                   VALUES (?, ?, 'BLCK', ?, '10ml', 10, ?, ?, 1, '2026-10-07')""",
                [
                    ("101", "101", "Blueberry Extra Concentrate (CAP) SL", 22, 2.2),
                    ("102", "102", "Blueberry Extra Concentrate (CAP)", 5, 0.5),
                ],
            )
            db.commit()
            rows = [
                {"id": 1, "ingredient_id": 101, "ingredient_type": "flavor", "display_name": "CAP Cucumber", "required_ml": 6},
                {"id": 2, "ingredient_id": 102, "ingredient_type": "flavor", "display_name": "CAP Blueberry Extra SL", "required_ml": 10},
            ]
            args = ({}, [{"target_bottle_count": 2, "target_bottle_size_ml": 30}], rows)
            estimate = job_quote_estimate.estimate_job(*args)
            self.assertEqual([entry["amount"] for entry in estimate["rows"][:2]], [1900, 2200])
            self.assertIn("historical rate", estimate["rows"][0]["source"])
            self.assertIn("BLCK catalogue", estimate["rows"][1]["source"])
            bottle = next(entry for entry in estimate["rows"] if entry["key"] == "bottle-30")
            self.assertEqual(bottle["amount"], 1700)
            self.assertEqual(estimate["source_counts"]["supplier"], 2)
            baseline = job_quote_estimate.estimate_job(*args, use_supplier=False)
            self.assertEqual([entry["amount"] for entry in baseline["rows"][:2]], [2400, 2200])

    def test_job_quote_matches_verified_supplier_names_without_guessing(self):
        from services import job_quote_estimate

        with flask_app.app_context():
            db = get_db()
            ingredients = [
                (201, "CAP", "Fizz Pop"), (202, "CAP", "Sugar Cookie"),
                (203, "Sobucky Super Aromas", "Ripe Cherry"), (204, "FLV", "Ice"),
                (205, "CAP", "Sugar Cookie V2"), (206, "FLV", "Blood Orange"),
            ]
            db.executemany("INSERT INTO flavor_reference (id, brand, name, category, active) VALUES (?, ?, ?, 'Flavor', 1)",
                           ingredients)
            db.executemany(
                """INSERT INTO blck_product_variants
                   (source_product_id, source_variant_id, vendor, product_title, variant_title,
                    pack_volume_ml, pack_price, price_per_ml, available, last_scraped)
                   VALUES (?, ?, ?, ?, '10ml', 10, ? * 10, ?, 1, '2026-10-07')""",
                [(str(i), str(i), vendor, title, rate, rate) for i, (vendor, title, rate) in enumerate([
                    ("CAP", "Fizz Pop Enhancer Concentrate (CAP)", 3.5),
                    ("CAP", "Sugar Cookie V1 Concentrate** (CAP)", 4.5),
                    ("SA", "Ripe Cherry Concentrate (S/SUPA)", 2.9),
                    ("FLV", "Woodspice Concentrate (FLV)", 5.9),
                    ("BV", "BLCK Ice 30% WS23 Additive (BV)", 3.5),
                    ("FLV", "Blood Orange Concentrate (FLV)", 7.9),
                    ("FLV", "Blueberry Concentrate (FLV)", 6.9),
                    ("FLV", "Blueberry Concentrate (FLV)", 8.9),
                ], start=1)],
            )
            stock = [{"id": i, "ingredient_id": i, "ingredient_type": "flavor",
                      "display_name": name, "required_ml": 1} for i, _, name in ingredients]
            args = ({}, [{"target_bottle_count": 1, "target_bottle_size_ml": 30}], stock)
            result = job_quote_estimate.estimate_job(*args)
            costs = {line["key"]: line for line in result["rows"]}
            self.assertEqual([costs[f"ingredient-{i}"]["amount"] for i, _, _ in ingredients],
                             [350, 450, 290, 690, None, 790])
            self.assertEqual(costs["ingredient-204"]["basis"], "brand_estimate")
            self.assertTrue(costs["ingredient-204"]["editable"])
            self.assertIn("median of 3 flavours", costs["ingredient-204"]["source"])
            self.assertEqual(costs["ingredient-206"]["basis"], "catalogue")
            manual = job_quote_estimate.estimate_job(*args, rates={"ingredient-204": Decimal("5.00")})
            self.assertEqual(manual["rows"][3]["amount"], 500)
            self.assertEqual(manual["rows"][3]["basis"], "entered")
            db.execute("UPDATE blck_product_variants SET available=0 WHERE vendor='FLV'")
            self.assertIsNone(job_quote_estimate.estimate_job(*args)["rows"][3]["amount"])

    def test_full_job_quote_can_be_priced_before_any_purchase(self):
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE flavor_reference SET price_per_ml = 4 WHERE id = 101")
            db.commit()
            job_id = production_job_service.create_job(name="Quote first", created_by_user_id=2)
            job_recipe_id = production_job_service.add_recipe_to_job(
                job_id=job_id, recipe_id=1, recipe_version_id=1, target_bottle_size_ml=100,
                target_bottle_count=2, mix_target_nic_mg_ml=0, mix_pg_ratio=30, mix_vg_ratio=70,
                mix_nic_base_mg_ml=100, mix_nicotine_carrier="PG",
            )
            stock = production_job_service.list_job_inventory(job_id)
        with self.client.session_transaction() as state:
            state.update(user_id=2, role="Old Goat", username="Old Goat")
        url = f"/lab/production-jobs/{job_id}"
        incomplete = self.client.get(url + "?tab=costs&markup=25")
        self.assertEqual(incomplete.status_code, 200)
        self.assertIn(b"Priced subtotal", incomplete.data)
        self.assertNotIn(b"Cost plus markup", incomplete.data)
        self.assertEqual(BeautifulSoup(incomplete.data, "html.parser").select_one("#job-quote-profit").get_text(strip=True), "Costs incomplete")
        rates = {f'rate_ingredient-{row["id"]}': "0.10" for row in stock if row["ingredient_type"] in {"pg", "vg"}}
        result = self.client.get(url, query_string={"markup": "25", "extras": "10", **rates})
        self.assertEqual(result.status_code, 200)
        self.assertIn(b"Estimated job cost", result.data)
        page = BeautifulSoup(result.data, "html.parser")
        self.assertEqual(page.select_one("#job-quote-cost").get_text(strip=True), "R87.00")
        self.assertEqual(page.select_one("#job-quote-sale").get_text(strip=True), "R108.75")
        self.assertEqual(page.select_one("#job-quote-profit").get_text(strip=True), "R21.75")
        self.assertFalse(page.select_one("#job-quote-estimate details").has_attr("open"))
        manual = self.client.get(url, query_string={"quote_total": "80", "markup": "25", "extras": "10", **rates})
        page = BeautifulSoup(manual.data, "html.parser")
        self.assertEqual(page.select_one("#job-quote-sale").get_text(strip=True), "R80.00")
        self.assertEqual(page.select_one("#job-quote-profit").get_text(strip=True), "−R7.00")
        self.assertIn(b"below your estimated cost", manual.data)
        comparison = self.client.get(url, query_string={
            **rates, "tab": "costs", f"retail_{job_recipe_id}": "75", "extras": "10",
            "labour_per_bottle": "5", "target_margin": "40", "discount": "20",
        })
        self.assertEqual(comparison.status_code, 200)
        for label in (b"R97.00", b"R150.00", b"R120.00", b"R161.67", b"Review retail pricing",
                      b"Discount falls below your target margin"):
            self.assertIn(label, comparison.data)
        page = BeautifulSoup(comparison.data, "html.parser")
        overview_link = next(link["href"] for link in page.select(".pj-tab") if link.get_text(strip=True) == "Overview")
        overview = self.client.get(overview_link)
        self.assertIn(b"R161.67", overview.data)
        with flask_app.app_context():
            self.assertEqual(get_db().execute("SELECT COUNT(*) FROM production_job_inventory_purchases").fetchone()[0], 0)

    def test_retail_margin_options_for_single_and_large_orders(self):
        book = job_retail_pricing.DEFAULTS
        product = {"id": 1, "recipe_name": "Original", "target_bottle_count": 1,
                   "target_bottle_size_ml": 120, "mix_target_nic_mg_ml": 3}
        estimate = {"rows": [True], "total": 9999, "missing": 0, "client_price": 12499}
        single = job_retail_pricing.price_options([product], estimate, book, {"target_margin": "40", "discount": "10"})
        self.assertEqual(single["retail"]["revenue"], 22000)
        self.assertEqual(single["discounted"]["profit"], 9801)
        self.assertEqual(single["floor"], 16665)
        self.assertEqual(single["max_discount"], Decimal("24.25"))
        self.assertTrue(single["meets_target"])
        self.assertEqual(single["markup"]["revenue"], 12499)
        self.assertEqual(single["headline"], single["discounted"])

        menu_price = job_retail_pricing.price_options([product], {**estimate, "client_price": None}, book, {})
        self.assertEqual(menu_price["headline"], menu_price["retail"])
        self.assertEqual(menu_price["headline"]["profit"], 12001)

        batch = {**product, "target_bottle_count": 1000, "target_bottle_size_ml": 30, "mix_target_nic_mg_ml": 10}
        large = job_retail_pricing.price_options([batch], {**estimate, "total": 8000001}, book,
                                                {"target_margin": "40", "discount": "15"})
        self.assertEqual(large["retail"]["revenue"], 15000000)
        self.assertEqual(large["discounted"]["profit"], 4749999)
        self.assertEqual(large["floor"], 13333335)
        self.assertEqual(large["unit_floor"], 13334)
        self.assertEqual(large["max_discount"], Decimal("11.11"))
        self.assertFalse(large["meets_target"])
        self.assertEqual(large["headline"], large["discounted"])

        custom = {**product, "id": 2, "mix_target_nic_mg_ml": 4}
        mixed = job_retail_pricing.price_options([batch, custom], estimate, book, {})
        self.assertIsNone(mixed["retail"])
        custom_quote = job_retail_pricing.price_options([custom], {**estimate, "client_price": None}, book, {"target_margin": "40"})
        self.assertEqual(custom_quote["headline"]["revenue"], 16665)
        self.assertEqual(custom_quote["headline"]["profit"], 6666)
        incomplete = job_retail_pricing.price_options(
            [batch, custom], {**estimate, "missing": 1, "client_price": None}, book,
            {"retail_2": "225", "target_margin": "40", "discount": "10"},
        )
        self.assertEqual(incomplete["retail"]["revenue"], 15022500)
        self.assertIsNone(incomplete["discounted"]["profit"])
        self.assertIsNone(incomplete["floor"])

    def test_retail_pricing_settings_save_defaults(self):
        url = "/lab/production-jobs/retail-pricing"
        with self.client.session_transaction() as state:
            state.update(user_id=2, role="Old Goat", username="Old Goat")
        response = self.client.get(url)
        page = BeautifulSoup(response.data, "html.parser")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(page.select_one("#originals-price")["value"], "220.00")
        self.assertEqual(page.select_one("#coil-killer-price")["value"], "150.00")
        fields = {"originals": "230", "coil_killer": "155", "target_margin": "42.5"}
        self.assertEqual(self.client.post(url, data=fields).status_code, 403)
        fields["token"] = page.select_one("input[name=token]")["value"]
        saved = self.client.post(url, data=fields, follow_redirects=True)
        page = BeautifulSoup(saved.data, "html.parser")
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(page.select_one("#originals-price")["value"], "230.00")
        self.assertEqual(page.select_one("#coil-killer-price")["value"], "155.00")
        self.assertEqual(page.select_one("#book-margin")["value"], "42.50")

    def test_costing_and_job_ingredients_use_saved_offers(self):
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE flavor_reference SET brand = 'CAP', name = 'Cucumber', price_per_ml = 4 WHERE id = 101")
            db.commit()
            job_id = production_job_service.create_job(name="Test run", created_by_user_id=2)
            production_job_service.add_recipe_to_job(
                job_id=job_id, recipe_id=1, recipe_version_id=1, target_bottle_size_ml=100,
                target_bottle_count=2, mix_target_nic_mg_ml=0, mix_pg_ratio=30, mix_vg_ratio=70,
                mix_nic_base_mg_ml=100, mix_nicotine_carrier="PG",
            )
        quote = parse_flavour_mill_email(EMAIL, dated="2026-10-12")
        self._review(quote, {"vat_mode": "included", "delivery": "25", "for_shopping": "1"})
        with self.client.session_transaction() as state:
            state.update(user_id=2, role="Old Goat", username="Old Goat")
        costing_path = (
            "/recipes/cost-calculator/calculate?recipe_id=1&recipe_version_id=1"
            "&batch_volume_ml=120&bottle_size_ml=30&selling_price_per_bottle=50&use_canonical_base=0"
        )
        baseline = self.client.get(costing_path)
        self.assertEqual(baseline.status_code, 200)
        baseline = baseline.json["result"]
        self.assertEqual(baseline["pricing_basis"], "catalogue")
        self.assertEqual(baseline["recipe"]["ingredients"][0]["line_cost"], 24)
        self.assertIsNone(baseline["recipe"]["ingredients"][0]["supplier_price"])

        costs = self.client.get(costing_path + "&pricing_basis=supplier")
        self.assertEqual(costs.status_code, 200)
        costs = costs.json["result"]
        self.assertEqual(costs["pricing_basis"], "supplier")
        self.assertEqual(costs["recipe"]["ingredients"][0]["line_cost"], 19)
        self.assertEqual(costs["outputs"]["total_sales_value"], baseline["outputs"]["total_sales_value"])
        self.assertAlmostEqual(costs["outputs"]["gross_profit"] - baseline["outputs"]["gross_profit"], 5)
        page = BeautifulSoup(self.client.get("/recipes/cost-calculator").data, "html.parser")
        self.assertEqual(page.select_one("#pricingBasis option")["value"], "catalogue")
        overview = self.client.get(f"/lab/production-jobs/{job_id}")
        self.assertEqual(overview.status_code, 200)
        self.assertIn(b"?tab=ingredients#compare-suppliers", overview.data)
        self.assertIn(b"Buying at a glance", overview.data)
        self.assertIn(b"1 items covered", overview.data)
        self.assertIn(b"R120.00", overview.data)
        job_costs = self.client.get(f"/lab/production-jobs/{job_id}?tab=costs")
        self.assertEqual(job_costs.status_code, 200)
        self.assertIn(b"Supplier estimate for remaining ingredients and bottles", job_costs.data)
        self.assertIn(b"R120.00", job_costs.data)
        self.assertIn(b"This is a partial estimate", job_costs.data)
        view = self.client.get(f"/lab/production-jobs/{job_id}?tab=ingredients")
        self.assertEqual(view.status_code, 200)
        page = BeautifulSoup(view.data, "html.parser")
        prefill_href = page.find("a", string="Fill purchase form")["href"]
        prefill = self.client.get(prefill_href)
        self.assertEqual(prefill.status_code, 200)
        page = BeautifulSoup(prefill.data, "html.parser")
        self.assertEqual(page.select_one("#total_paid")["value"], "95.00")
        self.assertEqual(Decimal(page.select_one("#quantity_ml")["value"]), Decimal(30))
        with flask_app.app_context():
            count = get_db().execute("SELECT COUNT(*) FROM production_job_inventory_purchases").fetchone()[0]
            self.assertEqual(count, 0)
        form = page.select_one("#total_paid").find_parent("form")
        fields = {element["name"]: element.get("value", "") for element in form.select("input[name]")}
        fields["inventory_id"] = form.select_one("option[selected]")["value"]
        self.assertEqual(self.client.post(form["action"], data=fields).status_code, 302)
        with flask_app.app_context():
            purchase = get_db().execute(
                "SELECT quantity_ml, total_paid FROM production_job_inventory_purchases WHERE production_job_id = ?",
                (job_id,),
            ).fetchone()
            self.assertEqual(tuple(purchase), (30, 95))

        with patch("routes.master_admin_console.svc.render_shopping_list", return_value=[{
            "reference_id": 101, "brand": "CAP", "name": "Cucumber", "category": "Flavor",
            "target_quantity_ml": 25, "quantity_ml": 5, "library_item_id": 1,
        }]):
            restock = self.client.get("/master-admin?tab=shopping")
        self.assertEqual(restock.status_code, 200)
        self.assertIn(b"Total with delivery", restock.data)
        self.assertIn(b"R120.00", restock.data)
