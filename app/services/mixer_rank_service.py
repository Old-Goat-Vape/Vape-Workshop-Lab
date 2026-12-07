"""Experience recognition, deliberately independent of permissions and mixing volume."""
from __future__ import annotations
import os
from db import get_db

RANKS = (
    ("Kid", 0), ("Apprentice", 50), ("Mixing Rookie", 150),
    ("Mixer", 300), ("Craftsman", 600), ("Experienced Mixer", 1000),
    ("Artisan", 1600), ("Alchemist", 2500), ("Master Mixer", 4000),
)
SCHEMA = """
CREATE TABLE IF NOT EXISTS mixer_xp_events (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    event_key TEXT NOT NULL,
    xp INTEGER NOT NULL CHECK (xp > 0),
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY(user_id,event_key)
);
CREATE TABLE IF NOT EXISTS mixer_founder_awards (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    awarded_by INTEGER NOT NULL REFERENCES users(id),
    reason TEXT NOT NULL DEFAULT '',
    awarded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS mixer_founder_award_audit (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    actor_id INTEGER NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('award','revoke')),
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS mixer_preferences (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    mix_preference TEXT NOT NULL DEFAULT 'auto' CHECK(mix_preference IN ('auto','guided','quick'))
);
"""

def rank_for_xp(xp, honorary=False):
    i = max(i for i, (_, threshold) in enumerate(RANKS) if xp >= threshold)
    name, floor = RANKS[i]
    next_rank = RANKS[i+1] if i+1 < len(RANKS) else None
    return dict(level=10 if honorary else i+1, name="Old Goat" if honorary else name,
                xp=xp, earned_level=i+1, earned_name=name, floor=floor,
                next_name=next_rank[0] if next_rank else None,
                next_xp=next_rank[1] if next_rank else None,
                remaining=next_rank[1]-xp if next_rank else 0,
                percent=round((xp-floor)*100/(next_rank[1]-floor)) if next_rank else 100)

def ranks_for_users(user_ids):
    if not user_ids:
        return {}
    ids = tuple(user_ids)
    marks = ",".join("?" for _ in ids)
    db = get_db()
    rows = db.execute(f"""
        SELECT u.id, COALESCE((SELECT SUM(xp) FROM mixer_xp_events WHERE user_id=u.id),0)
          + 25 * (SELECT COUNT(*) FROM sensory_descriptor_suggestions
                   WHERE requester_id=u.id AND status='added' AND reviewed_by<>u.id)
          + 25 * (SELECT COUNT(DISTINCT identity_key) FROM flavour_requests
                   WHERE requester_id=u.id AND status='added' AND reviewed_by<>u.id) AS xp,
          a.awarded_at, a.reason
        FROM users u LEFT JOIN mixer_founder_awards a ON a.user_id=u.id
        WHERE u.id IN ({marks})
    """, ids)
    out = {}
    for row in rows:
        out[row["id"]] = rank_for_xp(int(row["xp"]), bool(row["awarded_at"]))
        out[row["id"]].update(awarded_at=row["awarded_at"], reason=row["reason"])
    return out

def progress(user_id):
    if user_id is None:
        return rank_for_xp(0)
    return ranks_for_users({int(user_id)}).get(int(user_id), rank_for_xp(0))

def preference(user_id):
    if user_id is None:
        return "auto"
    row = get_db().execute("SELECT mix_preference FROM mixer_preferences WHERE user_id=?", (user_id,)).fetchone()
    return row["mix_preference"] if row else "auto"

def preferred_mode(user_id):
    pref = preference(user_id)
    if pref != "auto":
        return pref
    return "quick" if progress(user_id)["earned_level"] >= 6 else "guided"

def is_founder(user_id):
    # Pin the single founder account on the server, never infer from an assignable role.
    configured = os.environ.get("TVW_FOUNDER_USER_ID", "")
    return bool(configured.isdecimal() and int(configured) > 0 and user_id is not None
                and int(configured) == int(user_id))

def change_honor(actor_id, target_id, action, reason):
    if not is_founder(actor_id):
        raise PermissionError("Only the founder may change this distinction.")
    if action not in ("award", "revoke") or len(reason) > 500:
        raise ValueError("Invalid award action or reason.")
    db = get_db()
    with db:
        if action == "award":
            changed = db.execute("INSERT OR IGNORE INTO mixer_founder_awards(user_id,awarded_by,reason) VALUES(?,?,?)",
                                 (target_id,actor_id,reason)).rowcount
        else:
            changed = db.execute("DELETE FROM mixer_founder_awards WHERE user_id=?", (target_id,)).rowcount
        if changed:
            db.execute("INSERT INTO mixer_founder_award_audit(user_id,actor_id,action,reason) VALUES(?,?,?,?)",
                       (target_id,actor_id,action,reason))

def award_safety_assessment(user_id, answers):
    if tuple(answers) != ("label", "secure", "medical"):
        return False
    db = get_db()
    with db:
        db.execute("INSERT OR IGNORE INTO mixer_xp_events(user_id,event_key,xp) VALUES(?,'safety-assessment-v1',50)",
                   (user_id,))
    return True
