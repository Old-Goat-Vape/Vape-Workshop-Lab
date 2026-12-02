"""Private supplier price imports and review."""
from __future__ import annotations

import secrets

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

from models.cost_catalogue_repo import search_catalogue_for_costing
from services import production_job_service, supplier_prices
from services.supplier_quote_parser import MAX_PDF_BYTES, parse_blck_pdf, parse_flavour_mill_email
from utils.auth import (
    can_access_lab_bridge, can_access_private_costs, login_required, tvw_enforce_account_before_request,
)

supplier_prices_bp = Blueprint("supplier_prices", __name__, url_prefix="/lab/supplier-prices")


@supplier_prices_bp.before_request
@login_required
def require_price_access():
    account_gate = tvw_enforce_account_before_request()
    if account_gate is not None:
        return account_gate
    if not can_access_lab_bridge(session.get("role")) or not can_access_private_costs(
        session.get("username"), session.get("role")
    ):
        abort(403)
    if request.method == "POST":
        if request.content_length and request.content_length > MAX_PDF_BYTES + 64 * 1024:
            abort(413)
        expected = session.get("supplier_review_token", "")
        supplied = request.form.get("token", "")
        if not expected or not secrets.compare_digest(expected.encode(), supplied.encode()):
            abort(403)


def _token():
    if "supplier_review_token" not in session:
        session["supplier_review_token"] = secrets.token_urlsafe(32)
    return session["supplier_review_token"]


def _source_job():
    job_id = request.args.get("job_id", type=int)
    return production_job_service.get_job(job_id) if job_id and 0 < job_id < 2**63 else None


@supplier_prices_bp.route("", methods=["GET", "POST"])
def index():
    job = _source_job()
    nicotine_kind = request.args.get("nicotine_kind")
    email = ""
    dated = ""
    if request.method == "POST":
        if request.form.get("format") == "email":
            email = request.form.get("email", "")
            dated = request.form.get("dated", "")
        try:
            if request.form.get("format") == "pdf":
                upload = request.files.get("pdf")
                if not upload:
                    raise ValueError("Choose a BLCK invoice PDF.")
                document = parse_blck_pdf(upload.stream.read(MAX_PDF_BYTES + 1))
            elif request.form.get("format") == "email":
                document = parse_flavour_mill_email(email, dated=dated)
            else:
                abort(400)
            document_id = supplier_prices.save_document(document, int(session["user_id"]))
            return redirect(url_for("supplier_prices.review", document_id=document_id, job_id=job["id"] if job else None, nicotine_kind=nicotine_kind))
        except ValueError as exc:
            flash(str(exc), "warning")
    return render_template(
        "lab_supplier_prices.html", documents=supplier_prices.documents(), token=_token(), email=email, dated=dated, source_job=job, nicotine_kind=nicotine_kind,
    )


@supplier_prices_bp.route("/<int:document_id>", methods=["GET", "POST"])
def review(document_id):
    job = _source_job()
    nicotine_kind = request.args.get("nicotine_kind")
    doc, lines = supplier_prices.document_detail(document_id)
    if doc is None:
        abort(404)
    if request.method == "POST":
        try:
            supplier_prices.save_review(doc, lines, request.form)
        except ValueError as exc:
            flash(str(exc), "warning")
        else:
            flash("Supplier price review saved.", "success")
            if job:
                return redirect(url_for("production_jobs.detail", job_id=job["id"], tab="ingredients", nicotine_kind=nicotine_kind, _anchor="compare-suppliers"))
            return redirect(url_for("supplier_prices.review", document_id=document_id))
    supplier_prices.suggest_matches(doc, lines)
    return render_template("lab_supplier_review.html", doc=doc, lines=lines, token=_token(), source_job=job, nicotine_kind=nicotine_kind)


@supplier_prices_bp.get("/catalogue")
def catalogue():
    query = request.args.get("q", "").strip()
    if not 2 <= len(query) <= 100:
        return jsonify([])
    return jsonify([
        dict(id=row["id"], label=f"{row['brand']} {row['name']} ({row['category']})".strip())
        for row in search_catalogue_for_costing(query=query, limit=30)
    ])
