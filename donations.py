import json
import uuid
from pathlib import Path
from datetime import datetime, timezone

from flask import (
    Blueprint, current_app, jsonify, request, session,
    redirect, url_for, render_template, flash
)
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

        return parsed.astimezone(timezone.utc).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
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
                "image": url_for(
                    "food_image",
                    filename=Path(image["image_path"]).name
                ),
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

        original_name = secure_filename(file.filename)

        if not allowed_file(original_name):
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


def create_donation_record(user_id, data, images):
    db = get_db()

    allowed, message = donor_allowed(db, user_id)

    if not allowed:
        raise PermissionError(message)

    food_name = data.get("food_name", "").strip()
    food_category = data.get("food_category", data.get("category", "")).strip()
    quantity = data.get("quantity", "").strip()

    preparation_time = parse_datetime(
        data.get("preparation_time", data.get("prepared_at", ""))
    )

    consume_by = parse_datetime(
        data.get("consume_by", data.get("expiry_time", ""))
    )

    pickup_place = data.get(
        "pickup_place", data.get("pickup_location", "")
    ).strip()

    if not all([food_name, food_category, quantity, consume_by, pickup_place]):
        raise ValueError(
            "Food name, category, quantity, expiry time and pickup location are required."
        )

    if preparation_time and datetime.strptime(
        preparation_time, "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=timezone.utc) > datetime.now(timezone.utc):
        raise ValueError("Preparation time cannot be in the future.")

    consume_datetime = datetime.strptime(
        consume_by, "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=timezone.utc)

    if consume_datetime <= datetime.now(timezone.utc):
        raise ValueError("Expiry time must be in the future.")

    agreement = (
        data.get("donor_agreement") == "1"
        or data.get("food_safety_confirmed") == "yes"
    )

    if not agreement:
        raise ValueError("You must accept the food safety agreement.")

    if len(images) > MAX_IMAGES:
        raise ValueError(f"Maximum {MAX_IMAGES} images are allowed.")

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
            (user_id, AGREEMENT_VERSION, request.remote_addr)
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
                data.get("food_description", data.get("description", "")).strip(),
                quantity,
                preparation_time,
                consume_by,
                data.get("storage_instructions", "").strip(),
                data.get("allergens", "").strip(),
                pickup_place,
                parse_coordinate(
                    data.get("pickup_latitude"), -90, 90, "latitude"
                ),
                parse_coordinate(
                    data.get("pickup_longitude"), -180, 180, "longitude"
                )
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

        return donation_dict(donation)

    except Exception:
        db.rollback()

        for path in saved_paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                pass

        raise


def parse_coordinate(value, low, high, label):
    if value is None:
        return None

    if isinstance(value, str):
        value = value.strip()
        if not value:
            return None

    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"Invalid pickup {label}.")

    if not low <= number <= high:
        raise ValueError(f"Invalid pickup {label}.")

    return number


def form_images():
    files = request.files.getlist("images")
    single_image = request.files.get("food_image")

    if single_image and single_image.filename:
        files.append(single_image)

    return files


@donations_bp.route("/create", methods=["GET", "POST"])
def create_donation():
    if not current_user_id():
        flash("Please log in to donate food.", "warning")
        return redirect(url_for("auth.login"))

    if request.method == "GET":
        return render_template("donation.html")

    try:
        donation = create_donation_record(
            current_user_id(),
            request.form,
            form_images()
        )

        flash("Your food donation has been published successfully.", "success")
        return redirect(url_for("donations.create_donation"))

    except PermissionError as exc:
        flash(str(exc), "error")
        return redirect(url_for("donations.create_donation"))

    except ValueError as exc:
        flash(str(exc), "error")
        return redirect(url_for("donations.create_donation"))

    except Exception:
        current_app.logger.exception("Donation form submission failed")
        flash("Unable to publish your donation. Please try again.", "error")
        return redirect(url_for("donations.create_donation"))


@donations_bp.route("", methods=["POST"])
def api_create_donation():
    user_id = current_user_id()

    if not user_id:
        return error("Login required.", 401)

    try:
        donation = create_donation_record(
            user_id,
            request.form,
            form_images()
        )

        return jsonify({
            "success": True,
            "message": "Donation created successfully.",
            "donation": donation
        }), 201

    except PermissionError as exc:
        return error(str(exc), 403)

    except ValueError as exc:
        return error(str(exc), 400)

    except Exception:
        current_app.logger.exception("Donation API creation failed")
        return error("Unable to create donation.", 500)


@donations_bp.route("", methods=["GET"])
def list_donations():
    db = get_db()

    status = request.args.get("status", "available")
    category = request.args.get("category", "").strip()
    search = request.args.get("q", "").strip()

    page = max(request.args.get("page", 1, type=int), 1)
    per_page = min(max(request.args.get("per_page", 12, type=int), 1), 50)

    conditions = []
    values = []

    if status:
        conditions.append("d.status = ?")
        values.append(status)
        if status == "available":
            conditions.append("d.consume_by > datetime('now')")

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

            if field in {"consume_by", "preparation_time"}:
                value = parse_datetime(value)

                if field == "consume_by" and not value:
                    return error("Invalid consume-by date/time.")

                if value and field == "consume_by":
                    if datetime.strptime(
                        value, "%Y-%m-%d %H:%M:%S"
                    ).replace(tzinfo=timezone.utc) <= datetime.now(timezone.utc):
                        return error("Consume-by time must be in the future.")

            elif field == "pickup_latitude":
                try:
                    value = parse_coordinate(value, -90, 90, "latitude")
                except ValueError as exc:
                    return error(str(exc))

            elif field == "pickup_longitude":
                try:
                    value = parse_coordinate(value, -180, 180, "longitude")
                except ValueError as exc:
                    return error(str(exc))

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