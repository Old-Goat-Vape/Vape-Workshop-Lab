import sqlite3
import unittest
from unittest.mock import patch
from services import achievement_service as svc

class AchievementCabinetTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""CREATE TABLE users(
                id INTEGER PRIMARY KEY,
                username TEXT,
                role TEXT DEFAULT 'member',
                status TEXT DEFAULT 'Active');
            INSERT INTO users(id, username) VALUES (1,'member-one'),(2,'founder'),(3,'member-three');
            CREATE TABLE mixer_xp_events(user_id INTEGER,event_key TEXT,xp INTEGER,created_at TEXT);
            CREATE TABLE flavour_requests(requester_id INTEGER,identity_key TEXT,status TEXT,reviewed_by INTEGER,reviewed_at TEXT,created_at TEXT);
            CREATE TABLE sensory_descriptor_suggestions(requester_id INTEGER,resolved_id TEXT,status TEXT,reviewed_by INTEGER,reviewed_at TEXT,created_at TEXT);
        """)
        self.db.executescript(svc.SCHEMA)
        self.addCleanup(self.db.close)
        for p in (patch.object(svc,"get_db",return_value=self.db),patch.dict("os.environ",{"TVW_FOUNDER_USER_ID":"2"})):
            p.start()
            self.addCleanup(p.stop)
    def test_secrets_and_idempotent_unlock(self):
        self.assertNotIn("human-search-engine",[a["key"] for a in svc.cabinet(1,own=True)["locked"]])
        self.db.executemany("INSERT INTO sensory_descriptor_suggestions VALUES(?,?,'added',2,NULL,'2026-12-07')",[(1,str(i)) for i in range(5)])
        self.db.commit()
        self.assertEqual(set(svc.refresh(1)),{"wordsmith","human-search-engine"})
        self.assertEqual(svc.refresh(1),[])
        self.assertEqual(len(svc.cabinet(1)["earned"]),2)
    def test_retired_and_founder_only(self):
        with self.assertRaises(PermissionError):
            svc.grant(3,1,"founding-herd")
        self.assertTrue(svc.grant(2,1,"founding-herd"))
        self.assertFalse(svc.grant(2,1,"founding-herd"))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0], 1)
        self.assertEqual(svc.cabinet(1)["earned"][0]["serial"], 1)
        svc.retire(2,"founding-herd")
        self.assertFalse(svc.grant(2,3,"founding-herd"))
        self.assertEqual(svc.cabinet(1)["earned"][0]["retired"],1)
        self.db.executescript(svc.SCHEMA)
        self.assertEqual(svc.cabinet(1)["earned"][0]["retired"],1)

    def test_badge_collector_unlocks_at_fifty_one_other_badges(self):
        key = svc.BADGE_COLLECTOR
        self.assertNotIn(key, {badge["key"] for badge in svc.cabinet(1, own=True)["locked"]})
        self.assertFalse(svc.grant(2, 1, key))
        self.db.executemany("""INSERT INTO achievement_definitions
            (key,name,description,message,rarity,artwork,metric,threshold,secret,retired)
            VALUES(?,?,'desc','message','common','star','manual',1,1,1)""",
            [(f"badge-{i}", f"Badge {i}") for i in range(49)])
        self.db.executemany("INSERT INTO achievement_unlocks(user_id,achievement_key) VALUES(1,?)",
                            [(f"badge-{i}",) for i in range(49)] + [("forgetful-bastard",)])
        self.db.commit()
        self.assertEqual(svc.refresh(1), [])
        self.assertEqual(len(svc.cabinet(1, own=True)["earned"]), 50)
        self.db.execute("INSERT INTO mixer_xp_events VALUES(1,'safety-assessment-v1',25,'2026-12-08')")
        self.db.commit()
        self.assertEqual(svc.refresh(1), ["safety-first", key])
        self.assertEqual(svc.refresh(1), [])
        self.assertEqual(len(svc.cabinet(1, own=True)["earned"]), 52)
        self.assertEqual(self.db.execute("SELECT SUM(xp) FROM mixer_xp_events WHERE user_id=1").fetchone()[0], 25)

    def test_pins_and_ownership(self):
        svc.grant(2,1,"founding-herd")
        svc.save_pins(1,["founding-herd"])
        self.assertEqual(len(svc.cabinet(1)["pinned"]),1)
        with self.assertRaises(ValueError):
            svc.save_pins(3,["founding-herd"])
        svc.save_pins(1,[])
        self.assertFalse(svc.cabinet(1)["pinned"])
    def test_new_definition_and_no_self_review(self):
        data=dict(key="new-helper",name="New helper",description="Verified catalogue contribution",message="Well done",rarity="rare",artwork="star",metric="catalogue",threshold="1",secret="1")
        with self.assertRaises(PermissionError):svc.create(3,data)
        svc.create(2,data)
        self.db.execute("INSERT INTO flavour_requests VALUES(1,'test','added',1,NULL,'2026-12-07')")
        self.db.commit()
        self.assertEqual(svc.refresh(1),[])
        self.db.execute("UPDATE flavour_requests SET reviewed_by=2")
        self.db.commit()
        self.assertEqual(set(svc.refresh(1)),{"catalogue-helper","new-helper"})
        # XP history reads only the ledger. The real approval-to-ledger
        # path is exercised by WorkshopXPTests.test_approval_history_and_sensory_feedback.
        self.assertEqual(svc.xp_history(1),[])
        self.db.execute("INSERT INTO mixer_xp_events VALUES(1,'catalogue:test',25,'2026-12-07')")
        self.db.commit()
        self.assertEqual(svc.xp_history(1)[0]["xp"],25)

    def test_founding_herd_rejects_guests_bots_and_service_accounts(self):
        self.db.executemany(
            "INSERT INTO users(id, username, role, status) VALUES(?,?,?, 'Active')",
            [
                (4, "tvw_admin", "admin",),
                (5, "guest", "member"),
                (6, "helper-bot", "bot"),
                (7, "local-dev", "development"),
            ],
        )
        for user_id in (4, 5, 6, 7, 99):
            with self.assertRaises(ValueError):
                svc.grant(2, user_id, "founding-herd")
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0], 0)

    def test_deleted_account_never_releases_its_serial(self):
        self.assertTrue(svc.grant(2, 1, "founding-herd"))
        self.db.execute("DELETE FROM users WHERE id=1")
        self.db.commit()
        kept = self.db.execute(
            "SELECT serial, user_id, username_snapshot FROM founding_herd_serials"
        ).fetchone()
        self.assertEqual((kept["serial"], kept["user_id"], kept["username_snapshot"]), (1, None, "member-one"))
        self.assertTrue(svc.grant(2, 3, "founding-herd"))
        self.assertEqual(
            [tuple(row) for row in self.db.execute(
                "SELECT serial, user_id FROM founding_herd_serials ORDER BY serial"
            )],
            [(1, None), (2, 3)],
        )

    def test_hundredth_award_retires_and_founder_cannot_add_a_101st(self):
        self.db.executemany(
            "INSERT INTO users(id, username, role, status) VALUES(?,?, 'member', 'Active')",
            [(user_id, f"member-{user_id}") for user_id in range(4, 104)],
        )
        awarded = [1, *range(3, 101)]
        self.assertEqual(len(awarded), 99)
        for user_id in awarded:
            self.assertTrue(svc.grant(2, user_id, "founding-herd"))
        self.assertTrue(svc.grant(2, 101, "founding-herd"))
        self.assertEqual(svc.founding_places()["allocated"], 100)
        self.assertEqual(
            self.db.execute("SELECT serial FROM founding_herd_serials WHERE user_id=101").fetchone()[0],
            100,
        )
        self.assertEqual(
            self.db.execute("SELECT retired FROM achievement_definitions WHERE key='founding-herd'").fetchone()[0],
            1,
        )
        self.db.execute("UPDATE achievement_definitions SET retired=0 WHERE key='founding-herd'")
        self.db.commit()
        with self.assertRaises(ValueError):
            svc.grant(2, 102, "founding-herd")
        with self.assertRaises(sqlite3.IntegrityError) as failure:
            self.db.execute(
                "INSERT INTO founding_herd_serials(serial, user_id, username_snapshot) VALUES(1, 102, 'overflow')"
            )
        self.assertIn("limited to 100", str(failure.exception).lower())
        self.assertEqual(svc.founding_places()["allocated"], 100)

    def test_concurrent_allocation_stops_at_one_hundred(self):
        import os
        import tempfile
        import threading

        handle, path = tempfile.mkstemp(suffix=".db")
        os.close(handle)
        self.addCleanup(lambda: os.path.exists(path) and os.remove(path))
        setup = sqlite3.connect(path)
        setup.row_factory = sqlite3.Row
        setup.execute("PRAGMA foreign_keys=ON")
        setup.executescript("""
            CREATE TABLE users(
                id INTEGER PRIMARY KEY,
                username TEXT,
                role TEXT DEFAULT 'member',
                status TEXT DEFAULT 'Active');
            INSERT INTO users(id, username) VALUES (2, 'founder');
        """)
        setup.executemany(
            "INSERT INTO users(id, username, role, status) VALUES(?,?, 'member', 'Active')",
            [(user_id, f"member-{user_id}") for user_id in range(1, 103) if user_id != 2],
        )
        setup.executescript(svc.SCHEMA)
        setup.close()

        def connect():
            connection = sqlite3.connect(path, timeout=10)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            return connection

        first = connect()
        for user_id in [1, *range(3, 101)]:
            self.assertTrue(svc._grant_founding_herd(first, 2, user_id))
        first.close()
        barrier = threading.Barrier(2)
        results = []

        def attempt(user_id):
            connection = connect()
            barrier.wait()
            try:
                results.append(svc._grant_founding_herd(connection, 2, user_id))
            except ValueError as exc:
                results.append(exc)
            finally:
                connection.close()

        threads = [threading.Thread(target=attempt, args=(user_id,)) for user_id in (101, 102)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(results), 2)
        self.assertEqual(sum(result is True for result in results), 1)
        self.assertEqual(sum(isinstance(result, ValueError) for result in results), 1)
        check = connect()
        self.assertEqual(check.execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0], 100)
        self.assertEqual(check.execute("SELECT COUNT(DISTINCT serial) FROM founding_herd_serials").fetchone()[0], 100)
        self.assertEqual(check.execute("SELECT retired FROM achievement_definitions WHERE key='founding-herd'").fetchone()[0], 1)
        check.close()

    def test_existing_awards_are_serialised_without_guessing_registration_order(self):
        self.db.execute("ALTER TABLE users ADD COLUMN created_at TEXT")
        self.db.execute(
            "INSERT INTO users(id, username, role, status, created_at) VALUES(4, 'earliest-beta', 'member', 'Active', '2020-01-01')"
        )
        self.db.execute(
            "INSERT INTO users(id, username, role, status) VALUES(5, 'tvw_admin', 'admin', 'Active')"
        )
        self.db.executemany(
            """INSERT INTO achievement_unlocks(user_id, achievement_key, unlocked_at, awarded_by)
               VALUES(?, 'founding-herd', ?, 2)""",
            [(3, "2026-02-01"), (1, "2026-01-01"), (5, "2026-01-15")],
        )
        self.db.execute("UPDATE users SET created_at='2024-01-01' WHERE id=4")
        self.db.commit()
        before = [
            tuple(row) for row in self.db.execute(
                "SELECT user_id FROM achievement_unlocks WHERE achievement_key='founding-herd' ORDER BY user_id"
            )
        ]
        svc.preserve_existing_founding_awards(self.db)
        first = [
            tuple(row) for row in self.db.execute(
                "SELECT serial, user_id, username_snapshot FROM founding_herd_serials ORDER BY serial"
            )
        ]
        self.db.executescript(svc.SCHEMA)
        svc.preserve_existing_founding_awards(self.db)
        second = [
            tuple(row) for row in self.db.execute(
                "SELECT serial, user_id, username_snapshot FROM founding_herd_serials ORDER BY serial"
            )
        ]
        self.assertEqual(first, [(1, 1, "member-one"), (2, 3, "member-three")])
        self.assertEqual(second, first)
        self.assertEqual(
            [tuple(row) for row in self.db.execute(
                "SELECT user_id FROM achievement_unlocks WHERE achievement_key='founding-herd' ORDER BY user_id"
            )],
            before,
        )
        self.assertIsNone(
            self.db.execute("SELECT 1 FROM achievement_unlocks WHERE user_id=4 AND achievement_key='founding-herd'").fetchone()
        )
