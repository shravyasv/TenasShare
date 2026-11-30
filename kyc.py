import hashlib
import hmac
import os
import secrets
from pathlib import Path

from flask import (
    Blueprint, flash, jsonify, redirect, request, session, current_app,
    send_file, url_for
)
from werkzeug.utils import secure_filename

from database import get_db

kyc_bp = Blueprint("kyc", __name__, url_prefix="/api/kyc")

ALLOWED_DOCUMENTS = {"pdf", "jpg", "jpeg", "png", "webp"}
MAX_DOCUMENT_SIZE = 5 * 1024 * 1024


def logged_in():
    return session.get("user_id")


def wants_html_response():
    return request.form.get("response_format") == "html"


def kyc_response(payload, status, ok=False):
    if wants_html_response():
        flash(
            payload.get("message") or payload.get("error") or "Request completed.",
            "success" if ok else "error"
        )
        return redirect(url_for("kyc_page"))

    return jsonify(payload), status


def is_admin():
    db = get_db()
    user = db.execute(
        "SELECT email FROM users WHERE id = ?",
        (session.get("user_id"),)
    ).fetchone()

    admin_email = os.getenv("ADMIN_EMAIL", "").strip().lower()

    return bool(user and admin_email and user["email"].lower() == admin_email)


def allowed_file(filename):
    return (
        "." in filename
        and filename.rsplit(".", 1)[1].lower() in ALLOWED_DOCUMENTS
    )


def hash_document_number(value):
    if not value:
        return None

    return hmac.new(
        current_app.config["SECRET_KEY"].encode(),
        value.strip().encode(),
        hashlib.sha256
    ).hexdigest()


def document_matches_type(file, extension):
    header = file.read(16)
    file.seek(0)

    if extension in {"jpg", "jpeg"}:
        return header.startswith(b"\xff\xd8\xff")

    if extension == "png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")

    if extension == "webp":
        return len(header) >= 12 and header.startswith(b"RIFF") and header[8:12] == b"WEBP"

    if extension == "pdf":
        return header.startswith(b"%PDF")

    return False


def delete_private_file(relative_path):
    if not relative_path:
        return

    root = Path(current_app.config["PRIVATE_UPLOAD_FOLDER"]).resolve()
    file_path = (root / relative_path).resolve()

    if root in file_path.parents and file_path.is_file():
        file_path.unlink()


@kyc_bp.route("/status", methods=["GET"])
def kyc_status():
    if not logged_in():
        return jsonify({"error": "Login required."}), 401

    db = get_db()

    record = db.execute(
        """
        SELECT id, legal_name, document_type, address,
               status, admin_notes, submitted_at, reviewed_at
        FROM donor_kyc
        WHERE user_id = ?
        """,
        (session["user_id"],)
    ).fetchone()

    if not record:
        return jsonify({"status": "not_submitted"}), 200

    return jsonify(dict(record)), 200


@kyc_bp.route("/submit", methods=["POST"])
def submit_kyc():
    if not logged_in():
        if wants_html_response():
            flash("Please log in to continue.", "warning")
            return redirect(url_for("auth.login"))
        return jsonify({"error": "Login required."}), 401

    db = get_db()

    user = db.execute(
        """
        SELECT email_verified, account_status, kyc_status
        FROM users
        WHERE id = ?
        """,
        (session["user_id"],)
    ).fetchone()

    if not user:
        return kyc_response({"error": "Account not found."}, 404)

    if not user["email_verified"] or user["account_status"] != "active":
        return kyc_response({"error": "Your account is not eligible for KYC."}, 403)

    if user["kyc_status"] == "approved":
        return kyc_response({"error": "KYC already approved."}, 409)

    legal_name = request.form.get("legal_name", "").strip()
    document_type = request.form.get("document_type", "").strip()
    address = request.form.get("address", "").strip()
    document_number = request.form.get("document_number", "").strip()
    file = request.files.get("document")

    if not legal_name or not document_type or not address or not file:
        return kyc_response({"error": "All KYC fields are required."}, 400)

    if len(legal_name) > 150 or len(address) > 1000:
        return kyc_response({"error": "Input exceeds permitted length."}, 400)

    if not allowed_file(file.filename):
        return kyc_response({"error": "Unsupported document file type."}, 400)

    extension = secure_filename(file.filename).rsplit(".", 1)[-1].lower()

    if extension not in ALLOWED_DOCUMENTS:
        return kyc_response({"error": "Unsupported document file type."}, 400)

    file.seek(0, os.SEEK_END)
    size = file.tell()
    file.seek(0)

    if size == 0 or size > MAX_DOCUMENT_SIZE:
        return kyc_response({"error": "Document must be between 1 byte and 5 MB."}, 400)

    if not document_matches_type(file, extension):
        return kyc_response({"error": "The file contents do not match its type."}, 400)

    existing = db.execute(
        "SELECT id, status, document_path FROM donor_kyc WHERE user_id = ?",
        (session["user_id"],)
    ).fetchone()

    if existing and existing["status"] == "pending":
        return kyc_response({"error": "Your KYC is already under review."}, 409)

    private_folder = Path(current_app.config["PRIVATE_UPLOAD_FOLDER"])
    kyc_folder = private_folder / "kyc"
    kyc_folder.mkdir(parents=True, exist_ok=True)

    filename = f"{secrets.token_hex(24)}.{extension}"
    file_path = kyc_folder / filename
    file.save(file_path)
    relative_path = f"kyc/{filename}"
    document_hash = hash_document_number(document_number)

    old_path = existing["document_path"] if existing else None

    try:
        if existing:
            db.execute(
                """
                UPDATE donor_kyc
                SET legal_name = ?,
                    document_type = ?,
                    document_number_hash = ?,
                    document_path = ?,
                    address = ?,
                    status = 'pending',
                    admin_notes = NULL,
                    reviewed_by = NULL,
                    reviewed_at = NULL,
                    submitted_at = CURRENT_TIMESTAMP
                WHERE user_id = ?
                """,
                (
                    legal_name,
                    document_type,
                    document_hash,
                    relative_path,
                    address,
                    session["user_id"]
                )
            )
        else:
            db.execute(
                """
                INSERT INTO donor_kyc
                (user_id, legal_name, document_type, document_number_hash,
                 document_path, address, status)
                VALUES (?, ?, ?, ?, ?, ?, 'pending')
                """,
                (
                    session["user_id"],
                    legal_name,
                    document_type,
                    document_hash,
                    relative_path,
                    address
                )
            )

        db.execute(
            """
            UPDATE users
            SET kyc_status = 'pending',
                updated_at = CURRENT_TIMESTAMP
            WHERE id = ?
            """,
            (session["user_id"],)
        )

        db.execute(
            """
            INSERT INTO audit_logs
            (actor_id, action, entity_type, details)
            VALUES (?, 'kyc_submitted', 'donor_kyc', ?)
            """,
            (session["user_id"], "Donor verification submitted")
        )

        db.commit()
    except Exception:
        db.rollback()
        file_path.unlink(missing_ok=True)
        current_app.logger.exception("KYC submission failed")
        return kyc_response({"error": "Unable to submit verification."}, 500)

    delete_private_file(old_path)

    return kyc_response({
        "message": "Verification documents submitted successfully.",
        "status": "pending"
    }, 201, ok=True)


@kyc_bp.route("/admin/pending", methods=["GET"])
def pending_kyc():
    if not logged_in() or not is_admin():
        return jsonify({"error": "Admin access required."}), 403

    db = get_db()

    records = db.execute(
        """
        SELECT k.id, k.user_id, k.legal_name, k.document_type,
               k.address, k.status, k.submitted_at,
               u.username, u.email
        FROM donor_kyc k
        JOIN users u ON u.id = k.user_id
        WHERE k.status = 'pending'
        ORDER BY k.submitted_at ASC
        """
    ).fetchall()

    return jsonify([dict(row) for row in records]), 200


@kyc_bp.route("/admin/<int:kyc_id>/review", methods=["POST"])
def review_kyc(kyc_id):
    def review_response(payload, status_code, ok=False):
        if request.form.get("response_format") == "html":
            flash(
                payload.get("message") or payload.get("error"),
                "success" if ok else "error"
            )
            return redirect(url_for("admin_dashboard"))
        return jsonify(payload), status_code

    if not logged_in() or not is_admin():
        return review_response({"error": "Admin access required."}, 403)

    data = request.get_json(silent=True) or request.form

    status = (data.get("status") or "").strip().lower()
    notes = (data.get("notes") or "").strip()

    if status not in {"approved", "rejected"}:
        return review_response({"error": "Status must be approved or rejected."}, 400)

    db = get_db()

    record = db.execute(
        "SELECT user_id, status FROM donor_kyc WHERE id = ?",
        (kyc_id,)
    ).fetchone()

    if not record:
        return review_response({"error": "KYC record not found."}, 404)

    if record["status"] != "pending":
        return review_response({"error": "This KYC record is no longer pending."}, 409)

    db.execute(
        """
        UPDATE donor_kyc
        SET status = ?,
            admin_notes = ?,
            reviewed_by = ?,
            reviewed_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (status, notes, session["user_id"], kyc_id)
    )

    db.execute(
        """
        UPDATE users
        SET kyc_status = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (status, record["user_id"])
    )

    db.execute(
        """
        INSERT INTO audit_logs
        (actor_id, action, entity_type, entity_id, details)
        VALUES (?, ?, 'donor_kyc', ?, ?)
        """,
        (
            session["user_id"],
            f"kyc_{status}",
            kyc_id,
            notes
        )
    )

    db.commit()

    return review_response({
        "message": f"KYC {status} successfully.",
        "status": status
    }, 200, ok=True)


@kyc_bp.route("/admin/document/<int:kyc_id>", methods=["GET"])
def view_kyc_document(kyc_id):
    if not logged_in() or not is_admin():
        return jsonify({"error": "Admin access required."}), 403

    db = get_db()

    record = db.execute(
        "SELECT document_path FROM donor_kyc WHERE id = ?",
        (kyc_id,)
    ).fetchone()

    if not record or not record["document_path"]:
        return jsonify({"error": "Document not found."}), 404

    root = Path(current_app.config["PRIVATE_UPLOAD_FOLDER"]).resolve()
    file_path = (root / record["document_path"]).resolve()

    if root not in file_path.parents or not file_path.is_file():
        return jsonify({"error": "Document unavailable."}), 404

    return send_file(
        file_path,
        as_attachment=False,
        download_name=secure_filename(file_path.name)
    )