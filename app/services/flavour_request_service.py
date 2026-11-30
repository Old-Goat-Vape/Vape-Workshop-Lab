"""Member requests stay separate from the catalogue until an admin reviews them."""
from contextlib import nullcontext
from urllib.parse import urlsplit

from config.canonical_library_brands import normalize_flavor_identity_name
from config.catalogue_identity import canonical_item, recipe_flavour_sql, visible_flavour_sql
from config.catalogue_product_policy import recipe_product_allowed
from db import get_db
from models import inventory_repo, recipes_repo, tvw_admin_repo

SCHEMA = """
CREATE TABLE IF NOT EXISTS flavour_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requester_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    brand TEXT NOT NULL,
    name TEXT NOT NULL,
    product_url TEXT NOT NULL DEFAULT '',
    identity_key TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK(status IN ('pending', 'added', 'matched', 'declined')),
    flavour_id INTEGER REFERENCES flavours(id) ON DELETE SET NULL,
    reviewed_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    reviewed_at TEXT,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_flavour_requests_pending_identity
    ON flavour_requests(identity_key) WHERE status = 'pending';
CREATE INDEX IF NOT EXISTS idx_flavour_requests_status ON flavour_requests(status, id);
CREATE INDEX IF NOT EXISTS idx_flavour_requests_requester ON flavour_requests(requester_id, id);
"""


def request_identity(brand, name):
    if not (0 < len(brand) <= 100 and 0 < len(name) <= 160):
        raise ValueError("Enter a brand and flavour name within the field limits.")
    _, _, key = canonical_item(brand, name)
    if not key:
        raise ValueError("Enter a valid brand and flavour name.")
    return key


def submit(requester_id, brand, name, product_url, *, commit=True):
    key = request_identity(brand, name)
    if product_url:
        try:
            url = urlsplit(product_url)
            valid = (
                len(product_url) <= 500 and url.scheme in {"https", "http"}
                and url.hostname and url.username is None and url.password is None
                and not any(ch.isspace() or ord(ch) < 32 or ch == '\\' for ch in product_url)
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("Enter a valid HTTP or HTTPS product link.")
    db = get_db()
    with (db if commit else nullcontext()):
        result = db.execute(
            """
            INSERT INTO flavour_requests (requester_id, brand, name, product_url, identity_key)
            SELECT ?, ?, ?, ?, ?
            WHERE NOT EXISTS (
                SELECT 1 FROM flavour_requests
                WHERE status = 'pending' AND tvw_catalogue_key(brand, name, 'Flavor') = ?
            )
            ON CONFLICT(identity_key) WHERE status = 'pending' DO NOTHING
            """,
            (requester_id, brand, name, product_url, key, key),
        )
        return result.rowcount == 1


def pending_count():
    return get_db().execute("SELECT COUNT(*) FROM flavour_requests WHERE status = 'pending'").fetchone()[0]


def member_requests(user_id):
    return get_db().execute(
        "SELECT brand, name, status FROM flavour_requests WHERE requester_id = ? ORDER BY id DESC LIMIT 20",
        (user_id,),
    ).fetchall()


def pending_requests(page, page_size):
    return get_db().execute(
        """
        SELECT r.id, r.brand, r.name, r.created_at, u.username
        FROM flavour_requests r LEFT JOIN users u ON u.id = r.requester_id
        WHERE r.status = 'pending'
        ORDER BY r.id LIMIT ? OFFSET ?
        """,
        (page_size, (page - 1) * page_size),
    ).fetchall()


def fetch(request_id):
    return get_db().execute("SELECT * FROM flavour_requests WHERE id = ?", (request_id,)).fetchone()


_REFERENCE_MATCH = """(
    tvw_catalogue_key(fr.brand, fr.name, fr.category) = :exact_key
    OR (fr.brand = :exact_brand COLLATE NOCASE AND fr.name = :exact_name COLLATE NOCASE)
)"""
_EXACT_MATCH = f"""(
    tvw_catalogue_key(f.brand, f.canonical_name, f.category) = :exact_key
    OR EXISTS (
        SELECT 1 FROM flavor_reference fr
        WHERE fr.id = f.source_flavor_ref_id AND {_REFERENCE_MATCH}
    )
)"""


def _identity_params(item):
    brand, name, key = canonical_item(item["brand"], item["name"])
    return {"exact_brand": brand, "exact_name": name, "exact_key": key}


def approval_options(item):
    """Identify existing catalogue entries and references before creating anything."""
    db = get_db()
    params = _identity_params(item)
    entries = db.execute(f"""
        SELECT f.id, f.brand, f.canonical_name, ({visible_flavour_sql('f')}) AS can_match
        FROM flavours f WHERE {_EXACT_MATCH}
        ORDER BY can_match DESC, f.id
    """, params).fetchall()
    references = db.execute(f"""
        SELECT fr.id, COALESCE(fr.active, 1) = 1 AND COALESCE(fr.is_nicotine, 0) = 0
               AND {recipe_flavour_sql('fr')} AS can_reuse
        FROM flavor_reference fr WHERE {_REFERENCE_MATCH}
        ORDER BY can_reuse DESC, (COALESCE(fr.price_per_ml, 0) > 0) DESC, fr.id
    """, params).fetchall()
    reusable = references[0]["id"] if references and references[0]["can_reuse"] and not entries else None
    return {
        "entries": entries,
        "references": references,
        "reference_id": reusable,
        "can_add": not entries and (not references or reusable is not None),
        "has_visible_match": any(row["can_match"] for row in entries),
    }


def search_matches(item, search, *, page, page_size):
    """Search all eligible catalogue rows and prioritize the requested identity."""
    params = {
        **_identity_params(item),
        "search": search,
        "include_exact": search.casefold() == item["name"].casefold(),
        "fuzzy": 0,
    }
    identity = _EXACT_MATCH
    score = "tvw_flavour_search_score(f.brand, f.canonical_name, :search, :fuzzy)"
    matching = f"""
        FROM flavours f
        WHERE {visible_flavour_sql('f')}
          AND ({score} > 0 OR (:include_exact AND {identity}))
    """
    db = get_db()
    total = db.execute("SELECT COUNT(*) " + matching, params).fetchone()[0]
    if not total:
        params["fuzzy"] = 1
        total = db.execute("SELECT COUNT(*) " + matching, params).fetchone()[0]
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, total_pages)
    rows = db.execute(
        f"""
        SELECT f.id, f.brand, f.canonical_name, COALESCE({identity}, 0) AS exact_match
        {matching}
        ORDER BY exact_match DESC, {score} DESC, f.canonical_name COLLATE NOCASE,
                 f.brand COLLATE NOCASE, f.id
        LIMIT :limit OFFSET :offset
        """,
        {**params, "limit": page_size, "offset": (page - 1) * page_size},
    ).fetchall()
    return rows, total, page, total_pages, bool(params["fuzzy"] and total)


def _create_flavour(db, request):
    brand, name, _ = canonical_item(request["brand"], request["name"])
    if not recipe_product_allowed(brand, name, "Flavor"):
        raise ValueError("Only flavour concentrates can be added to the flavour catalogue.")

    options = approval_options(request)
    if not options["can_add"]:
        if options["has_visible_match"]:
            raise ValueError("This identity is already in the catalogue. Select the exact match below.")
        raise ValueError("An existing entry blocks approval. Review the details below before adding this flavour.")

    reference_id = options["reference_id"]
    if reference_id is None:
        reference_id = inventory_repo.insert_reference(brand=brand, name=name, category="Flavor")
    return db.execute(
        """
        INSERT INTO flavours (
            brand, canonical_name, category, source_flavor_ref_id,
            canonical_brand, normalized_name, source, created_at, updated_at
        )
        VALUES (?, ?, 'Flavor', ?, ?, ?, 'Manual', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
        """,
        (brand, name, reference_id, brand, normalize_flavor_identity_name(name)),
    ).lastrowid


def review(request_id, actor_id, actor_role, action, flavour_id):
    statuses = {"add": "added", "match": "matched", "decline": "declined"}
    if action not in statuses:
        raise ValueError("Choose a review action.")
    with recipes_repo.transaction(immediate=True) as db:
        request = fetch(request_id)
        if not request or request["status"] != "pending":
            raise ValueError("This request is no longer pending.")
        if action == "match":
            match = db.execute(
                f"SELECT 1 FROM flavours f WHERE f.id = ? AND {visible_flavour_sql('f')}",
                (flavour_id,),
            ).fetchone()
            if not match:
                raise ValueError("Choose an existing visible flavour to match.")
        else:
            flavour_id = _create_flavour(db, request) if action == "add" else None
        status = statuses[action]
        db.execute(
            """
            UPDATE flavour_requests
            SET status = ?, flavour_id = ?, reviewed_by = ?, reviewed_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (status, flavour_id, actor_id, request_id),
        )
        tvw_admin_repo.insert_admin_audit_log(
            actor_user_id=actor_id, actor_role=actor_role, action=f"flavour_request_{status}",
            target_type="flavour_request", target_id=request_id, details={"flavour_id": flavour_id},
            commit=False,
        )
