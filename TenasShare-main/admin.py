"""Admin console: overview, KYC history, donations, requests and users."""
from flask import Blueprint, flash, redirect, render_template, request, session, url_for

from database import get_db
from helpers import admin_required, expire_stale_donations, notify

admin_bp = Blueprint("admin", __name__, url_prefix="/admin")


def _log(db, action, entity_type, entity_id, details=None):
    db.execute(
        "INSERT INTO audit_logs (actor_id, action, entity_type, entity_id, details) "
        "VALUES (?, ?, ?, ?, ?)",
        (session["user_id"], action, entity_type, entity_id, details),
    )


@admin_bp.route("/", endpoint="dashboard", strict_slashes=False)
@admin_required
def dashboard():
    db = get_db()
    expire_stale_donations(db)

    stats = db.execute(
        """
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(status = 'available'), 0) AS available,
            COALESCE(SUM(status = 'collected'), 0) AS collected,
            COALESCE(SUM(status = 'cancelled'), 0) AS cancelled
        FROM donations
        """
    ).fetchone()

    pending_kyc = db.execute(
        """
        SELECT k.id, k.legal_name, k.document_type, k.submitted_at,
               u.username, u.email
        FROM donor_kyc k JOIN users u ON u.id = k.user_id
        WHERE k.status = 'pending'
        ORDER BY k.submitted_at ASC
        """
    ).fetchall()

    donations = db.execute(
        """
        SELECT d.id, d.food_name, d.quantity, d.pickup_place AS location,
               d.status, u.username AS donor_name
        FROM donations d JOIN users u ON u.id = d.donor_id
        ORDER BY d.created_at DESC LIMIT 25
        """
    ).fetchall()

    users_total = db.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    return render_template(
        "admin/dashboard.html",
        stats=stats, pending_kyc=pending_kyc,
        donations=donations, users_total=users_total,
    )


@admin_bp.route("/kyc")
@admin_required
def kyc_list():
    applications = get_db().execute(
        """
        SELECT k.id, k.legal_name, k.document_type, k.address, k.status,
               k.admin_notes, k.submitted_at, k.reviewed_at,
               u.username, u.email
        FROM donor_kyc k JOIN users u ON u.id = k.user_id
        ORDER BY CASE k.status WHEN 'pending' THEN 0 WHEN 'rejected' THEN 1
                 ELSE 2 END, k.submitted_at DESC
        """
    ).fetchall()
    return render_template("admin/kyc.html", applications=applications)


@admin_bp.route("/donations")
@admin_required
def donations_list():
    db = get_db()
    expire_stale_donations(db)
    rows = db.execute(
        """
        SELECT d.id, d.food_name, d.quantity, d.pickup_place, d.status,
               d.consume_by, u.email, u.username AS donor_name
        FROM donations d JOIN users u ON u.id = d.donor_id
        ORDER BY d.id DESC LIMIT 200
        """
    ).fetchall()
    return render_template("admin/donations.html", donations=rows)


@admin_bp.route("/requests")
@admin_required
def requests_list():
    rows = get_db().execute(
        """
        SELECT r.id, r.status, r.created_at, d.food_name,
               ru.username AS receiver_name, du.username AS donor_name
        FROM food_requests r
        JOIN donations d ON d.id = r.donation_id
        JOIN users ru ON ru.id = r.receiver_id
        JOIN users du ON du.id = r.donor_id
        ORDER BY r.id DESC LIMIT 200
        """
    ).fetchall()
    return render_template("admin/requests.html", requests=rows)


@admin_bp.route("/users")
@admin_required
def users_list():
    rows = get_db().execute(
        """
        SELECT id, username, email, kyc_status, account_status,
               email_verified, created_at
        FROM users ORDER BY id DESC LIMIT 500
        """
    ).fetchall()
    return render_template("admin/users.html", users=rows)


@admin_bp.route("/users/<int:user_id>/status", methods=["POST"])
@admin_required
def set_user_status(user_id):
    new_status = request.form.get("status", "")
    if new_status not in {"active", "suspended", "blocked"}:
        flash("Invalid account status.", "error")
        return redirect(url_for("admin.users_list"))

    if user_id == session["user_id"]:
        flash("You cannot change your own account status.", "error")
        return redirect(url_for("admin.users_list"))

    db = get_db()
    target = db.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
    if not target:
        flash("User not found.", "error")
        return redirect(url_for("admin.users_list"))

    db.execute("BEGIN")
    db.execute(
        "UPDATE users SET account_status = ?, updated_at = CURRENT_TIMESTAMP "
        "WHERE id = ?",
        (new_status, user_id),
    )
    _log(db, f"user_{new_status}", "user", user_id)
    db.commit()

    flash(f"Account set to {new_status}.", "success")
    return redirect(url_for("admin.users_list"))
