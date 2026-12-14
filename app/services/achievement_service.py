"""Persistent, versioned recognition. No purchase, batch-volume or frequency rewards."""
from __future__ import annotations

import re
import sqlite3
from db import get_db
from services import workshop_milestones
from services.workshop_milestones import (
    BATCHES as _BATCHES, OWN_RECIPES as _OWN_RECIPES, PERSONAL_MIX as _PERSONAL_MIX,
    PUBLIC as _PUBLIC, RECORDED_MIX as _RECORDED,
)
from services.mixer_rank_service import is_founder

RARITIES = ("common", "uncommon", "rare", "epic", "legendary", "legacy")
ART = ("shield", "book", "star", "gem", "flag", "skull")
METRICS = {
    "safety": "Safety assessment completed",
    "catalogue": "Independently approved catalogue contributions",
    "vocabulary": "Independently approved vocabulary contributions",
    "manual": "Founder appointment",
    "inactivity": "Built-in inactivity rule",
    "starter": "Built-in workshop milestone",
    "collection": "Other achievements earned",
}
# Only trusted server-side, fixed SQL; no executable admin-supplied conditions.
QUERIES = {
    "safety": "SELECT COUNT(*) FROM mixer_xp_events WHERE user_id=? AND event_key='safety-assessment-v1'",
    "catalogue": "SELECT COUNT(DISTINCT identity_key) FROM flavour_requests WHERE requester_id=? AND status='added' AND reviewed_by<>requester_id",
    "vocabulary": "SELECT COUNT(DISTINCT resolved_id) FROM sensory_descriptor_suggestions WHERE requester_id=? AND status='added' AND reviewed_by<>requester_id",
}
SCHEMA = """
CREATE TABLE IF NOT EXISTS achievement_definitions (
    key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    description TEXT NOT NULL,
    message TEXT NOT NULL,
    rarity TEXT NOT NULL CHECK(rarity IN ('common','uncommon','rare','epic','legendary','legacy')),
    artwork TEXT NOT NULL CHECK(artwork IN ('shield','book','star','gem','flag','skull')),
    metric TEXT NOT NULL CHECK(metric IN ('safety','catalogue','vocabulary','manual')),
    threshold INTEGER NOT NULL CHECK(threshold BETWEEN 1 AND 10000),
    secret INTEGER NOT NULL CHECK(secret IN (0,1)),
    retired INTEGER NOT NULL DEFAULT 0 CHECK(retired IN (0,1)),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS achievement_unlocks (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    achievement_key TEXT NOT NULL REFERENCES achievement_definitions(key),
    unlocked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    awarded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    PRIMARY KEY(user_id,achievement_key)
);
CREATE TABLE IF NOT EXISTS achievement_pins (
    user_id INTEGER NOT NULL,
    achievement_key TEXT NOT NULL,
    position INTEGER NOT NULL CHECK(position BETWEEN 1 AND 3),
    PRIMARY KEY(user_id,achievement_key),
    UNIQUE(user_id,position),
    FOREIGN KEY(user_id,achievement_key) REFERENCES achievement_unlocks(user_id,achievement_key) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS achievement_audit (
    id INTEGER PRIMARY KEY,
    actor_id INTEGER NOT NULL,
    achievement_key TEXT NOT NULL,
    action TEXT NOT NULL,
    target_user_id INTEGER,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO achievement_definitions
(key,name,description,message,rarity,artwork,metric,threshold,secret)
VALUES
('safety-first','Safety First','Complete the safety assessment.','Common sense: surprisingly uncommon.','common','shield','safety',1,0),
('catalogue-helper','Catalogue Keeper','Contribute an independently approved catalogue addition.','Someone had to put the library in order.','uncommon','book','catalogue',1,0),
('wordsmith','The Wordsmith','Contribute an independently approved sensory descriptor.','There is finally a word for that.','uncommon','book','vocabulary',1,0),
('human-search-engine','The Human Search Engine','Contribute five independently approved sensory descriptors.','Apparently the dictionary needed an upgrade.','rare','gem','vocabulary',5,1),
('founding-herd','The Founding Herd','Recognised by the founder for early beta participation. Permanently limited to 100 registered members.','You were here before the paint dried.','legacy','flag','manual',1,0),
('fuck-all-goat','The Fuck-All Goat','Congratulations. You''ve successfully occupied a small corner of the database without contributing a damn thing.','You came. You registered. You did fuck all.','uncommon','shield','manual',1,1),
('forgetful-bastard','The Forgetful Bastard','Demonstrated the remarkable ability to forget the very thing required to enter the Workshop.','Welcome back, you forgetful bastard. Try writing it down somewhere secure this time.','common','skull','manual',1,1),
('badge-collector','The Badge Collector','Earn 51 other badges. Hidden badges count.','You earned 51 badges. Here’s another fucking badge.','rare','gem','manual',51,1);
UPDATE achievement_definitions
SET description='Recognised by the founder for early beta participation. Permanently limited to 100 registered members.'
WHERE key='founding-herd' AND description NOT LIKE '%100 registered members%';
CREATE TABLE IF NOT EXISTS founding_herd_serials (
    serial INTEGER PRIMARY KEY CHECK (serial BETWEEN 1 AND 100),
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    username_snapshot TEXT NOT NULL,
    awarded_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    awarded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_founding_herd_live_user
    ON founding_herd_serials(user_id) WHERE user_id IS NOT NULL;
CREATE TRIGGER IF NOT EXISTS founding_herd_serials_cap
BEFORE INSERT ON founding_herd_serials
WHEN (SELECT COUNT(*) FROM founding_herd_serials) >= 100
BEGIN
    SELECT RAISE(ABORT, 'Founding Herd is limited to 100 members');
END;
"""

FOUNDING_HERD = "founding-herd"
FOUNDING_HERD_LIMIT = 100
# This fixed rule uses the legacy manual storage value so existing SQLite CHECK
# constraints and foreign keys need no table rebuild. Its effective metric is
# inactivity; neither manual grant nor custom definition creation is allowed.
INACTIVITY_BADGE = "fuck-all-goat"
INACTIVITY_DAYS = 30
BADGE_COLLECTOR = "badge-collector"
_BADGE_COUNT_SQL = """SELECT COUNT(*) FROM achievement_unlocks
    WHERE user_id=? AND achievement_key<>?"""
PRIVATE_BADGES = (INACTIVITY_BADGE, "forgetful-bastard")

STARTER_BADGES = (
    ("first-mix", "First Mix", "Record your first completed Quick Mix or Guided Mix.",
     "Your first bottle is on the bench.", "common", "star"),
    ("first-recipe", "First Recipe", "Save your first recipe.",
     "You put the idea into a recipe.", "common", "book"),
    ("stocking-the-shelf", "Stocking the Shelf", "Add your first flavour to your stash.",
     "There's something on the shelf now.", "common", "gem"),
    ("bench-notes", "Bench Notes", "Save tasting notes on a completed batch.",
     "Future you will appreciate the notes.", "common", "book"),
    ("back-for-seconds", "Back for Seconds", "Record a second completed batch of the same recipe.",
     "That one earned another go.", "uncommon", "star"),
    ("version-two", "Version Two", "Save a new version of one of your recipes after mixing it.",
     "You mixed it. You changed it. That's how recipes get better.", "uncommon", "gem"),
    ("out-in-the-open", "Out in the Open", "Publish your first recipe.",
     "Your recipe is out in the workshop.", "common", "flag"),
    ("second-opinion", "Second Opinion", "Mark one of your recipes as Help Needed.",
     "Another pair of eyes never hurt.", "common", "shield"),
    ("someone-mixed-your-shit", "Someone Mixed Your Shit", "Have another member record a completed batch of one of your public recipes.",
     "Someone thought your recipe was worth a bottle.", "uncommon", "skull"),
)

_WORKSHOP_RULES = {
    **workshop_milestones.RULES,
    "first-mix": f"SELECT 1 {_BATCHES} WHERE {_PERSONAL_MIX}",
    "first-recipe": f"SELECT 1 FROM recipes r WHERE {_OWN_RECIPES}",
    "stocking-the-shelf": "SELECT 1 FROM user_stash_items WHERE user_id=:user_id",
    "bench-notes": f"""SELECT 1 {_BATCHES} WHERE {_PERSONAL_MIX}
        AND EXISTS (SELECT 1 FROM batch_tastings t WHERE t.session_id=ms.id AND TRIM(t.notes)<>'')""",
    "back-for-seconds": f"""SELECT 1 {_BATCHES} JOIN recipe_versions rv ON rv.id=ms.recipe_version_id
        WHERE {_PERSONAL_MIX} AND rv.recipe_id IS NOT NULL
        GROUP BY rv.recipe_id HAVING COUNT(*)>=2""",
    "version-two": f"""SELECT 1 FROM recipes r
        JOIN recipe_versions mixed ON mixed.recipe_id=r.id
        JOIN mix_sessions ms ON ms.recipe_version_id=mixed.id
        LEFT JOIN batch_steeping bs ON bs.session_id=ms.id
        WHERE {_OWN_RECIPES} AND ms.user_id=:user_id AND {_RECORDED}
        AND EXISTS (SELECT 1 FROM recipe_versions revision
            WHERE revision.recipe_id=r.id AND revision.id>mixed.id
            AND JULIANDAY(revision.created_at)>=JULIANDAY(
                CASE ms.mode WHEN 'quick' THEN bs.mixed_at ELSE ms.completed_at END))""",
    "out-in-the-open": f"SELECT 1 FROM recipes r WHERE {_OWN_RECIPES} AND {_PUBLIC}",
    "second-opinion": f"""SELECT 1 FROM recipes r WHERE {_OWN_RECIPES}
        AND (
            EXISTS (SELECT 1 FROM recipe_status_updates s WHERE s.recipe_id=r.id
                AND s.changed_by=:user_id AND UPPER(TRIM(s.to_status))='HELP')
            OR ({_PUBLIC} AND UPPER(TRIM(r.status))='HELP' AND NOT EXISTS (
                SELECT 1 FROM recipe_status_updates s WHERE s.recipe_id=r.id
                AND UPPER(TRIM(s.to_status))='HELP'))
        )""",
    "someone-mixed-your-shit": f"""SELECT 1 FROM recipes r
        JOIN recipe_versions rv ON rv.recipe_id=r.id
        JOIN mix_sessions ms ON ms.recipe_version_id=rv.id
        LEFT JOIN batch_steeping bs ON bs.session_id=ms.id
        JOIN users mixer ON mixer.id=ms.user_id
        WHERE {_OWN_RECIPES} AND {_PUBLIC} AND {_RECORDED}
        AND mixer.id<>:user_id
        AND LOWER(TRIM(mixer.username)) NOT IN ('guest','system','bot','tvw_admin','santa''s little helper')
        AND LOWER(TRIM(mixer.role)) NOT IN ('guest','system','bot','development')""",
}


def seed_workshop_badges(db):
    # Like inactivity, built-in rules use the legacy storage discriminator.
    # Fixed automatic keys are never exposed as founder appointments.
    db.executemany("""INSERT OR IGNORE INTO achievement_definitions
        (key,name,description,message,rarity,artwork,metric,threshold,secret)
        VALUES(?,?,?,?,?,?,'manual',1,?)""",
        [(*badge, 0) for badge in STARTER_BADGES] + list(workshop_milestones.BADGES))

# Any surviving evidence of real use disqualifies the member, including attempts
# and private work. The database is not an immutable historical activity ledger.
INACTIVITY_ACTIVITY = (
    ("recipes", "created_by"),
    ("mix_sessions", "user_id"),
    ("mix_history", "user_id"),
    ("recipe_feedback", "author_user_id"),
    ("flavour_notes", "author_user_id"),
    ("flavour_reviews", "author_user_id"),
    ("flavour_requests", "requester_id"),
    ("sensory_descriptor_suggestions", "requester_id"),
    ("recipe_likes", "user_id"),
    ("recipe_favorites", "user_id"),
    ("recipe_ratings", "user_id"),
    ("user_stash_items", "user_id"),
    ("flavour_tasting_tests", "user_id"),
    ("flavour_private_notebooks", "user_id"),
    ("recipe_private_notebooks", "user_id"),
    ("tvw_content_reports", "reporter_user_id"),
    ("mixer_xp_events", "user_id"),
)
# Guests have no user row. These names and roles are service, bot, or development
# identities, not registered members. There is no separate account-kind column.
SERVICE_USERNAMES = frozenset({"tvw_admin", "system", "guest", "bot"})
SERVICE_ROLES = frozenset({"system", "bot", "guest", "development"})
HUMAN_ROLES = frozenset({
    "member", "moderator", "admin", "Master", "Old Goat",
    "Kid", "Hand", "Mixer", "Ram", "Foreman",
})

def _founder(actor):
    if not is_founder(actor):
        raise PermissionError("Founder access required.")

def definitions(actor):
    _founder(actor)
    rows = [dict(row) for row in get_db().execute(
        "SELECT * FROM achievement_definitions ORDER BY retired,name")]
    for row in rows:
        if row["key"] == INACTIVITY_BADGE:
            row["metric"] = "inactivity"
        elif row["key"] == BADGE_COLLECTOR:
            row["metric"] = "collection"
        elif row["key"] in _WORKSHOP_RULES:
            row["metric"] = "starter"
    return rows

def create(actor, values):
    _founder(actor)
    key = values.get("key","").strip()
    name = values.get("name","").strip()
    description = values.get("description","").strip()
    message = values.get("message","").strip()
    rarity, art, metric = (values.get(k,"") for k in ("rarity","artwork","metric"))
    try:
        threshold = int(values.get("threshold","1"))
    except (ValueError,TypeError):
        raise ValueError("Invalid threshold.") from None
    if (not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}",key)
        or not 1<=len(name)<=80 or not 1<=len(description)<=500 or len(message)>300
        or key in (INACTIVITY_BADGE, BADGE_COLLECTOR) or key in _WORKSHOP_RULES
        or rarity not in RARITIES or art not in ART
        or metric not in (*QUERIES, "manual")
        or not 1<=threshold<=10000 or (metric in ("manual","safety") and threshold!=1)):
        raise ValueError("Check the identifier, text and supported unlock condition.")
    db=get_db()
    with db:
        changed=db.execute("""INSERT OR IGNORE INTO achievement_definitions
            (key,name,description,message,rarity,artwork,metric,threshold,secret)
            VALUES(?,?,?,?,?,?,?,?,?)""",(key,name,description,message,rarity,art,metric,threshold,int(values.get("secret")=="1"))).rowcount
        if not changed:
            raise ValueError("That identifier already exists. Use a new one.")
        db.execute("INSERT INTO achievement_audit(actor_id,achievement_key,action) VALUES(?,?,'create')",(actor,key))

def retire(actor,key):
    _founder(actor)
    db=get_db()
    with db:
        if db.execute("UPDATE achievement_definitions SET retired=1 WHERE key=? AND retired=0",(key,)).rowcount:
            db.execute("INSERT INTO achievement_audit(actor_id,achievement_key,action) VALUES(?,?,'retire')",(actor,key))

def _user_columns(db):
    return {row[1] for row in db.execute("PRAGMA table_info(users)")}

def _load_member(db, user_id):
    columns = _user_columns(db)
    banned = "is_banned" if "is_banned" in columns else "0"
    suspended = "is_suspended" if "is_suspended" in columns else "0"
    return db.execute(
        f"""SELECT id, username, role, COALESCE(status,'Active') AS status,
                   {banned} AS is_banned, {suspended} AS is_suspended
            FROM users WHERE id=?""",
        (user_id,),
    ).fetchone()

def is_genuine_member(row):
    """Registered workshop member. Guests, bots, and service accounts are not eligible."""
    if row is None:
        return False
    username = str(row["username"] or "").strip().lower()
    role = str(row["role"] or "").strip()
    if not username or username in SERVICE_USERNAMES or role in SERVICE_ROLES or role not in HUMAN_ROLES:
        return False
    if str(row["status"] or "Active").strip() != "Active":
        return False
    return not row["is_banned"] and not row["is_suspended"]

def founding_places(db=None):
    db = db or get_db()
    allocated = db.execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0]
    return {"allocated": allocated, "limit": FOUNDING_HERD_LIMIT}

def _retire_herd_if_full(db, actor):
    allocated = db.execute("SELECT COUNT(*) FROM founding_herd_serials").fetchone()[0]
    if allocated < FOUNDING_HERD_LIMIT:
        return
    if db.execute(
        "UPDATE achievement_definitions SET retired=1 WHERE key=? AND retired=0",
        (FOUNDING_HERD,),
    ).rowcount:
        db.execute(
            "INSERT INTO achievement_audit(actor_id,achievement_key,action) VALUES(?,?,'retire')",
            (actor, FOUNDING_HERD),
        )

def _insert_serial(db, user_id, username, actor):
    for _ in range(5):
        serial = db.execute("SELECT COALESCE(MAX(serial),0)+1 FROM founding_herd_serials").fetchone()[0]
        if serial > FOUNDING_HERD_LIMIT:
            raise ValueError("The Founding Herd is limited to 100 members.")
        try:
            db.execute(
                """INSERT INTO founding_herd_serials(serial, user_id, username_snapshot, awarded_by)
                   VALUES(?,?,?,?)""",
                (serial, user_id, username, actor),
            )
            return serial
        except sqlite3.IntegrityError as exc:
            if "limited to 100" in str(exc).lower():
                raise ValueError("The Founding Herd is limited to 100 members.") from None
            if db.execute("SELECT 1 FROM founding_herd_serials WHERE user_id=?", (user_id,)).fetchone():
                return None
    raise ValueError("The Founding Herd is limited to 100 members.")

def _grant_founding_herd(db, actor, user_id):
    """Allocate one permanent serial. The database trigger rejects a 101st insert."""
    _founder(actor)
    own_transaction = not db.in_transaction
    if own_transaction:
        db.execute("BEGIN IMMEDIATE")
    try:
        awarded = _grant_founding_herd_locked(db, actor, user_id)
        if own_transaction:
            db.commit()
        return awarded
    except Exception:
        if own_transaction:
            db.rollback()
        raise

def _grant_founding_herd_locked(db, actor, user_id):
    member = _load_member(db, user_id)
    if not is_genuine_member(member):
        raise ValueError("Only genuine registered members can join The Founding Herd.")
    if db.execute(
        "SELECT 1 FROM founding_herd_serials WHERE user_id=?",
        (user_id,),
    ).fetchone() or db.execute(
        "SELECT 1 FROM achievement_unlocks WHERE user_id=? AND achievement_key=?",
        (user_id, FOUNDING_HERD),
    ).fetchone():
        return False
    if founding_places(db)["allocated"] >= FOUNDING_HERD_LIMIT:
        raise ValueError("The Founding Herd is limited to 100 members.")
    definition = db.execute(
        "SELECT retired FROM achievement_definitions WHERE key=? AND metric='manual'",
        (FOUNDING_HERD,),
    ).fetchone()
    if definition is None or definition["retired"]:
        return False
    serial = _insert_serial(db, user_id, str(member["username"]), actor)
    if serial is None:
        return False
    db.execute(
        """INSERT OR IGNORE INTO achievement_unlocks(user_id,achievement_key,awarded_by)
           SELECT ?,key,? FROM achievement_definitions WHERE key=? AND retired=0""",
        (user_id, actor, FOUNDING_HERD),
    )
    db.execute(
        """INSERT INTO achievement_audit(actor_id,achievement_key,action,target_user_id)
           VALUES(?,?,'grant',?)""",
        (actor, FOUNDING_HERD, user_id),
    )
    _retire_herd_if_full(db, actor)
    return True

def preserve_existing_founding_awards(db=None):
    """Give serials to badges already awarded. Does not create awards.

    users.created_at cannot order the beta: that column was added later, and SQLite
    filled every existing account with the migration timestamp. Membership order is
    therefore not reconstructed here.
    """
    db = db or get_db()
    own_transaction = not db.in_transaction
    if own_transaction:
        db.execute("BEGIN IMMEDIATE")
    try:
        rows = db.execute(
            """SELECT a.user_id, a.unlocked_at, a.awarded_by
               FROM achievement_unlocks a
               WHERE a.achievement_key=?
                 AND NOT EXISTS (
                    SELECT 1 FROM founding_herd_serials s WHERE s.user_id=a.user_id)
               ORDER BY a.unlocked_at, a.user_id""",
            (FOUNDING_HERD,),
        ).fetchall()
        for row in rows:
            member = _load_member(db, row["user_id"])
            if not is_genuine_member(member):
                continue
            if founding_places(db)["allocated"] >= FOUNDING_HERD_LIMIT:
                break
            _insert_serial(db, row["user_id"], str(member["username"]), row["awarded_by"])
        _retire_herd_if_full(db, None)
        if own_transaction:
            db.commit()
    except Exception:
        if own_transaction:
            db.rollback()
        raise

def grant(actor,user_id,key):
    _founder(actor)
    if key in (INACTIVITY_BADGE, BADGE_COLLECTOR) or key in _WORKSHOP_RULES:
        return False
    if key == FOUNDING_HERD:
        return _grant_founding_herd(get_db(), actor, user_id)
    db=get_db()
    with db:
        changed=db.execute("""INSERT OR IGNORE INTO achievement_unlocks(user_id,achievement_key,awarded_by)
           SELECT u.id,d.key,? FROM users u CROSS JOIN achievement_definitions d
           WHERE u.id=? AND d.key=? AND d.metric='manual' AND d.retired=0""",(actor,user_id,key)).rowcount
        if changed:
            db.execute("INSERT INTO achievement_audit(actor_id,achievement_key,action,target_user_id) VALUES(?,?,'grant',?)",(actor,key,user_id))
        return bool(changed)

def _inactivity_predicate(db, user_id):
    # Missing/unknown timestamps or legacy partial schemas fail closed.
    columns = _user_columns(db)
    if not {"created_at", "is_banned", "is_suspended"} <= columns:
        return None
    member = _load_member(db, user_id)
    if not is_genuine_member(member) or str(member["username"]).strip().lower() == "santa's little helper":
        return None
    roles = sorted(HUMAN_ROLES)
    excluded = sorted(SERVICE_USERNAMES | {"santa's little helper"})
    role_marks = ",".join("?" for _ in roles)
    excluded_marks = ",".join("?" for _ in excluded)
    # The recorded created_at of legacy accounts is only a conservative lower
    # bound on age; never manufacture an older signup date.
    condition = f"""EXISTS (
        SELECT 1 FROM users u WHERE u.id=?
        AND JULIANDAY('now') - JULIANDAY(u.created_at) >= ?
        AND TRIM(u.role) IN ({role_marks})
        AND LOWER(TRIM(u.username)) NOT IN ({excluded_marks})
        AND TRIM(u.username)<>''
        AND TRIM(COALESCE(u.status,'Active'))='Active'
        AND COALESCE(u.is_banned,0)=0 AND COALESCE(u.is_suspended,0)=0
        )"""
    params = [user_id, INACTIVITY_DAYS, *roles, *excluded]
    for table, column in INACTIVITY_ACTIVITY:
        # These identifiers are static and never derived from requests.
        condition += f" AND NOT EXISTS (SELECT 1 FROM {table} WHERE {column}=?)"
        params.append(user_id)
    return condition, params


def refresh(user_id):
    """Evaluate missing, active automatic achievements; only write if something qualifies."""
    db=get_db()
    built_in_keys = (INACTIVITY_BADGE, BADGE_COLLECTOR, *sorted(_WORKSHOP_RULES))
    placeholders = ",".join("?" for _ in built_in_keys)
    candidates=db.execute(f"""SELECT d.key,d.metric,d.threshold FROM achievement_definitions d
        WHERE d.retired=0 AND (d.metric<>'manual' OR d.key IN ({placeholders})) AND NOT EXISTS
        (SELECT 1 FROM achievement_unlocks a WHERE a.user_id=? AND a.achievement_key=d.key)""",
        (*built_in_keys,user_id)).fetchall()
    if not candidates:
        return []
    automatic = [d for d in candidates if d["metric"] in QUERIES]
    counts={metric:db.execute(QUERIES[metric],(user_id,)).fetchone()[0] for metric in {d["metric"] for d in automatic}}
    eligible=[d["key"] for d in automatic if counts[d["metric"]] >= d["threshold"]]
    workshop_keys = [d["key"] for d in candidates if d["key"] in _WORKSHOP_RULES]
    collector = next((d for d in candidates if d["key"] == BADGE_COLLECTOR), None)
    member = (workshop_keys or collector) and is_genuine_member(_load_member(db, user_id))
    if member:
        eligible.extend(key for key in workshop_keys if db.execute(
            f"SELECT EXISTS ({_WORKSHOP_RULES[key]})", {"user_id": user_id},
        ).fetchone()[0])
    predicate = None
    if any(d["key"] == INACTIVITY_BADGE for d in candidates):
        predicate = _inactivity_predicate(db, user_id)
        if predicate:
            condition, params = predicate
            if db.execute(f"SELECT {condition}", params).fetchone()[0]:
                eligible.append(INACTIVITY_BADGE)
    # Count every earned badge, including private and retired ones. Other
    # badges from this same refresh can supply the final qualifying unlock.
    collector_pending = False
    if collector and member:
        count = db.execute(_BADGE_COUNT_SQL, (user_id, BADGE_COLLECTOR)).fetchone()[0]
        collector_pending = count + len(eligible) >= collector["threshold"]
    if not eligible and not collector_pending:
        return []
    unlocked=[]
    with db:
        for key in eligible:
            if key == INACTIVITY_BADGE:
                # Re-evaluate in the write statement, so a concurrent real
                # contribution cannot slip between the check and the award.
                condition, params = predicate
                if db.execute(f"""INSERT OR IGNORE INTO achievement_unlocks(user_id,achievement_key)
                    SELECT ?,key FROM achievement_definitions WHERE key=? AND retired=0
                    AND {condition}""", (user_id,key,*params)).rowcount:
                    unlocked.append(key)
                continue
            if db.execute("""INSERT OR IGNORE INTO achievement_unlocks(user_id,achievement_key)
                SELECT ?,key FROM achievement_definitions WHERE key=? AND retired=0""",(user_id,key)).rowcount:
                unlocked.append(key)
        if collector_pending and db.execute(f"""
            INSERT OR IGNORE INTO achievement_unlocks(user_id,achievement_key)
            SELECT ?,key FROM achievement_definitions
            WHERE key=? AND retired=0 AND ({_BADGE_COUNT_SQL})>=threshold
            """, (user_id, BADGE_COLLECTOR, user_id, BADGE_COLLECTOR)).rowcount:
            unlocked.append(BADGE_COLLECTOR)
    return unlocked

def cabinet(user_id, *, own=False):
    """Show private awards only in the member's own cabinet."""
    db=get_db()
    earned=[dict(row) for row in db.execute("""SELECT d.key,d.name,d.description,d.message,d.rarity,d.artwork,
        d.retired,a.unlocked_at,p.position,
        (SELECT s.serial FROM founding_herd_serials s
            WHERE s.user_id=a.user_id AND a.achievement_key='founding-herd') AS serial
        FROM achievement_unlocks a JOIN achievement_definitions d ON d.key=a.achievement_key
        LEFT JOIN achievement_pins p ON p.user_id=a.user_id AND p.achievement_key=a.achievement_key
        WHERE a.user_id=? AND (? OR d.key NOT IN (?,?))
        ORDER BY p.position IS NULL,p.position,a.unlocked_at DESC,d.name""",(user_id,own,*PRIVATE_BADGES))]
    visible=[]
    if own:
        visible=[dict(row) for row in db.execute("""SELECT key,name,description,rarity,artwork
            FROM achievement_definitions d WHERE d.secret=0 AND d.retired=0 AND NOT EXISTS
            (SELECT 1 FROM achievement_unlocks a WHERE a.user_id=? AND a.achievement_key=d.key)
            ORDER BY name""",(user_id,))]
    pinnable = [a for a in earned if a["key"] not in PRIVATE_BADGES]
    return {"earned":earned,"locked":visible,"pinnable":pinnable,
            "pinned":[a for a in pinnable if a["position"] is not None]}

def save_pins(user_id, keys):
    keys=list(keys)
    if len(keys)>3 or len(set(keys))!=len(keys):
        raise ValueError("Choose up to three different earned badges.")
    db=get_db()
    with db:
        for key in keys:
            if key in PRIVATE_BADGES:
                raise ValueError("Private badges cannot be featured.")
            if not db.execute("SELECT 1 FROM achievement_unlocks WHERE user_id=? AND achievement_key=?",(user_id,key)).fetchone():
                raise ValueError("Only earned badges may be pinned.")
        db.execute("DELETE FROM achievement_pins WHERE user_id=?",(user_id,))
        db.executemany("INSERT INTO achievement_pins(user_id,achievement_key,position) VALUES(?,?,?)",
                       [(user_id,key,i+1) for i,key in enumerate(keys)])

def xp_history(user_id, limit=30):
    """Private history; existing ledger and independently accepted contributions."""
    from services.workshop_xp_service import label
    rows = get_db().execute("""SELECT event_key AS label,xp,created_at AS occurred FROM mixer_xp_events WHERE user_id=?
        UNION ALL SELECT 'Approved vocabulary contribution',25,COALESCE(reviewed_at,created_at)
          FROM sensory_descriptor_suggestions WHERE requester_id=? AND status='added' AND reviewed_by<>requester_id
        UNION ALL SELECT 'Approved catalogue addition',25,MAX(COALESCE(reviewed_at,created_at))
          FROM flavour_requests WHERE requester_id=? AND status='added' AND reviewed_by<>requester_id GROUP BY identity_key
        ORDER BY occurred DESC LIMIT ?""",(user_id,user_id,user_id,limit)).fetchall()
    return [dict(row, label=label(row["label"])) for row in rows]
