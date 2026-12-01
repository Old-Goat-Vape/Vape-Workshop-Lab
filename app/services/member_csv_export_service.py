"""Export the signed-in member's recipe and flavour records."""
import csv
import io
import json

from config.catalogue_identity import visible_flavour_sql
from db import get_db
from services import stash_service

RECIPE_COLUMNS = (
    "recipe_id", "recipe_name", "recipe_code", "visibility", "status",
    "version_id", "version", "is_current", "version_created_at", "recipe_updated_at",
    "target_vg_pg", "default_batch_ml", "default_nic_mg_ml", "default_nic_base_mg_ml",
    "default_nicotine_carrier", "total_flavour_percent", "steep_days",
    "profiles_json", "tags_json", "short_description", "description", "recipe_notes",
    "private_notes", "ingredient_position", "ingredient_reference_id",
    "ingredient_brand", "ingredient_name", "ingredient_percent",
)
FLAVOUR_COLUMNS = (
    "record_type", "record_id", "flavour_id", "ingredient_reference_id", "brand",
    "flavour_name", "recorded_at", "test_id", "test_created_at", "test_label", "test_kind",
    "test_percent", "test_pg_percent", "test_device", "test_power_watts",
    "steep_days", "perceived_strength", "rating", "notes", "quantity",
    "quantity_unit", "quantity_status", "reviewer", "source_url", "source_testing_header",
    "tasted_on", "sensory_json",
)


def _spreadsheet_cell(value):
    if isinstance(value, str) and (
        value.startswith(("\t", "\r", "\n")) or value.lstrip().startswith(("=", "+", "-", "@"))
    ):
        return "'" + value
    return value


def csv_file(columns, rows):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(columns)
    for row in rows:
        writer.writerow(_spreadsheet_cell(row.get(column)) for column in columns)
    return io.BytesIO(output.getvalue().encode("utf-8-sig"))


def recipe_rows(user_id):
    db = get_db()
    tags_by_recipe = {}
    for row in db.execute("""
        SELECT t.recipe_id, t.tag
        FROM recipe_tags t JOIN recipes r ON r.id = t.recipe_id
        WHERE r.created_by = ? AND COALESCE(r.active, 1) = 1
        ORDER BY t.id
    """, (user_id,)):
        tags_by_recipe.setdefault(row["recipe_id"], []).append(row["tag"])
    tags = {recipe_id: json.dumps(values, ensure_ascii=False) for recipe_id, values in tags_by_recipe.items()}

    for row in db.execute("""
        SELECT r.id AS recipe_id, r.name AS recipe_name, r.recipe_code, r.visibility, r.status,
               v.id AS version_id, v.version_number AS version,
               CASE WHEN v.id IS NOT NULL THEN v.id = COALESCE(r.current_version_id, (
                   SELECT MAX(latest.id) FROM recipe_versions latest WHERE latest.recipe_id = r.id
               )) END AS is_current,
               v.created_at AS version_created_at, r.updated_at AS recipe_updated_at,
               v.target_vg_pg_ratio AS target_vg_pg, v.default_batch_ml, v.default_nic_mg_ml,
               v.default_nic_base_mg_ml, v.default_nicotine_carrier,
               v.total_flavor_percent AS total_flavour_percent,
               s.steep_days, s.profiles_json, s.short_description, s.description,
               v.notes AS recipe_notes, n.notes AS private_notes,
               CASE WHEN i.id IS NOT NULL THEN ROW_NUMBER() OVER (PARTITION BY v.id ORDER BY i.id) END
                   AS ingredient_position,
               i.ingredient_id AS ingredient_reference_id, fr.brand AS ingredient_brand,
               fr.name AS ingredient_name, i.amount_percent AS ingredient_percent
        FROM recipes r
        LEFT JOIN recipe_versions v ON v.recipe_id = r.id
        LEFT JOIN recipe_stories s ON s.version_id = v.id
        LEFT JOIN recipe_private_notebooks n ON n.recipe_id = r.id AND n.user_id = r.created_by
        LEFT JOIN recipe_items i ON i.version_id = v.id
        LEFT JOIN flavor_reference fr ON fr.id = i.ingredient_id
        WHERE r.created_by = ? AND COALESCE(r.active, 1) = 1
        ORDER BY r.id, v.id, i.id
    """, (user_id,)):
        yield dict(row, tags_json=tags.get(row["recipe_id"], "[]"))


def flavour_rows(*, user_id, role, username):
    db = get_db()
    stash, _, _ = stash_service.build_stash_page_rows(user_id=user_id, role=role, username=username)
    flavour_ids = {row["flavour_id"] for row in stash if row["flavour_id"] is not None}
    for row in stash:
        unknown = row["quantity_unknown"]
        yield {
            "record_type": "stash", "record_id": row["stash_item_id"], "flavour_id": row["flavour_id"],
            "ingredient_reference_id": row["reference_id"], "brand": row["brand"],
            "flavour_name": row["display_name"], "quantity": None if unknown else row["quantity_ml"],
            "quantity_unit": row["unit"], "quantity_status": "unknown" if unknown else "known",
        }

    for row in db.execute("""
        SELECT records.*, f.source_flavor_ref_id AS ingredient_reference_id,
               f.brand, f.canonical_name AS flavour_name
        FROM (
            SELECT 'notebook' AS record_type, n.flavour_id AS record_id,
                   n.flavour_id, n.updated_at AS recorded_at,
                   NULL AS steep_days, NULL AS rating, n.notes
            FROM flavour_private_notebooks n WHERE n.user_id = :owner
            UNION ALL
            SELECT 'community_note', n.id, n.flavour_id, n.created_at, NULL, NULL, n.note
            FROM flavour_notes n WHERE n.author_user_id = :owner
            UNION ALL
            SELECT 'personal_review', r.id, r.flavour_id, r.created_at, r.steep_days, r.rating, r.review
            FROM flavour_reviews r WHERE r.author_user_id = :owner
        ) records
        JOIN flavours f ON f.id = records.flavour_id
        ORDER BY records.flavour_id, records.record_type, records.record_id
    """, {"owner": user_id}):
        flavour_ids.add(row["flavour_id"])
        yield dict(row)

    for row in db.execute("""
        SELECT CASE WHEN o.id IS NULL THEN 'tasting_test' ELSE 'tasting_observation' END AS record_type,
               COALESCE(o.id, t.id) AS record_id, f.id AS flavour_id,
               f.source_flavor_ref_id AS ingredient_reference_id, f.brand, f.canonical_name AS flavour_name,
               COALESCE(o.created_at, t.created_at) AS recorded_at, t.id AS test_id,
               t.created_at AS test_created_at, t.label AS test_label, t.kind AS test_kind,
               t.percentage AS test_percent, t.pg_percent AS test_pg_percent,
               t.device AS test_device, t.power_watts AS test_power_watts,
               o.age_days AS steep_days, o.strength AS perceived_strength, o.impressions AS notes,
               o.tasted_on, o.sensory_json
        FROM flavour_tasting_tests t
        JOIN flavours f ON f.id = t.flavour_id
        LEFT JOIN flavour_tasting_observations o ON o.test_id = t.id
        WHERE t.user_id = ?
        ORDER BY f.id, t.id, o.age_days, o.id
    """, (user_id,)):
        flavour_ids.add(row["flavour_id"])
        yield dict(row)

    # Include citations for reference reviews associated with flavours in this export.
    ids = sorted(flavour_ids)
    for start in range(0, len(ids), 400):
        batch = ids[start:start + 400]
        placeholders = ", ".join("?" for _ in batch)
        for row in db.execute(f"""
            SELECT 'reference_review' AS record_type, r.source_key AS record_id, f.id AS flavour_id,
                   f.source_flavor_ref_id AS ingredient_reference_id, f.brand, f.canonical_name AS flavour_name,
                   r.reviewer, r.source_url, r.testing_header AS source_testing_header
            FROM expert_flavour_reviews r
            JOIN flavours f ON f.id = r.flavour_id
            WHERE r.match_status = 'matched' AND r.flavour_id IN ({placeholders}) AND {visible_flavour_sql('f')}
            ORDER BY f.id, r.reviewer, r.source_key
        """, batch):
            yield dict(row)
