from dotenv import load_dotenv

load_dotenv()
import os
import sqlite3
from pathlib import Path
from functools import wraps
from datetime import timedelta

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g
)
from flask_mail import Mail, Message
from itsdangerous import URLSafeTimedSerializer, SignatureExpired, BadSignature
from werkzeug.security import generate_password_hash, check_password_hash


# ==============================
# CONFIGURATION
# ==============================

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "tenasshare.db"

app = Flask(
    __name__,
    template_folder=str(BASE_DIR / "templates"),
    static_folder=str(BASE_DIR / "static")
)

app.config["SECRET_KEY"] = os.environ.get(
    "TENASSHARE_SECRET_KEY",
    "dev-only-change-this-secret"
)

app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=3650)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

# Gmail configuration
app.config["MAIL_SERVER"] = "smtp.gmail.com"
app.config["MAIL_PORT"] = 587
app.config["MAIL_USE_TLS"] = True
app.config["MAIL_USE_SSL"] = False
app.config["MAIL_USERNAME"] = os.environ.get("TENASSHARE_EMAIL")
app.config["MAIL_PASSWORD"] = os.environ.get("TENASSHARE_EMAIL_PASSWORD")
app.config["MAIL_DEFAULT_SENDER"] = os.environ.get("TENASSHARE_EMAIL")

mail = Mail(app)

serializer = URLSafeTimedSerializer(app.config["SECRET_KEY"])


# ==============================
# DATABASE
# ==============================

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")

    db.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS donations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            food_name TEXT NOT NULL,
            quantity TEXT NOT NULL,
            pickup_location TEXT NOT NULL,
            pickup_time TEXT NOT NULL,
            description TEXT,
            status TEXT NOT NULL DEFAULT 'Available',
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        );
    """)

    columns = [
        column["name"]
        for column in db.execute("PRAGMA table_info(users)").fetchall()
    ]

    if "email_verified" not in columns:
        db.execute("""
            ALTER TABLE users
            ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0
        """)

    db.commit()
    db.close()


# ==============================
# LOGIN PROTECTION
# ==============================

def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


# ==============================
# EMAIL TOKENS
# ==============================

def generate_verification_token(email):
    return serializer.dumps(email, salt="tenasshare-verify")


def verify_email_token(token, max_age=3600):
    try:
        return serializer.loads(
            token,
            salt="tenasshare-verify",
            max_age=max_age
        )
    except (SignatureExpired, BadSignature):
        return None


def generate_reset_token(email):
    return serializer.dumps(email, salt="tenasshare-reset")


def verify_reset_token(token, max_age=1800):
    try:
        return serializer.loads(
            token,
            salt="tenasshare-reset",
            max_age=max_age
        )
    except (SignatureExpired, BadSignature):
        return None


# ==============================
# EMAIL SENDING
# ==============================

def send_verification_email(email):
    token = generate_verification_token(email)

    link = url_for(
        "verify_email",
        token=token,
        _external=True
    )

    msg = Message(
        subject="Verify your TenasShare account",
        recipients=[email]
    )

    msg.body = f"""
Welcome to TenasShare!

Click the link below to verify your email:

{link}

This link expires in 1 hour.
"""

    mail.send(msg)


# ==============================
# HOMEPAGE
# ==============================

@app.route("/")
def index():
    db = get_db()
    search = request.args.get("search", "").strip()

    donations = db.execute("""
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        WHERE donations.status = 'Available'
        AND (
            donations.food_name LIKE ?
            OR donations.pickup_location LIKE ?
        )
        ORDER BY donations.created_at DESC
    """, (f"%{search}%", f"%{search}%")).fetchall()

    return render_template(
        "index.html",
        donations=donations,
        search=search
    )


# ==============================
# REGISTER
# ==============================

@app.route("/register", methods=["GET", "POST"])
def register():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not all([name, email, password, confirm_password]):
            flash("All fields are required.", "error")
            return redirect(url_for("register"))

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("register"))

        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("register"))

        if not any(c.isupper() for c in password):
            flash("Password needs at least one uppercase letter.", "error")
            return redirect(url_for("register"))

        if not any(c.islower() for c in password):
            flash("Password needs at least one lowercase letter.", "error")
            return redirect(url_for("register"))

        if not any(c.isdigit() for c in password):
            flash("Password needs at least one number.", "error")
            return redirect(url_for("register"))

        db = get_db()

        existing = db.execute(
            "SELECT id FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if existing:
            flash("Email is already registered.", "error")
            return redirect(url_for("register"))

        password_hash = generate_password_hash(password)

        db.execute("""
            INSERT INTO users (name, email, password_hash, email_verified)
            VALUES (?, ?, ?, 0)
        """, (name, email, password_hash))

        db.commit()

        try:
            print("1. Starting verification email...")
            send_verification_email(email)
            print("2. Email sent successfully!")
            flash("Registration successful! Check your email to verify.", "success")

        except Exception:
            print("3. Email sending failed!")
            app.logger.exception("Verification email failed")
            flash("Account created, but verification email could not be sent.", "warning")
        return redirect(url_for("login"))
    return render_template("register.html")


# ==============================
# EMAIL VERIFICATION
# ==============================

@app.route("/verify-email/<token>")
def verify_email(token):
    email = verify_email_token(token)

    if not email:
        flash("Verification link is invalid or expired.", "error")
        return redirect(url_for("login"))

    db = get_db()

    user = db.execute(
        "SELECT id, email_verified FROM users WHERE email = ?",
        (email,)
    ).fetchone()

    if not user:
        flash("Account not found.", "error")
        return redirect(url_for("register"))

    if user["email_verified"]:
        flash("Email already verified. Please login.", "success")
        return redirect(url_for("login"))

    db.execute(
        "UPDATE users SET email_verified = 1 WHERE email = ?",
        (email,)
    )
    db.commit()

    flash("Email verified successfully! You can now login.", "success")
    return redirect(url_for("login"))


# ==============================
# LOGIN
# ==============================

@app.route("/login", methods=["GET", "POST"])
def login():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Enter email and password.", "error")
            return redirect(url_for("login"))

        db = get_db()

        user = db.execute("""
            SELECT id, name, email, password_hash, email_verified
            FROM users WHERE email = ?
        """, (email,)).fetchone()

        if not user or not check_password_hash(
            user["password_hash"], password
        ):
            flash("Invalid email or password.", "error")
            return redirect(url_for("login"))

        if not user["email_verified"]:
            flash("Please verify your email before logging in.", "warning")
            return redirect(url_for("login"))

        session.clear()
        session.permanent = True
        session["user_id"] = user["id"]
        session["user_name"] = user["name"]

        flash(f"Welcome back, {user['name']}!", "success")
        return redirect(url_for("dashboard"))

    return render_template("login.html")


# ==============================
# DASHBOARD
# ==============================

@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    user_id = session["user_id"]

    donations = db.execute("""
        SELECT * FROM donations
        WHERE user_id = ?
        ORDER BY created_at DESC
    """, (user_id,)).fetchall()

    stats = db.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status = 'Available' THEN 1 ELSE 0 END) AS available,
            SUM(CASE WHEN status = 'Collected' THEN 1 ELSE 0 END) AS collected,
            SUM(CASE WHEN status = 'Cancelled' THEN 1 ELSE 0 END) AS cancelled
        FROM donations
        WHERE user_id = ?
    """, (user_id,)).fetchone()

    return render_template(
        "dashboard.html",
        donations=donations,
        stats=stats
    )


# ==============================
# ALL AVAILABLE DONATIONS
# ==============================

@app.route("/donations")
@login_required
def donation():
    db = get_db()

    donations = db.execute("""
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        WHERE donations.status = 'Available'
        ORDER BY donations.created_at DESC
    """).fetchall()

    return render_template("donation.html", donations=donations)


# ==============================
# CREATE DONATION
# ==============================

@app.route("/donations/new", methods=["GET", "POST"])
@login_required
def new_donation():

    if request.method == "POST":
        food_name = request.form.get("food_name", "").strip()
        quantity = request.form.get("quantity", "").strip()
        pickup_location = request.form.get("pickup_location", "").strip()
        pickup_time = request.form.get("pickup_time", "").strip()
        description = request.form.get("description", "").strip()

        if not food_name or not quantity or not pickup_location or not pickup_time:
            flash("Please fill in all required fields.", "error")
            return redirect(url_for("new_donation"))

        db = get_db()

        db.execute("""
            INSERT INTO donations
            (user_id, food_name, quantity, pickup_location,
             pickup_time, description)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (
            session["user_id"],
            food_name,
            quantity,
            pickup_location,
            pickup_time,
            description
        ))

        db.commit()

        flash("Food donation posted successfully!", "success")
        return redirect(url_for("dashboard"))

    return render_template("new_donation.html")


# ==============================
# DONATION DETAILS
# ==============================

@app.route("/donations/<int:donation_id>")
def donation_detail(donation_id):
    db = get_db()

    donation = db.execute("""
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        WHERE donations.id = ?
    """, (donation_id,)).fetchone()

    if donation is None:
        flash("Donation not found.", "error")
        return redirect(url_for("index"))

    return render_template("donation_detail.html", donation=donation)


# ==============================
# FORGOT PASSWORD
# ==============================

@app.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()

        if email:
            db = get_db()

            user = db.execute(
                "SELECT email FROM users WHERE email = ?",
                (email,)
            ).fetchone()

            if user:
                try:
                    token = generate_reset_token(email)

                    reset_url = url_for(
                        "reset_password",
                        token=token,
                        _external=True
                    )

                    msg = Message(
                        subject="Reset your TenasShare password",
                        recipients=[email]
                    )

                    msg.body = f"""
You requested to reset your TenasShare password.

Use this link to reset your password:

{reset_url}

This link expires in 30 minutes.
If you did not request this, ignore this email.
"""

                    mail.send(msg)

                except Exception:
                    app.logger.exception("Password reset email failed")

        flash(
            "If the email is registered, a reset link will be sent.",
            "success"
        )
        return redirect(url_for("forgot_password"))

    return render_template("forgot_password.html")


# ==============================
# RESET PASSWORD
# ==============================

@app.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    email = verify_reset_token(token)

    if not email:
        flash("Reset link is invalid or expired.", "error")
        return redirect(url_for("forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        if not password or not confirm_password:
            flash("Both password fields are required.", "error")
            return redirect(url_for("reset_password", token=token))

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("reset_password", token=token))

        if len(password) < 8:
            flash("Password must be at least 8 characters.", "error")
            return redirect(url_for("reset_password", token=token))

        if not any(c.isupper() for c in password):
            flash("Include an uppercase letter.", "error")
            return redirect(url_for("reset_password", token=token))

        if not any(c.islower() for c in password):
            flash("Include a lowercase letter.", "error")
            return redirect(url_for("reset_password", token=token))

        if not any(c.isdigit() for c in password):
            flash("Include a number.", "error")
            return redirect(url_for("reset_password", token=token))

        new_hash = generate_password_hash(password)

        db = get_db()
        db.execute(
            "UPDATE users SET password_hash = ? WHERE email = ?",
            (new_hash, email)
        )
        db.commit()

        flash("Password reset successful. Please login.", "success")
        return redirect(url_for("login"))

    return render_template("reset_password.html")


# ==============================
# ADMIN
# ==============================

@app.route("/admin")
@login_required
def admin():
    db = get_db()

    user = db.execute(
        "SELECT email FROM users WHERE id = ?",
        (session["user_id"],)
    ).fetchone()

    admin_email = os.environ.get("TENASSHARE_ADMIN_EMAIL", "").strip().lower()

    if not admin_email or user["email"].lower() != admin_email:
        flash("Access denied. Admin only.", "error")
        return redirect(url_for("dashboard"))

    donations = db.execute("""
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        ORDER BY donations.created_at DESC
    """).fetchall()

    return render_template("admin.html", donations=donations)


# ==============================
# REOPEN CANCELLED DONATION
# ==============================

@app.route("/donations/<int:donation_id>/reopen", methods=["POST"])
@login_required
def reopen_donation(donation_id):
    db = get_db()

    donation = db.execute(
        "SELECT * FROM donations WHERE id = ?",
        (donation_id,)
    ).fetchone()

    if donation is None:
        flash("Donation not found.", "error")
        return redirect(url_for("dashboard"))

    if donation["user_id"] != session["user_id"]:
        flash("You can only reopen your own donations.", "error")
        return redirect(url_for("dashboard"))

    if donation["status"] != "Cancelled":
        flash("Only cancelled donations can be reopened.", "warning")
        return redirect(url_for("dashboard"))

    db.execute(
        "UPDATE donations SET status = 'Available' WHERE id = ?",
        (donation_id,)
    )
    db.commit()

    flash("Donation reopened successfully!", "success")
    return redirect(url_for("dashboard"))


# ==============================
# LOGOUT
# ==============================

@app.route("/logout", methods=["GET", "POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))


# ==============================
# RUN APPLICATION
# ==============================

if __name__ == "__main__":
    init_db()

    print("PROJECT PATH:", BASE_DIR)
    print("TEMPLATE PATH:", app.template_folder)
    print("INDEX EXISTS:", (BASE_DIR / "templates" / "index.html").exists())
    print("TEMPLATE FILES:", list((BASE_DIR / "templates").glob("*")))

    app.run(debug=True)