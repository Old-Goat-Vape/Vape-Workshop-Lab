"""Read-only public member summaries and founder-only award choices."""
from db import get_db
from services import achievement_service as achievements, mixer_rank_service as ranks


def annotate(rows):
    """Batch public recognition fields; never fetch private activity or locked badges."""
    if not rows:
        return rows
    ids = [int(row["id"]) for row in rows]
    marks = ",".join("?" for _ in ids)
    db = get_db()
    progress = ranks.ranks_for_users(ids)
    counts = dict(db.execute(
        f"""SELECT user_id, COUNT(*) FROM achievement_unlocks
            WHERE user_id IN ({marks}) AND achievement_key NOT IN (?,?) GROUP BY user_id""",
        (*ids, *achievements.PRIVATE_BADGES),
    ))
    serials = dict(db.execute(
        f"SELECT user_id, serial FROM founding_herd_serials WHERE user_id IN ({marks})", ids
    ))
    for row in rows:
        uid = int(row["id"])
        row["rank"] = progress.get(uid, ranks.rank_for_xp(0))
        row["achievement_count"] = counts.get(uid, 0)
        row["herd_serial"] = serials.get(uid)
    return rows


def directory(search="", page=1, page_size=24):
    roles = sorted(achievements.HUMAN_ROLES)
    excluded = sorted(achievements.SERVICE_USERNAMES)
    role_marks = ",".join("?" for _ in roles)
    excluded_marks = ",".join("?" for _ in excluded)
    db = get_db()
    # Only public profile fields leave this query; never search email addresses.
    rows = [dict(row) for row in db.execute(f"""
        SELECT u.id, u.username, p.display_name
        FROM users u LEFT JOIN user_profiles p ON p.user_id=u.id
        WHERE TRIM(u.role) IN ({role_marks})
          AND LOWER(TRIM(u.username)) NOT IN ({excluded_marks})
          AND TRIM(u.username) <> ''
          AND TRIM(COALESCE(u.status,'Active'))='Active'
          AND COALESCE(u.is_banned,0)=0 AND COALESCE(u.is_suspended,0)=0
          AND (INSTR(LOWER(u.username),LOWER(?))>0
               OR INSTR(LOWER(COALESCE(p.display_name,'')),LOWER(?))>0)
        ORDER BY u.username COLLATE NOCASE,u.id
        LIMIT ? OFFSET ?
    """, (*roles, *excluded, search, search, page_size+1, (page-1)*page_size))]
    return annotate(rows[:page_size]), len(rows)>page_size


def founder_controls(actor, target):
    if not ranks.is_founder(actor):
        raise PermissionError("Founder access required.")
    db = get_db()
    earned_keys = {row[0] for row in db.execute(
        "SELECT achievement_key FROM achievement_unlocks WHERE user_id=?", (target,)
    )}
    herd_award = next((a for a in achievements.cabinet(target)["earned"]
                       if a["key"]==achievements.FOUNDING_HERD), None)
    definitions = achievements.definitions(actor)
    herd = next((d for d in definitions if d["key"]==achievements.FOUNDING_HERD), None)
    places = achievements.founding_places()
    member = db.execute("""SELECT username,role,status,COALESCE(is_banned,0) AS is_banned,
        COALESCE(is_suspended,0) AS is_suspended FROM users WHERE id=?""", (target,)).fetchone()
    return {
        "manual": [d for d in definitions if d["metric"]=="manual" and not d["retired"]
                   and d["key"] not in earned_keys and d["key"]!=achievements.FOUNDING_HERD],
        "herd_earned": herd_award,
        "herd_places": places,
        "herd_available": bool(herd and not herd["retired"] and
            achievements.FOUNDING_HERD not in earned_keys and
            places["allocated"]<places["limit"] and achievements.is_genuine_member(member)),
    }
