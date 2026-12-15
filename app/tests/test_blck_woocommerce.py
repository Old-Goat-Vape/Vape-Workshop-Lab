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
