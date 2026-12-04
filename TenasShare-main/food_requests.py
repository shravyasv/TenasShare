"""Food request workflow:
request -> accept/decline -> collected/cancelled.

Supports both JSON API responses and HTML form submissions.
HTML forms must include response_format=html.
"""

import sqlite3
from datetime import datetime, timezone

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    request,
    url_for,
)

from database import get_db
from helpers import current_user_id, login_required, notify


requests_bp = Blueprint(
    "food_requests",
    __name__,
    url_prefix="/api/requests",
)


# ---------------------------------------------------------
# Response helpers
# ---------------------------------------------------------

def wants_html_response():
    return request.form.get("response_format") == "html"


def respond(
    message,
    status=200,
    ok=False,
    redirect_to=None,
    payload=None,
):
    if wants_html_response():
        flash(message, "success" if ok else "error")
        return redirect(
            redirect_to or url_for("browse_donations")
        )

    body = {
        "success": ok,
        "message": message,
    }

    if payload:
        body.update(payload)

    return jsonify(body), status


def donation_is_expired(consume_by):
    if not consume_by:
        return False

    try:
        expires = datetime.strptime(
            str(consume_by).split(".")[0],
            "%Y-%m-%d %H:%M:%S",
        ).replace(tzinfo=timezone.utc)

    except ValueError:
        return False

    return datetime.now(timezone.utc) > expires


def request_data(row):
    return {
        "id": row["id"],
        "donation_id": row["donation_id"],
        "receiver_id": row["receiver_id"],
        "donor_id": row["donor_id"],
        "request_message": row["request_message"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "delivery_mode": row["delivery_mode"],
        "delivery_address": row["delivery_address"],
    }


def receiver_allowed(db, user_id):
    user = db.execute(
        """
        SELECT account_status, email_verified
        FROM users
        WHERE id = ?
        """,
        (user_id,),
    ).fetchone()

    return bool(
        user
        and user["account_status"] == "active"
        and user["email_verified"]
    )


# ---------------------------------------------------------
# Create food request
# ---------------------------------------------------------

@requests_bp.route("", methods=["POST"])
@login_required
def create_request():
    receiver_id = current_user_id()

    data = request.get_json(silent=True) or request.form

    message = (
        data.get("request_message") or ""
    ).strip()[:500]

    delivery_mode = (
        data.get("delivery_mode") or "receiver"
    ).strip()

    delivery_address = (
        data.get("delivery_address") or ""
    ).strip()[:500]

    if delivery_mode not in ("donor", "receiver"):
        return respond(
            "Choose a valid delivery method.",
            400,
        )

    if delivery_mode == "donor" and not delivery_address:
        return respond(
            "Enter the delivery address.",
            400,
        )

    if delivery_mode == "receiver":
        delivery_address = None

    try:
        donation_id = int(data.get("donation_id"))
    except (TypeError, ValueError):
        return respond(
            "A valid donation ID is required.",
            400,
        )

    detail_page = url_for(
        "donation_page",
        donation_id=donation_id,
    )

    db = get_db()

    if not receiver_allowed(db, receiver_id):
        return respond(
            "Your account cannot request food.",
            403,
            redirect_to=detail_page,
        )

    request_id = None
    donation_name = None
    donor_id = None

    try:
        db.execute("BEGIN IMMEDIATE")

        # Check donation availability inside the transaction.
        donation = db.execute(
            """
            SELECT id, donor_id, food_name, status, consume_by
            FROM donations
            WHERE id = ?
            """,
            (donation_id,),
        ).fetchone()

        if not donation:
            db.rollback()
            return respond(
                "Donation not found.",
                404,
                redirect_to=url_for("browse_donations"),
            )

        if donation["donor_id"] == receiver_id:
            db.rollback()
            return respond(
                "You cannot request your own donation.",
                403,
                redirect_to=detail_page,
            )

        if (
            donation["status"] != "available"
            or donation_is_expired(donation["consume_by"])
        ):
            db.rollback()
            return respond(
                "This donation is no longer available.",
                409,
                redirect_to=detail_page,
            )

        previous = db.execute(
            """
            SELECT id, status
            FROM food_requests
            WHERE donation_id = ?
              AND receiver_id = ?
            """,
            (donation_id, receiver_id),
        ).fetchone()

        if previous and previous["status"] != "cancelled":
            db.rollback()
            return respond(
                "You have already requested this donation.",
                409,
                redirect_to=detail_page,
            )

        if previous:
            # Reopen the cancelled request.
            # The database permits only one request per receiver
            # for each donation.
            request_id = previous["id"]

            db.execute(
                """
                UPDATE food_requests
                SET status = 'pending',
                    request_message = ?,
                    delivery_mode = ?,
                    delivery_address = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                  AND status = 'cancelled'
                """,
                (
                    message,
                    delivery_mode,
                    delivery_address,
                    request_id,
                ),
            )

        else:
            cursor = db.execute(
                """
                INSERT INTO food_requests (
                    donation_id,
                    receiver_id,
                    donor_id,
                    request_message,
                    delivery_mode,
                    delivery_address
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    donation_id,
                    receiver_id,
                    donation["donor_id"],
                    message,
                    delivery_mode,
                    delivery_address,
                ),
            )

            request_id = cursor.lastrowid

        donor_id = donation["donor_id"]
        donation_name = donation["food_name"]

        notify(
            db,
            donor_id,
            "New food request",
            f"Someone requested your donation “{donation_name}”.",
            "request",
            request_id,
        )

        db.commit()

    except sqlite3.Error:
        if db.in_transaction:
            db.rollback()

        current_app.logger.exception(
            "Request creation failed"
        )

        return respond(
            "Unable to submit request.",
            500,
            redirect_to=detail_page,
        )

    created = db.execute(
        """
        SELECT *
        FROM food_requests
        WHERE id = ?
        """,
        (request_id,),
    ).fetchone()

    if wants_html_response():
        flash(
            "Food request submitted successfully.",
            "success",
        )

        return redirect(
            url_for("my_requests_page")
        )

    return jsonify({
        "success": True,
        "message": "Food request submitted successfully.",
        "food_request": request_data(created),
    }), 201


# ---------------------------------------------------------
# Read requests
# ---------------------------------------------------------

@requests_bp.route("/my", methods=["GET"])
@login_required
def my_requests():
    rows = get_db().execute(
        """
        SELECT *
        FROM food_requests
        WHERE receiver_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (current_user_id(),),
    ).fetchall()

    return jsonify({
        "success": True,
        "requests": [
            request_data(row) for row in rows
        ],
    })


@requests_bp.route("/received", methods=["GET"])
@login_required
def received_requests():
    rows = get_db().execute(
        """
        SELECT *
        FROM food_requests
        WHERE donor_id = ?
        ORDER BY created_at DESC, id DESC
        """,
        (current_user_id(),),
    ).fetchall()

    return jsonify({
        "success": True,
        "requests": [
            request_data(row) for row in rows
        ],
    })


@requests_bp.route("/<int:request_id>", methods=["GET"])
@login_required
def get_request(request_id):
    user_id = current_user_id()

    row = get_db().execute(
        """
        SELECT *
        FROM food_requests
        WHERE id = ?
          AND (receiver_id = ? OR donor_id = ?)
        """,
        (request_id, user_id, user_id),
    ).fetchone()

    if not row:
        return respond(
            "Request not found.",
            404,
        )

    return jsonify({
        "success": True,
        "food_request": request_data(row),
    })


# ---------------------------------------------------------
# Request actions
# ---------------------------------------------------------

RECEIVED_PAGE = "received_requests_page"


# ---------------------------------------------------------
# Accept request
# ---------------------------------------------------------

@requests_bp.route(
    "/<int:request_id>/accept",
    methods=["POST"],
)
@login_required
def accept_request(request_id):
    donor_id = current_user_id()
    db = get_db()

    target = url_for(RECEIVED_PAGE)

    try:
        db.execute("BEGIN IMMEDIATE")

        food_request = db.execute(
            """
            SELECT *
            FROM food_requests
            WHERE id = ?
              AND donor_id = ?
            """,
            (request_id, donor_id),
        ).fetchone()

        if not food_request:
            db.rollback()
            return respond(
                "Request not found.",
                404,
                redirect_to=target,
            )

        if food_request["status"] != "pending":
            db.rollback()
            return respond(
                "This request is no longer pending.",
                409,
                redirect_to=target,
            )

        donation = db.execute(
            """
            SELECT id, food_name, status, consume_by
            FROM donations
            WHERE id = ?
              AND donor_id = ?
            """,
            (
                food_request["donation_id"],
                donor_id,
            ),
        ).fetchone()

        if not donation:
            db.rollback()
            return respond(
                "Donation not found.",
                404,
                redirect_to=target,
            )

        if (
            donation["status"] != "available"
            or donation_is_expired(donation["consume_by"])
        ):
            db.rollback()
            return respond(
                "This donation is no longer available.",
                409,
                redirect_to=target,
            )

        # Reserve only if the donation is still available.
        cursor = db.execute(
            """
            UPDATE donations
            SET status = 'reserved',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND donor_id = ?
              AND status = 'available'
            """,
            (
                donation["id"],
                donor_id,
            ),
        )

        if cursor.rowcount != 1:
            db.rollback()
            return respond(
                "This donation has already been reserved.",
                409,
                redirect_to=target,
            )

        cursor = db.execute(
            """
            UPDATE food_requests
            SET status = 'accepted',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND donor_id = ?
              AND status = 'pending'
            """,
            (request_id, donor_id),
        )

        if cursor.rowcount != 1:
            db.rollback()
            return respond(
                "This request is no longer pending.",
                409,
                redirect_to=target,
            )

        # Decline other pending requests for this donation.
        others = db.execute(
            """
            SELECT id, receiver_id
            FROM food_requests
            WHERE donation_id = ?
              AND id != ?
              AND status = 'pending'
            """,
            (
                donation["id"],
                request_id,
            ),
        ).fetchall()

        db.execute(
            """
            UPDATE food_requests
            SET status = 'declined',
                updated_at = CURRENT_TIMESTAMP
            WHERE donation_id = ?
              AND id != ?
              AND status = 'pending'
            """,
            (
                donation["id"],
                request_id,
            ),
        )

        notify(
            db,
            food_request["receiver_id"],
            "Request accepted",
            (
                f"Your request for “{donation['food_name']}” "
                "was accepted. Check the pickup details."
            ),
            "request",
            request_id,
        )

        for other in others:
            notify(
                db,
                other["receiver_id"],
                "Request declined",
                (
                    f"“{donation['food_name']}” "
                    "was given to someone else."
                ),
                "request",
                other["id"],
            )

        db.commit()

    except sqlite3.Error:
        if db.in_transaction:
            db.rollback()

        current_app.logger.exception(
            "Accept request failed"
        )

        return respond(
            "Unable to accept request.",
            500,
            redirect_to=target,
        )

    return respond(
        "Request accepted. Donation reserved successfully.",
        200,
        ok=True,
        redirect_to=target,
    )


# ---------------------------------------------------------
# Decline request
# ---------------------------------------------------------

@requests_bp.route(
    "/<int:request_id>/decline",
    methods=["POST"],
)
@login_required
def decline_request(request_id):
    donor_id = current_user_id()
    db = get_db()

    target = url_for(RECEIVED_PAGE)

    try:
        db.execute("BEGIN IMMEDIATE")

        row = db.execute(
            """
            SELECT
                fr.receiver_id,
                d.food_name
            FROM food_requests fr
            JOIN donations d ON d.id = fr.donation_id
            WHERE fr.id = ?
              AND fr.donor_id = ?
              AND fr.status = 'pending'
            """,
            (request_id, donor_id),
        ).fetchone()

        if not row:
            db.rollback()
            return respond(
                "Request not found or no longer pending.",
                404,
                redirect_to=target,
            )

        cursor = db.execute(
            """
            UPDATE food_requests
            SET status = 'declined',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND donor_id = ?
              AND status = 'pending'
            """,
            (request_id, donor_id),
        )
        if cursor.rowcount != 1:
            db.rollback()
            return respond(
                "This request is no longer pending.",
                409,
                redirect_to=target,
            )

        notify(
            db,
            row["receiver_id"],
            "Request declined",
            (
                f"Your request for “{row['food_name']}” "
                "was declined."
            ),
            "request",
            request_id,
        )

        db.commit()

    except sqlite3.Error:
        if db.in_transaction:
            db.rollback()

        current_app.logger.exception(
            "Decline request failed"
        )

        return respond(
            "Unable to decline request.",
            500,
            redirect_to=target,
        )

    return respond(
        "Request declined.",
        200,
        ok=True,
        redirect_to=target,
    )


# ---------------------------------------------------------
# Cancel request
# ---------------------------------------------------------

@requests_bp.route(
    "/<int:request_id>/cancel",
    methods=["POST"],
)
@login_required
def cancel_request(request_id):
    receiver_id = current_user_id()
    db = get_db()

    target = url_for("my_requests_page")

    try:
        db.execute("BEGIN IMMEDIATE")

        row = db.execute(
            """
            SELECT
                fr.id,
                fr.status,
                fr.donation_id,
                fr.donor_id,
                d.food_name
            FROM food_requests fr
            JOIN donations d ON d.id = fr.donation_id
            WHERE fr.id = ?
              AND fr.receiver_id = ?
              AND fr.status IN ('pending', 'accepted')
            """,
            (request_id, receiver_id),
        ).fetchone()

        if not row:
            db.rollback()
            return respond(
                "Request not found or cannot be cancelled.",
                404,
                redirect_to=target,
            )

        cursor = db.execute(
            """
            UPDATE food_requests
            SET status = 'cancelled',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND receiver_id = ?
              AND status IN ('pending', 'accepted')
            """,
            (request_id, receiver_id),
        )

        if cursor.rowcount != 1:
            db.rollback()
            return respond(
                "This request cannot be cancelled.",
                409,
                redirect_to=target,
            )

        if row["status"] == "accepted":
            # Release the donation only if it is still reserved.
            db.execute(
                """
                UPDATE donations
                SET status = 'available',
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                  AND status = 'reserved'
                """,
                (row["donation_id"],),
            )

        notify(
            db,
            row["donor_id"],
            "Request cancelled",
            (
                f"A receiver cancelled their request for "
                f"“{row['food_name']}”."
            ),
            "request",
            request_id,
        )

        db.commit()

    except sqlite3.Error:
        if db.in_transaction:
            db.rollback()

        current_app.logger.exception(
            "Cancel request failed"
        )

        return respond(
            "Unable to cancel request.",
            500,
            redirect_to=target,
        )

    return respond(
        "Request cancelled successfully.",
        200,
        ok=True,
        redirect_to=target,
    )


# ---------------------------------------------------------
# Complete request / mark as collected
# ---------------------------------------------------------

@requests_bp.route(
    "/<int:request_id>/complete",
    methods=["POST"],
)
@login_required
def complete_request(request_id):
    """Donor confirms the food was handed over."""

    donor_id = current_user_id()
    db = get_db()

    target = url_for(RECEIVED_PAGE)

    try:
        db.execute("BEGIN IMMEDIATE")

        row = db.execute(
            """
            SELECT
                fr.receiver_id,
                fr.donation_id,
                d.food_name
            FROM food_requests fr
            JOIN donations d ON d.id = fr.donation_id
            WHERE fr.id = ?
              AND fr.donor_id = ?
              AND fr.status = 'accepted'
            """,
            (request_id, donor_id),
        ).fetchone()

        if not row:
            db.rollback()
            return respond(
                "Accepted request not found.",
                404,
                redirect_to=target,
            )

        cursor = db.execute(
            """
            UPDATE food_requests
            SET status = 'completed',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND donor_id = ?
              AND status = 'accepted'
            """,
            (request_id, donor_id),
        )

        if cursor.rowcount != 1:
            db.rollback()
            return respond(
                "This request is no longer accepted.",
                409,
                redirect_to=target,
            )

        cursor = db.execute(
            """
            UPDATE donations
            SET status = 'collected',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
              AND donor_id = ?
              AND status = 'reserved'
            """,
            (
                row["donation_id"],
                donor_id,
            ),
        )

        if cursor.rowcount != 1:
            db.rollback()
            return respond(
                "The donation is no longer reserved.",
                409,
                redirect_to=target,
            )

        notify(
            db,
            row["receiver_id"],
            "Pickup confirmed",
            (
                f"“{row['food_name']}” was marked "
                "as collected. Thank you!"
            ),
            "request",
            request_id,
        )

        db.commit()

    except sqlite3.Error:
        if db.in_transaction:
            db.rollback()

        current_app.logger.exception(
            "Complete request failed"
        )

        return respond(
            "Unable to update request.",
            500,
            redirect_to=target,
        )

    return respond(
        "Marked as collected. Thank you for sharing!",
        200,
        ok=True,
        redirect_to=target,
    )