"""Persistent XP for original, recorded Workshop activity.

Reconcile only committed source rows, using permanent source-specific keys.
Historical and live reconciliation share exactly the same eligibility rules.
"""
from hashlib import sha256
from db import get_db
from models import recipes_repo
from services import workshop_milestones as rules

MEMBER = """LOWER(TRIM(u.username)) NOT IN ('guest','system','bot','tvw_admin','santa''s little helper')
    AND LOWER(TRIM(u.role)) NOT IN ('guest','system','bot','development')
    AND LOWER(COALESCE(u.status,'active'))='active'
    AND COALESCE(u.is_banned,0)=0 AND COALESCE(u.is_suspended,0)=0"""
PEER = rules.MEMBER_SQL
OWN = rules.OWN_RECIPES.replace(":user_id", "r.created_by")
PUBLIC = rules.PUBLIC
MIX = rules.RECORDED_MIX
VISIBLE = recipes_repo.tvw_community_content_visible_sql
# A version is meaningful when its saved formula differs from its predecessor.
# Compare ordered ingredient/percentage pairs and the target ratio, not the version label.
FORMULA = """(SELECT GROUP_CONCAT(item, '|') FROM (
    SELECT ingredient_id || ':' || printf('%.8f',amount_percent) AS item
    FROM recipe_items WHERE version_id={version} ORDER BY ingredient_id,amount_percent
))"""
NEW_FORMULA = FORMULA.format(version="rv.id")
OLD_FORMULA = FORMULA.format(version="prev.id")
RATES = {
    "recipe": (100, "Original recipe saved"),
    "guided": (25, "Guided Mix recorded"),
    "quick": (25, "Quick Mix recorded"),
    "publish": (50, "Recipe published"),
    "version": (25, "Recipe formula revised"),
    "review": (100, "Flavour review"),
    "sensory": (150, "Structured sensory assessment"),
    "tasting": (25, "Batch tasting notes"),
    "feedback": (25, "Recipe feedback"),
    "like": (5, "Recipe liked by another member"),
    "peer-mix": (25, "Another member mixed your recipe"),
    "catalogue": (25, "Approved flavour addition"),
    "vocabulary": (25, "Approved sensory descriptor"),
}
# Each SELECT yields recipient, stable event key, source timestamp.
QUERIES = {
    "recipe": f"""SELECT r.created_by,'recipe:'||r.id,
        (SELECT MIN(created_at) FROM recipe_versions WHERE recipe_id=r.id)
        FROM recipes r WHERE {OWN}""",
    "publish": f"""SELECT r.created_by,'publish:'||r.id,
        (SELECT MIN(created_at) FROM recipe_versions WHERE recipe_id=r.id)
        FROM recipes r WHERE {OWN} AND {PUBLIC}""",
    "version": f"""SELECT r.created_by,'version:'||rv.id,rv.created_at
        FROM recipes r JOIN recipe_versions rv ON rv.recipe_id=r.id
        JOIN recipe_versions prev ON prev.id=(SELECT MAX(p.id) FROM recipe_versions p
            WHERE p.recipe_id=r.id AND p.id<rv.id)
        WHERE {OWN} AND (COALESCE({NEW_FORMULA},'')<>COALESCE({OLD_FORMULA},'')
            OR COALESCE(rv.target_vg_pg_ratio,'')<>COALESCE(prev.target_vg_pg_ratio,''))""",
    "guided": f"""SELECT ms.user_id,'guided:'||ms.id,ms.completed_at
        {rules.BATCHES} WHERE {MIX} AND ms.mode='guided'""",
    "quick": f"""SELECT ms.user_id,'quick:'||ms.id,bs.mixed_at
        {rules.BATCHES} WHERE {MIX} AND ms.mode='quick'""",
    # Distinct original reviews can revisit a flavour. Preserve both source ID
    # and text digest so editing a row or reposting deleted text cannot pay twice.
    "review": f"""SELECT fr.author_user_id,
        'review:'||MIN(fr.id)||':'||fr.flavour_id||':'||tvw_xp_digest(fr.review),MIN(fr.created_at)
        FROM flavour_reviews fr WHERE TRIM(COALESCE(fr.review,''))<>''
        AND {VISIBLE('fr')}
        AND NOT EXISTS (SELECT 1 FROM mixer_xp_events e WHERE e.user_id=fr.author_user_id
            AND (e.event_key LIKE 'review:'||fr.id||':%'
                OR e.event_key LIKE 'review:%:'||fr.flavour_id||':'||tvw_xp_digest(fr.review)))
        GROUP BY fr.author_user_id,fr.flavour_id,tvw_xp_digest(fr.review)""",
    # One structured assessment per test and observation age, with actual sensory data.
    "sensory": """SELECT t.user_id,'sensory:'||t.id||':'||o.age_days,MIN(o.created_at)
        FROM flavour_tasting_tests t JOIN flavour_tasting_observations o ON o.test_id=t.id
        WHERE json_valid(o.sensory_json)
        AND EXISTS (SELECT 1 FROM json_each(o.sensory_json) j
            WHERE j.key<>'version' AND j.type NOT IN ('null')
                AND TRIM(CAST(j.value AS TEXT)) NOT IN ('','{}','[]'))
        GROUP BY t.user_id,t.id,o.age_days""",
    "tasting": f"""SELECT ms.user_id,'tasting:'||ms.id||':'||DATE(t.tasted_at),MIN(t.tasted_at)
        {rules.BATCHES} JOIN batch_tastings t ON t.session_id=ms.id
        WHERE {MIX} AND TRIM(t.notes)<>'' AND DATE(t.tasted_at) IS NOT NULL
        GROUP BY ms.user_id,ms.id,DATE(t.tasted_at)""",
    # Reward distinct feedback entries, not blank remarks or self-comments.
    "feedback": f"""SELECT rf.author_user_id,'feedback:'||rf.recipe_id||':'||MIN(rf.id),MIN(rf.created_at)
        FROM recipe_feedback rf JOIN recipes r ON r.id=rf.recipe_id
        WHERE {recipes_repo.tvw_recipe_public_list_predicate_sql('r')}
        AND {VISIBLE('rf')} AND rf.author_user_id<>r.created_by
        AND LENGTH(TRIM(COALESCE(rf.body,'')))>=20
        GROUP BY rf.author_user_id,rf.recipe_id,LOWER(TRIM(rf.body))""",
    "like": f"""SELECT r.created_by,'like:'||r.id||':'||peer.id,NULL
        FROM recipes r JOIN recipe_likes l ON l.recipe_id=r.id
        JOIN users peer ON peer.id=l.user_id
        WHERE {OWN} AND {PUBLIC} AND peer.id<>r.created_by AND {PEER}
        AND LOWER(COALESCE(peer.status,'active'))='active'
        AND COALESCE(peer.is_banned,0)=0 AND COALESCE(peer.is_suspended,0)=0""",
    "peer-mix": f"""SELECT r.created_by,'peer-mix:'||r.id||':'||peer.id,
        MIN({rules.MIXED_AT})
        {rules.BATCHES} JOIN recipe_versions rv ON rv.id=ms.recipe_version_id
        JOIN recipes r ON r.id=rv.recipe_id JOIN users peer ON peer.id=ms.user_id
        WHERE {OWN} AND {PUBLIC} AND {MIX} AND peer.id<>r.created_by AND {PEER}
        AND LOWER(COALESCE(peer.status,'active'))='active'
        AND COALESCE(peer.is_banned,0)=0 AND COALESCE(peer.is_suspended,0)=0
        GROUP BY r.created_by,r.id,peer.id""",
    "catalogue": """SELECT requester_id,'catalogue:'||identity_key,MIN(COALESCE(reviewed_at,created_at))
        FROM flavour_requests WHERE status='added' AND reviewed_by<>requester_id
        GROUP BY requester_id,identity_key""",
    "vocabulary": """SELECT requester_id,'vocabulary:'||resolved_id,MIN(COALESCE(reviewed_at,created_at))
        FROM sensory_descriptor_suggestions WHERE status='added' AND reviewed_by<>requester_id
        AND resolved_id IS NOT NULL GROUP BY requester_id,resolved_id""",
}


def reconcile(db=None):
    """Insert newly eligible events atomically; returns newly credited XP by member.

    Never commit another service's unfinished transaction. This is called at startup
    after migration/commit and after a successful committed HTTP mutation.
    """
    db = db if db is not None else get_db()
    if db.in_transaction:
        return {}
    db.create_function('tvw_xp_digest', 1, lambda value: sha256(' '.join(str(value or '').casefold().split()).encode('utf-8')).hexdigest(), deterministic=True)
    # Name the source columns using CTEs.
    ctes = ",".join(f"q{i}(user_id,event_key,occurred) AS ({sql})"
                    for i, sql in enumerate(QUERIES.values()))
    select = " UNION ALL ".join(
        f"SELECT user_id,event_key,{RATES[k][0]} AS xp,occurred FROM q{i}"
        for i,k in enumerate(QUERIES))
    with db:
        rows = db.execute(f"""WITH {ctes}, candidates AS ({select})
            INSERT OR IGNORE INTO mixer_xp_events(user_id,event_key,xp,created_at)
            SELECT c.user_id,c.event_key,c.xp,COALESCE(c.occurred,CURRENT_TIMESTAMP)
            FROM candidates c JOIN users u ON u.id=c.user_id
            WHERE {MEMBER}
            AND NOT EXISTS (SELECT 1 FROM mixer_xp_events e
                WHERE e.user_id=c.user_id AND e.event_key=c.event_key)
            RETURNING user_id,xp""").fetchall()
    result = {}
    for row in rows:
        result[row[0]] = result.get(row[0],0) + row[1]
    return result


def label(event_key):
    if event_key == "safety-assessment-v1":
        return "Safety assessment"
    return RATES.get(event_key.split(":",1)[0], (0,event_key))[1]
