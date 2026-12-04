"""Server-rendered pages (HTML views)."""
from pathlib import Path

from flask import abort, current_app, render_template, request, send_file, session
from werkzeug.utils import secure_filename

from database import get_db
from donations import donation_dict
from helpers import expire_stale_donations, login_required

CATEGORIES = [
    "Cooked Meals", "Rice & Grains", "Fruits", "Vegetables",
    "Bakery", "Packaged Food", "Other",
]
PER_PAGE = 9


def home():
    return render_template("index.html")


@login_required
def dashboard():
    db = get_db()
    user_id = session["user_id"]

    summary = {
        "donations": db.execute(
            "SELECT COUNT(*) FROM donations WHERE donor_id = ?", (user_id,)
        ).fetchone()[0],
        "pending_received": db.execute(
            "SELECT COUNT(*) FROM food_requests "
            "WHERE donor_id = ? AND status = 'pending'", (user_id,)
        ).fetchone()[0],
        "my_requests": db.execute(
            "SELECT COUNT(*) FROM food_requests WHERE receiver_id = ?", (user_id,)
        ).fetchone()[0],
    }
    kyc = db.execute(
        "SELECT kyc_status FROM users WHERE id = ?", (user_id,)
    ).fetchone()

    return render_template(
        "dashboard.html",
        user={"name": session.get("username") or "there"},
        summary=summary,
        kyc_status=kyc["kyc_status"] if kyc else "not_submitted",
    )


def browse_donations():
    db = get_db()
    expire_stale_donations(db)

    search = request.args.get("q", "").strip()[:100]
    category = request.args.get("category", "").strip()
    page = max(request.args.get("page", 1, type=int), 1)

    conditions = ["status = 'available'", "consume_by > datetime('now')"]
    values = []

    if category in CATEGORIES:
        conditions.append("food_category = ?")
        values.append(category)
    else:
        category = ""

    if search:
        conditions.append("(food_name LIKE ? OR food_description LIKE ?)")
        values.extend([f"%{search}%", f"%{search}%"])

    where = " AND ".join(conditions)
    total = db.execute(
        f"SELECT COUNT(*) FROM donations WHERE {where}", values
    ).fetchone()[0]
    total_pages = max((total + PER_PAGE - 1) // PER_PAGE, 1)
    page = min(page, total_pages)

    rows = db.execute(
        f"SELECT * FROM donations WHERE {where} "
        "ORDER BY created_at DESC LIMIT ? OFFSET ?",
        values + [PER_PAGE, (page - 1) * PER_PAGE],
    ).fetchall()

    return render_template(
        "donations.html",
        donations=[donation_dict(row) for row in rows],
        categories=CATEGORIES, selected_category=category, search=search,
        page=page, total_pages=total_pages, total=total,
    )


def donation_page(donation_id):
    db = get_db()
    row = db.execute(
        "SELECT * FROM donations WHERE id = ?", (donation_id,)
    ).fetchone()

    if not row:
        abort(404)

    existing_request = None
    user_id = session.get("user_id")
    if user_id:
        existing_request = db.execute(
            "SELECT status FROM food_requests "
            "WHERE donation_id = ? AND receiver_id = ?",
            (donation_id, user_id),
        ).fetchone()

    return render_template(
        "donation_detail.html",
        donation=donation_dict(row),
        existing_request=existing_request,
    )


@login_required
def my_donations_page():
    db = get_db()
    expire_stale_donations(db)

    rows = db.execute(
        "SELECT * FROM donations WHERE donor_id = ? ORDER BY created_at DESC",
        (session["user_id"],),
    ).fetchall()

    pending = {
        r["donation_id"]: r["total"]
        for r in db.execute(
            "SELECT donation_id, COUNT(*) AS total FROM food_requests "
            "WHERE donor_id = ? AND status = 'pending' GROUP BY donation_id",
            (session["user_id"],),
        ).fetchall()
    }

    donations = []
    for row in rows:
        item = donation_dict(row)
        item["pending_requests"] = pending.get(row["id"], 0)
        donations.append(item)

    return render_template("my_donations.html", donations=donations)


@login_required
def my_requests_page():
    rows = get_db().execute(
        """
        SELECT r.id, r.donation_id, r.request_message, r.status,
               r.created_at, d.food_name, d.pickup_place, d.consume_by
        FROM food_requests r
        JOIN donations d ON d.id = r.donation_id
        WHERE r.receiver_id = ?
        ORDER BY r.created_at DESC
        """,
        (session["user_id"],),
    ).fetchall()

    return render_template("my_requests.html", requests=rows)


@login_required
def received_requests_page():
    rows = get_db().execute(
        """
        SELECT r.id, r.status, r.request_message, r.created_at,
               d.id AS donation_id, d.food_name, d.quantity,
               u.username AS receiver_name, u.email AS receiver_email
        FROM food_requests r
        JOIN donations d ON d.id = r.donation_id
        JOIN users u ON u.id = r.receiver_id
        WHERE r.donor_id = ?
        ORDER BY CASE r.status WHEN 'pending' THEN 0 WHEN 'accepted' THEN 1
                 ELSE 2 END, r.created_at DESC
        """,
        (session["user_id"],),
    ).fetchall()

    return render_template("received_requests.html", requests=rows)


@login_required
def notifications_page():
    db = get_db()
    rows = db.execute(
        "SELECT id, title, message, is_read, created_at FROM notifications "
        "WHERE user_id = ? ORDER BY id DESC LIMIT 50",
        (session["user_id"],),
    ).fetchall()

    db.execute(
        "UPDATE notifications SET is_read = 1 WHERE user_id = ? AND is_read = 0",
        (session["user_id"],),
    )
    return render_template("notifications.html", notifications=rows)


@login_required
def kyc_page():
    db = get_db()
    user = db.execute(
        "SELECT kyc_status FROM users WHERE id = ?", (session["user_id"],)
    ).fetchone()
    record = db.execute(
        """
        SELECT legal_name, document_type, address, status,
               admin_notes, submitted_at
        FROM donor_kyc WHERE user_id = ?
        """,
        (session["user_id"],),
    ).fetchone()

    return render_template(
        "kyc.html",
        user_kyc_status=user["kyc_status"] if user else "not_submitted",
        record=record,
    )


def food_image(filename):
    safe_name = secure_filename(filename)
    folder = Path(current_app.config["FOOD_UPLOAD_FOLDER"]).resolve()
    file_path = (folder / safe_name).resolve()

    if file_path.parent != folder or not file_path.is_file():
        abort(404)

    return send_file(file_path)


def register_pages(app):
    rules = [
        ("/", "home", home),
        ("/dashboard", "dashboard", dashboard),
        ("/donations", "browse_donations", browse_donations),
        ("/donations/<int:donation_id>", "donation_page", donation_page),
        ("/my-donations", "my_donations_page", my_donations_page),
        ("/my-requests", "my_requests_page", my_requests_page),
        ("/received-requests", "received_requests_page", received_requests_page),
        ("/notifications", "notifications_page", notifications_page),
        ("/kyc", "kyc_page", kyc_page),
        ("/uploads/food/<filename>", "food_image", food_image),
    ]
    for rule, endpoint, view in rules:
        app.add_url_rule(rule, endpoint=endpoint, view_func=view)
    app.add_url_rule("/", endpoint="index", view_func=home)
