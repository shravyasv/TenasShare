import hashlib
import hmac
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

from flask import (
    Blueprint, render_template, request, redirect,
    url_for, flash, session, current_app
)
from flask_mail import Message
from werkzeug.security import generate_password_hash, check_password_hash

from database import get_db
from extensions import mail


auth_bp = Blueprint("auth", __name__)

OTP_EXPIRY_MINUTES = 10
OTP_LENGTH = 6
OTP_MAX_ATTEMPTS = 5
OTP_RESEND_SECONDS = 60
OTP_MAX_PER_HOUR = 5

PASSWORD_MIN_LENGTH = 8
LOGIN_MAX_FAILURES = 8
LOGIN_WINDOW_MINUTES = 15

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{1,38}[A-Za-z0-9]$")


def utc_now():
    return datetime.now(timezone.utc)


def parse_db_time(value):
    return datetime.strptime(
        str(value).split(".")[0],
        "%Y-%m-%d %H:%M:%S"
    ).replace(tzinfo=timezone.utc)


def valid_email(email):
    return bool(EMAIL_PATTERN.fullmatch(email))


def valid_username(username):
    return bool(USERNAME_PATTERN.fullmatch(username))


def hash_otp(email, purpose, code):
    secret = current_app.config["SECRET_KEY"]
    raw = f"{email.lower()}:{purpose}:{code}"

    return hmac.new(
        secret.encode(),
        raw.encode(),
        hashlib.sha256
    ).hexdigest()


def send_otp(email, purpose, code):
    subject = (
        "Verify your TenasShare account"
        if purpose == "signup"
        else "TenasShare password reset"
    )

    body = f"""
Hello,

Your TenasShare verification code is:

{code}

This code expires in {OTP_EXPIRY_MINUTES} minutes.

If you did not request this code, please ignore this email.

Thank you,
TenasShare
"""

    message = Message(
        subject=subject,
        recipients=[email],
        body=body
    )

    mail.send(message)


def create_otp(email, purpose):
    db = get_db()

    email = email.strip().lower()
    now = utc_now()

    # Check resend cooldown
    recent = db.execute(
        """
        SELECT created_at
        FROM otp_codes
        WHERE email = ? AND purpose = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (email, purpose)
    ).fetchone()

    if recent:
        last_time = parse_db_time(recent["created_at"])
        elapsed = (now - last_time).total_seconds()

        if elapsed < OTP_RESEND_SECONDS:
            remaining = int(OTP_RESEND_SECONDS - elapsed)
            return False, f"Please wait {remaining} seconds before requesting another OTP."

    # Hourly OTP limit
    count = db.execute(
        """
        SELECT COUNT(*) AS total
        FROM otp_codes
        WHERE email = ?
          AND purpose = ?
          AND created_at >= datetime('now', '-1 hour')
        """,
        (email, purpose)
    ).fetchone()["total"]

    if count >= OTP_MAX_PER_HOUR:
        return False, "OTP request limit reached. Try again later."

    # Generate OTP
    code = f"{secrets.randbelow(10 ** OTP_LENGTH):0{OTP_LENGTH}d}"
    code_hash = hash_otp(email, purpose, code)

    expires_at = (
        now + timedelta(minutes=OTP_EXPIRY_MINUTES)
    ).strftime("%Y-%m-%d %H:%M:%S")

    # Remove previous OTP
    db.execute(
        """
        DELETE FROM otp_codes
        WHERE email = ? AND purpose = ?
        """,
        (email, purpose)
    )

    # Save new OTP
    db.execute(
        """
        INSERT INTO otp_codes
        (email, purpose, code_hash, attempts, expires_at)
        VALUES (?, ?, ?, 0, ?)
        """,
        (email, purpose, code_hash, expires_at)
    )

    db.commit()

    # Send email
    try:
        send_otp(email, purpose, code)

    except Exception as error:
        current_app.logger.exception(
            "Failed to send OTP email to %s", email
        )

        db.execute(
            """
            DELETE FROM otp_codes
            WHERE email = ? AND purpose = ?
            """,
            (email, purpose)
        )
        db.commit()

        return False, "Email could not be sent. Check your email configuration."

    return True, "OTP sent successfully."


def verify_otp(email, purpose, code):
    db = get_db()
    email = email.strip().lower()
    code = code.strip()

    record = db.execute(
        """
        SELECT *
        FROM otp_codes
        WHERE email = ? AND purpose = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (email, purpose)
    ).fetchone()

    if not record:
        return False, "OTP not found. Request a new one."

    # Attempt limit
    if record["attempts"] >= OTP_MAX_ATTEMPTS:
        db.execute(
            "DELETE FROM otp_codes WHERE id = ?",
            (record["id"],)
        )
        db.commit()

        return False, "Too many attempts. Request a new OTP."

    # Expiration check
    expires = parse_db_time(record["expires_at"])

    if utc_now() > expires:
        db.execute(
            "DELETE FROM otp_codes WHERE id = ?",
            (record["id"],)
        )
        db.commit()

        return False, "OTP expired. Request a new one."

    expected = hash_otp(email, purpose, code)

    # Compare hashes safely
    if not hmac.compare_digest(record["code_hash"], expected):
        db.execute(
            """
            UPDATE otp_codes
            SET attempts = attempts + 1
            WHERE id = ?
            """,
            (record["id"],)
        )
        db.commit()

        return False, "Incorrect OTP."

    # OTP successfully verified
    db.execute(
        "DELETE FROM otp_codes WHERE id = ?",
        (record["id"],)
    )
    db.commit()

    return True, "OTP verified."


# =========================
# REGISTER
# =========================
@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        email = request.form.get("email", "").strip().lower()
        account_type = request.form.get("account_type", "").strip().lower()

        if not username or not email or not account_type:
            flash("Username, email, and account type are required.", "error")
            return redirect(url_for("auth.register"))

        if account_type not in {"donor", "receiver"}:
            flash("Choose a valid account type.", "error")
            return redirect(url_for("auth.register"))

        if not valid_username(username):
            flash(
                "Username must be 3 to 40 characters and use letters, "
                "numbers, spaces, dots, underscores, or hyphens.",
                "error"
            )
            return redirect(url_for("auth.register"))

        if not valid_email(email):
            flash("Enter a valid email address.", "error")
            return redirect(url_for("auth.register"))

        db = get_db()

        existing = db.execute(
            "SELECT id FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if existing:
            flash("This email is already registered.", "error")
            return redirect(url_for("auth.register"))

        session["signup_username"] = username
        session["signup_email"] = email
        session["signup_account_type"] = account_type

        success, message = create_otp(email, "signup")

        if not success:
            flash(message, "error")
            return redirect(url_for("auth.register"))

        flash(message, "success")
        return redirect(url_for("auth.verify_signup"))

    return render_template("register.html")
# =========================
# VERIFY SIGNUP OTP
# =========================

@auth_bp.route("/verify-signup", methods=["GET", "POST"])
def verify_signup():
    email = session.get("signup_email")

    if not email:
        return redirect(url_for("auth.register"))

    if request.method == "POST":
        code = request.form.get("otp", "").strip()

        if len(code) != OTP_LENGTH or not code.isdigit():
            flash(f"Enter the {OTP_LENGTH}-digit OTP.", "error")
            return redirect(url_for("auth.verify_signup"))

        success, message = verify_otp(email, "signup", code)

        if not success:
            flash(message, "error")
            return redirect(url_for("auth.verify_signup"))

        session["signup_verified"] = True

        flash("Email verified. Create your password.", "success")
        return redirect(url_for("auth.set_password"))

    return render_template(
        "verify_otp.html",
        purpose="signup",
        otp_length=OTP_LENGTH,
        verify_action=url_for("auth.verify_signup"),
        resend_action=url_for("auth.resend_signup_otp")
    )


# =========================
# SET PASSWORD
# =========================

@auth_bp.route("/set-password", methods=["GET", "POST"])
def set_password():
    email = session.get("signup_email")
    username = session.get("signup_username")
    account_type = session.get("signup_account_type")
    if not email or not username or account_type not in {"donor", "receiver"} or not session.get("signup_verified"):
        return redirect(url_for("auth.register"))
    
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(password) < PASSWORD_MIN_LENGTH:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("auth.set_password"))

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("auth.set_password"))

        db = get_db()
        password_hash = generate_password_hash(password)

        try:
            db.execute(
                """
                INSERT INTO users
                (username, email, password_hash, email_verified, account_type)
                VALUES (?, ?, ?, 1, ?)
                """,
                (username, email, password_hash, account_type)
            )
            db.commit()

        except sqlite3.IntegrityError:
            db.rollback()

            session.pop("signup_username", None)
            session.pop("signup_email", None)
            session.pop("signup_verified", None)
            session.pop("signup_account_type", None)
            
            flash("This email is already registered.", "error")
            return redirect(url_for("auth.register"))

        session.pop("signup_username", None)
        session.pop("signup_email", None)
        session.pop("signup_verified", None)
        session.pop("signup_account_type", None)
                    
        flash("Account created successfully. You can log in.", "success")
        return redirect(url_for("auth.login"))

    return render_template("set_password.html")

# =========================
# RESEND SIGNUP OTP
# =========================

@auth_bp.route("/resend-signup-otp", methods=["POST"])
def resend_signup_otp():
    email = session.get("signup_email")

    if not email:
        return redirect(url_for("auth.register"))

    success, message = create_otp(email, "signup")

    flash(message, "success" if success else "error")

    return redirect(url_for("auth.verify_signup"))


# =========================
# LOGIN LIMIT
# =========================

def too_many_login_failures(db, email):
    row = db.execute(
        """
        SELECT COUNT(*) AS total
        FROM login_attempts
        WHERE email = ?
          AND success = 0
          AND created_at >= datetime('now', ?)
        """,
        (email, f"-{LOGIN_WINDOW_MINUTES} minutes")
    ).fetchone()

    return row["total"] >= LOGIN_MAX_FAILURES


def record_login_attempt(db, email, success):
    db.execute(
        """
        INSERT INTO login_attempts (email, success)
        VALUES (?, ?)
        """,
        (email, 1 if success else 0)
    )
    db.commit()


# =========================
# LOGIN
# =========================

@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET" and session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        db = get_db()

        if email and too_many_login_failures(db, email):
            flash("Too many login attempts. Try again later.", "error")
            return redirect(url_for("auth.login"))

        user = db.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if not user or not user["password_hash"]:
            if email:
                record_login_attempt(db, email, False)

            flash("Invalid email or password.", "error")
            return redirect(url_for("auth.login"))

        if not check_password_hash(user["password_hash"], password):
            record_login_attempt(db, email, False)

            flash("Invalid email or password.", "error")
            return redirect(url_for("auth.login"))

        if not user["email_verified"]:
            flash("Please verify your email first.", "error")
            return redirect(url_for("auth.login"))

        if user["account_status"] != "active":
            flash("Your account is currently restricted.", "error")
            return redirect(url_for("auth.login"))

        record_login_attempt(db, email, True)

        session.clear()

        # Store logged-in user details
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        session["email"] = user["email"]

# Store account type for dashboard navigation
        session["account_type"] = user["account_type"]

        session.permanent = True

        flash("Welcome back!", "success")
        return redirect(url_for("dashboard"))

    return render_template("login.html")

# =========================
# LOGOUT
# =========================

@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()

    flash("You have been logged out.", "success")
    return redirect(url_for("auth.login"))

# =========================
# FORGOT PASSWORD
# =========================

@auth_bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()

        db = get_db()

        user = db.execute(
            """
            SELECT id, email_verified, account_status
            FROM users
            WHERE email = ?
            """,
            (email,)
        ).fetchone()
        if user and user["email_verified"] and user["account_status"] == "active":
            success, message = create_otp(email, "reset_password")

            if success:
                session["reset_email"] = email
                flash(message, "success")
                return redirect(url_for("auth.reset_password"))

        flash(
            "If the account exists, a reset code can be requested.",
            "info"
        )
        return redirect(url_for("auth.forgot_password"))
    return render_template("forgot_password.html")

# =========================
# RESET PASSWORD
# =========================

@auth_bp.route("/reset-password", methods=["GET", "POST"])
def reset_password():
    email = session.get("reset_email")

    if not email:
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        code = request.form.get("otp", "").strip()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if len(code) != OTP_LENGTH or not code.isdigit():
            flash(f"Enter the {OTP_LENGTH}-digit OTP.", "error")
            return redirect(url_for("auth.reset_password"))

        if len(password) < PASSWORD_MIN_LENGTH:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("auth.reset_password"))

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("auth.reset_password"))

        success, message = verify_otp(email, "reset_password", code)

        if not success:
            flash(message, "error")
            return redirect(url_for("auth.reset_password"))

        db = get_db()

        db.execute(
            """
            UPDATE users
            SET password_hash = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE email = ?
            """,
            (generate_password_hash(password), email)
        )
        db.commit()

        session.pop("reset_email", None)

        flash("Password reset successfully. Please log in.", "success")
        return redirect(url_for("auth.login"))

    return render_template(
        "reset_password.html",
        otp_length=OTP_LENGTH
    )

# =========================
# RESEND RESET OTP
# =========================

@auth_bp.route("/resend-reset-otp", methods=["POST"])
def resend_reset_otp():
    email = session.get("reset_email")

    if not email:
        return redirect(url_for("auth.forgot_password"))

    success, message = create_otp(email, "reset_password")

    flash(message, "success" if success else "error")

    return redirect(url_for("auth.reset_password"))