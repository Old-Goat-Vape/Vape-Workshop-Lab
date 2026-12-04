"""Lab Production Jobs routes — manufacturing projects with job-linked guided mixes."""

from __future__ import annotations

import secrets
from math import isfinite

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from models import recipes_repo
from services import production_job_finance_service as finance
from services import production_job_service as pjs
from services import production_pay_service as pay, supplier_prices, job_supplier_prices, job_quote_estimate, job_retail_pricing
from services.recipe_cost_calculator_service import recipe_picker_rows
from utils.auth import (
    can_access_private_costs,
    can_manage_production_jobs,
    can_produce_on_production_jobs,
    is_old_goat_role,
    login_required,
    production_jobs_required,
)

production_jobs_bp = Blueprint("production_jobs", __name__)


def _uid() -> int:
    return int(session["user_id"])


def _role() -> str | None:
    return session.get("role")


@production_jobs_bp.route("/lab/production-jobs")
@login_required
@production_jobs_required(min_level="view")
def index():
    jobs = pjs.list_jobs(include_cancelled=True)
    return render_template(
        "production_jobs/list.html",
        jobs=jobs,
        can_manage=can_manage_production_jobs(_role(), _uid()),
        can_produce=can_produce_on_production_jobs(_role(), _uid()),
    )


@production_jobs_bp.route("/lab/production-jobs/new", methods=["GET", "POST"])
@login_required
@production_jobs_required(min_level="manage")
def create():
    if request.method == "POST":
        try:
            job_id = pjs.create_job(
                name=request.form.get("name") or "",
                job_type=request.form.get("job_type") or "internal",
                description=request.form.get("description") or "",
                notes=request.form.get("notes") or "",
                reference_label=request.form.get("reference_label") or "",
                created_by_user_id=_uid(),
                status="planning",
            )
            flash("Production job created.", "success")
            return redirect(url_for("production_jobs.detail", job_id=job_id))
        except ValueError as exc:
            flash(str(exc), "danger")
    return render_template(
        "production_jobs/create.html",
        job_types=pjs.JOB_TYPES,
    )


@production_jobs_bp.route("/lab/production-jobs/earnings")
@login_required
@production_jobs_required(min_level="view")
def earnings():
    """Helper sees own earnings; managers may view any user via ?user_id=."""
    target_id = _uid()
    if can_manage_production_jobs(_role(), _uid()):
        raw = request.args.get("user_id")
        if raw and str(raw).isdigit():
            target_id = int(raw)
    summary = pay.earnings_summary_for_user(user_id=target_id)
    from db import get_db

    user_row = get_db().execute(
        "SELECT id, username FROM users WHERE id = ?",
        (target_id,),
    ).fetchone()
    helpers = []
    if can_manage_production_jobs(_role(), _uid()):
        helpers = get_db().execute(
            """
            SELECT DISTINCT u.id, u.username
            FROM users u
            JOIN production_job_credits c ON c.user_id = u.id
            WHERE c.labour_kind = 'helper'
            ORDER BY u.username COLLATE NOCASE
            """
        ).fetchall()
    return render_template(
        "production_jobs/earnings.html",
        summary=summary,
        target_user=dict(user_row) if user_row else {"id": target_id, "username": "User"},
        helpers=[dict(h) for h in helpers],
        can_manage=can_manage_production_jobs(_role(), _uid()),
    )


@production_jobs_bp.route("/lab/production-jobs/earnings/pay", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def record_helper_payment():
    try:
        pay.record_payment(
            user_id=int(request.form.get("user_id") or 0),
            amount=float(request.form.get("amount") or 0),
            production_job_id=int(request.form.get("production_job_id") or 0) or None,
            recorded_by_user_id=_uid(),
            note=request.form.get("note") or "",
        )
        flash("Payment recorded.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc) or "Could not record payment.", "danger")
    return redirect(
        url_for("production_jobs.earnings", user_id=request.form.get("user_id") or _uid())
    )


@production_jobs_bp.route("/lab/production-jobs/retail-pricing", methods=["GET", "POST"])
@login_required
@production_jobs_required(min_level="manage")
def retail_pricing():
    if not can_access_private_costs(session.get("username"), _role()):
        abort(403)
    if "retail_pricing_token" not in session:
        session["retail_pricing_token"] = secrets.token_urlsafe(32)
    token = session["retail_pricing_token"]
    if request.method == "POST":
        if not secrets.compare_digest(token.encode(), request.form.get("token", "").encode()):
            abort(403)
        try:
            job_retail_pricing.save_price_book(request.form)
        except ValueError as exc:
            flash(str(exc), "warning")
        else:
            flash("Retail pricing saved.", "success")
            return redirect(url_for("production_jobs.retail_pricing"))
    return render_template("production_jobs/retail_pricing.html", book=job_retail_pricing.price_book(), token=token)


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>")
@login_required
@production_jobs_required(min_level="view")
def detail(job_id: int):
    tab = (request.args.get("tab") or "overview").strip().lower()
    if tab not in ("overview", "recipes", "production", "ingredients", "costs", "pay"):
        tab = "overview"
    try:
        overview = pjs.job_overview(job_id)
    except ValueError:
        abort(404)
    can_manage = can_manage_production_jobs(_role(), _uid())
    can_compare_suppliers = can_manage and can_access_private_costs(session.get("username"), _role())
    if tab == "costs" and not can_compare_suppliers:
        return redirect(url_for("production_jobs.detail", job_id=job_id))
    batches = pjs.list_job_batches(job_id) if tab in ("production", "overview", "pay") else []
    inventory = pjs.list_job_inventory(job_id) if tab in ("ingredients", "costs") else []
    purchases = finance.list_purchase_transactions(job_id) if tab == "ingredients" and can_compare_suppliers else []
    financials = finance.job_financial_summary(job_id) if tab in ("costs", "overview") and can_compare_suppliers else None
    pay_sum = pay.job_production_pay_summary(job_id) if tab in ("pay", "overview") else None
    picker = recipe_picker_rows(session_user_id=_uid()) if tab == "recipes" and can_manage else []
    production_mixed = bool(overview["recipes"]) and all(
        row["remaining_bottles"] < 0.000001 and not row["in_progress_ml"]
        for row in overview["recipes"]
    )
    completed_batches = [batch for batch in batches if batch["status"] == "completed"]
    still_steeping = [batch["steep_due_at"] for batch in completed_batches if batch["steeping"]]
    steeping_status = {
        "has_completed_batches": bool(completed_batches),
        "latest_due": pjs.local_steep_date(max(still_steeping)) if still_steeping else None,
        "missing": sum(batch["steep_due_at"] is None for batch in completed_batches),
        "checks_due": [batch for batch in completed_batches if batch["needs_final_check"]],
    }
    ready_for_handover = production_mixed and pjs.order_ready_for_handover(batches)
    if can_manage and "job_order_token" not in session and tab == "overview":
        session["job_order_token"] = secrets.token_urlsafe(32)
    quote_actions = None
    if tab == "overview" and overview["job"]["job_type"] == "customer_order" and can_manage:
        quote_actions = {
            "token": session["job_order_token"],
            "ready_to_sell": ready_for_handover,
        }
    supplier_plan = None
    supplier_error = None
    purchase_prefill = None
    nicotine_kind = request.args.get("nicotine_kind")
    if nicotine_kind not in {"freebase", "salt"}:
        nicotine_kind = None
    nicotine_selection = None
    catalogue_prices = []
    supplier_documents = None
    if can_compare_suppliers and tab in {"overview", "ingredients", "costs"}:
        if tab == "overview":
            inventory = pjs.list_job_inventory(job_id)
            documents = supplier_prices.documents()
            supplier_documents = {
                "imported": len(documents),
                "reviewed": sum(bool(document["reviewed"]) for document in documents),
            }
        needs, nicotine_selection = job_supplier_prices.buying_needs(inventory, overview["recipes"], nicotine_kind)
        catalogue_prices = job_supplier_prices.catalogue_prices(needs + nicotine_selection["catalogue_needs"])
        try:
            supplier_plan = supplier_prices.shopping_plan(needs, supplier_prices.offers_by_item(shopping=True))
        except ValueError as exc:
            supplier_error = str(exc)
        row_id = request.args.get("buy", type=int)
        if tab == "ingredients" and supplier_plan and row_id:
            mode = request.args.get("basket", "best")
            choice = supplier_plan.get(mode) if mode in {"best", "single", "confirmed"} else None
            if choice:
                purchase_prefill = next((line for line in choice["lines"] if line["need"]["row_id"] == row_id), None)
    quote_estimate = None
    retail_options = None
    quote_error = None
    quote_inputs = {}
    quote_price_source = request.args.get("quote_price_source", "supplier")
    if can_compare_suppliers and tab in {"overview", "costs"}:
        quote_inputs = {
            key: value for key, value in request.args.items()
            if value and (
                key in {"quote_price_source", "quote_total", "markup", "extras", "labour_per_bottle", "discount", "target_margin"}
                or key.startswith(("rate_", "retail_"))
            )
        }
        if "target_margin" in request.args:
            quote_inputs["target_margin"] = request.args["target_margin"]
        rates = {}
        try:
            markup = job_quote_estimate.quote_input(request.args.get("markup"), maximum=10000)
            extras = job_quote_estimate.quote_input(request.args.get("extras"), maximum=10000000)
            labour_per_bottle = job_quote_estimate.quote_input(
                request.args.get("labour_per_bottle"), maximum=1000000, field="labour cost per bottle",
            )
            rates = {
                key.removeprefix("rate_"): job_quote_estimate.quote_input(value, maximum=10000000)
                for key, value in request.args.items() if key.startswith("rate_")
            }
        except ValueError as exc:
            quote_error = str(exc)
            markup, extras, labour_per_bottle = None, None, None
        quote_estimate = job_quote_estimate.estimate_job(
            overview["job"], overview["recipes"], inventory, nicotine_kind=nicotine_kind,
            markup=markup, extras=extras, labour_per_bottle=labour_per_bottle, rates=rates,
            use_supplier=quote_price_source != "catalogue",
        )
        book = job_retail_pricing.price_book()
        pricing_fields = request.args
        saved_quote = overview["job"]["quoted_amount_cents"]
        if saved_quote is not None and not any(request.args.get(key) for key in ("quote_total", "markup", "discount")):
            pricing_fields = {**request.args, "quote_total": f"{saved_quote / 100:.2f}"}
        try:
            retail_options = job_retail_pricing.price_options(overview["recipes"], quote_estimate, book, pricing_fields)
        except ValueError as exc:
            quote_error = str(exc)
            retail_options = job_retail_pricing.price_options(overview["recipes"], quote_estimate, book, {})
    if quote_actions and overview["recipes"]:
        amount = overview["job"]["quoted_amount_cents"]
        if retail_options and retail_options["headline"] and not quote_error:
            amount = retail_options["headline"]["revenue"]
        elif amount is None:
            menu = job_retail_pricing.price_options(overview["recipes"], None, job_retail_pricing.price_book(), {})["retail"]
            amount = menu["revenue"] if menu else None
        quote_actions["suggested_cents"] = amount
    return render_template(
        "production_jobs/detail.html",
        quote_actions=quote_actions,
        production_mixed=production_mixed,
        ready_for_handover=ready_for_handover,
        steeping_status=steeping_status,
        retail_options=retail_options,
        quote_inputs=quote_inputs,
        quote_estimate=quote_estimate,
        quote_error=quote_error,
        quote_price_source=quote_price_source,
        can_compare_suppliers=can_compare_suppliers,
        supplier_plan=supplier_plan,
        catalogue_prices=catalogue_prices,
        supplier_documents=supplier_documents,
        nicotine_kind=nicotine_kind,
        nicotine_selection=nicotine_selection,
        supplier_error=supplier_error,
        supplier_job_id=job_id if can_compare_suppliers else None,
        purchase_prefill=purchase_prefill,
        tab=tab,
        overview=overview,
        job=overview["job"],
        recipes=overview["recipes"],
        batches=batches,
        inventory=inventory,
        stock_shortfalls=[row for row in inventory if row["still_to_buy_ml"] > 0],
        purchases=purchases,
        financials=financials,
        pay_summary=pay_sum,
        recipe_picker=picker,
        can_manage=can_manage,
        can_produce=can_produce_on_production_jobs(_role(), _uid()),
        operator_user_id=_uid(),
        job_statuses=pjs.JOB_STATUSES,
    )


@production_jobs_bp.post("/lab/production-jobs/<int:job_id>/order")
@login_required
@production_jobs_required(min_level="manage")
def save_order_action(job_id: int):
    job = pjs.get_job(job_id)
    if not job or job["job_type"] != "customer_order":
        abort(404)
    token = session.get("job_order_token")
    if not token or not secrets.compare_digest(token.encode(), request.form.get("token", "").encode()):
        abort(403)
    action = request.form.get("action")
    if action not in {"quote", "sale"}:
        abort(400)
    try:
        amount = job_quote_estimate.quote_input(request.form.get("amount"), maximum=1000000000, field="order price")
        if amount is None:
            raise ValueError("Enter the total selling price.")
        amount_cents = supplier_prices.cents(amount)
        if action == "quote":
            finance.save_customer_quote(job_id, amount_cents)
            flash("Customer quote saved.", "success")
        else:
            finance.record_quoted_sale(job_id, amount_cents)
            flash("Sale recorded at the saved quote price.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(url_for("production_jobs.detail", job_id=job_id, _anchor="customer-order"))


@production_jobs_bp.post("/lab/production-jobs/<int:job_id>/batches/<int:batch_id>/final-check")
@login_required
@production_jobs_required(min_level="manage")
def batch_final_check(job_id: int, batch_id: int):
    token = session.get("job_order_token")
    if not token or not secrets.compare_digest(token.encode(), request.form.get("token", "").encode()):
        abort(403)
    action = request.form.get("action", "")
    try:
        pjs.record_batch_final_check(job_id=job_id, batch_id=batch_id, action=action)
        flash("Batch ready to hand over." if action == "release" else "Steeping extended by one day.", "success")
    except ValueError as exc:
        flash(str(exc), "warning")
    return redirect(url_for("production_jobs.detail", job_id=job_id, _anchor="job-steeping-heading"))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/status", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def set_status(job_id: int):
    try:
        pjs.update_job_status(job_id=job_id, status=request.form.get("status") or "")
        flash("Job status updated.", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="overview"))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/recipes/add", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def add_recipe(job_id: int):
    try:
        recipe_id = int(request.form.get("recipe_id") or 0)
        version_id = int(request.form.get("recipe_version_id") or 0)
        size = float(request.form.get("target_bottle_size_ml") or 0)
        count = int(request.form.get("target_bottle_count") or 0)
        recipe = recipes_repo.fetch_recipe(recipe_id)
        if not recipe or not recipes_repo.can_view_recipe_in_tvw_community(
            recipe,
            viewer_user_id=_uid(),
            viewer_is_old_goat=is_old_goat_role(_role()),
        ):
            raise ValueError("Recipe is not available for this Production Job.")
        pjs.add_recipe_to_job(
            job_id=job_id,
            recipe_id=recipe_id,
            recipe_version_id=version_id,
            target_bottle_size_ml=size,
            target_bottle_count=count,
            mix_target_nic_mg_ml=float(request.form.get("mix_target_nic_mg_ml") or 0),
            mix_pg_ratio=float(request.form.get("mix_pg_ratio") or 30),
            mix_vg_ratio=float(request.form.get("mix_vg_ratio") or 70),
            mix_nic_base_mg_ml=float(request.form.get("mix_nic_base_mg_ml") or 100),
            mix_nicotine_carrier=request.form.get("mix_nicotine_carrier") or "PG",
        )
        flash("Recipe locked onto this job.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc) or "Could not add recipe.", "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="recipes"))


@production_jobs_bp.route(
    "/lab/production-jobs/<int:job_id>/recipes/<int:job_recipe_id>/mix",
    methods=["GET", "POST"],
)
@login_required
@production_jobs_required(min_level="produce")
def mix_for_job(job_id: int, job_recipe_id: int):
    jr = pjs.get_job_recipe(job_recipe_id)
    if not jr or int(jr["production_job_id"]) != int(job_id):
        abort(404)
    recipe = recipes_repo.fetch_recipe(int(jr["recipe_id"]))
    if not recipe or not recipes_repo.can_view_recipe_in_tvw_community(
        recipe,
        viewer_user_id=_uid(),
        viewer_is_old_goat=is_old_goat_role(_role()),
    ):
        flash("This recipe is unavailable.", "warning")
        return redirect(url_for("production_jobs.detail", job_id=job_id, tab="recipes"))

    remaining_bottles = pjs.bottles_to_start(jr)
    size = float(jr["target_bottle_size_ml"])
    open_job = jr["job_status"] not in {"complete", "cancelled"}

    if request.method == "POST":
        try:
            if not open_job or not remaining_bottles:
                raise ValueError("There are no bottles to start for this recipe.")
            mode = (request.form.get("bottle_mode") or "remaining").strip().lower()
            if mode in {"1", "5", "10"}:
                bottles = float(mode)
            elif mode == "remaining":
                bottles = remaining_bottles
            elif mode == "custom":
                bottles = float(request.form.get("custom_bottles") or 0)
            else:
                raise ValueError("Choose a batch size.")
            if not isfinite(bottles) or not 0 < bottles <= remaining_bottles:
                raise ValueError(f"Choose a batch size up to {remaining_bottles:g} bottles.")
            result = pjs.start_job_linked_mix(
                job_recipe_id=job_recipe_id,
                operator_user_id=_uid(),
                bottle_count=bottles,
            )
            return redirect(
                url_for("tvw_recipes.tvw_guided_mix_session", session_id=int(result["mix_session_id"]))
            )
        except ValueError as exc:
            flash(str(exc), "danger")

    return render_template(
        "production_jobs/mix_start.html",
        job_id=job_id,
        job_recipe=jr,
        remaining_bottles=remaining_bottles,
        open_job=open_job,
        bottle_size_ml=size,
        producing_as=session.get("username") or "Operator",
    )


@production_jobs_bp.route(
    "/lab/production-jobs/<int:job_id>/batches/<int:batch_id>/cancel",
    methods=["POST"],
)
@login_required
@production_jobs_required(min_level="produce")
def cancel_batch(job_id: int, batch_id: int):
    try:
        batches = pjs.list_job_batches(job_id)
        match = next((b for b in batches if int(b["id"]) == int(batch_id)), None)
        if not match:
            raise ValueError("Batch not found on this job.")
        if int(match.get("operator_user_id") or 0) != _uid() and not can_manage_production_jobs(
            _role(), _uid()
        ):
            raise ValueError("You can only cancel your own in-progress batches.")
        pjs.cancel_batch(batch_id=batch_id, cancelled_by_user_id=_uid())
        flash("Batch cancelled — no production credit or ingredient usage applied.", "warning")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="production"))


@production_jobs_bp.route("/lab/production-jobs/sessions/<int:session_id>/cancel", methods=["POST"])
@login_required
@production_jobs_required(min_level="produce")
def cancel_session_batch(session_id: int):
    """Cancel production batch from Guided Mix bench."""
    ctx = pjs.production_context_for_session(session_id)
    if not ctx:
        flash("This mix is not linked to a Production Job.", "warning")
        return redirect(url_for("tvw_recipes.tvw_guided_mix_session", session_id=session_id))
    if int(ctx.get("operator_user_id") or 0) != _uid() and not can_manage_production_jobs(
        _role(), _uid()
    ):
        flash("You can only cancel your own production batch.", "danger")
        return redirect(url_for("tvw_recipes.tvw_guided_mix_session", session_id=session_id))
    try:
        result = pjs.cancel_batch_for_guided_session(
            mix_session_id=session_id,
            cancelled_by_user_id=_uid(),
        )
        flash("Production batch cancelled.", "warning")
        job_id = int((result or ctx)["production_job_id"])
        return redirect(url_for("production_jobs.detail", job_id=job_id, tab="production"))
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("tvw_recipes.tvw_guided_mix_session", session_id=session_id))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/ingredients/purchase", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def record_purchase(job_id: int):
    try:
        pack_count = request.form.get("pack_count")
        pack_size = request.form.get("pack_size_ml")
        pack_price = request.form.get("pack_price")
        total_paid = request.form.get("total_paid")
        finance.record_job_purchase(
            job_id=job_id,
            inventory_id=int(request.form.get("inventory_id") or 0),
            quantity_ml=float(request.form.get("quantity_ml") or 0),
            pack_count=float(pack_count) if pack_count not in (None, "") else None,
            pack_size_ml=float(pack_size) if pack_size not in (None, "") else None,
            pack_price=float(pack_price) if pack_price not in (None, "") else None,
            total_paid=float(total_paid) if total_paid not in (None, "") else None,
            source=request.form.get("source") or "",
            note=request.form.get("note") or "",
            pack_info=request.form.get("pack_info") or "",
            recorded_by_user_id=_uid(),
        )
        flash("Purchase recorded for this job inventory.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc) or "Could not record purchase.", "danger")
    nicotine_kind = request.form.get("nicotine_kind")
    if nicotine_kind not in {"freebase", "salt"}:
        nicotine_kind = None
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="ingredients", nicotine_kind=nicotine_kind))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/costs/revenue", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def set_revenue(job_id: int):
    try:
        finance.update_job_revenue(
            job_id=job_id,
            revenue_mode=request.form.get("revenue_mode") or "none",
            revenue_amount=float(request.form.get("revenue_amount") or 0),
            revenue_note=request.form.get("revenue_note") or "",
        )
        flash("Revenue updated.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="costs"))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/costs/packaging", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def set_packaging(job_id: int):
    try:
        bottle = request.form.get("bottle_cost_override")
        label = request.form.get("label_cost_override")
        finance.update_job_packaging_overrides(
            job_id=job_id,
            bottle_cost_override=float(bottle) if bottle not in (None, "") else None,
            label_cost_override=float(label) if label not in (None, "") else None,
        )
        flash("Packaging overrides saved.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="costs"))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/costs/referral", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def set_referral(job_id: int):
    try:
        finance.update_job_referral(
            job_id=job_id,
            referral_label=request.form.get("referral_label") or "",
            referral_mode=request.form.get("referral_mode") or "none",
            referral_value=float(request.form.get("referral_value") or 0),
        )
        flash("Referral commission saved.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="costs"))


@production_jobs_bp.route("/lab/production-jobs/<int:job_id>/costs/expense", methods=["POST"])
@login_required
@production_jobs_required(min_level="manage")
def add_expense(job_id: int):
    try:
        finance.add_job_expense(
            job_id=job_id,
            category=request.form.get("category") or "other",
            description=request.form.get("description") or "",
            amount=float(request.form.get("amount") or 0),
            note=request.form.get("note") or "",
            recorded_by_user_id=_uid(),
        )
        flash("Expense recorded.", "success")
    except (TypeError, ValueError) as exc:
        flash(str(exc), "danger")
    return redirect(url_for("production_jobs.detail", job_id=job_id, tab="costs"))
