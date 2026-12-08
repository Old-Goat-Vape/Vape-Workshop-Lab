"""Recipe-owner recognition for replies to public Help Needed requests."""
from db import get_db
from models import recipes_repo

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipe_helpful_feedback (
    feedback_id INTEGER PRIMARY KEY REFERENCES recipe_feedback(id) ON DELETE CASCADE,
    marked_by INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    marked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_recipe_helpful_feedback_marked_by
    ON recipe_helpful_feedback(marked_by);
"""

PUBLIC_RECIPE_SQL = recipes_repo.tvw_recipe_public_list_predicate_sql("r")
VISIBLE_REPLY_SQL = recipes_repo.tvw_community_content_visible_sql("rf")
# New replies record the status at creation. For older replies, use historical
# transitions when present and the current status for pre-history Help recipes.
HELP_REPLY_SQL = """COALESCE(rf.on_help_request,
    (SELECT UPPER(TRIM(COALESCE(s.to_status,'')))='HELP'
       FROM recipe_status_updates s
      WHERE s.recipe_id=rf.recipe_id AND JULIANDAY(s.created_at)<=JULIANDAY(rf.created_at)
      ORDER BY JULIANDAY(s.created_at) DESC,s.id DESC LIMIT 1),
    UPPER(TRIM(COALESCE(r.status,'')))='HELP' AND NOT EXISTS (
        SELECT 1 FROM recipe_status_updates s WHERE s.recipe_id=rf.recipe_id
    ))=1"""
QUALIFYING_REPLY_SQL = f"""({PUBLIC_RECIPE_SQL} AND {VISIBLE_REPLY_SQL} AND {HELP_REPLY_SQL}
    AND rf.author_user_id IS NOT NULL AND rf.author_user_id<>r.created_by
    AND TRIM(COALESCE(rf.body,''))<>'')"""


def set_helpful(*, recipe_id, feedback_id, owner_id, helpful):
    """Set an owner's mark atomically, with idempotent retries."""
    db = get_db()
    with recipes_repo.transaction(immediate=True):
        eligible = db.execute(f"""
            SELECT 1 FROM recipe_feedback rf JOIN recipes r ON r.id=rf.recipe_id
            WHERE rf.id=? AND r.id=? AND r.created_by=? AND {QUALIFYING_REPLY_SQL}
            """, (feedback_id, recipe_id, owner_id)).fetchone()
        if not eligible:
            return False
        if helpful:
            db.execute("""INSERT OR IGNORE INTO recipe_helpful_feedback(feedback_id,marked_by)
                VALUES(?,?)""", (feedback_id, owner_id))
        else:
            db.execute("DELETE FROM recipe_helpful_feedback WHERE feedback_id=? AND marked_by=?",
                       (feedback_id, owner_id))
    return True
