from __future__ import annotations

import secrets

from flask import abort, request, Blueprint, current_app, flash, jsonify, redirect, render_template, session, url_for

from services import community_discovery_service, guided_mix_session_service, member_notification_service, recognition_service, mixer_rank_service, achievement_service
from services import member_directory_service
from db import get_db, sqlite_retry
from models import recipes_repo
from utils.auth import (
    can_access_lab_bridge,
    is_old_goat_role,
    login_required,
    tvw_enforce_account_before_request,
)

tvw_community_bp = Blueprint("tvw_community", __name__)


@tvw_community_bp.before_request
def _tvw_community_account_gate():
    return tvw_enforce_account_before_request(for_api=False)


@tvw_community_bp.route("/")
def community_home():
    if session.get("user_id"):
        return redirect(url_for("tvw_community.community_feed"))
    if session.get("guest_token"):
        return redirect(url_for("tvw_recipes.tvw_recipe_library"))
    return redirect(url_for("auth.login"))


@tvw_community_bp.route("/community")
@login_required
def community_feed():
    viewer = int(session["user_id"]) if session.get("user_id") is not None else None
    viewer_is_old_goat = is_old_goat_role(session.get("role"))
    discovery = community_discovery_service.build_community_discovery_context(
        viewer_user_id=viewer,
        viewer_is_old_goat=viewer_is_old_goat,
    )
    active_guided_mix = None
    if viewer is not None:
        for session_row in guided_mix_session_service.list_user_guided_sessions(
            user_id=viewer, limit=10
        ):
            if session_row.get("in_progress"):
                active_guided_mix = session_row
                break
    return render_template(
        "tvw_community_home.html",
        active_guided_mix=active_guided_mix,
        viewer_rank=mixer_rank_service.progress(viewer),
        viewer_is_old_goat=viewer_is_old_goat,
        **discovery,
    )


@tvw_community_bp.route("/notifications", methods=["GET", "POST"])
@login_required
def notifications():
    user_id = int(session["user_id"])
    if request.method == "POST":
        token = request.form.get("notification_token", "").encode()
        expected = session.get("notification_token", "").encode()
        if not expected or not secrets.compare_digest(token, expected):
            abort(403)
        action = request.form.get("action")
        if action == "read_all":
            sqlite_retry(lambda: member_notification_service.mark_all_read(user_id))
            return redirect(url_for(".notifications"), code=303)
        if action != "open":
            abort(400)
        item = sqlite_retry(lambda: member_notification_service.open_notification(
            user_id, request.form.get("kind", ""), request.form.get("event_key", ""),
        ))
        if not item:
            flash("This notification is no longer available.", "info")
            return redirect(url_for(".notifications"), code=303)
        if item["kind"] == "recipe_shared":
            target = url_for("tvw_recipes.tvw_recipe_detail", slug=item["target_id"])
        else:
            target = url_for("tvw_recipes.tvw_batch_steeping", session_id=item["target_id"])
        return redirect(target, code=303)

    if "notification_token" not in session:
        session["notification_token"] = secrets.token_urlsafe(32)
    page = max(1, request.args.get("page", 1, type=int))
    if page > 1_000_000:
        abort(404)
    page_size = 25
    items = member_notification_service.list_notifications(user_id, page=page, page_size=page_size)
    if not items and page > 1:
        return redirect(url_for(".notifications"))
    return render_template(
        "tvw_notifications.html", items=items[:page_size], page=page,
        has_next=len(items) > page_size, notification_token=session["notification_token"],
    ), 200, {"Cache-Control": "private, no-store"}


@tvw_community_bp.route("/my-mixer-stats")
@login_required
def mixer_stats():
    return redirect(url_for(".profile", username=session["username"]))


@tvw_community_bp.route("/herd")
@login_required
def herd():
    search = (request.args.get("search") or "").strip()[:100]
    page = max(1, request.args.get("page", 1, type=int) or 1)
    if page > 100000:
        abort(404)
    members, has_next = member_directory_service.directory(search, page)
    return render_template("tvw_herd.html", members=members, search=search,
                           page=page, has_next=has_next), 200, {"Cache-Control": "private, no-store"}


@tvw_community_bp.route("/profile/<username>", methods=["GET", "POST"])
@login_required
def profile(username: str):
    db = get_db()
    user = db.execute("""SELECT u.id,u.username,p.display_name,p.bio
        FROM users u LEFT JOIN user_profiles p ON p.user_id=u.id
        WHERE u.username=? COLLATE NOCASE""", (username,)).fetchone()
    if not user:
        abort(404)
    uid, viewer = int(user["id"]), int(session["user_id"])
    own = uid == viewer
    founder = mixer_rank_service.is_founder(viewer)
    if "profile_token" not in session:
        session["profile_token"] = secrets.token_urlsafe(32)
    if request.method == "POST":
        if not secrets.compare_digest(request.form.get("profile_token","").encode(), session["profile_token"].encode()):
            abort(403)
        action = request.form.get("action")
        if action in ("award","revoke"):
            if not founder:
                abort(403)
            try:
                mixer_rank_service.change_honor(viewer,uid,action,request.form.get("reason","").strip())
            except ValueError as exc:
                flash(str(exc),"warning")
        elif action == "grant-achievement":
            if not founder:
                abort(403)
            key = request.form.get("achievement_key", "")
            if key == achievement_service.FOUNDING_HERD and request.form.get("confirm_herd") != "1":
                flash("Confirm the permanent Founding Herd appointment.", "warning")
            else:
                try:
                    if not sqlite_retry(lambda: achievement_service.grant(viewer, uid, key)):
                        raise ValueError("Already awarded, retired, or not a founder-appointed badge.")
                except ValueError as exc:
                    flash(str(exc), "warning")
                else:
                    flash("Achievement granted.", "success")
        elif action == "save":
            if not own:
                abort(403)
            name = request.form.get("display_name","").strip()
            bio = request.form.get("bio","").strip()
            pref = request.form.get("mix_preference","auto")
            if len(name)>60 or len(bio)>1000 or pref not in ("auto","guided","quick"):
                abort(400)
            with db:
                db.execute("""INSERT INTO user_profiles(user_id,display_name,bio) VALUES(?,?,?)
                    ON CONFLICT(user_id) DO UPDATE SET display_name=excluded.display_name,bio=excluded.bio""",
                    (uid,name,bio))
                db.execute("""INSERT INTO mixer_preferences(user_id,mix_preference) VALUES(?,?)
                    ON CONFLICT(user_id) DO UPDATE SET mix_preference=excluded.mix_preference""",(uid,pref))
            flash("Profile updated.","success")
        elif action == "pins":
            if not own:
                abort(403)
            try:
                achievement_service.save_pins(uid,request.form.getlist("pin"))
            except ValueError as exc:
                flash(str(exc),"warning")
        elif action == "safety":
            if not own:
                abort(403)
            correct = mixer_rank_service.award_safety_assessment(uid,[request.form.get(k) for k in ("q1","q2","q3")])
            flash("Safety assessment completed." if correct else "Review the safety guidance and try again.",
                  "success" if correct else "warning")
        else:
            abort(400)
        return redirect(url_for(".profile",username=user["username"]),code=303)
    page = max(1,request.args.get("page",1,type=int) or 1)
    recipes, total = recipes_repo.fetch_tvw_library(owner_user_id=uid,viewer_user_id=viewer,page=page,page_size=20)
    recognition_service.annotate_recipes(recipes,include_mixers=False)
    if own:
        newly_unlocked = sqlite_retry(lambda: achievement_service.refresh(uid))
    else:
        newly_unlocked = []
    cabinet = achievement_service.cabinet(uid,own=own)
    rank = mixer_rank_service.progress(uid)
    safety_done = own and db.execute("SELECT 1 FROM mixer_xp_events WHERE user_id=? AND event_key='safety-assessment-v1'",(uid,)).fetchone() is not None
    return render_template("tvw_profile.html",profile_user=dict(user),recipes=recipes,
                           profile_badge=rank["name"],rank=rank,own=own,founder=founder,
                           activity=recipes_repo.fetch_mixer_activity_counts(uid) if own else None,
                           preference=mixer_rank_service.preference(uid) if own else None,
                           safety_done=safety_done,profile_token=session["profile_token"],
                           cabinet=cabinet,newly_unlocked=newly_unlocked,
                           founder_awards=member_directory_service.founder_controls(viewer, uid) if founder else None,
                           xp_history=achievement_service.xp_history(uid) if own else [],
                           total=total,page=page,has_next=page*20<total), 200, {"Cache-Control":"private, no-store"}


@tvw_community_bp.route("/bridge/lab")
@login_required
def bridge_to_lab():
    if not bool(current_app.config.get("TVW_ENABLE_LAB_MODULES")):
        flash("Lab bridge is currently disabled.", "warning")
        return redirect(url_for("tvw_community.community_feed"))
    if not can_access_lab_bridge(session.get("role")):
        flash("Lab access is restricted to admin-level users.", "warning")
        return redirect(url_for("tvw_community.community_feed"))
    return redirect(url_for("dashboard_index"))


@tvw_community_bp.route('/first-mix')
@login_required
def first_mix():
    from services.what_can_i_make_service import fetch_version_ingredients_map, map_reference_ids_to_flavour_pages
    candidates = get_db().execute(f"""SELECT r.id,r.name,r.slug,r.current_version_id
        FROM recipes r JOIN recipe_items ri ON ri.version_id=r.current_version_id
        WHERE {recipes_repo.tvw_recipe_public_list_predicate_sql('r')}
          AND LOWER(r.status)='ready' AND COALESCE(r.slug,'')!=''
        GROUP BY r.id HAVING COUNT(*) BETWEEN 2 AND 4
          AND MIN(ri.amount_percent)>0 AND SUM(ri.amount_percent)<=30
        ORDER BY COUNT(*),r.id LIMIT 50""").fetchall()
    beginner_recipe = None
    ingredient_map = fetch_version_ingredients_map([row['current_version_id'] for row in candidates])
    links = map_reference_ids_to_flavour_pages({i['ingredient_id'] for items in ingredient_map.values() for i in items})
    for row in candidates:
        items = ingredient_map.get(row['current_version_id'], [])
        if items and all(links.get(i['ingredient_id']) for i in items):
            beginner_recipe = dict(row)
            break
    return render_template('tvw_first_mix.html', beginner_recipe=beginner_recipe)


@tvw_community_bp.route('/recipe-guide')
@login_required
def recipe_guide():
    from services.stash_recipe_guide_service import build_context
    context = build_context(user_id=int(session['user_id']), role=session.get('role'),
                            username=session.get('username'), main_id=request.args.get('main', type=int))
    return render_template('tvw_recipe_guide.html', **context), 200, {'Cache-Control': 'private, no-store'}
