import json
import uuid
from pathlib import Path
from datetime import datetime, timezone

from flask import Blueprint, current_app, jsonify, request, session
from werkzeug.utils import secure_filename

from database import get_db


donations_bp = Blueprint("donations", __name__, url_prefix="/api/donations")

ALLOWED_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
MAX_IMAGES = 5
MAX_IMAGE_SIZE = 5 * 1024 * 1024
AGREEMENT_VERSION = "1.0"


def current_user_id():
    return session.get("user_id")


def error(message, status=400):
    return jsonify({"success": False, "message": message}), status


def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS
    )


def valid_image(file):
    header = file.read(12)
    file.seek(0)

    if header.startswith(b"\xff\xd8\xff"):
        return "jpg"

    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"

    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "webp"

    return None


def parse_datetime(value):
    if not value:
        return None

    try:
        value = value.strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(value)

        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)

        return parsed.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, AttributeError):
        return None


def donation_dict(row):
    db = get_db()

    images = db.execute(
        """
        SELECT id, image_path, is_primary
        FROM donation_images
        WHERE donation_id = ?
        ORDER BY is_primary DESC, id ASC
        """,
        (row["id"],)
    ).fetchall()

    return {
        "id": row["id"],
        "donor_id": row["donor_id"],
        "food_name": row["food_name"],
        "food_category": row["food_category"],
        "food_description": row["food_description"],
        "quantity": row["quantity"],
        "preparation_time": row["preparation_time"],
        "consume_by": row["consume_by"],
        "storage_instructions": row["storage_instructions"],
        "allergens": row["allergens"],
        "pickup_place": row["pickup_place"],
        "pickup_latitude": row["pickup_latitude"],
        "pickup_longitude": row["pickup_longitude"],
        "status": row["status"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "images": [
            {
                "id": image["id"],
                "image": "/" + image["image_path"].replace("\\", "/"),
                "is_primary": bool(image["is_primary"])
            }
            for image in images
        ]
    }


def save_images(files, donation_id, db):
    folder = Path(current_app.config["FOOD_UPLOAD_FOLDER"])
    folder.mkdir(parents=True, exist_ok=True)

    saved_paths = []

    if len(files) > MAX_IMAGES:
        raise ValueError(f"Maximum {MAX_IMAGES} images are allowed.")

    for index, file in enumerate(files):
        if not file or not file.filename:
            continue

        if not allowed_file(file.filename):
            raise ValueError("Only JPG, PNG and WEBP images are allowed.")

        file.seek(0, 2)
        file_size = file.tell()
        file.seek(0)

        if file_size > MAX_IMAGE_SIZE:
            raise ValueError("Each image must be smaller than 5 MB.")

        image_type = valid_image(file)

        if not image_type:
            raise ValueError("An uploaded file is not a valid image.")

        filename = f"{uuid.uuid4().hex}.{image_type}"
        destination = folder / filename
        file.save(destination)

        relative_path = f"uploads/food/{filename}"
        saved_paths.append(str(destination))

        db.execute(
            """
            INSERT INTO donation_images
                (donation_id, image_path, is_primary)
            VALUES (?, ?, ?)
            """,
            (donation_id, relative_path, 1 if index == 0 else 0)
        )

    return saved_paths


def audit(db, user_id, action, entity_id, details=None):
    db.execute(
        """
        INSERT INTO audit_logs
            (actor_id, action, entity_type, entity_id, details)
        VALUES (?, ?, 'donation', ?, ?)
        """,
        (
            user_id,
            action,
            entity_id,
            json.dumps(details) if details else None
        )
    )


def donor_allowed(db, user_id):
    user = db.execute(
        """
        SELECT account_status, kyc_status
        FROM users
        WHERE id = ?
        """,
        (user_id,)
    ).fetchone()

    if not user:
        return False, "Account not found."

    if user["account_status"] != "active":
        return False, "Your account is not active."

    if user["kyc_status"] != "approved":
        return False, "Donor KYC approval is required."

    kyc = db.execute(
        """
        SELECT status
        FROM donor_kyc
        WHERE user_id = ?
        """,
        (user_id,)
    ).fetchone()

    if not kyc or kyc["status"] != "approved":
        return False, "Your donor verification has not been approved."

    return True, None


@donations_bp.route("", methods=["POST"])
def create_donation():
    user_id = current_user_id()

    if not user_id:
        return error("Login required.", 401)

    db = get_db()

    allowed, message = donor_allowed(db, user_id)

    if not allowed:
        return error(message, 403)

    data = request.form

    food_name = data.get("food_name", "").strip()
    food_category = data.get("food_category", "").strip()
    quantity = data.get("quantity", "").strip()
    consume_by = parse_datetime(data.get("consume_by"))
    pickup_place = data.get("pickup_place", "").strip()

    if not all([food_name, food_category, quantity, consume_by, pickup_place]):
        return error(
            "Food name, category, quantity, consume-by time and pickup place are required."
        )

    consume_datetime = datetime.strptime(
        consume_by, "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=timezone.utc)

    if consume_datetime <= datetime.now(timezone.utc):
        return error("Consume-by time must be in the future.")

    agreement = data.get("donor_agreement") == "1"

    if not agreement:
        return error("You must accept the food safety agreement.")

    images = request.files.getlist("images")

    if len(images) > MAX_IMAGES:
        return error(f"Maximum {MAX_IMAGES} images are allowed.")

    saved_paths = []

    try:
        db.execute("BEGIN")

        db.execute(
            """
            INSERT INTO food_safety_agreements
                (user_id, agreement_type, agreement_version,
                 accepted, ip_address)
            VALUES (?, 'donor', ?, 1, ?)
            """,
            (
                user_id,
                AGREEMENT_VERSION,
                request.remote_addr
            )
        )

        cursor = db.execute(
            """
            INSERT INTO donations (
                donor_id, food_name, food_category, food_description,
                quantity, preparation_time, consume_by,
                storage_instructions, allergens, pickup_place,
                pickup_latitude, pickup_longitude, status
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'available')
            """,
            (
                user_id,
                food_name,
                food_category,
                data.get("food_description", "").strip(),
                quantity,
                data.get("preparation_time", "").strip(),
                consume_by,
                data.get("storage_instructions", "").strip(),
                data.get("allergens", "").strip(),
                pickup_place,
                data.get("pickup_latitude") or None,
                data.get("pickup_longitude") or None
            )
        )

        donation_id = cursor.lastrowid

        saved_paths = save_images(images, donation_id, db)

        audit(
            db,
            user_id,
            "donation_created",
            donation_id,
            {"food_name": food_name}
        )

        db.commit()

        donation = db.execute(
            "SELECT * FROM donations WHERE id = ?",
            (donation_id,)
        ).fetchone()

        return jsonify({
            "success": True,
            "message": "Donation created successfully.",
            "donation": donation_dict(donation)
        }), 201

    except (ValueError, Exception) as exc:
        db.rollback()

        for path in saved_paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass

        current_app.logger.exception("Donation creation failed")
        return error(str(exc) if isinstance(exc, ValueError) else "Unable to create donation.", 400)


@donations_bp.route("", methods=["GET"])
def list_donations():
    db = get_db()

    status = request.args.get("status", "available")
    category = request.args.get("category", "").strip()
    search = request.args.get("q", "").strip()

    page = request.args.get("page", 1, type=int)
    per_page = request.args.get("per_page", 12, type=int)

    page = max(page, 1)
    per_page = min(max(per_page, 1), 50)

    conditions = []
    values = []

    if status:
        conditions.append("d.status = ?")
        values.append(status)

    if category:
        conditions.append("d.food_category = ?")
        values.append(category)

    if search:
        conditions.append("(d.food_name LIKE ? OR d.food_description LIKE ?)")
        values.extend([f"%{search}%", f"%{search}%"])

    where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""

    total = db.execute(
        f"SELECT COUNT(*) FROM donations d {where_clause}",
        values
    ).fetchone()[0]

    rows = db.execute(
        f"""
        SELECT d.*
        FROM donations d
        {where_clause}
        ORDER BY d.created_at DESC
        LIMIT ? OFFSET ?
        """,
        values + [per_page, (page - 1) * per_page]
    ).fetchall()

    return jsonify({
        "success": True,
        "donations": [donation_dict(row) for row in rows],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": (total + per_page - 1) // per_page
        }
    })


@donations_bp.route("/<int:donation_id>", methods=["GET"])
def get_donation(donation_id):
    db = get_db()

    row = db.execute(
        "SELECT * FROM donations WHERE id = ?",
        (donation_id,)
    ).fetchone()

    if not row:
        return error("Donation not found.", 404)

    return jsonify({
        "success": True,
        "donation": donation_dict(row)
    })


@donations_bp.route("/my", methods=["GET"])
def my_donations():
    user_id = current_user_id()

    if not user_id:
        return error("Login required.", 401)

    db = get_db()

    rows = db.execute(
        """
        SELECT *
        FROM donations
        WHERE donor_id = ?
        ORDER BY created_at DESC
        """,
        (user_id,)
    ).fetchall()

    return jsonify({
        "success": True,
        "donations": [donation_dict(row) for row in rows]
    })


@donations_bp.route("/<int:donation_id>", methods=["PUT"])
def update_donation(donation_id):
    user_id = current_user_id()

    if not user_id:
        return error("Login required.", 401)

    db = get_db()

    donation = db.execute(
        """
        SELECT *
        FROM donations
        WHERE id = ? AND donor_id = ?
        """,
        (donation_id, user_id)
    ).fetchone()

    if not donation:
        return error("Donation not found or access denied.", 404)

    if donation["status"] != "available":
        return error("Only available donations can be edited.", 409)

    data = request.get_json(silent=True) or request.form

    allowed_fields = {
        "food_name",
        "food_category",
        "food_description",
        "quantity",
        "preparation_time",
        "consume_by",
        "storage_instructions",
        "allergens",
        "pickup_place",
        "pickup_latitude",
        "pickup_longitude"
    }

    updates = {}

    for field in allowed_fields:
        if field in data:
            value = data.get(field)

            if field == "consume_by":
                value = parse_datetime(value)

                if not value:
                    return error("Invalid consume-by date/time.")

                if datetime.strptime(
                    value, "%Y-%m-%d %H:%M:%S"
                ).replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
                    return error("Consume-by time must be in the future.")

            elif isinstance(value, str):
                value = value.strip()

            updates[field] = value

    if not updates:
        return error("No valid fields provided.")

    for field in ("food_name", "food_category", "quantity", "consume_by", "pickup_place"):
        if field in updates and not updates[field]:
            return error(f"{field} cannot be empty.")

    updates["updated_at"] = datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S"
    )

    assignments = ", ".join(f"{field} = ?" for field in updates)
    values = list(updates.values()) + [donation_id, user_id]

    try:
        db.execute("BEGIN")

        db.execute(
            f"""
            UPDATE donations
            SET {assignments}
            WHERE id = ? AND donor_id = ?
            """,
            values
        )

        audit(db, user_id, "donation_updated", donation_id)
        db.commit()

    except Exception:
        db.rollback()
        current_app.logger.exception("Donation update failed")
        return error("Unable to update donation.", 500)

    updated = db.execute(
        "SELECT * FROM donations WHERE id = ?",
        (donation_id,)
    ).fetchone()

    return jsonify({
        "success": True,
        "message": "Donation updated successfully.",
        "donation": donation_dict(updated)
    })


@donations_bp.route("/<int:donation_id>/cancel", methods=["POST"])
def cancel_donation(donation_id):
    user_id = current_user_id()

    if not user_id:
        return error("Login required.", 401)

    db = get_db()

    donation = db.execute(
        """
        SELECT *
        FROM donations
        WHERE id = ? AND donor_id = ?
        """,
        (donation_id, user_id)
    ).fetchone()

    if not donation:
        return error("Donation not found or access denied.", 404)

    if donation["status"] != "available":
        return error("This donation cannot be cancelled now.", 409)

    try:
        db.execute("BEGIN")

        db.execute(
            """
            UPDATE donations
            SET status = 'cancelled',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ? AND donor_id = ?
            """,
            (donation_id, user_id)
        )

        audit(db, user_id, "donation_cancelled", donation_id)
        db.commit()

    except Exception:
        db.rollback()
        current_app.logger.exception("Donation cancellation failed")
        return error("Unable to cancel donation.", 500)

    return jsonify({
        "success": True,
        "message": "Donation cancelled successfully."
    }), 200