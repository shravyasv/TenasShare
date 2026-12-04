import sqlite3
from datetime import datetime, timezone

from flask import Blueprint, flash, jsonify, redirect, request, session, url_for
from database import get_db


requests_bp = Blueprint("requests", __name__, url_prefix="/api/requests")


def error(message, status=400):
    return jsonify({"success": False, "message": message}), status


def current_user_id():
    return session.get("user_id")


def wants_html_response():
    return request.form.get("response_format") == "html"


def donation_is_expired(consume_by):
    if not consume_by:
        return False

    try:
        expires = datetime.strptime(
            str(consume_by).split(".")[0],
            "%Y-%m-%d %H:%M:%S"
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return False

    return datetime.now(timezone.utc) > expires


def respond(message, status, ok=False, redirect_to=None):
    if wants_html_response():
        flash(message, "success" if ok else "error")
        return redirect(redirect_to or url_for("browse_donations"))

    body = {"success": ok, "message": message}
    return jsonify(body), status


def request_data(row):
    return {
        "id": row["id"],
        "donation_id": row["donation_id"],
        "receiver_id": row["receiver_id"],
        "donor_id": row["donor_id"],
        "request_message": row["request_message"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"]
    }


@requests_bp.route("", methods=["POST"])
def create_request():
    receiver_id = current_user_id()

    if not receiver_id:
        if wants_html_response():
            flash("Please log in to request food.", "warning")
            return redirect(url_for("auth.login"))
        return error("Login required.", 401)

    data = request.get_json(silent=True) or request.form

    donation_id = data.get("donation_id")
    message = (data.get("request_message") or "").strip()

    def fail(text, status, target=None):
        return respond(text, status, ok=False, redirect_to=target)

    if not donation_id:
        return fail("Donation ID is required.", 400)

    try:
        donation_id = int(donation_id)
    except (TypeError, ValueError):
        return fail("Invalid donation ID.", 400)

    detail_page = url_for("donation_page", donation_id=donation_id)
    db = get_db()

    donation = db.execute(
        """
        SELECT id, donor_id, status, consume_by
        FROM donations
        WHERE id = ?
        """,
        (donation_id,)
    ).fetchone()

    if not donation:
        return fail("Donation not found.", 404, url_for("browse_donations"))

    if donation["donor_id"] == receiver_id:
        return fail(
            "You cannot request your own donation.",
            403,
            detail_page
        )

    if donation["status"] != "available" or donation_is_expired(donation["consume_by"]):
        return fail(
            "This donation is no longer available.",
            409,
            detail_page
        )

    try:
        cursor = db.execute(
            """
            INSERT INTO food_requests (
                donation_id, receiver_id, donor_id, request_message
            )
            VALUES (?, ?, ?, ?)
            """,
            (donation_id, receiver_id, donation["donor_id"], message)
        )

        db.commit()

        created = db.execute(
            "SELECT * FROM food_requests WHERE id = ?",
            (cursor.lastrowid,)
        ).fetchone()

        if wants_html_response():
            flash("Food request submitted successfully.", "success")
            return redirect(url_for("my_requests_page"))

        return jsonify({
            "success": True,
            "message": "Food request submitted successfully.",
            "food_request": request_data(created)
        }), 201

    except sqlite3.IntegrityError:
        db.rollback()
        return fail(
            "You have already requested this donation.",
            409,
            detail_page
        )

    except sqlite3.Error:
        db.rollback()
        return fail("Unable to submit request.", 500, detail_page)


@requests_bp.route("/my", methods=["GET"])
def my_requests():
    receiver_id = current_user_id()

    if not receiver_id:
        return error("Login required.", 401)

    db = get_db()

    rows = db.execute(
        """
        SELECT *
        FROM food_requests
        WHERE receiver_id = ?
        ORDER BY created_at DESC
        """,
        (receiver_id,)
    ).fetchall()

    return jsonify({
        "success": True,
        "requests": [request_data(row) for row in rows]
    })


@requests_bp.route("/received", methods=["GET"])
def received_requests():
    donor_id = current_user_id()

    if not donor_id:
        return error("Login required.", 401)

    db = get_db()

    rows = db.execute(
        """
        SELECT *
        FROM food_requests
        WHERE donor_id = ?
        ORDER BY created_at DESC
        """,
        (donor_id,)
    ).fetchall()

    return jsonify({
        "success": True,
        "requests": [request_data(row) for row in rows]
    })


@requests_bp.route("/<int:request_id>", methods=["GET"])
def get_request(request_id):
    user_id = current_user_id()

    if not user_id:
        return error("Login required.", 401)

    db = get_db()

    row = db.execute(
        """
        SELECT *
        FROM food_requests
        WHERE id = ?
        AND (receiver_id = ? OR donor_id = ?)
        """,
        (request_id, user_id, user_id)
    ).fetchone()

    if not row:
        return error("Request not found.", 404)

    return jsonify({
        "success": True,
        "food_request": request_data(row)
    })


@requests_bp.route("/<int:request_id>/accept", methods=["POST"])
def accept_request(request_id):
    donor_id = current_user_id()

    if not donor_id:
        return error("Login required.", 401)

    db = get_db()

    try:
        db.execute("BEGIN IMMEDIATE")

        food_request = db.execute(
            """
            SELECT *
            FROM food_requests
            WHERE id = ? AND donor_id = ?
            """,
            (request_id, donor_id)
        ).fetchone()

        if not food_request:
            db.rollback()
            return error("Request not found.", 404)

        if food_request["status"] != "pending":
            db.rollback()
            return error("This request is no longer pending.", 409)

        donation = db.execute(
            """
            SELECT id, status, consume_by
            FROM donations
            WHERE id = ? AND donor_id = ?
            """,
            (food_request["donation_id"], donor_id)
        ).fetchone()

        if not donation:
            db.rollback()
            return error("Donation not found.", 404)

        if donation["status"] != "available" or donation_is_expired(donation["consume_by"]):
            db.rollback()
            return error("This donation is no longer available.", 409)

        db.execute(
            """
            UPDATE donations
            SET status = 'reserved',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND status = 'available'
            """,
            (donation["id"],)
        )

        db.execute(
            """
            UPDATE food_requests
            SET status = 'accepted',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (request_id,)
        )

        db.execute(
            """
            UPDATE food_requests
            SET status = 'declined',
                updated_at = CURRENT_TIMESTAMP
            WHERE donation_id = ?
            AND id != ?
            AND status = 'pending'
            """,
            (donation["id"], request_id)
        )

        db.commit()

        return jsonify({
            "success": True,
            "message": "Request accepted. Donation reserved successfully."
        })

    except sqlite3.Error:
        db.rollback()
        return error("Unable to accept request.", 500)


@requests_bp.route("/<int:request_id>/decline", methods=["POST"])
def decline_request(request_id):
    donor_id = current_user_id()

    if not donor_id:
        return error("Login required.", 401)

    db = get_db()

    cursor = db.execute(
        """
        UPDATE food_requests
        SET status = 'declined',
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        AND donor_id = ?
        AND status = 'pending'
        """,
        (request_id, donor_id)
    )

    db.commit()

    if cursor.rowcount == 0:
        return error("Request not found or no longer pending.", 404)

    return jsonify({
        "success": True,
        "message": "Request declined."
    })


@requests_bp.route("/<int:request_id>/cancel", methods=["POST"])
def cancel_request(request_id):
    receiver_id = current_user_id()

    if not receiver_id:
        return error("Login required.", 401)

    db = get_db()

    cursor = db.execute(
        """
        UPDATE food_requests
        SET status = 'cancelled',
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        AND receiver_id = ?
        AND status = 'pending'
        """,
        (request_id, receiver_id)
    )

    db.commit()

    if cursor.rowcount == 0:
        return error("Request not found or cannot be cancelled.", 404)

    return jsonify({
        "success": True,
        "message": "Request cancelled successfully."
    })