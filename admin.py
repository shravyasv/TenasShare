import os
from functools import wraps

from flask import (
    Blueprint,
    render_template,
    session,
    redirect,
    url_for,
    abort,
)

from database import get_db

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


# -------------------------
# ADMIN AUTHORIZATION
# -------------------------

def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        admin_email = os.getenv("ADMIN_EMAIL", "").strip().lower()
        logged_in_email = str(session.get("email", "")).strip().lower()

        if not session.get("user_id"):
            return redirect(url_for("auth.login"))

        if not admin_email or logged_in_email != admin_email:
            abort(403)

        return view(*args, **kwargs)

    return wrapped


# -------------------------
# ADMIN DASHBOARD
# -------------------------

@admin_bp.route("/")
@admin_required
def dashboard():
    db = get_db()

    # Donation statistics
    total = db.execute(
        "SELECT COUNT(*) FROM donations"
    ).fetchone()[0]

    available = db.execute(
        "SELECT COUNT(*) FROM donations WHERE status = 'available'"
    ).fetchone()[0]

    collected = db.execute(
        "SELECT COUNT(*) FROM donations WHERE status = 'collected'"
    ).fetchone()[0]

    cancelled = db.execute(
        "SELECT COUNT(*) FROM donations WHERE status = 'cancelled'"
    ).fetchone()[0]

    stats = {
        "total": total,
        "available": available,
        "collected": collected,
        "cancelled": cancelled,
    }

    # Pending KYC applications
    pending_kyc = db.execute("""
        SELECT
            k.id,
            k.user_id,
            k.legal_name,
            k.document_type,
            k.submitted_at,
            u.username,
            u.email
        FROM donor_kyc k
        LEFT JOIN users u ON u.id = k.user_id
        WHERE k.status = 'pending'
        ORDER BY k.submitted_at DESC
    """).fetchall()

    # All donations
    donations = db.execute("""
        SELECT
            d.id,
            d.food_name,
            d.quantity,
            d.location,
            d.status,
            u.username AS donor_name
        FROM donations d
        LEFT JOIN users u ON u.id = d.donor_id
        ORDER BY d.id DESC
    """).fetchall()

    return render_template(
        "admin.html",
        stats=stats,
        pending_kyc=pending_kyc,
        donations=donations,
    )


# -------------------------
# KYC MANAGEMENT
# -------------------------

@admin_bp.route("/kyc")
@admin_required
def kyc_list():
    db = get_db()

    applications = db.execute("""
        SELECT
            k.id,
            k.user_id,
            k.legal_name,
            k.document_type,
            k.address,
            k.status,
            k.admin_notes,
            k.submitted_at,
            k.reviewed_at,
            u.username,
            u.email
        FROM donor_kyc k
        LEFT JOIN users u ON u.id = k.user_id
        ORDER BY
            CASE k.status
                WHEN 'pending' THEN 0
                WHEN 'rejected' THEN 1
                WHEN 'approved' THEN 2
                ELSE 3
            END,
            k.submitted_at DESC
    """).fetchall()

    return render_template(
        "admin/kyc.html",
        applications=applications
    )


# -------------------------
# DONATION MANAGEMENT
# -------------------------

@admin_bp.route("/donations")
@admin_required
def donations_list():
    db = get_db()

    donations_list = db.execute("""
        SELECT d.*, u.email, u.username AS donor_name
        FROM donations d
        LEFT JOIN users u ON u.id = d.donor_id
        ORDER BY d.id DESC
    """).fetchall()

    return render_template(
        "admin/donations.html",
        donations=donations_list
    )


# -------------------------
# REQUEST MANAGEMENT
# -------------------------

@admin_bp.route("/requests")
@admin_required
def requests_list():
    db = get_db()

    requests_list = db.execute("""
        SELECT r.*, u.email
        FROM food_requests r
        LEFT JOIN users u ON u.id = r.receiver_id
        ORDER BY r.id DESC
    """).fetchall()

    return render_template(
        "admin/requests.html",
        requests=requests_list
    )


# -------------------------
# USER MANAGEMENT
# -------------------------

@admin_bp.route("/users")
@admin_required
def users_list():
    db = get_db()

    users_list = db.execute("""
        SELECT id, username, email, kyc_status,
               account_status, email_verified
        FROM users
        ORDER BY id DESC
    """).fetchall()

    return render_template(
        "admin/users.html",
        users=users_list
    )