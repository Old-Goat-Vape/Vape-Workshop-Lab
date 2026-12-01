import unittest
from bs4 import BeautifulSoup
from tests import test_flavour_search as base
from app import app as flask_app
from db import get_db
from models import recipes_repo, tvw_admin_repo
from config.canonical_library_brands import canonical_library_brand

class ManufacturerFilterTests(unittest.TestCase):
    setUp = base.FlavourSearchTests.setUp
    tearDown = base.FlavourSearchTests.tearDown

    def test_alias_filters_include_unmerged_rows(self):
        with flask_app.app_context():
            db = get_db()
            for i, brand in enumerate(['FA', 'Flavor Art', 'FlavourArt', 'VT', 'VTA', 'Vape Train Australia', 'SSA', 'Sobucky Super Aromas', 'CAP', 'CAP (SL)'], 500):
                db.execute("INSERT INTO flavours(id,brand,canonical_name,category) VALUES(?,?,?,'Flavor')", (i, brand, 'Test flavour ' + str(i)))
            db.commit()
            for get_options in [recipes_repo.fetch_tvw_flavour_manufacturers, tvw_admin_repo.list_flavour_manufacturers]:
                options = get_options()
                for name in ['FA', 'VT', 'SSA']:
                    self.assertEqual(options.count(name), 1)
                self.assertNotIn('Flavor Art', options)
                self.assertNotIn('VTA', options)
                self.assertIn('CAP (SL)', options)
            for query, count in [('FA', 3), ('Flavor Art', 3), ('VTA', 3), ('VT', 3), ('SSA', 2), ('CAP', 1), ('CAP (SL)', 1)]:
                for fetch in [recipes_repo.fetch_tvw_flavours, tvw_admin_repo.list_flavour_moderation_rows, tvw_admin_repo.list_flavour_identity_cleanup_rows]:
                    _, total = fetch(manufacturer=query)
                    self.assertEqual(total, count, (query, fetch.__name__))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM flavours WHERE id>=500').fetchone()[0], 10)
        response = self.client.get('/flavours?manufacturer=Flavor+Art')
        self.assertEqual(response.status_code, 200)
        selected = BeautifulSoup(response.data, 'html.parser').select_one('select[name="manufacturer"] option[selected]')
        self.assertEqual(selected.get('value', selected.get_text(strip=True)), 'FA')

    def test_unknown_brands_and_lines_stay_distinct(self):
        for alias, expected in [('flavour art', 'FA'), ('VTA', 'VT'), ('Sobucky Super Aromas', 'SSA'), ('Flavor West', 'FW'), ('Wonder Flavours', 'WF'), ('Inawera', 'INW'), ('Capella Silver Line', 'CAP (SL)'), ('Capella', 'CAP'), ('An Unknown Maker', 'An Unknown Maker')]:
            self.assertEqual(canonical_library_brand(alias), expected)
