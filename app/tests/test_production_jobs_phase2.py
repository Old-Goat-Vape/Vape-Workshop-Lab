"""Lab Production Jobs Phase 1 hardening + Phase 2 pay/costs."""

from __future__ import annotations

import os
import tempfile
import unittest

from bs4 import BeautifulSoup

from app import app as flask_app
from db import get_db
from migrations import run_startup_migrations
from services import guided_mix_session_service, job_quote_estimate, production_job_finance_service as finance
from services import production_job_service as pjs
from services import production_pay_service as pay
from utils.auth import (
    CAP_PRODUCTION_JOBS_MANAGE,
    CAP_PRODUCTION_JOBS_PRODUCE,
    CAP_PRODUCTION_JOBS_VIEW,
    can_access_lab_bridge,
    can_manage_production_jobs,
    can_produce_on_production_jobs,
    grant_user_capability,
    production_jobs_access_level,
)


class ProductionJobsPhase2Tests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "prod_jobs_p2.db")
        flask_app.config["TESTING"] = True
        flask_app.config["DATABASE"] = self.db_path
        flask_app.config["WTF_CSRF_ENABLED"] = False
        flask_app.config["TVW_ENABLE_LAB_MODULES"] = True

        from tests.late_blueprint import register_lab_blueprints_for_tests

        register_lab_blueprints_for_tests(
            flask_app,
            library=True,
            recipes=True,
            mix=True,
            production_jobs=True,
            supplier_prices=True,
            master_admin=True,
        )

        with flask_app.app_context():
            db = get_db()
            schema_path = os.path.join(os.path.dirname(__file__), "..", "schema.sql")
            with open(schema_path, "r", encoding="utf-8") as f:
                db.executescript(f.read())
            run_startup_migrations()
            db.execute(
                "INSERT INTO users (id, username, password_hash, role, status) "
                "VALUES (1, 'Wynand', 'x', 'Old Goat', 'Active')"
            )
            db.execute(
                "INSERT INTO users (id, username, password_hash, role, status) "
                "VALUES (2, 'Riku', 'x', 'member', 'Active')"
            )
            db.execute(
                "INSERT INTO flavor_reference (id, brand, name, category, density, price_per_ml, active) "
                "VALUES (101, 'INW', 'Biscuit', 'Flavor', 1.036, 1.0, 1)"
            )
            db.execute(
                "INSERT INTO recipes (id, name, recipe_code, status, created_by, current_version_id, visibility) "
                "VALUES (10, 'Yogi the Pink', 'YOGI', 'Production', 1, 100, 'private')"
            )
            db.execute(
                "INSERT INTO recipe_versions (id, recipe_id, version_number, target_vg_pg_ratio, total_flavor_percent) "
                "VALUES (100, 10, '1.3', '70/30', 10.0)"
            )
            db.execute(
                "INSERT INTO recipe_items (version_id, ingredient_id, amount_percent) VALUES (100, 101, 8.0)"
            )
            db.commit()
            grant_user_capability(2, CAP_PRODUCTION_JOBS_VIEW)
            grant_user_capability(2, CAP_PRODUCTION_JOBS_PRODUCE)

        self.client = flask_app.test_client()

    def tearDown(self):
        self.temp_dir.cleanup()

    def _trinidad(self, *, size=120.0, count=30) -> tuple[int, int]:
        job_id = pjs.create_job(name="Trinidad", job_type="customer_order", created_by_user_id=1)
        jr_id = pjs.add_recipe_to_job(
            job_id=job_id,
            recipe_id=10,
            recipe_version_id=100,
            target_bottle_size_ml=size,
            target_bottle_count=count,
            mix_target_nic_mg_ml=3.0,
            mix_pg_ratio=30,
            mix_vg_ratio=70,
        )
        return job_id, jr_id

    def test_identity_operator_is_logged_in_user(self):
        with flask_app.app_context():
            _job_id, jr_id = self._trinidad()
            a = pjs.start_job_linked_mix(job_recipe_id=jr_id, operator_user_id=1, bottle_count=1)
            b = pjs.start_job_linked_mix(job_recipe_id=jr_id, operator_user_id=2, bottle_count=1)
            self.assertEqual(
                int(get_db().execute(
                    "SELECT operator_user_id FROM production_job_batches WHERE id=?",
                    (a["batch_id"],),
                ).fetchone()["operator_user_id"]),
                1,
            )
            self.assertEqual(
                int(get_db().execute(
                    "SELECT operator_user_id FROM production_job_batches WHERE id=?",
                    (b["batch_id"],),
                ).fetchone()["operator_user_id"]),
                2,
            )

    def test_job_start_defaults_to_unallocated_bottles_and_can_resume(self):
        with flask_app.app_context():
            job_id, recipe_id = self._trinidad(count=10)
        with self.client.session_transaction() as state:
            state.update(user_id=1, username="Wynand", role="Old Goat")
        path = f"/lab/production-jobs/{job_id}"
        start = f"{path}/recipes/{recipe_id}/mix"
        page = BeautifulSoup(self.client.get(start).data, "html.parser")
        self.assertEqual(page.select_one("input[name=bottle_mode][checked]")["value"], "remaining")
        self.assertIn("All 10 still to start", page.get_text(" ", strip=True))
        self.assertEqual(self.client.post(start, data={"bottle_mode": "5"}).status_code, 302)
        page = BeautifulSoup(self.client.get(start).data, "html.parser")
        self.assertIn("All 5 still to start", page.get_text(" ", strip=True))
        production = self.client.get(path + "?tab=production")
        self.assertIn(b"Resume batch", production.data)
        self.assertEqual(self.client.post(start, data={"bottle_mode": "remaining"}).status_code, 302)
        self.assertNotIn(b"Start production batch", self.client.post(start, data={"bottle_mode": "remaining"}).data)
        with flask_app.app_context():
            batches = pjs.list_job_batches(job_id)
            self.assertEqual([batch["target_bottles"] for batch in batches], [5, 5])
            for batch in batches:
                pjs.complete_batch_for_guided_session(mix_session_id=batch["guided_mix_session_id"])
        self.assertIn(b"Steep time needed for 2 batches", self.client.get(path).data)
        self.assertNotIn(b"Ready to hand over", self.client.get(path).data)
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE batch_steeping SET steep_days = 0 WHERE session_id = ?",
                       (batches[0]["guided_mix_session_id"],))
            db.execute("UPDATE batch_steeping SET steep_days = 7 WHERE session_id = ?",
                       (batches[1]["guided_mix_session_id"],))
            db.commit()
        self.assertIn(b"Latest batch finishes steeping", self.client.get(path).data)
        self.assertIn(b"Batch steep plan", self.client.get(path + "?tab=production").data)
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE production_job_batches SET completed_at = datetime('now', '-8 days') WHERE id = ?",
                       (batches[1]["id"],))
            db.commit()
        self.assertIn(b"Ready for a final check", self.client.get(path).data)
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE batch_steeping SET steep_days = 0 WHERE session_id = ?",
                       (batches[1]["guided_mix_session_id"],))
            db.commit()
        self.assertIn(b"Order ready to hand over", self.client.get(path).data)
        self.assertNotIn(b"Start production batch", self.client.get(start).data)

    def test_final_check_waits_for_both_recipes_and_allows_an_extra_day(self):
        with flask_app.app_context():
            job_id, first_recipe = self._trinidad(size=30, count=10)
            second_recipe = pjs.add_recipe_to_job(
                job_id=job_id, recipe_id=10, recipe_version_id=100,
                target_bottle_size_ml=120, target_bottle_count=7,
            )
            batches = [
                pjs.start_job_linked_mix(job_recipe_id=recipe_id, operator_user_id=1, bottle_count=count)
                for recipe_id, count in [(first_recipe, 10), (second_recipe, 7)]
            ]
            db = get_db()
            for batch, days in zip(batches, [3, 7]):
                pjs.complete_batch_for_guided_session(mix_session_id=batch["mix_session_id"])
                db.execute("UPDATE batch_steeping SET steep_days = ? WHERE session_id = ?", (days, batch["mix_session_id"]))
                db.execute("UPDATE production_job_batches SET completed_at = datetime('now', '-4 days') WHERE id = ?",
                           (batch["batch_id"],))
            db.commit()
        with self.client.session_transaction() as state:
            state.update(user_id=1, username="Wynand", role="Old Goat")
        path = f"/lab/production-jobs/{job_id}"
        first = f"{path}/batches/{batches[0]['batch_id']}/final-check"
        second = f"{path}/batches/{batches[1]['batch_id']}/final-check"
        page = self.client.get(path)
        self.assertIn(b"More time (+1 day)", page.data)
        self.assertIn(b"Latest batch finishes steeping", page.data)
        with self.client.session_transaction() as state:
            token = state["job_order_token"]
        self.assertEqual(self.client.post(first, data={"action": "release"}).status_code, 403)
        self.client.post(second, data={"action": "release", "token": token})
        self.client.post(first, data={"action": "hold", "token": token})
        with flask_app.app_context():
            db = get_db()
            pending = {batch["id"]: batch for batch in pjs.list_job_batches(job_id)}
            self.assertIsNone(pending[batches[1]["batch_id"]]["released_at"])
            self.assertTrue(pending[batches[0]["batch_id"]]["steeping"])
            db.execute("UPDATE production_job_batches SET steep_hold_until = datetime('now', '-1 hour') WHERE id = ?",
                       (batches[0]["batch_id"],))
            db.commit()
        self.client.post(first, data={"action": "release", "token": token})
        self.assertNotIn(b"Order ready to hand over", self.client.get(path).data)
        with flask_app.app_context():
            db = get_db()
            db.execute("UPDATE production_job_batches SET completed_at = datetime('now', '-8 days') WHERE id = ?",
                       (batches[1]["batch_id"],))
            db.commit()
        self.client.post(second, data={"action": "release", "token": token})
        page = BeautifulSoup(self.client.get(path).data, "html.parser")
        self.assertIn("Order ready to hand over · 17 bottles", page.get_text(" ", strip=True))

    def test_manager_can_save_menu_quote_and_record_completed_sale(self):
        with flask_app.app_context():
            job_id, recipe_id = self._trinidad(count=7)
            grant_user_capability(2, CAP_PRODUCTION_JOBS_MANAGE)
        with self.client.session_transaction() as state:
            state.update(user_id=2, username="Riku", role="member")
        path = f"/lab/production-jobs/{job_id}"
        response = self.client.get(path)
        self.assertNotIn(b"job-quote-profit", response.data)
        self.assertNotIn(b"Costs recorded", response.data)
        self.assertEqual(self.client.get(path + "?tab=costs").status_code, 302)
        page = BeautifulSoup(response.data, "html.parser")
        quote = page.select_one("#save-customer-quote")
        fields = {field["name"]: field["value"] for field in quote.select("input")}
        self.assertEqual(fields["amount"], "1540.00")
        self.assertEqual(self.client.post(quote["action"], data={**fields, "token": ""}).status_code, 403)
        self.assertEqual(self.client.post(quote["action"], data=fields).status_code, 302)
        self.client.post(quote["action"], data={**fields, "action": "sale"})
        with flask_app.app_context():
            self.assertEqual(pjs.get_job(job_id)["revenue_mode"], "none")
            batch = pjs.start_job_linked_mix(job_recipe_id=recipe_id, operator_user_id=2, bottle_count=7)
            pjs.complete_batch_for_guided_session(mix_session_id=batch["mix_session_id"])
        self.assertNotIn(b'id="record-quoted-sale"', self.client.get(path).data)
        self.client.post(quote["action"], data={**fields, "action": "sale"})
        with flask_app.app_context():
            self.assertEqual(pjs.get_job(job_id)["revenue_mode"], "none")
            db = get_db()
            db.execute("UPDATE batch_steeping SET steep_days = 0 WHERE session_id = ?", (batch["mix_session_id"],))
            db.commit()
        page = BeautifulSoup(self.client.get(path).data, "html.parser")
        sale = page.select_one("#record-quoted-sale")
        fields = {field["name"]: field["value"] for field in sale.select("input")}
        self.client.post(sale["action"], data={**fields, "amount": "1500"})
        with flask_app.app_context():
            self.assertEqual(pjs.get_job(job_id)["revenue_mode"], "none")
        self.client.post(sale["action"], data=fields)
        with flask_app.app_context():
            self.assertEqual(pjs.get_job(job_id)["status"], "complete")
            self.assertEqual(pjs.get_job(job_id)["revenue_amount"], 1540)
        sold = self.client.get(path).data
        self.assertIn(b"Sale recorded", sold)
        self.assertNotIn(b"Order ready to hand over", sold)

    def test_job_uses_shared_stock_and_costs_only_the_quantity_consumed(self):
        with flask_app.app_context():
            db = get_db()
            db.execute("INSERT INTO library_items (reference_id, current_stock, cost_per_unit) VALUES (101, 10, 2)")
            job_id, recipe_id = self._trinidad(size=30, count=7)
            row = next(row for row in pjs.list_job_inventory(job_id) if row["ingredient_id"] == 101)
            self.assertEqual(row["shelf_ml"], 10)
            self.assertAlmostEqual(row["still_to_buy_ml"], 6.8)
            estimate = job_quote_estimate.estimate_job(
                pjs.get_job(job_id), pjs.list_job_recipes(job_id), pjs.list_job_inventory(job_id),
            )
            biscuit_estimate = next(line for line in estimate["rows"] if line["key"] == f'ingredient-{row["id"]}')
            self.assertEqual(biscuit_estimate["amount"], 2680)
            finance.record_job_purchase(job_id=job_id, inventory_id=row["id"], quantity_ml=10,
                                        total_paid=30, recorded_by_user_id=1)
            batch = pjs.start_job_linked_mix(job_recipe_id=recipe_id, operator_user_id=1, bottle_count=7)
            self.assertTrue(pjs.complete_batch_for_guided_session(mix_session_id=batch["mix_session_id"])["posted"])
            self.assertFalse(pjs.complete_batch_for_guided_session(mix_session_id=batch["mix_session_id"])["posted"])
            self.assertEqual(db.execute("SELECT current_stock FROM library_items WHERE reference_id = 101").fetchone()[0], 0)
            costs = finance.ingredients_consumed_cost(job_id)
            biscuit = next(line for line in costs["lines"] if line["ingredient_id"] == 101)
            self.assertAlmostEqual(biscuit["shared_used_ml"], 10)
            self.assertAlmostEqual(biscuit["consumed_cost"], 40.4)
            self.assertAlmostEqual(biscuit["remaining_ml"], 3.2)
            self.assertEqual(biscuit["still_to_buy_ml"], 0)
            self.assertEqual(biscuit["unpriced_ml"], 0)
            self.assertAlmostEqual(costs["cash_spent_on_inventory"], 30)

    def test_job_preserves_zero_vg_in_estimate_and_consumption(self):
        with flask_app.app_context():
            job_id = pjs.create_job(name="Zero VG", created_by_user_id=1)
            recipe_id = pjs.add_recipe_to_job(
                job_id=job_id, recipe_id=10, recipe_version_id=100, target_bottle_size_ml=30,
                target_bottle_count=1, mix_pg_ratio=100, mix_vg_ratio=0,
            )
            self.assertEqual(pjs.job_recipe_mix_totals(pjs.get_job_recipe(recipe_id))["vg_ml"], 0)
            self.assertFalse(any(row["ingredient_type"] == "vg" for row in pjs.list_job_inventory(job_id)))
            batch = pjs.start_job_linked_mix(job_recipe_id=recipe_id, operator_user_id=1, bottle_count=1)
            pjs.complete_batch_for_guided_session(mix_session_id=batch["mix_session_id"])
            self.assertAlmostEqual(sum(row["used_ml"] for row in pjs.list_job_inventory(job_id)), 30)

    def test_riku_permissions_no_manage_no_lab_bridge(self):
        with flask_app.app_context():
            self.assertEqual(production_jobs_access_level("member", 2), "produce")
            self.assertTrue(can_produce_on_production_jobs("member", 2))
            self.assertFalse(can_manage_production_jobs("member", 2))
            self.assertFalse(can_access_lab_bridge("member"))
            # Manage capability not granted
            caps = {
                r["capability"]
                for r in get_db().execute(
                    "SELECT capability FROM user_capabilities WHERE user_id=2"
                ).fetchall()
            }
            self.assertIn(CAP_PRODUCTION_JOBS_PRODUCE, caps)
            self.assertNotIn(CAP_PRODUCTION_JOBS_MANAGE, caps)

    def test_production_credit_120_and_30(self):
        with flask_app.app_context():
            job120, jr120 = self._trinidad(size=120, count=30)
            started = pjs.start_job_linked_mix(job_recipe_id=jr120, operator_user_id=2, bottle_count=10)
            pjs.complete_batch_for_guided_session(mix_session_id=int(started["mix_session_id"]))
            summary = pay.earnings_summary_for_user(user_id=2)
            self.assertAlmostEqual(summary["total_earned"], 50.0)

            job30, jr30 = self._trinidad(size=30, count=20)
            get_db().execute("UPDATE production_jobs SET name='Poison Rally' WHERE id=?", (job30,))
            get_db().commit()
            s2 = pjs.start_job_linked_mix(job_recipe_id=jr30, operator_user_id=2, bottle_count=10)
            pjs.complete_batch_for_guided_session(mix_session_id=int(s2["mix_session_id"]))
            summary2 = pay.earnings_summary_for_user(user_id=2)
            self.assertAlmostEqual(summary2["total_earned"], 80.0)  # 50 + 30

    def test_cancelled_batch_no_credit(self):
        with flask_app.app_context():
            _job, jr = self._trinidad()
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=2, bottle_count=10)
            pjs.cancel_batch(batch_id=int(started["batch_id"]), cancelled_by_user_id=2)
            row = get_db().execute(
                "SELECT status, cancelled_at FROM production_job_batches WHERE id=?",
                (started["batch_id"],),
            ).fetchone()
            self.assertEqual(row["status"], "cancelled")
            self.assertIsNotNone(row["cancelled_at"])
            self.assertAlmostEqual(pay.earnings_summary_for_user(user_id=2)["total_earned"], 0.0)

    def test_duplicate_completion_no_duplicate_credit(self):
        with flask_app.app_context():
            _job, jr = self._trinidad()
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=2, bottle_count=10)
            sid = int(started["mix_session_id"])
            pjs.complete_batch_for_guided_session(mix_session_id=sid)
            pjs.complete_batch_for_guided_session(mix_session_id=sid)
            n = get_db().execute(
                "SELECT COUNT(1) AS c FROM production_job_credits WHERE user_id=2"
            ).fetchone()["c"]
            self.assertEqual(int(n), 1)
            self.assertAlmostEqual(pay.earnings_summary_for_user(user_id=2)["total_earned"], 50.0)

    def test_payment_ledger_partial(self):
        with flask_app.app_context():
            job_id, jr = self._trinidad()
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=2, bottle_count=10)
            pjs.complete_batch_for_guided_session(mix_session_id=int(started["mix_session_id"]))
            pay.record_payment(user_id=2, amount=30, recorded_by_user_id=1, production_job_id=job_id)
            summary = pay.earnings_summary_for_user(user_id=2)
            self.assertAlmostEqual(summary["total_earned"], 50.0)
            self.assertAlmostEqual(summary["total_paid"], 30.0)
            self.assertAlmostEqual(summary["total_owed"], 20.0)
            pay.record_payment(user_id=2, amount=10, recorded_by_user_id=1)
            summary2 = pay.earnings_summary_for_user(user_id=2)
            self.assertAlmostEqual(summary2["total_paid"], 40.0)
            self.assertAlmostEqual(summary2["total_owed"], 10.0)
            self.assertEqual(len(summary2["payments"]), 2)

    def test_purchases_and_financials(self):
        with flask_app.app_context():
            job_id, jr = self._trinidad()
            inv = pjs.list_job_inventory(job_id)
            vg = next(x for x in inv if x["ingredient_type"] == "vg")
            finance.record_job_purchase(
                job_id=job_id,
                inventory_id=int(vg["id"]),
                quantity_ml=10000,
                pack_count=2,
                pack_size_ml=5000,
                pack_price=369,
                total_paid=738,
                source="BLCK",
                recorded_by_user_id=1,
            )
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=2, bottle_count=10)
            pjs.complete_batch_for_guided_session(mix_session_id=int(started["mix_session_id"]))
            finance.update_job_revenue(
                job_id=job_id, revenue_mode="customer_order", revenue_amount=19800
            )
            finance.update_job_referral(
                job_id=job_id, referral_label="Jaco", referral_mode="percent", referral_value=5
            )
            finance.add_job_expense(
                job_id=job_id,
                category="shipping",
                description="Courier",
                amount=1200,
                recorded_by_user_id=1,
            )
            fin = finance.job_financial_summary(job_id)
            self.assertAlmostEqual(fin["revenue"], 19800.0)
            self.assertAlmostEqual(fin["referral"]["amount"], 990.0)
            self.assertAlmostEqual(fin["shipping_packing"], 1200.0)
            self.assertAlmostEqual(fin["production_pay"], 50.0)
            self.assertGreater(fin["cash_spent_on_inventory"], 0)
            self.assertAlmostEqual(fin["old_goat_profit"], fin["revenue"] - fin["total_fulfilment_cost"])

    def test_personal_mix_isolation_financials(self):
        with flask_app.app_context():
            job_id, jr = self._trinidad()
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=2, bottle_count=10)
            pjs.complete_batch_for_guided_session(mix_session_id=int(started["mix_session_id"]))
            before = pay.earnings_summary_for_user(user_id=2)
            before_fin = finance.job_financial_summary(job_id)

            sid, _, _ = guided_mix_session_service.create_guided_mix_session(
                user_id=1,
                recipe_id=10,
                requested_version_id=100,
                target_ml=120,
                target_nic_mg_ml=3,
                nic_base_mg_ml=100,
                pg_ratio=30,
                vg_ratio=70,
                nicotine_carrier="PG",
            )
            row = get_db().execute(
                "SELECT production_job_id FROM mix_sessions WHERE id=?", (sid,)
            ).fetchone()
            self.assertIsNone(row["production_job_id"])
            after = pay.earnings_summary_for_user(user_id=2)
            after_fin = finance.job_financial_summary(job_id)
            self.assertAlmostEqual(before["total_earned"], after["total_earned"])
            self.assertAlmostEqual(before_fin["production_pay"], after_fin["production_pay"])
            overview = pjs.job_overview(job_id)
            self.assertAlmostEqual(overview["completed_bottles"], 10.0)

    def test_owner_labour_tracked_not_owed(self):
        with flask_app.app_context():
            _job, jr = self._trinidad()
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=1, bottle_count=10)
            pjs.complete_batch_for_guided_session(mix_session_id=int(started["mix_session_id"]))
            # Wynand/Old Goat credits are owner labour — not in helper earnings
            self.assertAlmostEqual(pay.earnings_summary_for_user(user_id=1)["total_earned"], 0.0)
            credit = get_db().execute(
                "SELECT labour_kind, amount FROM production_job_credits WHERE user_id=1"
            ).fetchone()
            self.assertEqual(credit["labour_kind"], "owner")
            self.assertAlmostEqual(float(credit["amount"]), 50.0)

    def test_cancel_from_session_helper(self):
        with flask_app.app_context():
            job_id, jr = self._trinidad()
            started = pjs.start_job_linked_mix(job_recipe_id=jr, operator_user_id=2, bottle_count=5)
            result = pjs.cancel_batch_for_guided_session(
                mix_session_id=int(started["mix_session_id"]),
                cancelled_by_user_id=2,
            )
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(int(result["production_job_id"]), job_id)
            self.assertAlmostEqual(pjs.job_overview(job_id)["completed_bottles"], 0.0)


if __name__ == "__main__":
    unittest.main()
