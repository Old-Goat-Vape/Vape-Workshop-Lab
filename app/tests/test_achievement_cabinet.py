import sqlite3
import unittest
from unittest.mock import patch
from services import achievement_service as svc

class AchievementCabinetTests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(":memory:")
        self.db.row_factory=sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""CREATE TABLE users(id INTEGER PRIMARY KEY);
            INSERT INTO users VALUES(1),(2),(3);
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
        svc.retire(2,"founding-herd")
        self.assertFalse(svc.grant(2,3,"founding-herd"))
        self.assertEqual(svc.cabinet(1)["earned"][0]["retired"],1)
        self.db.executescript(svc.SCHEMA)
        self.assertEqual(svc.cabinet(1)["earned"][0]["retired"],1)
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
        self.assertEqual(svc.xp_history(1)[0]["xp"],25)
