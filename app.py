import os
import sqlite3
from functools import wraps
from pathlib import Path

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, g
)
from werkzeug.security import generate_password_hash, check_password_hash

BASE_DIR = Path(__file__).resolve().parent
DATABASE = BASE_DIR / "tenasshare.db"

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
print("PROJECT PATH:", BASE_DIR)
print("TEMPLATE PATH:", app.template_folder)
print("INDEX EXISTS:", (BASE_DIR / "templates" / "index.html").exists())
print("TEMPLATE FILES:", list((BASE_DIR / "templates").glob("*")))
app.config["SECRET_KEY"] = os.environ.get(
    "TENASSHARE_SECRET_KEY",
    "dev-only-change-this-secret"
)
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
    # ---- Users table migration ----
    user_columns = db.execute("PRAGMA table_info(users)").fetchall()
    column_names = [column["name"] for column in user_columns]

    if "email_verified" not in column_names:
        db.execute("""
            ALTER TABLE users
            ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0
        """)

    db.commit()
    db.close()
def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in first.")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped


@app.route("/")
def index():
    db = get_db()
    search = request.args.get("search", "").strip()

    donations = db.execute(
        """
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        WHERE donations.status = 'Available'
        AND (
            donations.food_name LIKE ?
            OR donations.pickup_location LIKE ?
        )
        ORDER BY donations.created_at DESC
        """,
        (f"%{search}%", f"%{search}%")
    ).fetchall()

    return render_template(
        "index.html",
        donations=donations,
        search=search
    )
@app.route("/donations")
@login_required
def donation():
    db = get_db()

    donations = db.execute(
        """
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        WHERE donations.status = 'Available'
        ORDER BY donations.created_at DESC
        """
    ).fetchall()

    return render_template(
        "donation.html",
        donations=donations
    )
# ---------------- EMAIL VERIFICATION ROUTE ----------------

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
        flash("Your email is already verified. Please login.", "success")
        return redirect(url_for("login"))

    db.execute(
        "UPDATE users SET email_verified = 1 WHERE email = ?",
        (email,)
    )

    db.commit()

    flash("Email verified successfully! You can now login.", "success")
    return redirect(url_for("login"))
@app.route("/register", methods=["GET", "POST"])
def register():

    if session.get("user_id"):
        return redirect(url_for("dashboard"))

    if request.method == "POST":

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm_password = request.form.get("confirm_password", "")

        # Check required fields
        if not name or not email or not password or not confirm_password:
            flash("All fields are required.", "error")
            return redirect(url_for("register"))

        # Password confirmation
        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(url_for("register"))

        # Minimum password length
        if len(password) < 8:
            flash("Password must contain at least 8 characters.", "error")
            return redirect(url_for("register"))

        # Strong password validation
        if not any(c.isupper() for c in password):
            flash("Password must contain an uppercase letter.", "error")
            return redirect(url_for("register"))

        if not any(c.islower() for c in password):
            flash("Password must contain a lowercase letter.", "error")
            return redirect(url_for("register"))

        if not any(c.isdigit() for c in password):
            flash("Password must contain a number.", "error")
            return redirect(url_for("register"))

        db = get_db()

        # Check whether email already exists
        existing_user = db.execute(
            "SELECT id FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if existing_user:
            flash("This email is already registered.", "error")
            return redirect(url_for("register"))

        # Hash password
        password_hash = generate_password_hash(password)

        # Create unverified account
        db.execute(
            """
            INSERT INTO users (name, email, password_hash, email_verified)
            VALUES (?, ?, ?, 0)
            """,
            (name, email, password_hash)
        )

        db.commit()

        # Send verification email
        try:
            send_verification_email(email)
            flash("Registration successful! Check your email to verify your account.", "success")

        except Exception:
            app.logger.exception("Verification email sending failed")
            flash("Account created, but email delivery failed. Try again later.", "warning")

        return redirect(url_for("login"))

    return render_template("register.html")
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form["email"].strip().lower()
        password = request.form["password"]

        db = get_db()

        user = db.execute(
            "SELECT * FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if user is None:
            flash("Invalid email or password.")
            return redirect(url_for("login"))

        if not check_password_hash(user["password_hash"], password):
            flash("Invalid email or password.")
            return redirect(url_for("login"))

        session.clear()
        session["user_id"] = user["id"]
        session["user_name"] = user["name"]

        flash("Login successful!")
        return redirect(url_for("dashboard"))

    return render_template("login.html")
@app.route("/dashboard")
@login_required
def dashboard():
    db = get_db()
    user_id = session["user_id"]

    donations = db.execute(
        """
        SELECT * FROM donations
        WHERE user_id = ?
        ORDER BY created_at DESC
        """,
        (user_id,)
    ).fetchall()

    stats = db.execute(
        """
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN status = 'Available' THEN 1 ELSE 0 END) AS available,
            SUM(CASE WHEN status = 'Collected' THEN 1 ELSE 0 END) AS collected,
            SUM(CASE WHEN status = 'Cancelled' THEN 1 ELSE 0 END) AS cancelled
        FROM donations
        WHERE user_id = ?
        """,
        (user_id,)
    ).fetchone()

    return render_template(
        "dashboard.html",
        donations=donations,
        stats=stats
    )
@app.route("/donations/new", methods=["GET", "POST"])
@login_required
def new_donation():
    if request.method == "POST":
        food_name = request.form["food_name"].strip()
        quantity = request.form["quantity"].strip()
        pickup_location = request.form["pickup_location"].strip()
        pickup_time = request.form["pickup_time"].strip()
        description = request.form["description"].strip()

        if not food_name or not quantity or not pickup_location or not pickup_time:
            flash("Please fill in all required fields.")
            return redirect(url_for("new_donation"))

        db = get_db()

        db.execute(
            """
            INSERT INTO donations
            (user_id, food_name, quantity, pickup_location,
             pickup_time, description)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                session["user_id"],
                food_name,
                quantity,
                pickup_location,
                pickup_time,
                description
            )
        )

        db.commit()

        flash("Food donation posted successfully!")
        return redirect(url_for("dashboard"))

    return render_template("new_donation.html")
@app.route("/donations/<int:donation_id>")
def donation_detail(donation_id):
    db = get_db()

    donation = db.execute(
        """
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        WHERE donations.id = ?
        """,
        (donation_id,)
    ).fetchone()

    if donation is None:
        flash("Donation not found.")
        return redirect(url_for("index"))

    return render_template(
        "donation_detail.html",
        donation=donation
    )
@app.route("/admin")
@login_required
def admin():
    db = get_db()
    user = db.execute(
        "SELECT email FROM users WHERE id = ?",
        (session["user_id"],)
    ).fetchone()

    if user["email"] != os.environ.get("TENASSHARE_ADMIN_EMAIL"):
        flash("Access denied. Admin only.")
        return redirect(url_for("dashboard"))

    donations = db.execute(
        """
        SELECT donations.*, users.name AS donor_name
        FROM donations
        JOIN users ON users.id = donations.user_id
        ORDER BY donations.created_at DESC
        """
    ).fetchall()

    return render_template("admin.html", donations=donations)
@app.route("/donations/<int:donation_id>/reopen", methods=["POST"])
@login_required
def reopen_donation(donation_id):
    db = get_db()

    donation = db.execute(
        "SELECT * FROM donations WHERE id = ?",
        (donation_id,)
    ).fetchone()

    if donation is None:
        flash("Donation not found.")
        return redirect(url_for("dashboard"))

    if donation["user_id"] != session["user_id"]:
        flash("You can only reopen your own donations.")
        return redirect(url_for("dashboard"))

    if donation["status"] != "Cancelled":
        flash("Only cancelled donations can be reopened.")
        return redirect(url_for("dashboard"))

    db.execute(
        "UPDATE donations SET status = 'Available' WHERE id = ?",
        (donation_id,)
    )

    db.commit()

    flash("Donation reopened successfully!")
    return redirect(url_for("dashboard"))
if __name__ == "__main__":
    init_db()
    app.run(debug=True)

def send_verification_email(email):
    token = generate_verification_token(email)

    verification_url = url_for(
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

Please verify your email address using the link below:

{verification_url}

This link expires in 1 hour.
"""

    mail.send(msg)


# PASTE BELOW HERE 👇

# ---------------- PASSWORD RESET TOKENS ----------------

def generate_reset_token(email):
    return verification_serializer.dumps(
        email,
        salt="tenasshare-password-reset"
    )


def verify_reset_token(token, max_age=1800):
    try:
        email = verification_serializer.loads(
            token,
            salt="tenasshare-password-reset",
            max_age=max_age
        )
        return email

    except (SignatureExpired, BadSignature):
        return None
# ---------------- LOGOUT ROUTE ----------------

@app.route("/logout", methods=["POST"])
def logout():

    session.clear()

    flash("You have been logged out successfully.", "success")
    return redirect(url_for("index"))