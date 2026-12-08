from __future__ import annotations

import secrets
import sqlite3
from urllib.parse import parse_qsl, urlsplit

from flask import Blueprint, abort, flash, redirect, render_template, request, session, url_for

from db import SQLITE_BUSY_USER_MESSAGE, is_sqlite_busy_error, sqlite_retry
from models import tvw_admin_repo, tvw_reports_repo
from services import flavour_request_service, member_directory_service, mixer_rank_service, achievement_service
from utils.auth import (
    can_access_tvw_admin,
    can_perform_destructive_tvw_admin_actions,
    login_required,
    tvw_enforce_account_before_request,
)

tvw_admin_bp = Blueprint("tvw_admin", __name__, url_prefix="/admin")


@tvw_admin_bp.before_request
def _tvw_admin_account_gate():
    return tvw_enforce_account_before_request(for_api=False)


def _require_tvw_admin():
    role = session.get("role")
    if not can_access_tvw_admin(role):
        abort(403)
    return role


@tvw_admin_bp.route("")
@login_required
def dashboard():
    _require_tvw_admin()
    counts = tvw_admin_repo.fetch_admin_dashboard_counts()
    recent = tvw_admin_repo.list_admin_audit_logs(limit=20)
    from services.mixer_rank_service import is_founder
    return render_template("tvw_admin_dashboard.html", counts=counts, recent_logs=recent,
                           achievement_founder=is_founder(session.get("user_id")))


@tvw_admin_bp.route("/flavours")
@login_required
def flavour_moderation():
    _require_tvw_admin()
    search = (request.args.get("search") or "").strip()
    from config.canonical_library_brands import canonical_library_brand
    manufacturer = canonical_library_brand(request.args.get("manufacturer") or "")
    status = (request.args.get("status") or "").strip().lower()
    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    rows, total = tvw_admin_repo.list_flavour_moderation_rows(
        search=search,
        manufacturer=manufacturer,
        status=status,
        page=page,
        page_size=50,
    )
    manufacturers = tvw_admin_repo.list_flavour_manufacturers()
    total_pages = (total + 49) // 50 if total else 1
    return render_template(
        "tvw_admin_flavours.html",
        rows=rows,
        total=total,
        page=page,
        total_pages=total_pages,
        search=search,
        manufacturer=manufacturer,
        status=status,
        manufacturers=manufacturers,
        can_destructive=can_perform_destructive_tvw_admin_actions(session.get("role")),
    )


@tvw_admin_bp.route("/sensory-suggestions", methods=["GET", "POST"])
@login_required
def sensory_suggestions():
    from services import sensory_suggestion_service as suggestions
    role = _require_tvw_admin()
    if request.method == "POST":
        expected = session.get("sensory_review_token", "")
        if not expected or not secrets.compare_digest(request.form.get("review_token", "").encode(), expected.encode()):
            abort(403)
        request_id = request.form.get("suggestion_id", type=int)
        if not request_id:
            abort(400)
        try:
            sqlite_retry(lambda: suggestions.review(
                request_id, int(session["user_id"]), str(role), request.form.get("action"),
                request.form.get("parent_id", ""), request.form.get("label", ""),
                request.form.get("target_id", ""),
            ))
        except ValueError as exc:
            flash(str(exc), "warning")
        else:
            flash("Descriptor suggestion reviewed.", "success")
        return redirect(url_for(".sensory_suggestions"), code=303)
    if "sensory_review_token" not in session:
        session["sensory_review_token"] = secrets.token_urlsafe(32)
    total_pages = max(1, (suggestions.pending_count()+29)//30)
    page = min(total_pages,max(1,request.args.get("page",1,type=int)))
    choices = suggestions.choices()
    return render_template("tvw_admin_sensory_suggestions.html",
                           rows=suggestions.pending_requests(page), choices=choices,
                           labels=dict(choices), page=page, total_pages=total_pages,
                           review_token=session["sensory_review_token"])


@tvw_admin_bp.get("/flavours/requests")
@login_required
def flavour_requests():
    _require_tvw_admin()
    page = max(1, request.args.get("page", 1, type=int))
    page_size = 30
    pending = flavour_request_service.pending_count()
    total_pages = max(1, (pending + page_size - 1) // page_size)
    page = min(page, total_pages)
    return render_template(
        "tvw_admin_flavour_requests.html", rows=flavour_request_service.pending_requests(page, page_size),
        page=page, total_pages=total_pages,
    )


@tvw_admin_bp.route("/flavours/requests/<int:request_id>", methods=["GET", "POST"])
@login_required
def review_flavour_request(request_id):
    role = _require_tvw_admin()
    item = flavour_request_service.fetch(request_id)
    if not item:
        abort(404)
    if request.method == "POST":
        token = request.form.get("review_token", "").encode()
        expected = session.get("flavour_review_token", "").encode()
        if not expected or not secrets.compare_digest(token, expected):
            abort(403)
        try:
            sqlite_retry(lambda: flavour_request_service.review(
                request_id, int(session["user_id"]), str(role),
                request.form.get("action"), request.form.get("flavour_id", type=int),
            ))
        except ValueError as exc:
            flash(str(exc), "warning")
            return redirect(url_for(".review_flavour_request", request_id=request_id), code=303)
        flash("Flavour request reviewed.", "success")
        return redirect(url_for(".flavour_requests"), code=303)

    if "flavour_review_token" not in session:
        session["flavour_review_token"] = secrets.token_urlsafe(32)
    search = request.args.get("search", "").strip()[:160] or item["name"]
    page = max(1, request.args.get("page", 1, type=int))
    page_size = 20
    matches, total, total_pages, suggestions = [], 0, 1, False
    approval = None
    if item["status"] == "pending":
        approval = flavour_request_service.approval_options(item)
        matches, total, page, total_pages, suggestions = flavour_request_service.search_matches(
            item, search, page=page, page_size=page_size,
        )
    return render_template(
        "tvw_admin_flavour_request_detail.html", item=item, matches=matches, search=search,
        total=total, page=page, total_pages=total_pages, suggestions=suggestions, approval=approval,
        first_match=(page - 1) * page_size + 1, last_match=(page - 1) * page_size + len(matches),
        review_token=session["flavour_review_token"],
    )


@tvw_admin_bp.route("/flavours/<int:flavour_id>/update", methods=["POST"])
@login_required
def update_flavour(flavour_id: int):
    role = _require_tvw_admin()
    action = (request.form.get("action") or "").strip()
    reason = (request.form.get("reason") or "").strip()
    canonical_name = (request.form.get("canonical_name") or "").strip() or None
    brand = (request.form.get("brand") or "").strip() or None
    category = (request.form.get("category") or "").strip() or None

    kwargs = {
        "flavour_id": flavour_id,
        "actor_user_id": int(session.get("user_id") or 0),
        "actor_role": str(role or ""),
        "moderation_reason": reason,
    }
    if action == "hide":
        kwargs.update({"is_hidden": 1, "moderation_status": "hidden"})
    elif action == "unhide":
        kwargs.update({"is_hidden": 0, "moderation_status": "active"})
    elif action == "mark_invalid":
        kwargs.update({"is_invalid": 1, "moderation_status": "invalid"})
    elif action == "mark_valid":
        kwargs.update({"is_invalid": 0, "moderation_status": "active"})
    elif action == "edit":
        kwargs.update({"canonical_name": canonical_name, "brand": brand, "category": category})
    else:
        flash("Unknown moderation action.", "warning")
        return redirect(url_for("tvw_admin.flavour_moderation"))

    tvw_admin_repo.update_flavour_moderation(**kwargs)
    flash("Flavour moderation action saved.", "success")
    return redirect(url_for("tvw_admin.flavour_moderation"))


def _cleanup_return_url(raw):
    if not raw or len(raw) > 2000:
        return None
    try:
        url = urlsplit(raw)
    except ValueError:
        return None
    if url.scheme or url.netloc or url.path != url_for(".flavour_identity_cleanup"):
        return None
    filters = {key: value for key, value in parse_qsl(url.query) if key in {"search", "manufacturer", "view", "page"}}
    return url_for(".flavour_identity_cleanup", **filters)


@tvw_admin_bp.route("/flavours/cleanup")
@login_required
def flavour_identity_cleanup():
    _require_tvw_admin()
    search = (request.args.get("search") or "").strip()
    from config.canonical_library_brands import canonical_library_brand
    manufacturer = canonical_library_brand(request.args.get("manufacturer") or "")
    view = (request.args.get("view") or "").strip().lower()
    page_raw = (request.args.get("page") or "1").strip()
    page = max(1, int(page_raw)) if page_raw.isdigit() else 1
    rows, total = tvw_admin_repo.list_flavour_identity_cleanup_rows(
        search=search,
        manufacturer=manufacturer,
        view=view,
        page=page,
        page_size=50,
    )
    manufacturers = tvw_admin_repo.list_flavour_manufacturers()
    total_pages = max(1, (total + 49) // 50)
    if page > total_pages:
        return redirect(url_for(".flavour_identity_cleanup", search=search, manufacturer=manufacturer, view=view, page=total_pages))
    return render_template(
        "tvw_admin_flavours_cleanup.html",
        return_to=url_for(".flavour_identity_cleanup", search=search, manufacturer=manufacturer, view=view, page=page),
        rows=rows,
        total=total,
        page=page,
        total_pages=total_pages,
        search=search,
        manufacturer=manufacturer,
        view=view,
        manufacturers=manufacturers,
        can_merge=can_perform_destructive_tvw_admin_actions(session.get("role")),
    )


@tvw_admin_bp.route("/flavours/merge/pick")
@login_required
def flavour_merge_pick():
    _require_tvw_admin()
    src_raw = (request.args.get("source") or "").strip()
    tgt_raw = (request.args.get("target") or "").strip()
    return_to = _cleanup_return_url(request.args.get("return_to"))
    if src_raw.isdigit() and tgt_raw.isdigit():
        return redirect(
            url_for(
                "tvw_admin.flavour_merge_compare",
                source_id=int(src_raw),
                target_id=int(tgt_raw),
                return_to=return_to,
            )
        )
    source = tvw_admin_repo.fetch_flavour_identity_bundle(int(src_raw)) if src_raw.isdigit() else None
    search = request.args.get("search", "").strip()[:160] or (source["canonical_name"] if source else "")
    return render_template(
        "tvw_admin_flavour_merge_pick.html",
        return_to=return_to,
        source=source,
        search=search,
        candidates=tvw_admin_repo.search_flavour_merge_targets(source, search) if source else [],
        can_merge=can_perform_destructive_tvw_admin_actions(session.get("role")),
    )


@tvw_admin_bp.route("/flavours/merge/<int:source_id>/<int:target_id>", methods=["GET", "POST"])
@login_required
def flavour_merge_compare(source_id: int, target_id: int):
    _require_tvw_admin()
    return_to = _cleanup_return_url(request.args.get("return_to"))
    role = session.get("role")
    can_merge = can_perform_destructive_tvw_admin_actions(role)
    if request.method == "POST":
        if not can_merge:
            flash("Only Master or Old Goat may run flavour merges.", "danger")
            return redirect(
                url_for("tvw_admin.flavour_merge_compare", source_id=source_id, target_id=target_id, return_to=return_to)
            )
        token = request.form.get("merge_token", "").encode()
        expected = session.get("flavour_merge_token", "").encode()
        if not expected or not secrets.compare_digest(token, expected):
            abort(403)
        if request.form.get("action") != "execute_merge" or request.form.get("confirm_merge") != "1":
            flash("Confirm both entries are the same flavour before merging.", "warning")
            return redirect(url_for(".flavour_merge_compare", source_id=source_id, target_id=target_id, return_to=return_to))

        selected = request.form.get("keep_flavour_id", str(target_id))
        if selected not in {str(source_id), str(target_id)}:
            abort(400)
        retire_id, keep_id = (target_id, source_id) if selected == str(source_id) else (source_id, target_id)

        reason = (request.form.get("reason") or "").strip()[:500]
        try:
            sqlite_retry(lambda: tvw_admin_repo.execute_flavour_merge_into(
                source_flavour_id=retire_id,
                target_flavour_id=keep_id,
                actor_user_id=int(session["user_id"]),
                actor_role=str(role or ""),
                reason=reason,
                allow_active_mixes=request.form.get('allow_active_mixes') == '1',
            ))
            flash("Flavours merged. Linked records are now under the kept flavour.", "success")
        except ValueError as exc:
            flash(str(exc), "warning")
            return redirect(
                url_for("tvw_admin.flavour_merge_compare", source_id=source_id, target_id=target_id, return_to=return_to)
            )
        return redirect(return_to or url_for(".flavour_identity_cleanup"))

    src = tvw_admin_repo.fetch_flavour_identity_bundle(source_id)
    tgt = tvw_admin_repo.fetch_flavour_identity_bundle(target_id)
    if not src or not tgt:
        abort(404)
    if "flavour_merge_token" not in session:
        session["flavour_merge_token"] = secrets.token_urlsafe(32)
    return render_template(
        "tvw_admin_flavour_merge.html",
        return_to=return_to,
        merge_token=session["flavour_merge_token"],
        source=src,
        target=tgt,
        can_merge=can_merge,
    )


@tvw_admin_bp.route("/recipes")
@login_required
def recipe_moderation():
    _require_tvw_admin()
    search = (request.args.get("search") or "").strip()
    visibility = (request.args.get("visibility") or "").strip().lower()
    status = (request.args.get("status") or "").strip().lower()
    moderation_status = (request.args.get("moderation_status") or "").strip().lower()
    hidden_filter = (request.args.get("hidden") or "").strip().lower()
    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    rows, total = tvw_admin_repo.list_recipe_moderation_rows(
        search=search,
        visibility=visibility,
        status=status,
        moderation_status=moderation_status,
        hidden_filter=hidden_filter,
        page=page,
        page_size=30,
    )
    total_pages = (total + 29) // 30 if total else 1
    return render_template(
        "tvw_admin_recipes.html",
        rows=rows,
        total=total,
        page=page,
        total_pages=total_pages,
        search=search,
        visibility=visibility,
        status=status,
        moderation_status=moderation_status,
        hidden_filter=hidden_filter,
    )


@tvw_admin_bp.route("/recipes/<int:recipe_id>")
@login_required
def recipe_moderation_detail(recipe_id: int):
    _require_tvw_admin()
    bundle = tvw_admin_repo.fetch_admin_recipe_bundle(recipe_id)
    if not bundle:
        abort(404)
    return render_template("tvw_admin_recipe_detail.html", recipe=bundle)


@tvw_admin_bp.route("/recipes/<int:recipe_id>/update", methods=["POST"])
@login_required
def update_recipe_moderation(recipe_id: int):
    role = _require_tvw_admin()
    action = (request.form.get("action") or "").strip().lower()
    reason = (request.form.get("reason") or "").strip()
    mod_status = (request.form.get("moderation_status") or "").strip() or None
    try:
        def _persist_moderation() -> None:
            tvw_admin_repo.update_recipe_moderation(
                recipe_id=recipe_id,
                actor_user_id=int(session.get("user_id") or 0),
                actor_role=str(role or ""),
                action=action,
                reason=reason,
                moderation_status=mod_status if action == "set_moderation" else None,
            )

        sqlite_retry(_persist_moderation, attempts=15, base_delay_s=0.05)
        if action == "hide":
            flash("Recipe hidden from public views.", "success")
        elif action == "unhide":
            flash("Recipe unhidden.", "success")
        elif action == "archive":
            flash("Recipe archived (inactive).", "success")
        elif action == "restore":
            flash("Recipe restored to active.", "success")
        elif action == "set_moderation":
            flash(f"Recipe moderation status set to {str(mod_status or '').upper()}.", "success")
        else:
            flash("Recipe moderation saved.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    except sqlite3.OperationalError as exc:
        if is_sqlite_busy_error(exc):
            flash(SQLITE_BUSY_USER_MESSAGE, "danger")
        else:
            flash("Could not update recipe moderation. Please try again.", "danger")
    return redirect(url_for("tvw_admin.recipe_moderation_detail", recipe_id=recipe_id))


@tvw_admin_bp.route("/community")
@login_required
def community_moderation():
    _require_tvw_admin()
    content_type = (request.args.get("type") or "feedback").strip().lower()
    search = (request.args.get("search") or "").strip()
    moderation_status = (request.args.get("moderation_status") or "").strip().lower()
    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    rows, total = tvw_admin_repo.list_community_content_queue(
        content_type=content_type,
        search=search,
        moderation_status=moderation_status,
        page=page,
        page_size=35,
    )
    total_pages = (total + 34) // 35 if total else 1
    return render_template(
        "tvw_admin_community.html",
        rows=rows,
        total=total,
        page=page,
        total_pages=total_pages,
        content_type=content_type,
        search=search,
        moderation_status=moderation_status,
    )


@tvw_admin_bp.route("/community/<kind>/<int:content_id>/update", methods=["POST"])
@login_required
def update_community_content(kind: str, content_id: int):
    role = _require_tvw_admin()
    action = (request.form.get("action") or "").strip().lower()
    reason = (request.form.get("reason") or "").strip()
    try:
        tvw_admin_repo.update_community_content_moderation(
            kind=kind,
            content_id=content_id,
            actor_user_id=int(session.get("user_id") or 0),
            actor_role=str(role or ""),
            action=action,
            reason=reason,
        )
        message_map = {
            "hide": "Content hidden from public view.",
            "unhide": "Content unhidden.",
            "mark_spam": "Content marked as spam.",
            "mark_review": "Content queued for review.",
            "restore_active": "Content restored to active.",
        }
        flash(message_map.get(action, "Community content updated."), "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    try:
        rp = int(request.form.get("return_page") or 1)
    except (TypeError, ValueError):
        rp = 1
    return redirect(
        url_for(
            "tvw_admin.community_moderation",
            type=request.form.get("return_type") or "feedback",
            search=request.form.get("return_search") or "",
            moderation_status=request.form.get("return_mod_status") or "",
            page=rp,
        )
    )


@tvw_admin_bp.route("/audit")
@login_required
def audit_log():
    _require_tvw_admin()
    logs = tvw_admin_repo.list_admin_audit_logs(limit=200)
    return render_template("tvw_admin_audit.html", logs=logs)


@tvw_admin_bp.route("/reports")
@login_required
def content_reports_queue():
    _require_tvw_admin()
    target_type = (request.args.get("target_type") or "").strip().lower()
    status = (request.args.get("status") or "").strip().lower()
    search = (request.args.get("search") or "").strip()
    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    rows, total = tvw_reports_repo.list_content_reports(
        target_type=target_type,
        status=status,
        search=search,
        page=page,
        page_size=35,
    )
    total_pages = (total + 34) // 35 if total else 1
    return render_template(
        "tvw_admin_reports.html",
        rows=rows,
        total=total,
        page=page,
        total_pages=total_pages,
        target_type=target_type,
        status=status,
        search=search,
    )


@tvw_admin_bp.route("/reports/<int:report_id>/update", methods=["POST"])
@login_required
def update_content_report(report_id: int):
    role = _require_tvw_admin()
    action = (request.form.get("action") or "").strip().lower()
    note = (request.form.get("note") or "").strip()
    try:
        tvw_reports_repo.update_report_moderation(
            report_id=report_id,
            action=action,
            actor_user_id=int(session.get("user_id") or 0),
            actor_role=str(role or ""),
            note=note,
        )
        msg = {
            "mark_reviewed": "Report marked reviewed.",
            "dismiss": "Report dismissed.",
            "escalate": "Report escalated.",
            "reopen": "Report reopened.",
        }.get(action, "Report updated.")
        flash(msg, "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    try:
        rp = int(request.form.get("return_page") or 1)
    except (TypeError, ValueError):
        rp = 1
    return redirect(
        url_for(
            "tvw_admin.content_reports_queue",
            target_type=request.form.get("return_target_type") or "",
            status=request.form.get("return_status") or "",
            search=request.form.get("return_search") or "",
            page=rp,
        )
    )


@tvw_admin_bp.route("/users")
@login_required
def user_moderation():
    _require_tvw_admin()
    search = (request.args.get("search") or "").strip()
    role_filter = (request.args.get("role") or "").strip().lower()
    moderation_status = (request.args.get("moderation_status") or "").strip().lower()
    suspended = (request.args.get("suspended") or "").strip().lower()
    banned = (request.args.get("banned") or "").strip().lower()
    muted = (request.args.get("muted") or "").strip().lower()
    page_raw = (request.args.get("page") or "1").strip()
    page = int(page_raw) if page_raw.isdigit() else 1
    rows, total = tvw_admin_repo.list_user_moderation_rows(
        search=search,
        role_filter=role_filter,
        moderation_status=moderation_status,
        suspended=suspended,
        banned=banned,
        muted=muted,
        page=page,
        page_size=35,
    )
    total_pages = (total + 34) // 35 if total else 1
    role_options = tvw_admin_repo.list_distinct_user_roles()
    member_directory_service.annotate(rows)
    return render_template(
        "tvw_admin_users.html",
        rows=rows,
        total=total,
        page=page,
        total_pages=total_pages,
        search=search,
        role_filter=role_filter,
        moderation_status=moderation_status,
        suspended=suspended,
        banned=banned,
        muted=muted,
        role_options=role_options,
    )


@tvw_admin_bp.route("/users/<int:user_id>")
@login_required
def user_moderation_detail(user_id: int):
    role = _require_tvw_admin()
    bundle = tvw_admin_repo.fetch_admin_user_bundle(user_id)
    if not bundle:
        abort(404)
    assignable_roles = tvw_admin_repo.list_assignable_roles_for_actor(role)
    actor = int(session["user_id"])
    founder = mixer_rank_service.is_founder(actor)
    if founder and "profile_token" not in session:
        session["profile_token"] = secrets.token_urlsafe(32)
    return render_template(
        "tvw_admin_user_detail.html",
        u=bundle,
        assignable_roles=assignable_roles,
        actor_role=role,
        mixer_rank=mixer_rank_service.progress(user_id),
        earned_badges=achievement_service.cabinet(user_id)["earned"],
        founder_awards=member_directory_service.founder_controls(actor, user_id) if founder else None,
        profile_token=session.get("profile_token"),
    ), 200, {"Cache-Control": "private, no-store"}


@tvw_admin_bp.route("/users/<int:user_id>/role", methods=["POST"])
@login_required
def update_user_role(user_id: int):
    role = _require_tvw_admin()
    new_role = (request.form.get("new_role") or "").strip()
    reason = (request.form.get("reason") or "").strip()
    try:
        tvw_admin_repo.update_user_role_with_audit(
            target_user_id=user_id,
            new_role=new_role,
            actor_user_id=int(session.get("user_id") or 0),
            actor_role=str(role or ""),
            reason=reason,
        )
        flash("User role updated.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(url_for("tvw_admin.user_moderation_detail", user_id=user_id))


@tvw_admin_bp.route("/users/<int:user_id>/update", methods=["POST"])
@login_required
def update_user_moderation_action(user_id: int):
    role = _require_tvw_admin()
    action = (request.form.get("action") or "").strip().lower()
    reason = (request.form.get("reason") or "").strip()
    mod_status = (request.form.get("moderation_status") or "").strip() or None
    mod_note_kw: str | None = None
    if action == "set_moderation_note":
        raw = request.form.get("moderation_note")
        mod_note_kw = "" if raw is None else str(raw)
    try:
        tvw_admin_repo.update_user_moderation(
            target_user_id=user_id,
            actor_user_id=int(session.get("user_id") or 0),
            actor_role=str(role or ""),
            action=action,
            reason=reason,
            moderation_status=mod_status if action == "set_moderation_status" else None,
            moderation_note=mod_note_kw,
        )
        flash("User moderation saved.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(url_for("tvw_admin.user_moderation_detail", user_id=user_id))


@tvw_admin_bp.route("/users/<int:user_id>/reset-password", methods=["POST"])
@login_required
def reset_user_password(user_id: int):
    """Admin-assisted password reset — stores hash only; forces change on next login."""
    from datetime import datetime

    from werkzeug.security import generate_password_hash

    from db import get_db
    from models import users_repo

    role = _require_tvw_admin()
    actor_id = int(session.get("user_id") or 0)
    from services.mixer_rank_service import is_founder
    if is_founder(user_id) and user_id != actor_id:
        abort(403)
    if int(user_id) == actor_id:
        flash("Use Change password for your own account.", "warning")
        return redirect(url_for("tvw_admin.user_moderation_detail", user_id=user_id))

    new_password = (request.form.get("new_password") or "").strip()
    confirm = (request.form.get("confirm_password") or "").strip()
    reason = (request.form.get("reason") or "").strip()
    if len(new_password) < 6:
        flash("Temporary password must be at least 6 characters.", "warning")
        return redirect(url_for("tvw_admin.user_moderation_detail", user_id=user_id))
    if new_password != confirm:
        flash("Passwords do not match.", "warning")
        return redirect(url_for("tvw_admin.user_moderation_detail", user_id=user_id))
    target = users_repo.fetch_user_by_id(int(user_id))
    if not target:
        abort(404)

    hashed = generate_password_hash(new_password)
    users_repo.update_user_password_hash(
        user_id=int(user_id),
        password_hash=hashed,
        must_change_password=True,
    )
    try:
        users_repo.insert_audit_log(
            actor_id=actor_id,
            action="admin_password_reset",
            target_id=int(user_id),
            details=reason or f"Password reset by {role}",
            timestamp=datetime.utcnow().isoformat(timespec="seconds"),
        )
    except Exception:
        pass
    get_db().commit()
    flash(
        "Password reset. Share the temporary password securely; the user must change it on next login.",
        "success",
    )
    return redirect(url_for("tvw_admin.user_moderation_detail", user_id=user_id))



@tvw_admin_bp.route('/flavours/merge-batch', methods=['GET', 'POST'])
@login_required
def flavour_merge_batch():
    _require_tvw_admin()
    from db import get_db
    from models.recipes_repo import transaction
    from config.canonical_library_brands import canonical_library_brand
    from services.catalogue_cleanup_service import duplicate_plan, consolidate_groups
    manufacturer = canonical_library_brand(request.values.get('manufacturer', ''))
    allow_active_mixes = request.values.get('allow_active_mixes') == '1'
    can_merge = can_perform_destructive_tvw_admin_actions(session.get('role'))
    if request.method == 'POST':
        if not can_merge:
            abort(403)
        expected = session.get('flavour_batch_token', '')
        if not expected or not secrets.compare_digest(expected, request.form.get('batch_token', '')):
            abort(403)
        selected = request.form.getlist('group')
        if request.form.get('confirm') != '1' or not 1 <= len(selected) <= 25 or len(set(selected)) != len(selected):
            flash('Confirm the selection and choose one to 25 groups.', 'warning')
            return redirect(url_for('.flavour_merge_batch', manufacturer=manufacturer, allow_active_mixes='1' if allow_active_mixes else '0'))
        def apply():
            with transaction(immediate=True) as db:
                plans = {p['fingerprint']: p for p in duplicate_plan(db, allow_active_mixes=allow_active_mixes)}
                if any(key not in plans for key in selected):
                    raise ValueError('Catalogue changed since preview; review a fresh plan.')
                results = consolidate_groups(db, [plans[key] for key in selected], actor_user_id=int(session['user_id']), actor_role=session.get('role'), current_plans=list(plans.values()), allow_active_mixes=allow_active_mixes)
                from services.flavor_recipe_analytics_service import recompute_recipe_analytics
                recompute_recipe_analytics(apply=True, commit=False)
                return results
        try:
            results = sqlite_retry(apply)
            flash(f"Merged {sum(len(r['source_ids']) for r in results)} duplicate entries in {len(results)} groups. Linked data preserved.", 'success')
        except ValueError as exc:
            flash(str(exc), 'warning')
        return redirect(url_for('.flavour_merge_batch', manufacturer=manufacturer, allow_active_mixes='1' if allow_active_mixes else '0'))
    plans = duplicate_plan(get_db(), allow_active_mixes=allow_active_mixes)
    if manufacturer:
        plans = [p for p in plans if p['brand'] == manufacturer]
    if 'flavour_batch_token' not in session:
        session['flavour_batch_token'] = secrets.token_urlsafe(32)
    return render_template('tvw_admin_merge_batch.html', plans=plans, manufacturer=manufacturer,
        manufacturers=tvw_admin_repo.list_flavour_manufacturers(), can_merge=can_merge,
        batch_token=session['flavour_batch_token'], allow_active_mixes=allow_active_mixes), 200, {'Cache-Control': 'private, no-store'}


@tvw_admin_bp.route("/achievements",methods=["GET","POST"])
@login_required
def achievements():
    from services import achievement_service as achievements_svc, mixer_rank_service
    from db import get_db
    actor=int(session["user_id"])
    if not mixer_rank_service.is_founder(actor):
        abort(403)
    if request.method=="POST":
        expected=session.get("achievement_token","")
        if not expected or not secrets.compare_digest(request.form.get("achievement_token","").encode(),expected.encode()):
            abort(403)
        try:
            action=request.form.get("action")
            if action=="create":
                achievements_svc.create(actor,request.form)
            elif action=="retire":
                achievements_svc.retire(actor,request.form.get("key",""))
            elif action=="grant":
                user=get_db().execute("SELECT id FROM users WHERE username=? COLLATE NOCASE",(request.form.get("username","").strip(),)).fetchone()
                if not user:
                    raise ValueError("Member not found.")
                if not achievements_svc.grant(actor,user["id"],request.form.get("key","")):
                    raise ValueError("Already awarded, retired, or not a founder-appointed badge.")
            else:
                abort(400)
        except ValueError as exc:
            flash(str(exc),"warning")
        else:
            flash("Achievement catalogue updated.","success")
        return redirect(url_for(".achievements"),code=303)
    if "achievement_token" not in session:
        session["achievement_token"]=secrets.token_urlsafe(32)
    return render_template("tvw_admin_achievements.html",definitions=achievements_svc.definitions(actor),
                           rarities=achievements_svc.RARITIES,artworks=achievements_svc.ART,
                           metrics=achievements_svc.METRICS,token=session["achievement_token"],
                           herd_places=achievements_svc.founding_places()),200,{"Cache-Control":"private, no-store"}
