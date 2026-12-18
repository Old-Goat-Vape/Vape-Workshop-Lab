from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import sqlite3
import secrets
import uuid

from secrets import compare_digest

from flask import Blueprint, abort, current_app, flash, make_response, redirect, render_template, request, session, url_for, send_file
from werkzeug.exceptions import RequestEntityTooLarge

from db import SQLITE_BUSY_USER_MESSAGE, is_sqlite_busy_error, sqlite_retry
from models import recipes_repo, users_repo
from services import flavour_request_service, guided_mix_session_service
from services import guided_mix_start_service
from services import recipe_library_discovery_service
from services import recipe_library_presentation, recognition_service, mixer_rank_service
from services import stash_service
from services import recipe_sharing_service
from services import what_can_i_make_service
from services import recipe_builder_service, recipe_story_service, recipe_artwork_service
from services.guided_mix_start_service import GuidedMixFormError
from services.recipe_builder_service import RecipeBuilderFormError
from utils.guided_mix_perf import (
    guided_mix_perf_span,
    log_guided_mix_stage,
    new_guided_mix_request_id,
)
from utils.auth import (
    can_access_tvw_admin,
    is_old_goat_role,
    can_access_private_costs,
    guest_or_login_required,
    is_guest_session,
    login_required,
    tvw_enforce_account_before_request,
)

tvw_recipes_bp = Blueprint("tvw_recipes", __name__)


def _editor_flavour_seed(items: list) -> list:
    ids = [int(i.get("ingredient_id") or 0) for i in (items or [])]
    ids = [x for x in ids if x > 0]
    if not ids:
        return []
    return list(recipes_repo.fetch_flavour_reference_map(ids).values())


@tvw_recipes_bp.before_request
def _tvw_recipes_account_gate():
    return tvw_enforce_account_before_request(for_api=False)


def _render_recipe_builder(
    *,
    mode: str,
    recipe=None,
    active_version=None,
    items=None,
    tags=None,
    flavour_options=None,
    form_values=None,
    form_errors=None,
    flavour_rows=None,
):
    if active_version and form_values is not None and 'has_image' not in form_values:
        form_values['has_image'] = recipe_story_service.read(active_version['id'])['has_image']
    return render_template(
        "tvw_recipe_builder.html",
        mode=mode,
        privacy_locked=bool(recipe and int(recipe.get('created_by') or 0)!=int(session.get('user_id') or 0)),
        profile_options=recipe_story_service.PROFILES,
        artwork_options=recipe_artwork_service.preview_artworks(),
        recipe=recipe,
        active_version=active_version,
        items=items or [],
        tags=tags or [],
        flavour_options=flavour_options or [],
        form_values=form_values or {},
        form_errors=form_errors or {},
        flavour_rows=flavour_rows,
    )


@tvw_recipes_bp.route("/recipes/new")
@guest_or_login_required
def tvw_recipe_new():
    if not is_guest_session() and request.args.get('guided') == '1':
        from services.stash_recipe_guide_service import build_context, draft_rows
        context = build_context(user_id=int(session['user_id']), role=session.get('role'), username=session.get('username'))
        try:
            selected = [int(v) for v in request.args.getlist('flavour')]
            rows = draft_rows(context, selected, [request.args.get(f'pct_{rid}', '') for rid in selected])
        except (ValueError, TypeError):
            flash('Check your selected flavours, percentages and stock for a 10 ml test.', 'warning')
            return redirect(url_for('tvw_community.recipe_guide'))
        return _render_recipe_builder(mode='create', flavour_rows=rows, form_values=dict(
            name='My stash experiment', visibility='private', status='wip', calc_target_ml='10',
            calc_target_nic='0', calc_pg_ratio='30', calc_vg_ratio='70',
            notes='Stash recipe guide beta: experimental starting point based on aggregate recipe usage. Record your tasting, steep age, balance, sweetness, cooling and next adjustment here.'))
    if request.args.get('practice') == '1':
        return _render_recipe_builder(mode='create',form_values=dict(name='My first practice mix',visibility='private',status='wip',calc_target_ml='10',calc_target_nic='0',calc_pg_ratio='30',calc_vg_ratio='70'))
    return _render_recipe_builder(mode="create")


def _slugify(name: str) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", str(name or "").strip().lower()).strip("-")
    return text or "recipe"


def _next_version(last_version: str | None) -> str:
    if not last_version:
        return "1.0"
    try:
        return f"{(float(last_version) + 0.1):.1f}"
    except Exception:
        return "1.0"


@tvw_recipes_bp.route("/recipes", methods=["GET"])
@guest_or_login_required
def tvw_recipe_library():
    search = (request.args.get("search") or "").strip()
    status = (request.args.get("status") or "").strip().lower()
    visibility = (request.args.get("visibility") or "").strip().lower()
    tag = (request.args.get("tag") or "").strip().lower()
    sort_by = (request.args.get("sort") or "updated").strip().lower()
    if sort_by not in {"updated", "newest", "name", "stash", "rating", "favorites"}:
        sort_by = "updated"
    sort_dir = (request.args.get("dir") or "desc").strip().lower()
    if sort_dir not in {"asc", "desc"}:
        sort_dir = "desc"
    batch_ml_raw = (request.args.get("batch_ml") or "").strip()
    target_batch_ml = None
    if batch_ml_raw:
        try:
            target_batch_ml = float(batch_ml_raw)
        except ValueError:
            target_batch_ml = None

    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    page_size = 20
    uid = int(session.get("user_id")) if session.get("user_id") is not None else None
    role_s = str(session.get("role") or "")
    viewer_is_old_goat = is_old_goat_role(role_s)
    username_s = str(session.get("username") or "")
    favorites_only = (request.args.get("favorites") or "").strip() in ("1", "true", "yes")
    favorites_user_id = uid if favorites_only and uid is not None else None
    mine_only = (request.args.get("mine") or "").strip() in ("1", "true", "yes")
    owner_user_id = uid if mine_only and uid is not None else None
    shared_only = request.args.get('shared') == '1'
    if is_guest_session():
        visibility = "public"
        favorites_only = mine_only = shared_only = False
        if sort_by in {"stash", "favorites"}:
            sort_by = "updated"


    stash_meta: dict | None = None
    if sort_by == "stash":
        recipes, total, stash_meta = recipe_library_discovery_service.fetch_tvw_library_stash_sorted_page(
            search=search,
            status=status,
            visibility=visibility,
            tag=tag,
            page=page,
            page_size=page_size,
            user_id=uid,
            viewer_is_old_goat=viewer_is_old_goat,
            role=role_s,
            username=username_s,
            target_batch_ml=target_batch_ml,
            favorites_user_id=favorites_user_id,
            owner_user_id=owner_user_id,
            shared_with_user_id=uid if shared_only else None,
        )
        total_pages = recipe_library_discovery_service.stash_sorted_total_pages(
            ranked_pool_size=int((stash_meta or {}).get("stash_rank_pool") or 0),
            page_size=page_size,
        )
    else:
        recipes, total = recipes_repo.fetch_tvw_library(
            search=search,
            status=status,
            visibility=visibility,
            tag=tag,
            page=page,
            page_size=page_size,
            sort_by=sort_by,
            sort_dir=sort_dir,
            viewer_user_id=uid,
            viewer_is_old_goat=viewer_is_old_goat,
            favorites_user_id=favorites_user_id,
            owner_user_id=owner_user_id,
            shared_with_user_id=uid if shared_only else None,
        )
        recipe_library_discovery_service.enrich_recipes_with_stash_summary(
            recipes,
            user_id=uid,
            role=role_s,
            username=username_s,
            target_batch_ml=target_batch_ml,
        )
        total_pages = (total + page_size - 1) // page_size if total else 1

    recipe_library_presentation.enrich_recipes_for_library_cards(
        recipes,
        viewer_user_id=uid,
        viewer_username=username_s,
    )
    recognition_service.annotate_recipes(recipes)
    scope_counts = recipe_library_presentation.library_scope_counts(
        viewer_user_id=uid,
        viewer_is_old_goat=viewer_is_old_goat,
    )
    active_scope = recipe_library_presentation.detect_library_scope(
        favorites_only=favorites_only,
        mine_only=mine_only,
        visibility=visibility,
    )
    if shared_only:active_scope='shared'
    sort_label = recipe_library_presentation.sort_label(sort_by=sort_by, sort_dir=sort_dir)
    advanced_filters_active = bool(
        status or tag or (visibility and active_scope not in {"public", "private"}) or sort_by != "updated" or sort_dir != "desc"
    )

    return render_template(
        "tvw_recipe_library.html",
        recipes=recipes,
        total=total,
        page=page,
        total_pages=total_pages,
        filters={
            "search": search,
            "status": status,
            "visibility": visibility,
            "tag": tag,
            "sort": sort_by,
            "dir": sort_dir,
            "batch_ml": batch_ml_raw,
            "favorites": favorites_only,
            "mine": mine_only,
            "shared": shared_only,
        },
        scope_counts=scope_counts,
        active_scope=active_scope,
        sort_label=sort_label,
        advanced_filters_active=advanced_filters_active,
        stash_meta=stash_meta,
        viewer_is_old_goat=viewer_is_old_goat,
        viewer_username=username_s,
    )


@tvw_recipes_bp.route("/what-can-i-make")
@login_required
def tvw_what_can_i_make():
    raw_batch = (request.args.get("batch_ml") or "").strip()
    target_batch_ml = None
    if raw_batch:
        try:
            target_batch_ml = float(raw_batch)
        except ValueError:
            target_batch_ml = None
    bundle = what_can_i_make_service.build_what_can_i_make_bundle(
        user_id=int(session.get("user_id")) if session.get("user_id") is not None else None,
        role=str(session.get("role") or ""),
        username=str(session.get("username") or ""),
        target_batch_ml=target_batch_ml,
    )
    group = request.args.get("group", "")
    recipe_groups = {"ready", "low_stock", "short_batch", "missing_1", "missing_2", "missing_more"}
    page = max(1, request.args.get("page", 1, type=int))
    page_size = 10
    if group in recipe_groups:
        last_page = max(1, (len(bundle[group]) + page_size - 1) // page_size)
        page = min(page, last_page)
    return render_template(
        "tvw_what_can_i_make.html", wcm=bundle,
        result_group=group, result_page=page, result_page_size=page_size,
    )


@tvw_recipes_bp.route("/my-mixes")
@login_required
def tvw_my_mixes():
    uid = int(session.get("user_id"))
    filt = (request.args.get("filter") or "all").strip().lower()
    if filt not in ("all", "in_progress", "completed", "guided", "quick", "abandoned"):
        filt = "all"
    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    page = max(1, page)
    page_size = 20
    rows, total = guided_mix_session_service.list_user_mix_sessions(
        user_id=uid,
        page=page,
        page_size=page_size,
        filter_mode=filt,
    )
    from services import batch_steeping_service as steeping
    for row in rows:
        row['steeping']=steeping.fetch(row['id'],uid)
    total_pages = (total + page_size - 1) // page_size if total else 1
    if page > total_pages and total > 0:
        return redirect(url_for("tvw_recipes.tvw_my_mixes", filter=filt, page=total_pages))
    return render_template(
        "tvw_my_mixes.html",
        sessions=rows,
        filter_active=filt,
        page=page,
        total=total,
        total_pages=total_pages,
    )


@tvw_recipes_bp.route('/steeping')
@login_required
def tvw_steeping_shelf():
    from services import batch_steeping_service as steeping
    page=max(1,request.args.get('page',1,type=int) or 1)
    batches=steeping.list_for(int(session['user_id']),page=page)
    return render_template('tvw_steeping_shelf.html',batches=batches,page=page,total=steeping.shelf_count(int(session['user_id'])))


@tvw_recipes_bp.route('/my-mixes/<int:session_id>/steeping',methods=['GET','POST'])
@login_required
def tvw_batch_steeping(session_id):
    from services import batch_steeping_service as steeping
    uid=int(session['user_id'])
    try:batch=steeping.fetch(session_id,uid)
    except LookupError:abort(404)
    if 'batch_steeping_token' not in session:session['batch_steeping_token']=secrets.token_urlsafe(32)
    if request.method=='POST':
        token=request.form.get('steeping_token','')
        if not token or not secrets.compare_digest(token,session['batch_steeping_token']):abort(403)
        action=request.form.get('action','save')
        try:
            if action=='save':steeping.save(session_id,uid,request.form.get('steep_days',''),request.form.get('remind')=='1')
            elif action=='confirm':steeping.confirm_quick(session_id,uid)
            elif action=='acknowledge':steeping.acknowledge(session_id,uid)
            elif action=='taste':steeping.add_tasting(session_id,uid,request.form.get('notes'),request.form.get('readiness'),request.form.get('score',''))
            else:abort(400)
        except ValueError as exc:flash(str(exc),'warning')
        else:flash('Batch updated.','success')
        return redirect(url_for('.tvw_batch_steeping',session_id=session_id))
    return render_template('tvw_batch_steeping.html',batch=batch,tastings=steeping.tastings(session_id,uid),
        readiness_options=steeping.READINESS,steeping_token=session['batch_steeping_token'])


@tvw_recipes_bp.route("/my-mixes/<int:session_id>/<action>", methods=["POST"])
@login_required
def tvw_mix_lifecycle(session_id: int, action: str):
    if action not in {"abandon", "restore"}:
        abort(404)
    from services.mix_session_lifecycle_service import set_abandoned
    try:
        set_abandoned(session_id=session_id, user_id=int(session["user_id"]), abandoned=action == "abandon")
    except LookupError:
        abort(404)
    except ValueError as exc:
        flash(str(exc), "warning")
    else:
        flash("Mix abandoned. You can restore it from Abandoned." if action == "abandon" else "Mix restored. Resume it from In progress.", "success")
    filt = request.form.get("filter", "all")
    if filt not in {"all", "in_progress", "completed", "guided", "quick", "abandoned"}:
        filt = "all"
    return redirect(url_for("tvw_recipes.tvw_my_mixes", filter=filt))


@tvw_recipes_bp.route("/guided-mix")
@login_required
def tvw_guided_mix_index():
    return redirect(url_for("tvw_recipes.tvw_my_mixes"))


@tvw_recipes_bp.route("/guided-mix/session/<int:session_id>")
@login_required
def tvw_guided_mix_session(session_id: int):
    req_id = session.pop("_guided_mix_perf_req", None) or new_guided_mix_request_id()
    from utils.guided_mix_perf import set_guided_mix_request_id

    set_guided_mix_request_id(str(req_id))
    with guided_mix_perf_span("route_guided_session_get", session_id=int(session_id), request=req_id) as span:
        uid = int(session.get("user_id"))
        with guided_mix_perf_span("session-page-bundle", session_id=int(session_id)):
            bundle = guided_mix_session_service.get_guided_session_bundle(session_id=session_id, user_id=uid)
        if not bundle:
            abort(404)
        with guided_mix_perf_span("session-page-recipe-gate", session_id=int(session_id)):
            recipe = recipes_repo.fetch_recipe(int(bundle["recipe_id"]))
            if not recipe or not recipes_repo.can_view_recipe_in_tvw_community(
                recipe,
                viewer_user_id=uid,
                viewer_is_old_goat=is_old_goat_role(session.get("role")),
            ):
                flash("This mix session is unavailable.", "warning")
                return redirect(url_for("tvw_recipes.tvw_my_mixes"))
        with guided_mix_perf_span("session-page-render", session_id=int(session_id)):
            from services.sensory_profile_service import personal_contributions

            contributions = personal_contributions(uid, (
                (step.get("payload") or {}).get("ingredient_id")
                for step in bundle.get("steps", ())
                if step.get("step_type") == "add_ingredient"
            ))
            html = render_template(
                "tvw_guided_mix_session.html",
                session_id=session_id,
                bundle=bundle,
                recipe=recipe,
                personal_contributions_by_ref=contributions,
            )
        span["html_bytes"] = len(html.encode("utf-8")) if isinstance(html, str) else 0
        log_guided_mix_stage(
            "session-page",
            session_id=int(session_id),
            html_bytes=span.get("html_bytes"),
            step_count=len(bundle.get("steps") or []),
            mix_summary=bool(bundle.get("mix_summary")),
        )
        return html


@tvw_recipes_bp.route("/recipes/<slug>/guided-mix/start", methods=["POST"])
@login_required
def tvw_guided_mix_start_post(slug: str):
    return _start_guided_mix_from_recipe(slug)


@tvw_recipes_bp.route("/recipes/<slug>/guided-mix", methods=["GET", "POST"])
@login_required
def tvw_guided_mix_start(slug: str):
    """Legacy URL — POST creates a session; GET redirects to recipe detail mixing panel."""
    if request.method == "POST":
        return _start_guided_mix_from_recipe(slug)
    recipe = recipes_repo.fetch_recipe_by_slug_or_id(slug)
    if not recipe:
        abort(404)
    uid = int(session.get("user_id")) if session.get("user_id") is not None else None
    if not recipes_repo.can_view_recipe_in_tvw_community(
        recipe,
        viewer_user_id=uid,
        viewer_is_old_goat=is_old_goat_role(session.get("role")),
    ):
        flash("This recipe is unavailable.", "warning")
        return redirect(url_for("tvw_recipes.tvw_recipe_library"))
    detail_slug = str(recipe.get("slug") or recipe["id"])
    qs = request.query_string.decode("utf-8")
    dest = url_for("tvw_recipes.tvw_recipe_detail", slug=detail_slug)
    if qs:
        dest = f"{dest}?{qs}"
    return redirect(f"{dest}#mix-card")


def _start_guided_mix_from_recipe(slug: str):
    req_id = new_guided_mix_request_id()
    with guided_mix_perf_span("route_guided_mix_start", slug=str(slug), request=req_id) as span:
        with guided_mix_perf_span("load-recipe"):
            recipe = recipes_repo.fetch_recipe_by_slug_or_id(slug)
        if not recipe:
            abort(404)
        uid = int(session.get("user_id")) if session.get("user_id") is not None else None
        if uid is None:
            abort(401)
        if not recipes_repo.can_view_recipe_in_tvw_community(
            recipe,
            viewer_user_id=uid,
            viewer_is_old_goat=is_old_goat_role(session.get("role")),
        ):
            flash("This recipe is unavailable.", "warning")
            return redirect(url_for("tvw_recipes.tvw_recipe_library"))
        try:
            with guided_mix_perf_span("validate-form"):
                targets = guided_mix_start_service.parse_guided_mix_form(request.form)
            with guided_mix_perf_span("create-session", recipe_id=int(recipe["id"])):
                sid, _rv, steps = guided_mix_session_service.create_guided_mix_session(
                    user_id=uid,
                    recipe_id=int(recipe["id"]),
                    **targets.as_create_kwargs(),
                )
            span["session_id"] = sid
            span["step_count"] = len(steps)
            log_guided_mix_stage(
                "start-route",
                session_id=sid,
                step_count=len(steps),
                recipe_id=int(recipe["id"]),
            )
            # Redirect only — do not build the bench bundle on POST.
            session["_guided_mix_perf_req"] = req_id
            return redirect(url_for("tvw_recipes.tvw_guided_mix_session", session_id=sid))
        except GuidedMixFormError as exc:
            return _render_recipe_detail(
                slug,
                mix_form=exc.values,
                mix_errors=exc.errors,
            )
        except ValueError as exc:
            preserved = guided_mix_start_service.mix_form_from_query_args(request.form) or {}
            return _render_recipe_detail(
                slug,
                mix_form=preserved,
                mix_errors={"mix_summary": str(exc)},
            )
        except sqlite3.OperationalError as exc:
            if is_sqlite_busy_error(exc):
                preserved = guided_mix_start_service.mix_form_from_query_args(request.form) or {}
                return _render_recipe_detail(
                    slug,
                    mix_form=preserved,
                    mix_errors={
                        "mix_summary": (
                            "The database was busy while starting your mix. "
                            "Please try Start guided mix again."
                        )
                    },
                )
            raise


def _render_recipe_detail(
    slug: str,
    *,
    mix_form: dict[str, str] | None = None,
    mix_errors: dict[str, str] | None = None,
):
    recipe = recipes_repo.fetch_recipe_by_slug_or_id(slug)
    if not recipe:
        abort(404)
    uid = int(session["user_id"]) if session.get("user_id") is not None else None
    if not recipes_repo.can_view_recipe_in_tvw_community(
        recipe,
        viewer_user_id=uid,
        viewer_is_old_goat=is_old_goat_role(session.get("role")),
    ):
        if is_guest_session():
            abort(404)
        flash("This recipe is unavailable.", "warning")
        return redirect(url_for("tvw_recipes.tvw_recipe_library"))

    effective_mix_form = mix_form if mix_form is not None else guided_mix_start_service.mix_form_from_query_args(request.args)

    requested_version_raw = (request.args.get("version_id") or "").strip()
    if effective_mix_form and str(effective_mix_form.get("version_id") or "").strip().isdigit():
        requested_version_raw = str(effective_mix_form.get("version_id") or "").strip()
    requested_version = int(requested_version_raw) if requested_version_raw.isdigit() else None
    batch_ml_raw = (request.args.get("batch_ml") or "").strip()
    try:
        batch_ml_param = float(batch_ml_raw) if batch_ml_raw else None
    except ValueError:
        batch_ml_param = None

    versions = recipes_repo.fetch_recipe_versions(int(recipe["id"]))
    versions_by_id = {int(v["id"]): v for v in versions}
    published_version_id = int(recipe["current_version_id"]) if recipe.get("current_version_id") else None
    published_version = (
        versions_by_id.get(published_version_id) if published_version_id is not None else None
    )
    current_version = None
    if published_version_id is not None:
        current_version = versions_by_id.get(published_version_id)
    if requested_version is not None and requested_version in versions_by_id:
        current_version = versions_by_id[requested_version]
    if current_version is None and versions:
        current_version = versions[0]

    if current_version is None:
        abort(404)

    viewing_version_id = int(current_version["id"])
    viewing_is_published_current = (
        published_version_id is not None and viewing_version_id == published_version_id
    )

    ingredients = recipes_repo.fetch_version_ingredients_for_view(
        viewing_version_id,
        recipe_id=int(recipe["id"]),
        recipe_code=str(recipe.get("recipe_code") or ""),
    )
    total_flavour_pct = sum(float(i.get("amount_percent") or 0.0) for i in ingredients)

    role = str(session.get("role") or "")
    username = str(session.get("username") or "")
    stash_panel = recipe_library_discovery_service.build_recipe_version_stash_panel(
        version_id=viewing_version_id,
        user_id=uid,
        role=role,
        username=username,
        target_batch_ml=batch_ml_param if batch_ml_param is not None else current_version.get("default_batch_ml"),
    )
    collab = recipes_repo.fetch_recipe_collab_snapshot(int(recipe["id"]))

    user_id_session = session.get("user_id")
    can_edit = recipes_repo.can_edit_recipe(recipe,user_id_session,admin=can_access_tvw_admin(role))
    is_owner = bool(uid is not None and int(recipe.get("created_by") or 0) == int(uid))
    can_cost_recipe = bool(
        current_app.config.get("TVW_ENABLE_LAB_MODULES")
        and can_access_private_costs(session.get("username"), session.get("role"))
    )
    cost_calculator_url = None
    if can_cost_recipe:
        cost_calculator_url = url_for(
            "recipes.cost_calculator",
            recipe_id=int(recipe["id"]),
            recipe_version_id=viewing_version_id,
        )
    moderation_snapshot = {
        "status": str(recipe.get("moderation_status") or "active"),
        "reason": str(recipe.get("moderation_reason") or ""),
        "hidden_from_public": bool(int(recipe.get("is_hidden") or 0) == 1),
        "inactive": not recipes_repo.recipe_is_active(recipe),
    }

    recipe_engagement = recipes_repo.fetch_recipe_engagement_for_viewer(
        recipe_id=int(recipe["id"]), viewer_user_id=uid
    )
    mixer_notes_preview, mixer_notes_total = guided_mix_session_service.list_recipe_mixer_notes(
        recipe_id=int(recipe["id"]),
        limit=3,
        only_user_id=recipe_sharing_service.history_user(recipe,uid,is_old_goat_role(role)),
    )
    tags = recipes_repo.fetch_recipe_tags(int(recipe["id"]))
    detail = recipe_library_presentation.build_recipe_detail_presentation(
        recipe=recipe,
        tags=tags,
        active_version=current_version,
        ingredients=ingredients,
        total_flavour_pct=round(total_flavour_pct, 2),
        stash_panel=stash_panel,
        mixer_notes_preview=mixer_notes_preview,
    )

    recipe["is_imported"] = detail["is_imported"]
    recognition_service.annotate_recipes([recipe])
    award_token = None
    if can_access_tvw_admin(role) and recognition_service.can_receive_recipe_award(recipe["id"]):
        if "recipe_award_token" not in session:
            session["recipe_award_token"] = secrets.token_urlsafe(32)
        award_token = session["recipe_award_token"]

    saved_draft = session.get('recipe_builder_saved') or {}
    clear_draft_key = None
    if saved_draft.get('recipe_id') == recipe['id']:
        clear_draft_key = session.pop('recipe_builder_saved')['draft_key']
    return render_template(
        "tvw_recipe_detail.html",
        preferred_mix_mode=mixer_rank_service.preferred_mode(uid),
        recipe_story=recipe_story_service.read(viewing_version_id),
        my_recipe_notes=recipe_story_service.private_notes(recipe['id'], uid),
        clear_draft_key=clear_draft_key,
        recipe=recipe,
        award_token=award_token,
        versions=versions,
        published_version=published_version,
        published_version_id=published_version_id,
        active_version=current_version,
        viewing_is_published_current=viewing_is_published_current,
        ingredients=ingredients,
        tags=tags,
        detail=detail,
        total_flavour_pct=round(total_flavour_pct, 2),
        stash_panel=stash_panel,
        collab=collab,
        can_edit=can_edit,
        can_cost_recipe=can_cost_recipe,
        cost_calculator_url=cost_calculator_url,
        recipe_engagement=recipe_engagement,
        is_owner=is_owner,
        moderation_snapshot=moderation_snapshot,
        mixer_notes_preview=detail["mixer_notes_preview"],
        mixer_notes_total=mixer_notes_total,
        viewer_user_id=uid,
        mix_form=effective_mix_form or {},
        mix_errors=mix_errors or {},
        guided_mix_start_url=url_for("tvw_recipes.tvw_guided_mix_start_post", slug=(recipe.get("slug") or recipe["id"])),
    )


@tvw_recipes_bp.route("/recipes/<slug>")
@guest_or_login_required
def tvw_recipe_detail(slug: str):
    return _render_recipe_detail(slug)


@tvw_recipes_bp.post("/recipes/<int:recipe_id>/awards")
@login_required
def tvw_recipe_award(recipe_id: int):
    token = request.form.get("award_token", "").encode()
    expected = session.get("recipe_award_token", "").encode()
    if not can_access_tvw_admin(session.get("role")) or not expected or not secrets.compare_digest(token, expected):
        abort(403)
    recipe = recipes_repo.fetch_recipe_by_slug_or_id(str(recipe_id))
    if not recipe:
        abort(404)
    try:
        recognition_service.record_recipe_award(recipe["id"], request.form.get("period", ""))
        flash("Recipe award recorded.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(url_for(".tvw_recipe_detail", slug=recipe.get("slug") or recipe["id"]))


@tvw_recipes_bp.route('/recipes/<int:recipe_id>/sharing',methods=['GET','POST'])
@login_required
def tvw_recipe_sharing(recipe_id):
    from services import recipe_sharing_service as sharing
    actor=int(session['user_id'])
    recipe=sharing.owner_recipe(recipe_id,actor)
    if not recipe:abort(404)
    if 'recipe_sharing_token' not in session:session['recipe_sharing_token']=secrets.token_urlsafe(32)
    if request.method=='POST':
        token=request.form.get('sharing_token','')
        if not token or not secrets.compare_digest(token,session['recipe_sharing_token']):abort(403)
        try:
            permission='revoke' if request.form.get('action')=='revoke' else request.form.get('permission','')
            sharing.change(recipe_id,actor,int(request.form.get('user_id') or 0),permission)
            flash('Recipe access updated.','success')
        except PermissionError:abort(403)
        except ValueError as exc:flash(str(exc),'warning')
        return redirect(url_for('.tvw_recipe_sharing',recipe_id=recipe_id))
    query=request.args.get('q','').strip()[:80]
    return render_template('tvw_recipe_sharing.html',recipe=recipe,recipients=sharing.recipients(recipe_id,actor),
        matches=sharing.search_users(query,actor),query=query,sharing_token=session['recipe_sharing_token'])


@tvw_recipes_bp.route("/recipes/<int:recipe_id>/manage", methods=["GET", "POST"])
@login_required
def tvw_recipe_manage(recipe_id: int):
    owner_id = int(session["user_id"])
    recipe = recipe_sharing_service.owner_recipe(recipe_id, owner_id)
    if not recipe:
        abort(404)
    if request.method == "GET":
        if "recipe_manage_token" not in session:
            session["recipe_manage_token"] = secrets.token_urlsafe(32)
        return render_template(
            "tvw_recipe_manage.html",
            recipe=recipe,
            confirm_delete=request.args.get("action") == "delete",
            manage_token=session["recipe_manage_token"],
        )

    token = request.form.get("manage_token", "").encode()
    expected = session.get("recipe_manage_token", "").encode()
    if not expected or not secrets.compare_digest(token, expected):
        abort(403)
    action = request.form.get("action")
    if action not in ("private", "delete"):
        abort(400)
    try:
        changed = sqlite_retry(
            lambda: recipes_repo.make_owned_recipe_private(
                recipe_id=recipe_id, owner_id=owner_id, archive=action == "delete"
            ),
            attempts=15,
            base_delay_s=0.05,
        )
    except sqlite3.OperationalError as exc:
        if not is_sqlite_busy_error(exc):
            raise
        flash(SQLITE_BUSY_USER_MESSAGE, "warning")
        return redirect(url_for(".tvw_recipe_manage", recipe_id=recipe_id, action=action), code=303)
    if not changed:
        abort(404)
    if action == "delete":
        flash("Recipe removed from the library. Existing mix records were kept.", "success")
        return redirect(url_for(".tvw_recipe_library", mine=1), code=303)
    flash("Recipe is now private.", "success")
    return redirect(url_for(".tvw_recipe_manage", recipe_id=recipe_id), code=303)


@tvw_recipes_bp.route("/recipes/<slug>/mix-logs")
@login_required
def tvw_recipe_mix_logs(slug: str):
    recipe = recipes_repo.fetch_recipe_by_slug_or_id(slug)
    if not recipe:
        abort(404)
    uid = int(session["user_id"]) if session.get("user_id") is not None else None
    if not recipes_repo.can_view_recipe_in_tvw_community(
        recipe,
        viewer_user_id=uid,
        viewer_is_old_goat=is_old_goat_role(session.get("role")),
    ):
        flash("This recipe is unavailable.", "warning")
        return redirect(url_for("tvw_recipes.tvw_recipe_library"))

    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    page = max(1, page)
    page_size = 20
    entries, total = guided_mix_session_service.list_recipe_batch_history(
        recipe_id=int(recipe["id"]),
        page=page,
        page_size=page_size,
        only_user_id=recipe_sharing_service.history_user(recipe,uid,is_old_goat_role(session.get('role'))),
    )
    total_pages = (total + page_size - 1) // page_size if total else 1
    if page > total_pages and total > 0:
        return redirect(
            url_for(
                "tvw_recipes.tvw_recipe_mix_logs",
                slug=recipe.get("slug") or recipe["id"],
                page=total_pages,
            )
        )

    return render_template(
        "tvw_recipe_mix_logs.html",
        recipe=recipe,
        entries=entries,
        page=page,
        total=total,
        total_pages=total_pages,
        viewer_user_id=uid,
    )


@tvw_recipes_bp.route("/recipes/<slug>/edit")
@login_required
def tvw_recipe_edit(slug: str):
    recipe = recipes_repo.fetch_recipe_by_slug_or_id(slug)
    if not recipe:
        abort(404)
    if not recipes_repo.can_view_recipe_in_tvw_community(
        recipe,
        viewer_user_id=int(session.get("user_id") or 0) if session.get("user_id") else None,
        viewer_is_old_goat=is_old_goat_role(session.get("role")),
    ):
        abort(404)
    user_id = session.get("user_id")
    role = str(session.get("role") or "")
    can_edit = recipes_repo.can_edit_recipe(recipe,user_id,admin=can_access_tvw_admin(role))
    if not can_edit:
        flash("You can only edit your own recipes.", "warning")
        return redirect(url_for("tvw_recipes.tvw_recipe_detail", slug=recipe.get("slug") or recipe["id"]))

    versions = recipes_repo.fetch_recipe_versions(int(recipe["id"]))
    active_version = None
    if recipe.get("current_version_id"):
        active_version = next((v for v in versions if int(v["id"]) == int(recipe["current_version_id"])), None)
    if active_version is None and versions:
        active_version = versions[0]
    items = recipes_repo.fetch_version_items_for_editor(int(active_version["id"])) if active_version else []
    flavour_options = _editor_flavour_seed(items)
    form_values = recipe_builder_service.form_values_from_version(active_version, recipe=recipe)
    form_values["name"] = str(recipe.get("name") or "")
    form_values["visibility"] = str(recipe.get("visibility") or "private").lower()
    form_values["status"] = str(recipe.get("status") or "wip").lower()
    form_values["tags"] = ", ".join(recipes_repo.fetch_recipe_tags(int(recipe["id"])))
    story = recipe_story_service.read(active_version['id']) if active_version else {}
    form_values.update(story)
    form_values['steep_days'] = '' if story.get('steep_days') is None else str(story['steep_days'])
    form_values['private_notes'] = recipe_story_service.private_notes(recipe['id'], int(user_id))
    form_values["recipe_id"] = str(recipe.get("id") or "")
    return _render_recipe_builder(
        mode="edit",
        recipe=recipe,
        active_version=active_version,
        items=items,
        tags=recipes_repo.fetch_recipe_tags(int(recipe["id"])),
        flavour_options=flavour_options,
        form_values=form_values,
    )


@tvw_recipes_bp.route("/recipes/save", methods=["POST"])
@guest_or_login_required
def tvw_recipe_save():
    logger = logging.getLogger("tvw.recipe_save")
    req_id = uuid.uuid4().hex[:10]
    guest = is_guest_session()
    user_id = None if guest else int(session["user_id"])
    form = request.form
    if guest:
        token = form.get("guest_publish_token", "")
        if not compare_digest(session["guest_token"].encode(), token.encode()) or form.get("recipe_id"):
            abort(403)
        form = form.copy()
        form["visibility"] = "public"
        form.pop("private_notes", None)
    if user_id is not None and users_repo.user_is_muted(user_id):
        flash("Your account is muted. You cannot create or edit recipes.", "warning")
        return redirect(request.referrer or url_for("tvw_recipes.tvw_recipe_library"))

    recipe_id_raw = (form.get("recipe_id") or "").strip()
    is_edit = recipe_id_raw.isdigit()
    existing = None
    if is_edit:
        existing = recipes_repo.fetch_recipe(int(recipe_id_raw))
        if not existing:
            abort(404)
        can_edit = recipes_repo.can_edit_recipe(existing,user_id,admin=can_access_tvw_admin(session.get('role')))
        if not recipes_repo.can_view_recipe_in_tvw_community(
            dict(existing),
            viewer_user_id=user_id,
            viewer_is_old_goat=is_old_goat_role(session.get("role")),
        ):
            flash("Recipe not found.", "warning")
            return redirect(url_for("tvw_recipes.tvw_recipe_library"))
        if not can_edit:
            flash("You can only edit your own recipes.", "warning")
            return redirect(
                url_for("tvw_recipes.tvw_recipe_detail", slug=existing.get("slug") or existing["id"])
            )

    is_owner = bool(existing and existing.get("created_by") == user_id)
    try:
        payload = recipe_builder_service.parse_recipe_builder_form(
            form, is_edit=is_edit, prefer_private=is_owner,
        )
        if existing and not is_owner and payload.visibility != str(existing.get("visibility") or "private").lower():
            abort(403, description="Only the recipe owner can change its visibility.")
        try:
            prepared_image = recipe_story_service.prepare_image(request.files.get('recipe_image'))
        except ValueError as image_error:
            raise RecipeBuilderFormError({'recipe_image': str(image_error)}, values=recipe_builder_service.form_values_from_request(form), rows=recipe_builder_service.parse_flavour_rows(form)) from image_error
    except RecipeBuilderFormError as exc:
        recipe = existing
        active_version = None
        if recipe and recipe.get("current_version_id"):
            versions = recipes_repo.fetch_recipe_versions(int(recipe["id"]))
            active_version = next(
                (v for v in versions if int(v["id"]) == int(recipe["current_version_id"])),
                versions[0] if versions else None,
            )
        flavour_options = _editor_flavour_seed(
            [{"ingredient_id": r.get("ingredient_id")} for r in exc.rows]
        )
        return _render_recipe_builder(
            mode="edit" if is_edit else "create",
            recipe=recipe,
            active_version=active_version,
            tags=[t.strip() for t in (exc.values.get("tags") or "").split(",") if t.strip()],
            flavour_options=flavour_options,
            form_values=exc.values,
            form_errors=exc.errors,
            flavour_rows=exc.rows,
        )

    name = payload.name
    status = payload.status
    visibility = payload.visibility
    notes = payload.notes
    tags = payload.tags
    ratio = payload.target_ratio
    items = payload.items
    total_pct = payload.total_pct
    recipe_id = payload.recipe_id
    stage = "begin"

    def _persist_recipe_save() -> dict:
        """Atomic create/update: recipe + community fields + version + items + tags."""
        nonlocal stage
        saved_id = recipe_id
        with recipes_repo.transaction() as db:
            if saved_id is None:
                stage = "insert-recipe"
                saved_id = recipes_repo.insert_recipe(
                    name=name,
                    recipe_code="",
                    status=status.upper(),
                    created_by=user_id,
                    created_as_guest=guest,
                )
                slug = f"{_slugify(name)}-{saved_id}"
            else:
                stage = "update-recipe"
                recipes_repo.update_recipe(
                    recipe_id=saved_id,
                    name=name,
                    recipe_code=str(existing.get("recipe_code") or ""),
                    status=status.upper(),
                )
                slug = existing.get("slug") or f"{_slugify(name)}-{saved_id}"

            stage = "update-community-fields"
            recipes_repo.update_recipe_community_fields(
                recipe_id=saved_id,
                visibility=visibility,
                status=status.upper(),
                slug=slug,
                library_type="personal" if recipe_id is None else None,
            )
            stage = "insert-version"
            last_version = recipes_repo.fetch_last_version_number(saved_id)
            new_version = _next_version(last_version)
            calc = payload.calc or {}
            version_id = recipes_repo.insert_recipe_version(
                recipe_id=saved_id,
                version_number=new_version,
                target_vg_pg_ratio=ratio,
                total_flavor_percent=round(total_pct, 2),
                notes=notes,
                default_batch_ml=float(calc.get("target_ml")) if calc.get("target_ml") is not None else None,
                default_nic_mg_ml=float(calc.get("target_nic_mg_ml")) if calc.get("target_nic_mg_ml") is not None else None,
                default_nic_base_mg_ml=float(calc.get("nic_base_mg_ml")) if calc.get("nic_base_mg_ml") is not None else None,
                default_nicotine_carrier=str(calc.get("nicotine_carrier") or "PG"),
            )
            recipe_story_service.save(version_id=version_id, recipe_id=saved_id, user_id=user_id, values=payload.story,
                image=prepared_image, previous_version_id=existing.get('current_version_id') if existing else None,
                remove_image=request.form.get('remove_image') == '1')
            stage = "insert-items"
            recipes_repo.insert_recipe_items(version_id=version_id, items=items)
            stage = "update-current-version"
            recipes_repo.set_current_version(recipe_id=saved_id, version_id=version_id)
            previous_status = (existing.get("status") or "") if existing else ""
            if not guest and (existing is None or is_owner) and status == "help" and previous_status.lower() != "help":
                db.execute(
                    """INSERT INTO recipe_status_updates
                       (recipe_id, recipe_version_id, from_status, to_status, changed_by)
                       VALUES (?, ?, ?, 'HELP', ?)""",
                    (saved_id, version_id, previous_status, user_id),
                )
            stage = "save-tags"
            recipes_repo.replace_recipe_tags(recipe_id=saved_id, tags=tags)
            stage = "commit"
        return {
            "recipe_id": saved_id,
            "slug": slug,
            "version": new_version,
            "created": recipe_id is None,
        }

    def _builder_error_response(message: str):
        values = recipe_builder_service.form_values_from_request(form)
        rows = recipe_builder_service.parse_flavour_rows(form)
        flavour_options = _editor_flavour_seed(
            [{"ingredient_id": r.get("ingredient_id")} for r in rows]
        )
        return _render_recipe_builder(
            mode="edit" if is_edit else "create",
            recipe=existing,
            tags=[t.strip() for t in (values.get("tags") or "").split(",") if t.strip()],
            flavour_options=flavour_options,
            form_values=values,
            form_errors={"_summary": message, "mix_summary": message},
            flavour_rows=rows,
        )

    try:
        saved = sqlite_retry(_persist_recipe_save, attempts=15, base_delay_s=0.05)
        if recipe_id is None:
            flash("Public guest recipe published." if guest else "Recipe created successfully.", "success")
        else:
            flash(f"Saved as version {saved['version']}.", "success")
        draft_slot = recipe_id or ('new-practice' if request.form.get('practice_mode') == '1' else 'new')
        if not guest:
            session['recipe_builder_saved'] = {'recipe_id': saved['recipe_id'], 'draft_key': f'tvw-recipe-draft:{user_id}:{draft_slot}'}
        return redirect(url_for("tvw_recipes.tvw_recipe_detail", slug=saved["slug"]))
    except sqlite3.OperationalError as exc:
        logger.exception(
            "[recipe-save] request=%s stage=%s pid=%s error=%s",
            req_id,
            stage,
            os.getpid(),
            exc,
        )
        if is_sqlite_busy_error(exc):
            return _builder_error_response(SQLITE_BUSY_USER_MESSAGE)
        return _builder_error_response(
            "Could not save recipe. Please try again. "
            f"(Reference {req_id})"
        )
    except Exception as exc:
        logger.exception(
            "[recipe-save] request=%s stage=%s error=%s",
            req_id,
            stage,
            exc,
        )
        return _builder_error_response(
            "Could not save recipe. Please try again. "
            f"(Reference {req_id})"
        )


@tvw_recipes_bp.get("/sensory-lab/preview")
@login_required
def sensory_lab_preview():
    """Isolated member preview: no production sensory writes or user data in HTML."""
    selected_subject = None
    return_url = url_for("tvw_recipes.tvw_flavours")
    if "flavour_id" in request.args:
        flavour_id = request.args.get("flavour_id", type=int)
        if flavour_id is None or flavour_id <= 0:
            abort(404)
        canonical_id = recipes_repo.resolve_tvw_flavour_id(flavour_id)
        flavour = recipes_repo.fetch_tvw_flavour(canonical_id)
        if not flavour:
            abort(404)
        selected_subject = {
            "id": f"catalogue-{canonical_id}",
            "kind": "Concentrate",
            "name": " · ".join(filter(None, [flavour.get("brand"), flavour["canonical_name"]])),
        }
        return_url = url_for("tvw_recipes.tvw_flavour_detail", flavour_id=canonical_id)
    token = session.setdefault("sensory_preview_token", secrets.token_urlsafe(24))
    response = make_response(render_template("tvw_sensory_prototype.html",
        prototype_storage_key="tvw-sensory-preview-" + token,
        prototype_selected_subject=selected_subject,
        prototype_return_url=return_url))
    response.headers["Cache-Control"] = "private, no-store"
    return response


@tvw_recipes_bp.route("/flavours/sensory-suggestions", methods=["GET", "POST"])
@login_required
def sensory_suggestions():
    from services import sensory_suggestion_service as suggestions
    uid = int(session["user_id"])
    values = {"parent_id": "", "label": "", "reason": ""}
    error = None
    if request.method == "POST":
        expected = session.get("sensory_request_token", "")
        if not expected or not secrets.compare_digest(request.form.get("request_token", "").encode(), expected.encode()) or users_repo.user_is_muted(uid):
            abort(403)
        values = {key: request.form.get(key, "") for key in values}
        try:
            submitted = sqlite_retry(lambda: suggestions.submit(uid, **values))
        except ValueError as exc:
            error = str(exc)
        else:
            flash("Descriptor suggestion sent." if submitted else "You already suggested this descriptor.", "success" if submitted else "info")
            return redirect(url_for(".sensory_suggestions"), code=303)
    if "sensory_request_token" not in session:
        session["sensory_request_token"] = secrets.token_urlsafe(32)
    choices = suggestions.choices()
    return render_template("tvw_sensory_suggestions.html", values=values, error=error,
                           request_token=session["sensory_request_token"], choices=choices,
                           labels=dict(choices), rows=suggestions.member_requests(uid)), 400 if error else 200


@tvw_recipes_bp.route("/flavours/request", methods=["GET", "POST"])
@login_required
def tvw_flavour_request():
    user_id = int(session["user_id"])
    values = {"brand": "", "name": request.args.get("name", "").strip()[:160], "product_url": ""}
    error = None
    if request.method == "POST":
        token = request.form.get("request_token", "").encode()
        expected = session.get("flavour_request_token", "").encode()
        if not expected or not secrets.compare_digest(token, expected) or users_repo.user_is_muted(user_id):
            abort(403)
        values = {field: request.form.get(field, "").strip() for field in values}
        try:
            submitted = sqlite_retry(lambda: flavour_request_service.submit(user_id, **values))
        except ValueError as exc:
            error = str(exc)
        else:
            if submitted:
                flash("Flavour request sent to the catalogue admins.", "success")
            else:
                flash("This flavour is already awaiting review.", "info")
            return redirect(url_for(".tvw_flavour_request"), code=303)

    if "flavour_request_token" not in session:
        session["flavour_request_token"] = secrets.token_urlsafe(32)
    return render_template(
        "tvw_flavour_request.html", values=values, error=error,
        request_token=session["flavour_request_token"],
        recent_requests=flavour_request_service.member_requests(user_id),
    ), 400 if error else 200


@tvw_recipes_bp.route("/flavours")
@login_required
def tvw_flavours():
    from services import flavour_browse_service as browse, holdings_bridge_service
    from services.recipe_story_service import PROFILES
    profile = request.args.get('profile','')
    if profile not in PROFILES: profile = ''
    in_stash = request.args.get('in_stash') == '1'
    lab_linked = holdings_bridge_service.is_old_goat_user(user_id=session.get('user_id'),role=session.get('role'),username=session.get('username'))
    search = (request.args.get("search") or "").strip()
    from config.canonical_library_brands import canonical_library_brand
    manufacturer = canonical_library_brand(request.args.get("manufacturer") or "")
    sort_by = (request.args.get("sort_by") or "name").strip().lower()
    sort_dir = (request.args.get("sort_dir") or "asc").strip().lower()
    page_raw = (request.args.get("page") or "1").strip()
    page = max(1,int(page_raw)) if page_raw.isdigit() else 1
    ps_raw = (request.args.get("page_size") or "25").strip()
    page_size = int(ps_raw) if ps_raw.isdigit() else 25
    page_size = max(10, min(100, page_size))
    flavours, total = recipes_repo.fetch_tvw_flavours(
        search=search,
        manufacturer=manufacturer,
        profile=profile,in_stash=in_stash,user_id=session.get('user_id'),lab_linked=lab_linked,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        page_size=page_size,
    )
    for item in flavours: item['artwork'] = browse.artwork(item['canonical_name'])
    manufacturers = recipes_repo.fetch_tvw_flavour_manufacturers(limit=1000)
    total_pages = (total + page_size - 1) // page_size if total else 1
    if page > total_pages:
        args = request.args.to_dict()
        args['page'] = total_pages
        return redirect(url_for('tvw_recipes.tvw_flavours',**args))
    shown_count = len(flavours)
    row_start = (page - 1) * page_size + 1 if total and shown_count else 0
    row_end = (page - 1) * page_size + shown_count
    return render_template(
        "tvw_flavour_index.html",
        library_return=browse.library_return(request.full_path),
        profiles=PROFILES,profile=profile,in_stash=in_stash,lab_linked=lab_linked,
        flavours=flavours,
        total=total,
        shown_count=shown_count,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        row_start=row_start,
        row_end=row_end,
        search=search,
        manufacturer=manufacturer,
        manufacturers=manufacturers,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )


@tvw_recipes_bp.route("/flavours/<int:flavour_id>")
@login_required
def tvw_flavour_detail(flavour_id: int):
    canonical_id = recipes_repo.resolve_tvw_flavour_id(flavour_id)
    if canonical_id != flavour_id:
        return redirect(url_for("tvw_recipes.tvw_flavour_detail", flavour_id=canonical_id,return_to=request.args.get('return_to','')), code=302)
    flavour = recipes_repo.fetch_tvw_flavour(flavour_id)
    if not flavour:
        abort(404)
    recipes_repo.attach_tvw_flavour_usage_display(flavour)
    ref_ids = recipes_repo.tvw_flavour_ingredient_ref_ids(flavour)
    from services.public_flavour_insights_service import flavour_insights
    insights = flavour_insights(ref_ids)
    community_counts = recipes_repo.fetch_tvw_flavour_community_counts(flavour_id)
    recipes_total = recipes_repo.count_tvw_public_current_recipes_using_refs(ref_ids)
    rp_raw = (request.args.get("recipes_page") or "1").strip()
    recipes_page = int(rp_raw) if rp_raw.isdigit() else 1
    recipes_page = max(1, recipes_page)
    recipes_page_size = 15
    recipes_total_pages = (
        (recipes_total + recipes_page_size - 1) // recipes_page_size if recipes_total else 1
    )
    if recipes_total and recipes_page > recipes_total_pages:
        return redirect(
            url_for(
                "tvw_recipes.tvw_flavour_detail",
                flavour_id=flavour_id,
                recipes_page=recipes_total_pages,return_to=request.args.get('return_to',''),
            ),
            code=302,
        )
    recipes_offset = (recipes_page - 1) * recipes_page_size
    recipes_using = recipes_repo.fetch_tvw_public_current_recipes_using_refs(
        ref_ids, offset=recipes_offset, limit=recipes_page_size
    )
    uid = int(session.get("user_id")) if session.get("user_id") is not None else None
    from services import expert_flavour_review_service as expert_reviews
    from services.flavour_review_knowledge_service import for_flavours as review_knowledge
    notes = recipes_repo.fetch_tvw_flavour_notes(flavour_id, viewer_user_id=uid)
    reviews = recipes_repo.fetch_tvw_flavour_reviews(flavour_id, viewer_user_id=uid)
    stash_binding = stash_service.fetch_stash_binding_for_flavour(
        user_id=int(session.get("user_id")) if session.get("user_id") is not None else None,
        role=str(session.get("role") or ""),
        username=str(session.get("username") or ""),
        flavour_id=flavour_id,
    )
    from services import flavour_browse_service as browse, flavour_testing_service as tasting
    from services import sensory_profile_service as sensory
    cost_info = None
    if can_access_private_costs(session.get('username'),session.get('role')):
        from db import get_db
        row = get_db().execute('SELECT price_per_ml FROM flavor_reference WHERE id=?',(flavour.get('source_flavor_ref_id'),)).fetchone()
        source_prices = get_db().execute("""
            SELECT DISTINCT fr.id, fr.brand, fr.name, fr.price_per_ml, fr.source
            FROM flavours old JOIN flavor_reference fr ON fr.id = old.source_flavor_ref_id
            WHERE old.merged_into_flavour_id = ? AND fr.id != ?
            ORDER BY fr.brand, fr.name, fr.id
        """, (flavour_id, flavour.get('source_flavor_ref_id'))).fetchall()
        cost_info = dict(price_per_ml=row['price_per_ml'] if row else None, source_prices=source_prices)
    from flask import g
    return render_template(
        "tvw_flavour_detail.html",
        flavour=flavour,flavour_artwork=browse.artwork(flavour['canonical_name']),cost_info=cost_info,
        private_notebook=browse.private_notes(uid,flavour_id),
        library_return=browse.library_return(request.values.get('return_to','')),
        tasting_tests=tasting.tests_for(uid,flavour_id),test_kinds=tasting.KINDS,test_strengths=tasting.STRENGTHS,
        tasting_error=getattr(g,'tasting_error',None),tasting_form=getattr(g,'tasting_form',{}),tasting_test_id=getattr(g,'tasting_test_id',None),
        notes=notes,
        reviews=reviews,
        sensory=sensory,
        expert_reviews=expert_reviews.for_flavour(flavour_id),
        review_knowledge=review_knowledge([flavour_id]),
        insights=insights,
        recipes_using=recipes_using,
        recipes_total=recipes_total,
        recipes_page=recipes_page,
        recipes_page_size=recipes_page_size,
        recipes_total_pages=recipes_total_pages,
        community_counts=community_counts,
        stash_binding=stash_binding,
    )


@tvw_recipes_bp.route('/flavours/<int:flavour_id>/notebook', methods=['POST'])
@login_required
def tvw_flavour_notebook(flavour_id):
    from services import flavour_browse_service as browse
    canonical_id = recipes_repo.resolve_tvw_flavour_id(flavour_id)
    if not recipes_repo.fetch_tvw_flavour(canonical_id): abort(404)
    try:
        browse.save_private_notes(int(session['user_id']),canonical_id,request.form.get('private_notes','').strip())
    except ValueError as error:
        abort(400,description=str(error))
    flash('Your private flavour notebook was saved.','success')
    return redirect(url_for('tvw_recipes.tvw_flavour_detail',flavour_id=canonical_id,return_to=browse.library_return(request.form.get('return_to','')))+'#my-notebook')


@tvw_recipes_bp.route('/flavours/<int:flavour_id>/tests', methods=['POST'])
@tvw_recipes_bp.route('/flavours/<int:flavour_id>/tests/<int:test_id>/<action>', methods=['POST'])
@login_required
def tvw_flavour_testing(flavour_id,test_id=None,action=None):
    from services import flavour_testing_service as tasting, flavour_browse_service as browse
    flavour_id=recipes_repo.resolve_tvw_flavour_id(flavour_id)
    if not recipes_repo.fetch_tvw_flavour(flavour_id): abort(404)
    uid=int(session['user_id'])
    try:
        if test_id is None:
            tasting.create(uid,flavour_id,request.form)
        elif action == 'observe':
            tasting.observe(uid,flavour_id,test_id,request.form)
        elif action == 'share':
            tasting.share(uid,flavour_id,test_id,request.form.get('share_digest',''))
        else: abort(404)
    except LookupError:
        abort(404)
    except ValueError as error:
        # Preserve submitted values in the owner-only page rather than losing a tasting.
        from flask import g
        g.tasting_error=str(error)
        from services.sensory_profile_service import form_values
        g.tasting_form=form_values(request.form)
        g.tasting_test_id=test_id
        return tvw_flavour_detail(flavour_id),400
    flash('Snapshot posted as a community note.' if action=='share' else 'Your private tasting record was saved.','success')
    return redirect(url_for('tvw_recipes.tvw_flavour_detail',flavour_id=flavour_id,return_to=browse.library_return(request.form.get('return_to','')))+'#tasting-tests')


@tvw_recipes_bp.get("/recipes/export.csv")
@login_required
def tvw_export_recipes():
    from services import member_csv_export_service as exports

    file = exports.csv_file(exports.RECIPE_COLUMNS, exports.recipe_rows(int(session["user_id"])))
    return _member_csv_download(file, "tvw-recipes.csv")


@tvw_recipes_bp.get("/flavours/export.csv")
@login_required
def tvw_export_flavours():
    from services import member_csv_export_service as exports

    rows = exports.flavour_rows(
        user_id=int(session["user_id"]), role=session.get("role"), username=session.get("username"),
    )
    return _member_csv_download(exports.csv_file(exports.FLAVOUR_COLUMNS, rows), "tvw-flavours.csv")


def _member_csv_download(file, filename):
    response = send_file(file, mimetype="text/csv", as_attachment=True, download_name=filename)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@tvw_recipes_bp.route("/imports", methods=["GET", "POST"])
@login_required
def tvw_member_import():
    from services import holdings_bridge_service, member_import_service as imports

    def page(*, fragment=False, status=200, **values):
        template = "partials/tvw_member_import_preview.html" if fragment else "tvw_member_import.html"
        review_count = len(imports.review_candidates(values.get("rows", ())))
        response = make_response(render_template(template, review_count=review_count,
            max_csv_bytes=imports.MAX_BYTES, max_csv_mib=imports.MAX_BYTES // (1024 * 1024), **values), status)
        response.headers["Cache-Control"] = "private, no-store"
        if fragment:
            response.headers["X-TVW-Import-Preview"] = "1"
        return response

    if request.method == "GET":
        return page()

    fragment = request.headers.get("X-TVW-Import-Preview") == "1"
    # Enforce a request-body cap before parsing multipart data; the upload
    # itself is checked separately so multipart overhead does not reject a
    # valid file at the advertised limit.
    if request.content_length is not None and request.content_length > imports.MAX_REQUEST_BYTES:
        return page(error=imports.file_size_error(), status=413, fragment=fragment)
    request.max_form_parts = imports.MAX_ROWS + 10
    try:
        action = request.form.get("action")
    except RequestEntityTooLarge:
        return page(error="Upload rejected by the server's request size or form limit. Choose a smaller CSV or contact an administrator.", status=413, fragment=fragment)
    fragment = action == "preview" and fragment
    if action not in {"preview", "apply"}:
        return page(error="Preview the CSV before importing it.", status=400)
    user_id = int(session["user_id"])
    lab_linked = holdings_bridge_service.is_old_goat_user(
        user_id=user_id, role=session.get("role"), username=session.get("username"),
    )
    if action == "apply":
        approved = session.get("member_import_preview") or {}
        token = request.form.get("preview_token", "")
        if approved.get("user_id") != user_id or not secrets.compare_digest(token.encode(), approved["token"].encode()):
            return page(error="Preview this CSV again before importing it.", status=400)
    upload = request.files.get("file")
    try:
        data = upload.read(imports.MAX_BYTES + 1) if upload is not None else b""
        kind, entries = imports.read_export(data)
    except imports.ImportTooLarge as error:
        return page(error=str(error), status=413, fragment=fragment)
    except ValueError as error:
        return page(error=str(error), status=400, fragment=fragment)

    def reviewed_plan():
        rows = imports.preview(kind, entries, user_id=user_id, lab_linked=lab_linked)
        payload = json.dumps([kind, lab_linked, rows], sort_keys=True).encode()
        digest = hashlib.sha256(hashlib.sha256(data).digest() + payload).hexdigest()
        return rows, digest

    if action == "preview":
        rows, digest = reviewed_plan()
        token = secrets.token_hex(24)
        session["member_import_preview"] = {"token": token, "digest": digest, "user_id": user_id}
        return page(fragment=fragment, rows=rows, kind=kind, token=token, lab_linked=lab_linked)

    with recipes_repo.transaction(immediate=True):
        rows, digest = reviewed_plan()
        if not secrets.compare_digest(digest, approved["digest"]):
            session.pop("member_import_preview", None)
            return page(error="The file, catalogue or stash changed. Preview the CSV again.", status=409)
        if kind == "stash":
            imports.fill_missing_amounts(rows, request.form)
            if any("quantity_error" in row for row in rows):
                # Keep the approved preview intact so a corrected value can be resubmitted.
                for row in rows:
                    if "entered_quantity" in row:
                        row.pop("quantity", None)
                return page(rows=rows, kind=kind, token=token, lab_linked=lab_linked,
                            error="Correct the quantities marked below.", status=400)
        count = imports.apply(kind, rows, user_id=user_id, lab_linked=lab_linked)
        queued = imports.queue_review_requests(rows, user_id=user_id)
        unknown_count = sum("issue" not in row and "quantity" not in row for row in rows) if kind == "stash" else 0
    session.pop("member_import_preview", None)
    label = "private recipes" if kind == "recipes" else "stash items"
    if count:
        unknown_note = f" Quantity unknown for {unknown_count}." if unknown_count else ""
        skipped_count = sum(row.get("record_count", 1) for row in rows if "issue" in row)
        flash(f"Imported {count} {label}.{unknown_note} Skipped {skipped_count} records.", "success")
    else:
        flash(f"No {label} imported. The preview explains why the records were skipped.", "warning")
    if queued:
        flash(f"Sent {queued} flavour request(s) to admins for review.", "info")
    return redirect(url_for("tvw_recipes.tvw_recipe_library", mine=1) if kind == "recipes" else url_for("tvw_recipes.tvw_stash"))


@tvw_recipes_bp.route("/stash")
@login_required
def tvw_stash():
    search = (request.args.get("search") or "").strip()
    sort_by = (request.args.get("sort_by") or "name").strip().lower()
    sort_dir = (request.args.get("sort_dir") or "asc").strip().lower()
    rows, stash_source, is_lab_linked = stash_service.build_stash_page_rows(
        user_id=int(session.get("user_id")) if session.get("user_id") is not None else None,
        role=str(session.get("role") or ""),
        username=str(session.get("username") or ""),
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    return render_template(
        "tvw_stash.html",
        stash_rows=rows,
        stash_source=stash_source,
        is_lab_linked=is_lab_linked,
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )



@tvw_recipes_bp.route('/recipes/image/<int:version_id>')
@guest_or_login_required
def tvw_recipe_image(version_id):
    from db import get_db
    version = recipes_repo.fetch_version(version_id)
    recipe = recipes_repo.fetch_recipe(version['recipe_id']) if version else None
    if not recipe or not recipes_repo.can_view_recipe_in_tvw_community(dict(recipe), viewer_user_id=session.get('user_id'), viewer_is_old_goat=is_old_goat_role(session.get('role'))):
        abort(404)
    row = get_db().execute('SELECT image_data FROM recipe_stories WHERE version_id=?', (version_id,)).fetchone()
    if not row or not row['image_data']:
        abort(404)
    response = send_file(io.BytesIO(row['image_data']), mimetype='image/webp', max_age=0)
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['X-Content-Type-Options'] = 'nosniff'
    return response


@tvw_recipes_bp.route('/shopping-list')
@login_required
def tvw_shopping_list():
    from services import purchase_purpose_service as purpose
    status = request.args.get('status','shopping')
    if status not in ('shopping','bought','archived'): status = 'shopping'
    rows = purpose.entries(int(session['user_id']),status=status,old_goat=is_old_goat_role(session.get('role')))
    bindings = {}
    for row in rows:
        fid = row['flavour_id']
        if fid not in bindings:
            bindings[fid] = stash_service.fetch_stash_binding_for_flavour(user_id=int(session['user_id']),
                role=str(session.get('role') or ''),username=str(session.get('username') or ''),flavour_id=fid)
        row['stash_ml'] = bindings[fid]['quantity_ml']
    return render_template('tvw_purchase_purposes.html', rows=rows, status=status, flavour=None, recipes=[], editing=None, form={})


@tvw_recipes_bp.route('/flavours/<int:flavour_id>/purchase-purpose', methods=['GET','POST'])
@login_required
def tvw_purchase_purpose(flavour_id):
    from services import purchase_purpose_service as purpose
    flavour_id = recipes_repo.resolve_tvw_flavour_id(flavour_id)
    flavour = recipes_repo.fetch_tvw_flavour(flavour_id)
    if not flavour: abort(404)
    uid = int(session['user_id'])
    og = is_old_goat_role(session.get('role'))
    rows = purpose.entries(uid,flavour_id=flavour_id,old_goat=og)
    entry_id = request.values.get('edit',type=int)
    editing = next((r for r in rows if r['id']==entry_id),None)
    if entry_id and not editing: abort(404)
    binding = stash_service.fetch_stash_binding_for_flavour(user_id=uid,role=str(session.get('role') or ''),
        username=str(session.get('username') or ''),flavour_id=flavour_id)
    form = request.form if request.method=='POST' else (editing or {'status':'bought' if binding['quantity_ml']>0 else 'shopping'})
    if request.method=='POST':
        try:
            purpose.save(uid,flavour_id,form,og,entry_id)
        except ValueError as exc:
            flash(str(exc),'warning')
        else:
            flash('Purchase reason saved privately.','success')
            return redirect(url_for('.tvw_purchase_purpose',flavour_id=flavour_id))
    recipes, _ = recipes_repo.fetch_tvw_library(search=request.args.get('search',''),page_size=30,
        viewer_user_id=uid,viewer_is_old_goat=og)
    selected = purpose.visible_recipe(form.get('recipe_id'),uid,og)
    if selected and not any(r['id']==selected['id'] for r in recipes): recipes.insert(0,selected)
    return render_template('tvw_purchase_purposes.html',flavour=flavour,rows=rows,recipes=recipes,
        editing=editing,form=form,status=None)


@tvw_recipes_bp.route('/shopping-list/<int:entry_id>/status', methods=['POST'])
@login_required
def tvw_purchase_status(entry_id):
    from services import purchase_purpose_service as purpose
    status = request.form.get('status')
    try:
        fid = purpose.change_status(int(session['user_id']),entry_id,status)
    except LookupError: abort(404)
    except ValueError: abort(400)
    if status=='bought':
        flash('Marked bought. Set your actual stash quantity below; your purchase reason is kept.','success')
        return redirect(url_for('.tvw_flavour_detail',flavour_id=fid,_anchor='stash-actions'))
    return redirect(url_for('.tvw_shopping_list',status='archived' if status=='archived' else 'shopping'))


@tvw_recipes_bp.route('/flavour-review-imports', methods=['GET','POST'])
@login_required
def tvw_flavour_review_imports():
    if not is_old_goat_role(session.get('role')): abort(403)
    from services import expert_flavour_review_service as expert
    if request.method=='POST':
        changed=expert.reconcile_unmatched()
        flash(f'{changed} reviews matched to exact catalogue identities.','success')
        return redirect(url_for('.tvw_flavour_review_imports'))
    page=max(1,request.args.get('page',1,type=int) or 1)
    search=request.args.get('search','').strip()[:200]
    reviewer=request.args.get('reviewer','').strip()[:100]
    counts,rows,total=expert.report(search,page,reviewer)
    from services.flavour_review_knowledge_service import coverage
    return render_template('tvw_expert_review_imports.html',counts=counts,rows=rows,total=total,page=page,search=search,reviewer=reviewer,reviewer_totals=expert.reviewer_totals(),knowledge_coverage=coverage())
