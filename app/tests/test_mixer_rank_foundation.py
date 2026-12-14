"""Isolated rank logic and SQLite regression tests, without an app server."""
import os
import sqlite3
import unittest
from unittest.mock import patch
from services import mixer_rank_service as rank


class MixerRankFoundationTest(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
            CREATE TABLE users(id INTEGER PRIMARY KEY,role TEXT);
            INSERT INTO users VALUES(1,'member'),(2,'Old Goat'),(3,'admin'),(4,'Old Goat');
            CREATE TABLE sensory_descriptor_suggestions(requester_id INTEGER,status TEXT,reviewed_by INTEGER);
            CREATE TABLE flavour_requests(requester_id INTEGER,identity_key TEXT,status TEXT,reviewed_by INTEGER);
        """)
        self.db.executescript(rank.SCHEMA)
        self.db_patch = patch.object(rank,"get_db",return_value=self.db)
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.addCleanup(self.db.close)

    def test_migration_idempotence(self):
        self.db.executescript(rank.SCHEMA)
        self.assertEqual(rank.progress(1)["xp"],0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM users").fetchone()[0],4)

    def test_all_thresholds(self):
        for i,(name,threshold) in enumerate(rank.RANKS):
            self.assertEqual(rank.rank_for_xp(threshold)["name"],name)
            if i:
                self.assertEqual(rank.rank_for_xp(threshold-1)["level"],i)
        self.assertEqual(rank.rank_for_xp(999999)["level"],8)
        self.assertEqual(rank.rank_for_xp(1000000)["level"],9)
        self.assertEqual(rank.rank_for_xp(1000000)["name"],"Master Mixer")

    def test_assessment_idempotence(self):
        self.assertFalse(rank.award_safety_assessment(1,["wrong"]*3))
        for _ in range(3):
            self.assertTrue(rank.award_safety_assessment(1,["label","secure","medical"]))
        self.assertEqual(rank.progress(1)["xp"],50)

    def test_approved_only(self):
        self.db.executemany("INSERT INTO sensory_descriptor_suggestions VALUES(?,?,?)",
                            [(1,"added",2),(1,"added",1),(1,"pending",None),(1,"declined",2),(3,"added",2)])
        # Approved contributions are now materialized into the permanent ledger.
        self.assertEqual(rank.progress(1)["xp"],0)
        self.assertEqual(rank.progress(3)["xp"],0)

    def test_preference_boundary(self):
        self.assertEqual(rank.preferred_mode(None),"guided")
        self.db.execute("INSERT INTO mixer_xp_events(user_id,event_key,xp) VALUES(1,'test',49999)")
        self.assertEqual(rank.preferred_mode(1),"guided")
        self.db.execute("UPDATE mixer_xp_events SET xp=50000")
        self.assertEqual(rank.preferred_mode(1),"quick")
        self.db.execute("INSERT INTO mixer_preferences VALUES(1,'guided')")
        self.assertEqual(rank.preferred_mode(1),"guided")

    def test_founder_only_and_no_role_change(self):
        with patch.dict(os.environ,{"TVW_FOUNDER_USER_ID":"2"}):
            for uid in [1,3,4]:
                with self.assertRaises(PermissionError):
                    rank.change_honor(uid,1,"award","test")
            rank.change_honor(2,1,"award","test")
            rank.change_honor(2,1,"award","repeat")
            self.assertEqual(rank.progress(1)["level"],10)
            self.assertEqual(rank.preferred_mode(1),"guided")
            self.assertEqual(self.db.execute("SELECT role FROM users WHERE id=1").fetchone()[0],"member")
            rank.change_honor(2,1,"revoke","test")
            self.assertEqual(rank.progress(1)["level"],1)
            self.assertEqual(self.db.execute("SELECT count(*) FROM mixer_founder_award_audit").fetchone()[0],2)

    def test_fail_closed(self):
        with patch.dict(os.environ,{"TVW_FOUNDER_USER_ID":""}):
            with self.assertRaises(PermissionError):
                rank.change_honor(2,1,"award","test")
