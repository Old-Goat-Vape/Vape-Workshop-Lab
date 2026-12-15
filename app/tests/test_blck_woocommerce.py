"""Regression tests against reduced real BLCK WooCommerce response, Dec 15 2026."""
from decimal import Decimal
from pathlib import Path
import json
import unittest
from scrapers.blck_woocommerce import normalize_concentrate

class TestBlckWooCommerce(unittest.TestCase):
    def setUp(self):
        path=Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json"
        self.sample=json.loads(path.read_text())

    def parse(self):
        return normalize_concentrate(self.sample["parent"],self.sample["variants"])

    def test_real_brown_sugar(self):
        p=self.parse()
        self.assertEqual((p["brand"],p["name"]),("TFA","Brown Sugar"))
        self.assertEqual(p["source_product_id"],"woo:4472")
        self.assertEqual(p["parent_sku"],"BLCK-PARENT-acai-flavor-tfa")
        self.assertEqual([v["source_variant_id"] for v in p["variants"]],["woo:5956","woo:5957","woo:5958"])
        self.assertEqual([v["pack_price"] for v in p["variants"]],[Decimal("39"),Decimal("169"),Decimal("319")])
        self.assertEqual([v["price_per_ml"] for v in p["variants"]],[Decimal("3.9"),Decimal("3.38"),Decimal("3.19")])

    def test_missing_or_duplicate_variant(self):
        self.sample["variants"].pop()
        with self.assertRaises(ValueError):
            self.parse()

    def test_wrong_parent(self):
        self.sample["variants"][0]["parent"]=999
        with self.assertRaises(ValueError):
            self.parse()

    def test_invalid_price_currency(self):
        self.sample["variants"][0]["prices"]["currency_code"]="USD"
        with self.assertRaises(ValueError):
            self.parse()

    def test_stock_not_assumed(self):
        self.sample["variants"][0]["is_in_stock"]=False
        self.assertFalse(self.parse()["variants"][-1]["available"])

    def test_missing_brand_not_inferred_from_sku(self):
        self.sample["parent"]["brands"]=[]
        with self.assertRaises(ValueError):
            self.parse()

    def test_option_conflict(self):
        self.sample["variants"][0]["variation"]="Title: 10ml"
        with self.assertRaises(ValueError):
            self.parse()


class TestBulkWooCommerce(unittest.TestCase):
    def test_full_pagination(self):
        from unittest.mock import Mock
        from scrapers.blck_woocommerce import fetch_collection, STORE_API
        responses=[]
        for i,ids in enumerate(([1,2],[3])):
            response=Mock(url=STORE_API)
            response.headers={"Content-Type":"application/json","X-WP-Total":"3","X-WP-TotalPages":"2"}
            response.json.return_value=[{"id":ident,"type":"variation"} for ident in ids]
            responses.append(response)
        session=Mock()
        session.get.side_effect=responses
        rows=fetch_collection(session,variations=True,per_page=2,delay_s=0)
        self.assertEqual([p["id"] for p in rows],[1,2,3])
        self.assertEqual(session.get.call_args.kwargs["params"]["page"],2)
        self.assertEqual(session.get.call_args.kwargs["params"]["type"],"variation")

    def test_duplicate_and_changed_totals_fail_closed(self):
        from unittest.mock import Mock
        from scrapers.blck_woocommerce import fetch_collection, STORE_API
        for changed in (False,True):
            responses=[]
            for page,ident in enumerate((1,1)):
                response=Mock(url=STORE_API)
                response.headers={"Content-Type":"application/json","X-WP-Total":str(3 if page and changed else 2),"X-WP-TotalPages":str(3 if page and changed else 2)}
                response.json.return_value=[{"id":ident,"type":"simple"}]
                responses.append(response)
            session=Mock()
            session.get.side_effect=responses
            with self.assertRaises(ValueError):
                fetch_collection(session,per_page=1,delay_s=0)

    def test_read_only_identity_comparison(self):
        import sqlite3
        from scrapers.blck_woocommerce import build_concentrate_report
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        db.execute("CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml)")
        db.execute("INSERT INTO flavor_reference VALUES(1,'TFA','Brown Sugar','Flavor','BLCK',1,3)")
        db.commit()
        db.execute("PRAGMA query_only=ON")
        fixture=Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json"
        sample=json.loads(fixture.read_text())
        result=build_concentrate_report([sample["parent"]],sample["variants"],db)
        self.assertEqual(result["matched_existing"],1)
        self.assertEqual(result["potential_new_flavours"],0)
        self.assertEqual(result["concentrates_rejected"],0)
        self.assertEqual(db.execute("SELECT price_per_ml FROM flavor_reference").fetchone()[0],3)
        db.close()


class TestRetailerNameCleanup(unittest.TestCase):
    def test_observed_suffixes(self):
        from scrapers.blck_woocommerce import concentrate_identity
        for brand,title,expected in (
            ("FW","Jungle Juice Concentrate (FW)^",("FW","Jungle Juice")),
            ("FLV","Sweet Coconut Concentrate (FLV)^",("FLV","Sweet Coconut")),
            ("FA","Pandoro Concentrate (FA)^",("FA","Pandoro")),
            ("TFA","Banana Ripe Concentrate** (TFA)^",("TFA","Banana Ripe")),
            ("VT","Devon Cream Concentrate (VT)^",("VT","Devon Cream")),
            ("CAP","27 Fish Concentrate (CAP) SL^",("CAP (SL)","27 Fish")),
            ("CAP (SL)","Biscuit Concentrate (CAP)",("CAP (SL)","Biscuit")),
            ("CAP","Vanilla Custard V2 Concentrate (CAP)^",("CAP","Vanilla Custard V2")),
            ("RF","Lychee Concentrate SC (RF)",("RF","Lychee Concentrate SC")),
            ("SA","Vanilla Ice Cream Type Concentrate (SSA/SUPA)^",("SSA","Vanilla Ice Cream Type")),
            ("MOL","Example Concentrate (MB)",("MOL","Example")),
            ("LCLC","Tennis Biscuit Concentrate (LCL)",("LCL","Tennis Biscuit")),
            ("CAP","Vanilla Whipped Cream Concentrate –",("CAP","Vanilla Whipped Cream")),
        ):
            with self.subTest(title=title):
                self.assertEqual(concentrate_identity(brand,title)[:2],expected)

    def test_conflicting_brand_or_series_rejected(self):
        from scrapers.blck_woocommerce import concentrate_identity
        for brand,title in (("SA","Sweet Mint Concentrate (MB)"),
                            ("MOL","Sweet Mint Concentrate (LCL)"),
                            ("CAP (ES)","27 Fish Concentrate (CAP) SL^")):
            with self.assertRaises(ValueError):
                concentrate_identity(brand,title)


class TestSimpleWooPack(unittest.TestCase):
    def setUp(self):
        self.product = {
            "id":2655,"name":"Lychee Concentrate SC (RF)","type":"simple",
            "attributes":[{"id":0,"name":"Title","taxonomy":None,"has_variations":False,
                           "terms":[{"id":0,"name":"10ml","slug":"10ml"}]}],
            "variations":[],"dimensions":{"length":"","width":"","height":""},
            "weight":"0.03",
            # Synthetic remaining fields; not observed in the diagnostic response.
            "brands":[{"name":"RF"}],"categories":[{"slug":"flavour-concentrate"}],
            "permalink":"https://blckflavour.co.za/product/example/",
            "prices":{"price":"5000","currency_code":"ZAR","currency_minor_unit":2},
            "is_in_stock":True,"is_purchasable":True,"is_on_backorder":False,
        }

    def test_actual_simple_attribute_shape(self):
        p=normalize_concentrate(self.product,[])
        self.assertEqual(p["variants"][0]["pack_volume_ml"],Decimal("10"))
        self.assertEqual(p["variants"][0]["price_per_ml"],Decimal("5"))

    def test_weight_only_does_not_supply_volume(self):
        self.product["attributes"]=[]
        with self.assertRaises(ValueError):
            normalize_concentrate(self.product,[])

    def test_conflicting_sizes_are_rejected(self):
        self.product["attributes"][0]["terms"].append({"name":"50ml"})
        with self.assertRaises(ValueError):
            normalize_concentrate(self.product,[])

    def test_title_and_attribute_conflict(self):
        self.product["name"]="Lychee 50ml Concentrate SC (RF)"
        with self.assertRaises(ValueError):
            normalize_concentrate(self.product,[])


class TestMigrationDiagnostics(unittest.TestCase):
    def test_brand_conflicts_and_missing_categories(self):
        import sqlite3
        from scrapers.blck_woocommerce import build_concentrate_report
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        db.execute("CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml)")
        db.execute("INSERT INTO flavor_reference VALUES(1,'TFA','Old Flavour','Flavor','BLCK',1,3)")
        fixture=Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json"
        sample=json.loads(fixture.read_text())
        sample["parent"]["brands"]=[{"name":"Unrelated"}]
        result=build_concentrate_report([sample["parent"]],sample["variants"],db)
        self.assertEqual(result["rejected"][0]["structured_brands"],["Unrelated"])
        self.assertEqual(result["rejected"][0]["title_suffix"],"TFA")
        self.assertEqual(result["legacy_missing_by_category"],{"Flavor":1})
        db.close()


class TestLegacyAliasAudit(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml)")
        fixture=Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json"
        self.sample=json.loads(fixture.read_text())
        self.sample["parent"]["brands"]=[{"name":"LCLC"}]
        self.sample["parent"]["name"]="Brown Sugar Concentrate (LCL)"
        for v in self.sample["variants"]:
            v["name"]=self.sample["parent"]["name"]

    def tearDown(self):
        self.db.close()

    def report(self):
        from scrapers.blck_woocommerce import build_concentrate_report
        return build_concentrate_report([self.sample["parent"]],self.sample["variants"],self.db)

    def add(self,id,brand,source="BLCK",active=1):
        self.db.execute("INSERT INTO flavor_reference VALUES(?,?,?,?,?,?,?)",
                        (id,brand,"Brown Sugar","Flavor",source,active,3))

    def test_unique_legacy_alias_reuses_existing_id_in_report(self):
        self.add(1,"LCLC")
        self.db.commit()
        self.db.execute("PRAGMA query_only=ON")
        result=self.report()
        self.assertEqual(result["legacy_alias_matches"],1)
        self.assertEqual(result["matched_existing"],1)
        self.assertEqual(result["potential_new_flavours"],0)
        self.assertEqual(result["legacy_missing_by_category"],{})
        self.assertEqual(result["legacy_alias_match_details"][0]["reference"]["id"],1)
        self.assertEqual(self.db.execute("SELECT brand FROM flavor_reference").fetchone()[0],"LCLC")

    def test_canonical_and_legacy_duplicate_are_ambiguous(self):
        self.add(1,"LCLC")
        self.add(2,"LCL")
        result=self.report()
        self.assertEqual(result["ambiguous_concentrates"],1)
        self.assertEqual(result["identity_conflict_details"][0]["reference_ids"],[1,2])

    def test_unrelated_source_is_only_suggestion(self):
        self.add(1,"LCLC","VC")
        result=self.report()
        self.assertEqual(result["legacy_alias_matches"],0)
        self.assertEqual(result["potential_new_flavours"],1)
        self.assertEqual(result["candidate_review"][0]["similar_existing"][0]["id"],1)

    def test_inactive_alias_is_not_new_flavour(self):
        self.add(1,"LCLC",active=0)
        result=self.report()
        self.assertEqual(result["ambiguous_concentrates"],1)
        self.assertEqual(result["potential_new_flavours"],0)


class TestVisibleCatalogueResolution(unittest.TestCase):
    def setUp(self):
        import sqlite3
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml)")
        self.db.execute("CREATE TABLE flavours(id INTEGER PRIMARY KEY,brand,canonical_name,category,source_flavor_ref_id,merged_into_flavour_id,is_hidden,is_invalid,moderation_status)")
        self.db.executemany("INSERT INTO flavor_reference VALUES(?,?,?,?,?,?,?)",[
            (1,"TFA","Brown Sugar","Flavor","BLCK",1,3),
            (2,"TFA","Brown Sugar","Flavor","VC",1,0)])
        self.db.execute("INSERT INTO flavours VALUES(10,'TFA','Brown Sugar','Flavor',1,NULL,0,0,'active')")
        self.sample=json.loads((Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json").read_text())
    def tearDown(self):
        self.db.close()
    def report(self):
        from scrapers.blck_woocommerce import build_concentrate_report
        return build_concentrate_report([self.sample["parent"]],self.sample["variants"],self.db)
    def test_unique_visible_catalogue_reference(self):
        result=self.report()
        self.assertEqual(result["resolved_by_visible_catalogue"],1)
        self.assertEqual(result["matched_existing"],1)
        self.assertEqual(result["catalogue_resolution_details"][0]["reference_id"],1)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM flavor_reference").fetchone()[0],2)
    def test_two_visible_entries_still_conflict(self):
        self.db.execute("INSERT INTO flavours VALUES(11,'TFA','Brown Sugar','Flavor',2,NULL,0,0,'active')")
        self.assertEqual(self.report()["ambiguous_concentrates"],1)
    def test_other_visible_link_still_conflicts(self):
        self.db.execute("INSERT INTO flavours VALUES(11,'TFA','Another Name','Flavor',2,NULL,0,0,'active')")
        self.assertEqual(self.report()["ambiguous_concentrates"],1)


class TestVerifiedFASpellingResolution(unittest.TestCase):
    def test_only_verified_fa_pairs(self):
        from scrapers.blck_woocommerce import audit_identity_key
        from config.catalogue_identity import canonical_item
        def key(brand,name):
            return audit_identity_key(canonical_item(brand,name,"Flavor")[2])
        self.assertEqual(key("FA","Black Currant"),key("FA","Blackcurrant"))
        self.assertEqual(key("FA","Passion Fruit"),key("FA","Passionfruit"))
        self.assertNotEqual(key("CAP","Passion Fruit"),key("CAP","Passionfruit"))
        self.assertNotEqual(key("FA","Black Currant V2"),key("FA","Blackcurrant"))

    def test_visible_fa_reference_selected_over_unlinked_spelling(self):
        import sqlite3
        from scrapers.blck_woocommerce import build_concentrate_report
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        db.execute("CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml)")
        db.execute("CREATE TABLE flavours(id INTEGER PRIMARY KEY,brand,canonical_name,category,source_flavor_ref_id,merged_into_flavour_id,is_hidden,is_invalid,moderation_status)")
        db.executemany("INSERT INTO flavor_reference VALUES(?,?,?,?,?,?,?)",[
            (565,"FA","Black Currant","Flavor","BLCK",1,3),
            (18070,"FA","Blackcurrant Concentrate ()","Flavor","BLCK",1,3),
            (20872,"Flavour Art","Blackcurrant","Flavor","VC Recipe Import",1,0)])
        db.execute("INSERT INTO flavours VALUES(499,'FA','Black Currant','Flavor',565,NULL,0,0,'active')")
        sample=json.loads((Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json").read_text())
        sample["parent"]["brands"]=[{"name":"FA"}]
        sample["parent"]["name"]="Blackcurrant Concentrate (FA)"
        for row in sample["variants"]:
            row["name"]=sample["parent"]["name"]
        result=build_concentrate_report([sample["parent"]],sample["variants"],db)
        self.assertEqual(result["ambiguous_concentrates"],0)
        self.assertEqual(result["catalogue_resolution_details"][0]["reference_id"],565)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM flavor_reference").fetchone()[0],3)
        db.close()


class TestLegacyRetailerSuffixes(TestLegacyAliasAudit):
    def test_lcl_suffix_keeps_id(self):
        self.db.execute("INSERT INTO flavor_reference VALUES(1,'LCLC','Brown Sugar Concentrate (LCL)','Flavor','BLCK',1,3)")
        result=self.report()
        self.assertEqual(result["legacy_alias_matches"],1)
        self.assertEqual(result["potential_new_flavours"],0)
        self.assertEqual(result["legacy_alias_match_details"][0]["reference"]["id"],1)

    def test_ssa_old_suffix_keeps_id(self):
        self.sample["parent"]["brands"]=[{"name":"SA"}]
        self.sample["parent"]["name"]="Brown Sugar Concentrate (SSA/SUPA)^"
        for row in self.sample["variants"]:
            row["name"]=self.sample["parent"]["name"]
        self.db.execute("INSERT INTO flavor_reference VALUES(1,'SA','Brown Sugar Concentrate (S/SUPA)','Flavor','BLCK',1,3)")
        result=self.report()
        self.assertEqual(result["legacy_alias_matches"],1)
        self.assertEqual(result["potential_new_flavours"],0)

    def test_exact_retailer_typos(self):
        from scrapers.blck_woocommerce import audit_identity_key
        from config.catalogue_identity import canonical_item
        def key(brand,name):
            return audit_identity_key(canonical_item(brand,name,"Flavor")[2])
        self.assertEqual(key("MOL","Dark Blackberrry"),key("MOL","Dark Blackberry"))
        self.assertEqual(key("WF","Sour Ball Candy Concentrate SC"),key("WF","Sour Ball Candy SC"))
        self.assertNotEqual(key("WF","Sour Ball Candy SC"),key("WF","Sour Ball Candy"))


class TestWooRehearsal(unittest.TestCase):
    def test_matched_writer_repeat_and_preservation(self):
        import sqlite3
        from services.blck_woo_rehearsal import rehearse
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        db.executescript("""
        CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml,price_raw,unit_size_ml,url,last_scraped);
        INSERT INTO flavor_reference VALUES(1,'TFA','Brown Sugar','Flavor','BLCK',1,3,30,10,'old','old');
        CREATE TABLE blck_product_variants(source,source_product_id,source_variant_id,product_title,variant_title,vendor,product_type,option1,sku,available,pack_volume_ml,pack_price,price_per_ml,product_url,last_scraped,updated_at,UNIQUE(source,source_variant_id));
        CREATE TABLE blck_variant_price_history(source,source_variant_id,pack_price,price_per_ml,available,recorded_at);
        INSERT INTO blck_product_variants(source,source_product_id,source_variant_id,pack_price,available) VALUES('BLCK','legacy','old',1,1);
        CREATE TABLE recipe_items(ingredient_id);
        INSERT INTO recipe_items VALUES(1);
        """)
        sample=json.loads((Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json").read_text())
        feed={"parents":[sample["parent"]],"variations":sample["variants"]}
        first=rehearse(db,feed)
        second=rehearse(db,feed)
        self.assertEqual(first["matched"],1)
        self.assertEqual(first["variants_upserted"],len(sample["variants"]))
        self.assertEqual(second.get("history_added",0),0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM flavor_reference").fetchone()[0],1)
        self.assertEqual(db.execute("SELECT name FROM flavor_reference").fetchone()[0],"Brown Sugar")
        self.assertEqual(db.execute("SELECT ingredient_id FROM recipe_items").fetchone()[0],1)
        self.assertEqual(db.execute("SELECT available FROM blck_product_variants WHERE source_variant_id='old'").fetchone()[0],1)
        db.close()


class TestWooLiveEntry(unittest.TestCase):
    def test_live_entry_retirement_and_repeat(self):
        import sqlite3
        from tests.test_blck_variant_costing import _schema
        from scrapers.blck_scraper import scrape_vc_flavors
        db=sqlite3.connect(":memory:")
        db.row_factory=sqlite3.Row
        _schema(db)
        db.executescript("""
        CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml,price_raw,unit_size_ml,url,last_scraped);
        INSERT INTO flavor_reference VALUES(1,'TFA','Brown Sugar','Flavor','BLCK',1,3,30,10,'old','old');
        INSERT INTO blck_product_variants(source_product_id,source_variant_id,product_title,vendor,product_type,pack_price,price_per_ml,available)
        VALUES('legacy','old-flavour','Brown Sugar Concentrate','TFA','concentrate',30,3,1),
              ('legacy-base','old-base','VG (Vegetable Glycerine)','BLCK','Base',100,0.1,1);
        """)
        sample=json.loads((Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json").read_text())
        feed={"parents":[sample["parent"]],"variations":sample["variants"]}
        first=scrape_vc_flavors(db,feed=feed)
        self.assertEqual(first["status"],"partial",first)
        self.assertEqual(first["updated"],1)
        self.assertEqual(first["stale_concentrate_offers_retired"],1)
        self.assertEqual(db.execute("SELECT available FROM blck_product_variants WHERE source_variant_id='old-flavour'").fetchone()[0],0)
        self.assertEqual(db.execute("SELECT available FROM blck_product_variants WHERE source_variant_id='old-base'").fetchone()[0],1)
        n=db.execute("SELECT COUNT(*) FROM blck_variant_price_history").fetchone()[0]
        second=scrape_vc_flavors(db,feed=feed)
        self.assertEqual(second["status"],"partial",second)
        self.assertEqual(second["stale_concentrate_offers_retired"],0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM blck_variant_price_history").fetchone()[0],n)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM flavor_reference").fetchone()[0],1)
        invalid=scrape_vc_flavors(db,feed={"parents":[],"variations":[]})
        self.assertEqual(invalid["status"],"error")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM blck_variant_price_history").fetchone()[0],n)
        db.close()


class TestIsolatedFeedValidation(unittest.TestCase):
    def setUp(self):
        import sqlite3
        from tests.test_blck_variant_costing import _schema
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        _schema(self.db)
        self.db.executescript("""
        CREATE TABLE flavor_reference(id INTEGER PRIMARY KEY,brand,name,category,source,active,price_per_ml,price_raw,unit_size_ml,url,last_scraped);
        INSERT INTO flavor_reference VALUES(1,'TFA','Brown Sugar','Flavor','BLCK',1,3,30,10,'old','old');
        INSERT INTO blck_product_variants(source_product_id,source_variant_id,product_title,vendor,product_type,pack_price,price_per_ml,available)
        VALUES('legacy','old-flavour','Brown Sugar Concentrate','TFA','concentrate',30,3,1);
        """)
        self.sample=json.loads((Path(__file__).parent/"fixtures"/"scrapers"/"blck_woocommerce_brown_sugar.json").read_text())

    def tearDown(self):
        self.db.close()

    def feed(self,good=100,bad=1):
        import copy
        parents=[self.sample["parent"]]
        variations=self.sample["variants"]
        # Distinct valid simple candidates; only the original Brown Sugar
        # has a verified existing reference. No candidate may be created.
        for i in range(good-1+bad):
            p=copy.deepcopy(self.sample["parent"])
            p.update(id=100000+i,type="simple",variations=[],attributes=[],
                     name=f"Unique {i} Concentrate 10ml",prices=self.sample["variants"][0]["prices"],
                     is_in_stock=True,is_purchasable=True,is_on_backorder=False)
            if i>=good-1:
                p["brands"]=[]
            parents.append(p)
        return {"parents":parents,"variations":variations}

    def test_small_rejection_quarantined_without_retirement(self):
        from scrapers.blck_scraper import scrape_vc_flavors
        result=scrape_vc_flavors(self.db,feed=self.feed())
        self.assertEqual(result["status"],"partial",result)
        self.assertEqual(result["concentrates_rejected"],1)
        self.assertEqual(result["updated"],1)
        self.assertTrue(result["retirement_deferred_due_to_rejections"])
        self.assertEqual(result["rejection_counts"],{"Missing or ambiguous manufacturer":1})
        self.assertEqual(self.db.execute("SELECT available FROM blck_product_variants WHERE source_variant_id='old-flavour'").fetchone()[0],1)

    def test_excess_rejections_fail_without_writes_and_report_reason(self):
        from scrapers.blck_scraper import scrape_vc_flavors
        result=scrape_vc_flavors(self.db,feed=self.feed(good=1,bad=1))
        self.assertEqual(result["status"],"error",result)
        self.assertEqual(result["concentrates_rejected"],1)
        self.assertEqual(result["rejected_sample"][0]["product_id"],100000)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM blck_product_variants").fetchone()[0],1)

    def test_orphan_still_fails_closed(self):
        import copy
        from scrapers.blck_scraper import scrape_vc_flavors
        feed=self.feed(good=100,bad=0)
        orphan=copy.deepcopy(feed["variations"][0])
        orphan.update(id=999999,parent=999998)
        feed["variations"]=[*feed["variations"],orphan]
        result=scrape_vc_flavors(self.db,feed=feed)
        self.assertEqual(result["status"],"error",result)
        self.assertEqual(result["orphan_variation_sample"],[999999])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM blck_product_variants").fetchone()[0],1)
