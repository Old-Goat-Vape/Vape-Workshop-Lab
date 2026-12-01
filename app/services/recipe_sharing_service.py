"""Owner-controlled recipe access. Grants never change recipe visibility."""
from difflib import SequenceMatcher
from unicodedata import normalize

from db import get_db
from models import users_repo

SCHEMA = """CREATE TABLE IF NOT EXISTS recipe_access (
 recipe_id INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
 user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
 can_edit INTEGER NOT NULL DEFAULT 0 CHECK(can_edit IN (0,1)),
 granted_by INTEGER NOT NULL REFERENCES users(id),
 granted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
 revoked_at TEXT,
 PRIMARY KEY(recipe_id,user_id)
);
CREATE INDEX IF NOT EXISTS idx_recipe_access_recipient ON recipe_access(user_id,revoked_at,recipe_id);
CREATE TABLE IF NOT EXISTS recipe_access_audit (
 id INTEGER PRIMARY KEY,recipe_id INTEGER NOT NULL,user_id INTEGER NOT NULL,
 actor_id INTEGER NOT NULL,action TEXT NOT NULL,created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);"""


def grant_sql(alias='r'):
    # User ID remains a bound parameter supplied by the caller.
    return f"""EXISTS(SELECT 1 FROM recipe_access ra WHERE ra.recipe_id={alias}.id
        AND ra.user_id=? AND ra.revoked_at IS NULL)"""


def access(recipe_id,user_id):
    if not user_id:return None
    row=get_db().execute("""SELECT can_edit FROM recipe_access
        WHERE recipe_id=? AND user_id=? AND revoked_at IS NULL""",(recipe_id,user_id)).fetchone()
    return dict(row) if row else None


def owner_recipe(recipe_id,actor_id):
    row=get_db().execute('SELECT * FROM recipes WHERE id=? AND created_by=? AND COALESCE(active, 1)=1',(recipe_id,actor_id)).fetchone()
    return dict(row) if row else None


def history_user(recipe,user_id,old_goat=False):
    """A private recipe grant does not share someone else's personal batch logs."""
    if (str(recipe.get('visibility') or 'private').lower()!='public' and not old_goat
            and int(recipe.get('created_by') or 0)!=int(user_id or 0)):
        return user_id
    return None


def recipients(recipe_id,actor_id):
    if not owner_recipe(recipe_id,actor_id):raise PermissionError('Only the recipe owner manages access.')
    return [dict(r) for r in get_db().execute("""SELECT ra.user_id,u.username,ra.can_edit,ra.granted_at
        FROM recipe_access ra JOIN users u ON u.id=ra.user_id
        WHERE ra.recipe_id=? AND ra.revoked_at IS NULL ORDER BY u.username COLLATE NOCASE""",(recipe_id,))]


def _username_key(value):
    return "".join(char for char in normalize("NFKD", value.casefold()) if char.isalnum())


def search_users(query, actor_id, *, recipient_id=None):
    query = str(query or "").strip()[:80]
    if len(query) < 2 or (recipient_id is not None and not 0 < recipient_id < 2**63):
        return []
    folded = query.casefold()
    key = _username_key(query)

    def score(username):
        if username.casefold() == folded:
            return 5
        if recipient_id is not None:
            return 0
        if len(key) < 2:
            return 2 if folded in username.casefold() else 0
        candidate = _username_key(username)
        if candidate == key:
            return 4
        if candidate.startswith(key):
            return 3
        if key in candidate:
            return 2
        if len(key) >= 5 and abs(len(key) - len(candidate)) <= 2:
            if SequenceMatcher(None, key, candidate, autojunk=False).ratio() >= 0.85:
                return 1
        return 0

    db = get_db()
    db.create_function("tvw_username_match", 1, score, deterministic=True)
    rows = db.execute("""
        SELECT id, username, tvw_username_match(username) AS score
        FROM users
        WHERE id != ? AND (? IS NULL OR id = ?)
          AND LOWER(TRIM(COALESCE(status,''))) != 'disabled'
          AND COALESCE(is_banned,0) = 0 AND COALESCE(is_suspended,0) = 0
          AND LOWER(TRIM(COALESCE(moderation_status,'active'))) NOT IN ('banned','suspended')
          AND tvw_username_match(username) > 0
        ORDER BY score DESC, username COLLATE NOCASE, id
        LIMIT 10
    """, (actor_id, recipient_id, recipient_id)).fetchall()
    return [{"id": row["id"], "username": row["username"]} for row in rows]


def change(recipe_id,actor_id,recipient_id,permission):
    db=get_db()
    # Re-check ownership inside the write transaction too; a view permission is
    # never sufficient, even if the caller posts directly rather than using UI.
    db.execute('BEGIN IMMEDIATE')
    try:
        if not owner_recipe(recipe_id,actor_id):raise PermissionError('Only the recipe owner manages access.')
        if users_repo.user_is_muted(actor_id):raise PermissionError('Your account is muted.')
        if actor_id==recipient_id:raise ValueError('You already own this recipe.')
        if permission not in ('view','edit','revoke'):raise ValueError('Choose view and mix, edit, or revoke.')
        if permission=='revoke':
            changed=db.execute("""UPDATE recipe_access SET revoked_at=CURRENT_TIMESTAMP
                WHERE recipe_id=? AND user_id=? AND revoked_at IS NULL""",(recipe_id,recipient_id)).rowcount
        else:
            user=db.execute('SELECT id FROM users WHERE id=?',(recipient_id,)).fetchone()
            if not user or users_repo.tvw_account_access_violation(recipient_id):
                raise ValueError('Choose an available user from the search results.')
            changed=db.execute("""INSERT INTO recipe_access(recipe_id,user_id,can_edit,granted_by)
                VALUES(?,?,?,?) ON CONFLICT(recipe_id,user_id) DO UPDATE SET
                can_edit=excluded.can_edit,granted_by=excluded.granted_by,
                granted_at=CURRENT_TIMESTAMP,revoked_at=NULL
                WHERE recipe_access.revoked_at IS NOT NULL OR recipe_access.can_edit != excluded.can_edit
                """,(recipe_id,recipient_id,int(permission=='edit'),actor_id)).rowcount
        if changed:
            db.execute('INSERT INTO recipe_access_audit(recipe_id,user_id,actor_id,action) VALUES(?,?,?,?)',
                (recipe_id,recipient_id,actor_id,permission))
        db.commit()
    except Exception:
        db.rollback();raise
