"""Reviewable exact-identity consolidation. No fuzzy matches or historical mix rewrites."""

import hashlib
import json
import math
from collections import defaultdict

from config.catalogue_identity import canonical_item, recipe_flavour_sql, visible_flavour_sql
from config.canonical_library_brands import normalize_flavor_identity_name
from models.tvw_admin_repo import (
    _merge_user_stash_flavours,
    _source_target_ref_ids,
    _repoint_recipe_items_merge_dup_versions,
)
from config.reference_category_infer import merge_category_bucket
from config.catalogue_product_policy import product_kind


def category_plan(db):
    """Suggestions require explicit review, including corrections of old false hardware labels."""
    result = []
    for row in db.execute(
        "SELECT * FROM flavours WHERE COALESCE(merged_into_flavour_id,0)=0 "
        "AND COALESCE(is_hidden,0)=0 AND COALESCE(is_invalid,0)=0 ORDER BY id"
    ):
        item = dict(row)
        ref = dict(
            db.execute(
                "SELECT * FROM flavor_reference WHERE id=?",
                (item["source_flavor_ref_id"],),
            ).fetchone()
            or {}
        )
        proposed = merge_category_bucket(
            item["brand"],
            item["canonical_name"],
            item["category"],
            ref.get("is_nicotine", 0),
        )
        ref_proposed = (
            merge_category_bucket(
                ref.get("brand", ""),
                ref.get("name", ""),
                ref.get("category"),
                ref.get("is_nicotine", 0),
            )
            if ref
            else proposed
        )
        if proposed == item["category"] and (
            not ref or ref.get("category") == proposed
        ):
            continue
        issues = []
        kind = product_kind(item["brand"], item["canonical_name"])
        if kind in {
            "Pending Verification",
            "Powder Additive",
            "Other Chemical",
            "Fragrance",
            "Finished Liquid",
        }:
            issues.append(
                f"Excluded from recipe choices: {kind}; do not infer a mixing ingredient category"
            )
        if (
            ref
            and canonical_item(item["brand"], item["canonical_name"], "Flavor")[2]
            != canonical_item(ref.get("brand"), ref.get("name"), "Flavor")[2]
        ):
            issues.append(
                "Catalogue and linked ingredient names or manufacturers disagree; review their identity first"
            )
        if ref_proposed != proposed:
            issues.append(
                "Catalogue and linked ingredient disagree; review their identity first"
            )
        if (
            ref
            and db.execute(
                "SELECT 1 FROM mix_sessions ms JOIN recipe_items ri ON ri.version_id=ms.recipe_version_id "
                "WHERE ms.completed_at IS NULL AND ms.abandoned_at IS NULL AND ms.mode='guided' AND ri.ingredient_id=? LIMIT 1",
                (ref["id"],),
            ).fetchone()
        ):
            issues.append("Linked ingredient is used by an unfinished guided mix")
        payload = {
            "catalogue_id": item["id"],
            "brand": item["brand"],
            "name": item["canonical_name"],
            "proposed_category": proposed,
            "product_kind": kind,
            "before": item,
            "reference": ref,
            "issues": issues,
        }
        payload["fingerprint"] = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()
        result.append(payload)
    return result


def apply_category_correction(db, plan, *, actor_user_id, actor_role):
    return apply_category_corrections(
        db, [plan], actor_user_id=actor_user_id, actor_role=actor_role
    )[0]


def apply_category_corrections(db, plans, *, actor_user_id, actor_role):
    """Validate every selection once before writing; caller holds the write transaction.

    Shared ingredient links with the same correction are supported. Conflicting corrections,
    stale previews and blocked selections reject the whole batch before its first mutation.
    """
    if not plans:
        return []
    current_by_id = {p["catalogue_id"]: p for p in category_plan(db)}
    validated = []
    selected_ids = set()
    reference_targets = {}
    for plan in plans:
        current = current_by_id.get(plan["catalogue_id"])
        if not current or current["fingerprint"] != plan["fingerprint"]:
            raise ValueError(
                "Catalogue category changed since preview; generate a fresh plan."
            )
        if current["issues"]:
            raise ValueError("; ".join(current["issues"]))
        if current["catalogue_id"] in selected_ids:
            raise ValueError("A catalogue correction was selected more than once.")
        selected_ids.add(current["catalogue_id"])
        if current["reference"]:
            ref_id = current["reference"]["id"]
            previous = reference_targets.setdefault(
                ref_id, current["proposed_category"]
            )
            if previous != current["proposed_category"]:
                raise ValueError(
                    "Selected corrections disagree about a shared ingredient category."
                )
        validated.append(current)
    return [
        _apply_validated_category_correction(
            db, current, actor_user_id=actor_user_id, actor_role=actor_role
        )
        for current in validated
    ]


def _apply_validated_category_correction(db, current, *, actor_user_id, actor_role):
    db.execute(
        "UPDATE flavours SET category=? WHERE id=?",
        (current["proposed_category"], current["catalogue_id"]),
    )
    if current["reference"]:
        db.execute(
            "UPDATE flavor_reference SET category=?,is_nicotine=? WHERE id=?",
            (
                current["proposed_category"],
                int(current["proposed_category"] == "Nicotine"),
                current["reference"]["id"],
            ),
        )
    db.execute(
        "INSERT INTO tvw_admin_audit_logs(actor_user_id,actor_role,action,target_type,target_id,reason,details_json) "
        "VALUES(?,?,'catalogue_category_corrected','flavour',?,'Reviewed category correction',?)",
        (
            actor_user_id,
            actor_role,
            current["catalogue_id"],
            json.dumps(current, default=str),
        ),
    )
    return {
        "catalogue_id": current["catalogue_id"],
        "category": current["proposed_category"],
    }


def validate_active_mix_snapshots(db, reference_ids):
    """An override never edits an active bench; require its frozen formula and steps."""
    placeholders = ','.join('?' for _ in reference_ids)
    sessions = db.execute(f"""SELECT DISTINCT m.id,m.result_json FROM mix_sessions m
        JOIN recipe_items i ON i.version_id=m.recipe_version_id
        WHERE m.completed_at IS NULL AND m.abandoned_at IS NULL AND m.mode='guided'
          AND i.ingredient_id IN ({placeholders})""", tuple(reference_ids)).fetchall()
    for row in sessions:
        try:
            meta = json.loads(row['result_json'] or '{}')
        except (ValueError, TypeError):
            meta = {}
        if not isinstance(meta, dict) or not isinstance(meta.get('recovery_formula'), list) or not meta['recovery_formula'] or not meta.get('planned_composition'):
            raise ValueError(f"Mix #{row['id']} has no complete frozen formula. It cannot be overridden safely.")
        try:
            valid = all(isinstance(item, dict) and item.get('step_type') == 'add_ingredient'
                and item.get('name') and all(math.isfinite(float(item[k])) and float(item[k]) >= 0
                    for k in ('ml', 'target_grams')) for item in meta['recovery_formula'])
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            raise ValueError(f"Mix #{row['id']} has an invalid frozen formula; review it before merging.")
        if not db.execute('SELECT 1 FROM mix_session_steps WHERE mix_session_id=? LIMIT 1', (row['id'],)).fetchone():
            raise ValueError(f"Mix #{row['id']} has no saved steps. It cannot be overridden safely.")
    return [row['id'] for row in sessions]


def duplicate_plan(db, *, allow_active_mixes=False):
    groups = defaultdict(list)
    for row in db.execute(
        "SELECT * FROM flavours WHERE COALESCE(merged_into_flavour_id,0)=0 "
        "AND COALESCE(is_invalid,0)=0 AND COALESCE(is_hidden,0)=0 "
        "AND LOWER(COALESCE(moderation_status,'active'))='active' ORDER BY id"
    ):
        item = dict(row)
        brand, name, key = canonical_item(
            item["brand"], item["canonical_name"], item["category"]
        )
        if key is not None and json.loads(key)[0] == "Flavor":
            item["reference"] = dict(
                db.execute(
                    "SELECT * FROM flavor_reference WHERE id=?",
                    (item["source_flavor_ref_id"],),
                ).fetchone()
                or {}
            )
            groups[key].append(item)
    result = []
    for key, rows in sorted(groups.items()):
        if len(rows) < 2:
            continue
        rows.sort(
            key=lambda r: (
                -int(float(r["reference"].get("price_per_ml") or 0) > 0),
                r["id"],
            )
        )
        brand, name, _ = canonical_item(
            rows[0]["brand"], rows[0]["canonical_name"], rows[0]["category"]
        )
        issues = []
        refs = {r["source_flavor_ref_id"] for r in rows}
        for row in rows:
            ref = row["reference"]
            if (
                not ref
                or canonical_item(
                    ref.get("brand"), ref.get("name"), ref.get("category")
                )[2]
                != key
            ):
                issues.append(
                    f"Catalogue {row['id']} has a missing or conflicting ingredient link"
                )
        for ref_id in refs:
            others = db.execute(
                "SELECT id,brand,canonical_name,category FROM flavours "
                "WHERE source_flavor_ref_id=? AND COALESCE(merged_into_flavour_id,0)=0",
                (ref_id,),
            ).fetchall()
            if any(r["id"] not in {x["id"] for x in rows} for r in others):
                issues.append(
                    f"Ingredient {ref_id} is shared with a catalogue entry outside this group"
                )
            active_mix = db.execute(
                "SELECT 1 FROM mix_sessions ms JOIN recipe_items ri ON ri.version_id=ms.recipe_version_id "
                "WHERE ms.completed_at IS NULL AND ms.abandoned_at IS NULL AND ms.mode='guided' AND ri.ingredient_id=? LIMIT 1",
                (ref_id,),
            ).fetchone()
            if active_mix:
                if allow_active_mixes:
                    try:
                        validate_active_mix_snapshots(db, [ref_id])
                    except ValueError as exc:
                        issues.append(str(exc))
                else:
                    issues.append(f"Ingredient {ref_id} is used by an unfinished guided mix")
        payload = {
            "identity": key,
            "brand": brand,
            "name": name,
            "target_id": rows[0]["id"],
            "source_ids": [r["id"] for r in rows[1:]],
            "rows": rows,
            "issues": sorted(set(issues)),
        }
        payload["fingerprint"] = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()
        result.append(payload)
    return result


def consolidate_group(db, plan, *, actor_user_id, actor_role):
    """Caller holds a write transaction and commits only after every selected group succeeds."""
    current = next(
        (p for p in duplicate_plan(db) if p["identity"] == plan["identity"]), None
    )
    if current is None or current["fingerprint"] != plan["fingerprint"]:
        raise ValueError("Catalogue changed since preview; generate a fresh plan.")
    if current["issues"]:
        raise ValueError("; ".join(current["issues"]))
    return _consolidate_validated_group(db, current, actor_user_id=actor_user_id, actor_role=actor_role)


def consolidate_groups(db, plans, *, actor_user_id, actor_role, current_plans=None, allow_active_mixes=False):
    """Validate the whole selection against one snapshot before modifying any group."""
    if not plans or len(plans) > 25:
        raise ValueError("Select between one and 25 groups per batch.")
    current = {p['identity']: p for p in (duplicate_plan(db, allow_active_mixes=allow_active_mixes) if current_plans is None else current_plans)}
    validated = []
    seen = set()
    for plan in plans:
        item = current.get(plan['identity'])
        if plan['identity'] in seen or not item or item['fingerprint'] != plan['fingerprint']:
            raise ValueError("Catalogue changed since preview; generate a fresh plan.")
        if item['issues']:
            raise ValueError('; '.join(item['issues']))
        seen.add(plan['identity'])
        validated.append(item)
    if allow_active_mixes:
        if actor_role not in {'Master', 'Old Goat'}:
            raise ValueError('Only Master or Old Goat may override active mixes.')
        for p in validated:
            sessions = validate_active_mix_snapshots(db, {r['source_flavor_ref_id'] for r in p['rows']})
            if sessions:
                db.execute("INSERT INTO tvw_admin_audit_logs(actor_user_id,actor_role,action,target_type,target_id,reason,details_json) VALUES(?,?,'catalogue_active_mix_override','flavour',?,'Saved bench snapshots preserved',?)",
                    (actor_user_id, actor_role, p['target_id'], json.dumps({'session_ids': sessions})))
    return [_consolidate_validated_group(db, p, actor_user_id=actor_user_id, actor_role=actor_role) for p in validated]


def _consolidate_validated_group(db, current, *, actor_user_id, actor_role):
    target_id = current["target_id"]
    target = next(r for r in current["rows"] if r["id"] == target_id)
    _merge_entries(db, current["rows"], target, actor_user_id=actor_user_id, reason="Exact identity catalogue cleanup")
    db.execute(
        "UPDATE flavours SET brand=?,canonical_brand=?,canonical_name=?,normalized_name=? WHERE id=?",
        (
            current["brand"],
            current["brand"],
            current["name"],
            normalize_flavor_identity_name(current["name"]),
            target_id,
        ),
    )
    db.execute(
        "INSERT INTO tvw_admin_audit_logs(actor_user_id,actor_role,action,target_type,target_id,reason,details_json) "
        "VALUES(?,?,'catalogue_identity_consolidated','flavour',?,'Exact identity cleanup',?)",
        (actor_user_id, actor_role, target_id, json.dumps(current, default=str)),
    )
    return {"target_id": target_id, "source_ids": current["source_ids"]}


def _table_exists(db, table):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone() is not None


def _move_private_notebooks(db, source, target_id):
    if not _table_exists(db, "flavour_private_notebooks"):
        return
    for notebook in db.execute(
        "SELECT user_id, notes, updated_at FROM flavour_private_notebooks WHERE flavour_id=?", (source["id"],)
    ).fetchall():
        keys = (notebook["user_id"], target_id)
        existing = db.execute(
            "SELECT notes, updated_at FROM flavour_private_notebooks WHERE user_id=? AND flavour_id=?", keys,
        ).fetchone()
        if existing is None:
            db.execute(
                "UPDATE flavour_private_notebooks SET flavour_id=? WHERE user_id=? AND flavour_id=?",
                (target_id, notebook["user_id"], source["id"]),
            )
            continue
        notes = existing["notes"]
        if notebook["notes"]:
            notes = (
                f"{notes}\n\n[Notes from {source['brand']} · {source['canonical_name']} ({notebook['updated_at']})]\n{notebook['notes']}"
                if notes else notebook["notes"]
            )
        db.execute(
            "UPDATE flavour_private_notebooks SET notes=?, updated_at=MAX(updated_at, ?) WHERE user_id=? AND flavour_id=?",
            (notes, notebook["updated_at"], *keys),
        )
        db.execute("DELETE FROM flavour_private_notebooks WHERE user_id=? AND flavour_id=?", (notebook["user_id"], source["id"]))


def _move_recipe_cost_overrides(db, source_ref, target_ref):
    if not _table_exists(db, "recipe_cost_ingredient_overrides"):
        return
    for source in db.execute(
        "SELECT * FROM recipe_cost_ingredient_overrides WHERE ingredient_id=?", (source_ref,)
    ).fetchall():
        target = db.execute(
            "SELECT * FROM recipe_cost_ingredient_overrides WHERE recipe_id=? AND version_id=? AND ingredient_id=?",
            (source["recipe_id"], source["version_id"], target_ref),
        ).fetchone()
        if target is None:
            db.execute("UPDATE recipe_cost_ingredient_overrides SET ingredient_id=? WHERE id=?", (target_ref, source["id"]))
            continue
        columns = ("catalogue_reference_id", "manual_price_per_ml")
        values = [source[col] if target[col] is None else target[col] for col in columns]
        if any(source[col] is not None and target[col] is not None and source[col] != target[col] for col in columns):
            raise ValueError(f"Recipe #{source['recipe_id']} has conflicting costing overrides. Resolve them before merging.")
        db.execute(
            "UPDATE recipe_cost_ingredient_overrides SET catalogue_reference_id=?, manual_price_per_ml=?, "
            "updated_at=MAX(updated_at, ?) WHERE id=?", (*values, source["updated_at"], target["id"]),
        )
        db.execute("DELETE FROM recipe_cost_ingredient_overrides WHERE id=?", (source["id"],))


def _merge_entries(db, rows, target, *, actor_user_id, reason):
    target_id = target["id"]
    target_ref = target["source_flavor_ref_id"]
    source_refs = set()
    recipe_items = stash_rows = 0
    db.execute(
        "INSERT OR IGNORE INTO flavour_aliases(flavour_id,alias_raw,alias_normalized,source) "
        "VALUES(?,?,?,?)",
        (
            target_id,
            target["canonical_name"],
            normalize_flavor_identity_name(target["canonical_name"]),
            "catalogue_cleanup",
        ),
    )
    for source in rows:
        sid = source["id"]
        if sid == target_id:
            continue
        source_ref = source["source_flavor_ref_id"]
        if source_ref != target_ref:
            _move_recipe_cost_overrides(db, source_ref, target_ref)
            recipe_items += _repoint_recipe_items_merge_dup_versions(
                db, source_ref_id=source_ref, target_ref_id=target_ref
            )
            # Keep individual stock lots, costs and quantities. Only their ingredient link changes.
            db.execute(
                "UPDATE library_items SET reference_id=? WHERE reference_id=?",
                (target_ref, source_ref),
            )
            for table, column in [
                ("recipe_reference_flavours", "matched_flavor_id"),
                ("flavor_aliases", "target_flavor_id"),
            ]:
                columns = {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}
                if column in columns:
                    db.execute(
                        f"UPDATE {table} SET {column}=? WHERE {column}=?",
                        (target_ref, source_ref),
                    )
            db.execute(
                """
                UPDATE flavor_reference
                SET price_per_ml = (SELECT price_per_ml FROM flavor_reference WHERE id=?),
                    price_10ml = (SELECT price_10ml FROM flavor_reference WHERE id=?)
                WHERE id=? AND COALESCE(price_per_ml, 0) <= 0
                  AND (SELECT price_per_ml FROM flavor_reference WHERE id=?) > 0
                """,
                (source_ref, source_ref, target_ref, source_ref),
            )
            source_refs.add(source_ref)
        stash_rows += _merge_user_stash_flavours(
            db, source_flavour_id=sid, target_flavour_id=target_id
        )
        _move_private_notebooks(db, source, target_id)
        for table in (
            "expert_flavour_reviews", "flavour_purchase_purposes", "flavour_tasting_tests",
            "flavour_notes", "flavour_reviews", "flavour_requests",
        ):
            if _table_exists(db, table):
                db.execute(f"UPDATE {table} SET flavour_id=? WHERE flavour_id=?", (target_id, sid))
        db.execute(
            "UPDATE flavours SET merged_into_flavour_id=? WHERE merged_into_flavour_id=?",
            (target_id, sid),
        )
        # Supplier metadata and all original price fields remain on archived source rows.
        db.execute(
            "INSERT OR IGNORE INTO flavour_aliases(flavour_id,alias_raw,alias_normalized,source) "
            "VALUES(?,?,?,?)",
            (
                target_id,
                source["canonical_name"],
                normalize_flavor_identity_name(source["canonical_name"]),
                "catalogue_cleanup",
            ),
        )
        for alias in db.execute(
            "SELECT alias_raw,alias_normalized,source FROM flavour_aliases WHERE flavour_id=?",
            (sid,),
        ).fetchall():
            db.execute(
                "INSERT OR IGNORE INTO flavour_aliases(flavour_id,alias_raw,alias_normalized,source) "
                "VALUES(?,?,?,?)",
                (
                    target_id,
                    alias["alias_raw"],
                    alias["alias_normalized"],
                    alias["source"],
                ),
            )
        for column in ("avg_usage", "default_percent", "profile"):
            db.execute(
                f"UPDATE flavours SET {column}=? WHERE id=? AND ({column} IS NULL OR {column}='' OR {column}=0)",
                (source.get(column), target_id),
            )
        db.execute(
            "UPDATE flavours SET merged_into_flavour_id=?,merged_at=CURRENT_TIMESTAMP,is_hidden=1,"
            "moderation_status='merged',moderation_reason=?,"
            "updated_by_user_id=?,updated_at=CURRENT_TIMESTAMP WHERE id=?",
            (target_id, reason, actor_user_id, sid),
        )
    for ref_id in source_refs:
        # Historical mixes and supplier data still reference the archived ingredient.
        db.execute("UPDATE flavor_reference SET active=0 WHERE id=?", (ref_id,))
    return recipe_items, stash_rows


def merge_pair(db, *, source_id, target_id, actor_user_id, actor_role, reason="", allow_active_mixes=False):
    rows = {row["id"]: dict(row) for row in db.execute("SELECT * FROM flavours WHERE id IN (?,?)", (source_id, target_id))}
    if source_id not in rows or target_id not in rows:
        raise ValueError("Source or target flavour not found.")
    source, target = rows[source_id], rows[target_id]
    source_ref, target_ref = _source_target_ref_ids(source=source, target=target)
    if not db.execute(
        f"SELECT 1 FROM flavours f JOIN flavor_reference fr ON fr.id=f.source_flavor_ref_id "
        f"WHERE f.id=? AND {visible_flavour_sql('f')}", (target_id,)
    ).fetchone():
        raise ValueError("Choose a visible, active target flavour.")
    if not db.execute(f"SELECT 1 FROM flavor_reference fr WHERE fr.id=? AND {recipe_flavour_sql('fr')} "
                      "AND COALESCE(is_nicotine,0)=0", (source_ref,)).fetchone():
        raise ValueError("The source ingredient must be a flavour concentrate.")
    if source_ref != target_ref:
        if db.execute(
            "SELECT 1 FROM flavours WHERE source_flavor_ref_id=? AND id<>? AND COALESCE(merged_into_flavour_id,0)=0 LIMIT 1",
            (source_ref, source_id),
        ).fetchone():
            raise ValueError("The source ingredient is shared with another catalogue entry. Review those links first.")
        if db.execute(
            "SELECT 1 FROM mix_sessions m JOIN recipe_items i ON i.version_id=m.recipe_version_id "
            "WHERE m.completed_at IS NULL AND m.abandoned_at IS NULL AND m.mode='guided' AND i.ingredient_id IN (?,?) LIMIT 1",
            (source_ref, target_ref),
        ).fetchone():
            if not allow_active_mixes:
                raise ValueError("Finish or abandon the guided mix using these flavours before merging.")
            if actor_role not in {'Master', 'Old Goat'}:
                raise ValueError('Only Master or Old Goat may override active mixes.')
            validate_active_mix_snapshots(db, [source_ref, target_ref])
            reason = '[Active-mix override; saved bench snapshots preserved] ' + reason
    reason = reason.strip() or "Confirmed catalogue duplicate"
    recipe_items, stash_rows = _merge_entries(db, [source], target, actor_user_id=actor_user_id, reason=reason)
    details = {
        "target_flavour_id": target_id, "source_flavor_ref_id": source_ref, "target_flavor_ref_id": target_ref,
        "recipe_items_touched": recipe_items, "stash_rows_merged": stash_rows, "before": source,
    }
    db.execute(
        "INSERT INTO tvw_admin_audit_logs(actor_user_id,actor_role,action,target_type,target_id,reason,details_json) "
        "VALUES(?,?,'flavour_merge_execute','flavour',?,?,?)",
        (actor_user_id, actor_role, source_id, reason, json.dumps(details, default=str)),
    )
    return {"source_flavour_id": source_id, "ingredient_changed": source_ref != target_ref, **details}
