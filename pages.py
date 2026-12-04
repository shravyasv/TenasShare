from pathlib import Path

from flask import (
    abort, flash, redirect, render_template, send_file,
    session, url_for, current_app
)
from werkzeug.utils import secure_filename

from database import get_db
from donations import donation_dict
from kyc import is_admin


def login_required_page():
    if session.get("user_id"):
        return None

    flash("Please log in to continue.", "warning")
    return redirect(url_for("auth.login"))


def home():
    return render_template("index.html")


def dashboard():
    redirect_response = login_required_page()
    if redirect_response:
        return redirect_response

    return render_template(
        "dashboard.html",
        user={"name": session.get("username") or "there"}
    )


def browse_donations():
    db = get_db()
    rows = db.execute(
        """
        SELECT *
        FROM donations
        WHERE status = 'available'
        AND consume_by > datetime('now')
        ORDER BY created_at DESC
        LIMIT 100
        """
    ).fetchall()

    return render_template(
        "donations.html",
        donations=[donation_dict(row) for row in rows]
    )


def donation_page(donation_id):
    db = get_db()
    row = db.execute(
        "SELECT * FROM donations WHERE id = ?",
        (donation_id,)
    ).fetchone()

    if not row:
        abort(404)

    return render_template(
        "donation_detail.html",
        donation=donation_dict(row)
    )


def my_donations_page():
    redirect_response = login_required_page()
    if redirect_response:
        return redirect_response

    db = get_db()
    rows = db.execute(
        """
        SELECT *
        FROM donations
        WHERE donor_id = ?
        ORDER BY created_at DESC
        """,
        (session["user_id"],)
    ).fetchall()

    return render_template(
        "my_donations.html",
        donations=[donation_dict(row) for row in rows]
    )


def my_requests_page():
    redirect_response = login_required_page()
    if redirect_response:
        return redirect_response

    db = get_db()
    rows = db.execute(
        """
        SELECT r.id, r.donation_id, r.request_message, r.status,
               r.created_at, d.food_name, d.pickup_place, d.consume_by
        FROM food_requests r
        JOIN donations d ON d.id = r.donation_id
        WHERE r.receiver_id = ?
        ORDER BY r.created_at DESC
        """,
        (session["user_id"],)
    ).fetchall()

    return render_template("my_requests.html", requests=rows)


def kyc_page():
    redirect_response = login_required_page()
    if redirect_response:
        return redirect_response

    db = get_db()
    user = db.execute(
        """
        SELECT kyc_status
        FROM users
        WHERE id = ?
        """,
        (session["user_id"],)
    ).fetchone()
    record = db.execute(
        """
        SELECT legal_name, document_type, address, status,
               admin_notes, submitted_at
        FROM donor_kyc
        WHERE user_id = ?
        """,
        (session["user_id"],)
    ).fetchone()

    return render_template(
        "kyc.html",
        user_kyc_status=user["kyc_status"] if user else "not_submitted",
        record=record
    )


def admin_dashboard():
    redirect_response = login_required_page()
    if redirect_response:
        return redirect_response

    if not is_admin():
        flash("Admin access is required.", "error")
        return redirect(url_for("dashboard"))

    db = get_db()
    stats = db.execute(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status = 'available' THEN 1 ELSE 0 END) AS available,
            SUM(CASE WHEN status = 'collected' THEN 1 ELSE 0 END) AS collected,
            SUM(CASE WHEN status = 'cancelled' THEN 1 ELSE 0 END) AS cancelled
        FROM donations
        """
    ).fetchone()

    donations = db.execute(
        """
        SELECT d.id, d.food_name, d.quantity,
               d.pickup_place AS location, d.status,
               u.username AS donor_name
        FROM donations d
        JOIN users u ON u.id = d.donor_id
        ORDER BY d.created_at DESC
        """
    ).fetchall()

    pending_kyc = db.execute(
        """
        SELECT k.id, k.legal_name, k.document_type, k.submitted_at,
               u.username, u.email
        FROM donor_kyc k
        JOIN users u ON u.id = k.user_id
        WHERE k.status = 'pending'
        ORDER BY k.submitted_at ASC
        """
    ).fetchall()

    return render_template(
        "admin.html",
        stats=stats,
        donations=donations,
        pending_kyc=pending_kyc
    )


def food_image(filename):
    safe_name = secure_filename(filename)
    folder = Path(current_app.config["FOOD_UPLOAD_FOLDER"]).resolve()
    file_path = (folder / safe_name).resolve()

    if file_path.parent != folder or not file_path.is_file():
        abort(404)

    return send_file(file_path)


def register_pages(app):
    app.add_url_rule("/", endpoint="home", view_func=home)
    app.add_url_rule("/", endpoint="index", view_func=home)
    app.add_url_rule("/dashboard", endpoint="dashboard", view_func=dashboard)
    app.add_url_rule(
        "/donations",
        endpoint="browse_donations",
        view_func=browse_donations
    )
    app.add_url_rule(
        "/donations/<int:donation_id>",
        endpoint="donation_page",
        view_func=donation_page
    )
    app.add_url_rule(
        "/my-donations",
        endpoint="my_donations_page",
        view_func=my_donations_page
    )
    app.add_url_rule(
        "/my-requests",
        endpoint="my_requests_page",
        view_func=my_requests_page
    )
    app.add_url_rule(
        "/admin",
        endpoint="admin_dashboard",
        view_func=admin_dashboard
    )
    app.add_url_rule("/kyc", endpoint="kyc_page", view_func=kyc_page)
    app.add_url_rule(
        "/uploads/food/<filename>",
        endpoint="food_image",
        view_func=food_image
    )
