"""Fixed automatic achievements using completed personal activity and public contributions."""
from models import recipes_repo
from services.help_feedback_service import QUALIFYING_REPLY_SQL

# Key, name, description, message, rarity, artwork, secret.
BADGES = (
    ("i-can-stop-at-ten", "I Can Stop at Ten", "Complete mixes of 10 different recipes.",
     "Ten recipes in. You can still see the bench if you stand at the right angle.", "uncommon", "star", 0),
    ("the-recipe-goblin", "The Recipe Goblin", "Save 10 original recipes. Private recipes count.",
     "You came here for one decent custard. Look at the state of you now.", "uncommon", "book", 0),
    ("fuck-it-ill-mix-yours", "Fuck It, I’ll Mix Yours", "Complete a mix of another member’s recipe.",
     "Someone else did the thinking. You still had to wash the damn syringe.", "common", "flag", 0),
    ("that-shit-has-legs", "That Shit Has Legs", "Have five different members complete a mix of the same recipe you published.",
     "Five people made a bottle of this. You’re going to be unbearable now.", "rare", "skull", 0),
    ("it-tastes-like-what", "It Tastes Like What?", "Publish your first written flavour review.",
     "You took a perfectly good strawberry and gave it a performance review.", "common", "book", 0),
    ("the-flavour-gobshite", "The Flavour Gobshite", "Publish written reviews for 10 different flavours.",
     "Ten flavours reviewed. Somewhere a concentrate is bracing itself.", "uncommon", "book", 0),
    ("the-biscuit-incident", "The Biscuit Incident", "Review three different biscuit concentrates.",
     "The third biscuit was where the investigation stopped being impartial.", "uncommon", "skull", 1),
    ("the-long-fucking-wait", "The Long Fucking Wait", "Log a tasting note at least 30 days after mixing a batch.",
     "Either you have the patience of a saint or that bottle fell behind the toaster.", "uncommon", "gem", 1),
    ("it-grew-on-me", "It Grew on Me", "Revisit a batch on a later day and change its readiness from Needs Longer to About Right.",
     "Turns out the best thing you added was leaving the bloody thing alone.", "common", "star", 0),
    ("fuck-around-and-find-out", "Fuck-Around and Find Out", "Record a mix and tasting note for three versions of the same recipe.",
     "You changed it, mixed it, wrote it down, and did it again. That’s perilously close to science.", "uncommon", "shield", 0),
    ("saved-my-batch", "Saved My Batch", "Have three different recipe authors mark your Help Needed feedback as helpful.",
     "Three mixers said you helped. Try to remain the same humble pain in the arse.", "rare", "star", 0),
    ("i-owe-you-a-beer", "I Owe You a Beer", "Mark another member’s reply to your Help Needed recipe as helpful.",
     "You took good advice from a stranger on the internet. Rare enough to warrant a medal.", "common", "flag", 0),
    ("the-stash-archaeologist", "The Stash Archaeologist", "Record a mix using a flavour you last used at least 90 days earlier.",
     "Found it behind the biscuit. Still had the original price sticker.", "uncommon", "gem", 1),
    ("a-second-opinion-was-a-mistake", "A Second Opinion Was a Mistake", "Receive Help Needed replies from three different members on one recipe.",
     "One says add vanilla. One says take it out. The third has rewritten your recipe.", "uncommon", "skull", 1),
    ("schrodingers-custard", "Schrödinger’s Custard", "Change a batch’s readiness from About Right to Needs Longer.",
     "The custard was ready until you tasted it again.", "uncommon", "gem", 1),
)

RECORDED_MIX = recipes_repo.RECORDED_PERSONAL_MIX_SQL
BATCHES = "FROM mix_sessions ms LEFT JOIN batch_steeping bs ON bs.session_id=ms.id"
PERSONAL_MIX = f"ms.user_id=:user_id AND {RECORDED_MIX}"
MIXED_AT = "CASE ms.mode WHEN 'quick' THEN bs.mixed_at ELSE ms.completed_at END"
OWN_RECIPES = f"""
    r.created_by=:user_id AND COALESCE(r.created_as_guest,0)=0
    AND LOWER(COALESCE(r.library_type,'personal'))='personal'
    AND {recipes_repo.tvw_recipe_analytics_predicate_sql()}
    AND NOT EXISTS (SELECT 1 FROM recipe_references ref WHERE ref.recipe_id=r.id)
    AND EXISTS (SELECT 1 FROM recipe_versions saved WHERE saved.recipe_id=r.id)
"""
PUBLIC = "LOWER(COALESCE(r.visibility,'private'))='public'"

MEMBER_SQL = """
    LOWER(TRIM(peer.username)) NOT IN ('guest','system','bot','tvw_admin','santa''s little helper')
    AND LOWER(TRIM(peer.role)) NOT IN ('guest','system','bot','development')
"""
REVIEWS = f"""FROM flavour_reviews fr JOIN flavours f ON f.id=fr.flavour_id
    WHERE fr.author_user_id=:user_id AND TRIM(COALESCE(fr.review,''))<>''
    AND {recipes_repo.tvw_community_content_visible_sql('fr')}"""
REPLIES = f"""FROM recipe_feedback rf JOIN recipes r ON r.id=rf.recipe_id
    JOIN users peer ON peer.id=rf.author_user_id
    WHERE {QUALIFYING_REPLY_SQL} AND {MEMBER_SQL}"""
HELPFUL_REPLIES = f"""FROM recipe_helpful_feedback h JOIN recipe_feedback rf ON rf.id=h.feedback_id
    JOIN recipes r ON r.id=rf.recipe_id JOIN users peer ON peer.id=rf.author_user_id
    WHERE h.marked_by=r.created_by AND {QUALIFYING_REPLY_SQL} AND {MEMBER_SQL}"""
TASTING_NOTES = """JOIN batch_tastings t ON t.session_id=ms.id AND TRIM(t.notes)<>''"""
TASTING_TRANSITIONS = f"""SELECT 1 FROM (
    SELECT t.readiness, DATE(t.tasted_at) AS tasting_day,
           LAG(t.readiness) OVER tasting_order AS previous_readiness,
           LAG(DATE(t.tasted_at)) OVER tasting_order AS previous_day
    {BATCHES} {TASTING_NOTES}
    WHERE {PERSONAL_MIX} AND JULIANDAY(t.tasted_at) IS NOT NULL
    WINDOW tasting_order AS (PARTITION BY ms.id ORDER BY JULIANDAY(t.tasted_at),t.id)
) t WHERE """

RULES = {
    "i-can-stop-at-ten": f"""SELECT COUNT(DISTINCT rv.recipe_id) {BATCHES}
        JOIN recipe_versions rv ON rv.id=ms.recipe_version_id
        WHERE {PERSONAL_MIX} HAVING COUNT(DISTINCT rv.recipe_id)>=10""",
    "the-recipe-goblin": f"SELECT COUNT(*) FROM recipes r WHERE {OWN_RECIPES} HAVING COUNT(*)>=10",
    "fuck-it-ill-mix-yours": f"""SELECT 1 {BATCHES}
        JOIN recipe_versions rv ON rv.id=ms.recipe_version_id JOIN recipes r ON r.id=rv.recipe_id
        JOIN users peer ON peer.id=r.created_by
        WHERE {PERSONAL_MIX} AND peer.id<>:user_id AND {MEMBER_SQL}
        AND COALESCE(r.created_as_guest,0)=0 AND LOWER(COALESCE(r.library_type,'personal'))='personal'
        AND NOT EXISTS (SELECT 1 FROM recipe_references ref WHERE ref.recipe_id=r.id)""",
    "that-shit-has-legs": f"""SELECT 1 {BATCHES}
        JOIN recipe_versions rv ON rv.id=ms.recipe_version_id JOIN recipes r ON r.id=rv.recipe_id
        JOIN users peer ON peer.id=ms.user_id
        WHERE {OWN_RECIPES} AND {PUBLIC} AND {RECORDED_MIX} AND peer.id<>:user_id AND {MEMBER_SQL}
        GROUP BY r.id HAVING COUNT(DISTINCT peer.id)>=5""",
    "it-tastes-like-what": f"SELECT 1 {REVIEWS}",
    "the-flavour-gobshite": f"SELECT COUNT(DISTINCT f.id) {REVIEWS} HAVING COUNT(DISTINCT f.id)>=10",
    "the-biscuit-incident": f"""SELECT COUNT(DISTINCT f.id) {REVIEWS}
        AND LOWER(f.canonical_name) LIKE '%biscuit%' HAVING COUNT(DISTINCT f.id)>=3""",
    "the-long-fucking-wait": f"""SELECT 1 {BATCHES} {TASTING_NOTES}
        WHERE {PERSONAL_MIX} AND t.age_days>=30""",
    "it-grew-on-me": TASTING_TRANSITIONS + """previous_readiness='needs_longer'
        AND readiness='about_right' AND previous_day<tasting_day""",
    "fuck-around-and-find-out": f"""SELECT 1 {BATCHES} {TASTING_NOTES}
        JOIN recipe_versions rv ON rv.id=ms.recipe_version_id
        WHERE {PERSONAL_MIX} AND rv.recipe_id IS NOT NULL
        GROUP BY rv.recipe_id HAVING COUNT(DISTINCT rv.id)>=3""",
    "saved-my-batch": f"""SELECT COUNT(DISTINCT h.marked_by) {HELPFUL_REPLIES}
        AND rf.author_user_id=:user_id AND rf.author_user_id<>h.marked_by
        HAVING COUNT(DISTINCT h.marked_by)>=3""",
    "i-owe-you-a-beer": f"SELECT 1 {HELPFUL_REPLIES} AND h.marked_by=:user_id",
    "the-stash-archaeologist": f"""WITH uses AS (
        SELECT DISTINCT ms.id, ri.ingredient_id, JULIANDAY({MIXED_AT}) AS mixed_day
        {BATCHES} JOIN recipe_items ri ON ri.version_id=ms.recipe_version_id AND ri.amount_percent>0
        WHERE {PERSONAL_MIX} AND JULIANDAY({MIXED_AT}) IS NOT NULL
    ), gaps AS (
        SELECT mixed_day-LAG(mixed_day) OVER (
            PARTITION BY ingredient_id ORDER BY mixed_day,id
        ) AS days_since_last_use FROM uses
    ) SELECT 1 FROM gaps WHERE days_since_last_use>=90""",
    "a-second-opinion-was-a-mistake": f"""SELECT 1 {REPLIES}
        AND r.created_by=:user_id GROUP BY r.id HAVING COUNT(DISTINCT rf.author_user_id)>=3""",
    "schrodingers-custard": TASTING_TRANSITIONS + "previous_readiness='about_right' AND readiness='needs_longer'",
}
