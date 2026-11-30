import sqlite3

from flask import Blueprint, jsonify, request, session
from database import get_db


requests_bp = Blueprint("food_requests", __name__, url_prefix="/api/requests")


def error(message, status=400):
    return jsonify({"success": False, "message": message}), status


def current_user_id():
    return session.get("user_id")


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
        return error("Login required.", 401)

    data = request.get_json(silent=True) or request.form

    donation_id = data.get("donation_id")
    message = data.get("request_message", "").strip()

    if not donation_id:
        return error("Donation ID is required.")

    try:
        donation_id = int(donation_id)
    except (TypeError, ValueError):
        return error("Invalid donation ID.")

    db = get_db()

    donation = db.execute(
        """
        SELECT id, donor_id, status
        FROM donations
        WHERE id = ?
        """,
        (donation_id,)
    ).fetchone()

    if not donation:
        return error("Donation not found.", 404)

    if donation["donor_id"] == receiver_id:
        return error("You cannot request your own donation.", 403)

    if donation["status"] != "available":
        return error("This donation is no longer available.", 409)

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

        return jsonify({
            "success": True,
            "message": "Food request submitted successfully.",
            "food_request": request_data(created)
        }), 201

    except sqlite3.IntegrityError:
        db.rollback()
        return error("You have already requested this donation.", 409)

    except sqlite3.Error:
        db.rollback()
        return error("Unable to submit request.", 500)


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
            SELECT id, status
            FROM donations
            WHERE id = ? AND donor_id = ?
            """,
            (food_request["donation_id"], donor_id)
        ).fetchone()

        if not donation:
            db.rollback()
            return error("Donation not found.", 404)

        if donation["status"] != "available":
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