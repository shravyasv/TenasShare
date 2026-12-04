"""Shared helpers: auth decorators, admin check, notifications, expiry sweep."""
from functools import wraps

from flask import (
    current_app, flash, jsonify, redirect, request, session, url_for, abort
)

from database import get_db


def current_user_id():
    return session.get("user_id")


def is_admin():
    """True when the logged-in user's email matches ADMIN_EMAIL."""
    admin_email = current_app.config.get("ADMIN_EMAIL", "")
    email = str(session.get("email", "")).strip().lower()
    return bool(session.get("user_id") and admin_email and email == admin_email)


def wants_json():
    return request.path.startswith("/api/") and request.form.get(
        "response_format"
    ) != "html"


def login_required(view):
    """Redirect browsers to the login page; return 401 JSON for API calls."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user_id():
            return view(*args, **kwargs)
        if wants_json():
            return jsonify({"success": False, "message": "Login required."}), 401
        flash("Please log in to continue.", "warning")
        return redirect(url_for("auth.login"))

    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user_id():
            if wants_json():
                return jsonify({"success": False, "message": "Login required."}), 401
            flash("Please log in to continue.", "warning")
            return redirect(url_for("auth.login"))
        if not is_admin():
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def notify(db, user_id, title, message, kind="general", related_id=None):
    """Create an in-app notification (caller commits)."""
    db.execute(
        """
        INSERT INTO notifications
            (user_id, title, message, notification_type, related_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        (user_id, title, message, kind, related_id),
    )


def expire_stale_donations(db):
    """Mark overdue donations as expired and close their open requests."""
    db.execute("BEGIN IMMEDIATE")
    try:
        db.execute(
            """
            UPDATE food_requests
            SET status = 'cancelled', updated_at = CURRENT_TIMESTAMP
            WHERE status = 'pending' AND donation_id IN (
                SELECT id FROM donations
                WHERE status = 'available' AND consume_by <= datetime('now')
            )
            """
        )
        db.execute(
            """
            UPDATE donations
            SET status = 'expired', updated_at = CURRENT_TIMESTAMP
            WHERE status = 'available' AND consume_by <= datetime('now')
            """
        )
        db.commit()
    except Exception:
        db.rollback()
        current_app.logger.exception("Expiry sweep failed")
