"""TenasShare application factory."""
import logging
import os
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, session, url_for, flash

from admin import admin_bp
from auth import auth_bp
from config import Config
from database import close_db, get_db, init_db
from donations import donations_bp
from extensions import csrf, mail, socketio
from food_requests import requests_bp
from helpers import is_admin
from kyc import kyc_bp
from pages import register_pages


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    logging.basicConfig(
        level=app.config.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    for folder in (
        app.instance_path,
        app.config["FOOD_UPLOAD_FOLDER"],
        app.config["PRIVATE_UPLOAD_FOLDER"],
    ):
        Path(folder).mkdir(parents=True, exist_ok=True)

    mail.init_app(app)
    csrf.init_app(app)
    socketio.init_app(app)
    for blueprint in (
        auth_bp, kyc_bp, donations_bp, requests_bp, admin_bp
    ):
        app.register_blueprint(blueprint)
    register_pages(app)

    with app.app_context():
        init_db()

    app.teardown_appcontext(close_db)

    @app.before_request
    def enforce_account_status():
        """Suspension/blocking takes effect immediately, not at next login."""
        user_id = session.get("user_id")
        if not user_id or request.endpoint == "static":
            return None

        row = get_db().execute(
            "SELECT account_status FROM users WHERE id = ?", (user_id,)
        ).fetchone()

        if row is None or row["account_status"] != "active":
            session.clear()
            if request.path.startswith("/api/"):
                return jsonify(
                    {"success": False, "message": "Login required."}
                ), 401
            flash("Your session has ended. Please log in again.", "warning")
            return redirect(url_for("auth.login"))
        return None

    @app.context_processor
    def template_globals():
        unread = 0
        account_type = None
        user_id = session.get("user_id")

        if user_id:
            db = get_db()

            unread = db.execute(
                "SELECT COUNT(*) FROM notifications "
                "WHERE user_id = ? AND is_read = 0",
                (user_id,),
            ).fetchone()[0]

            user = db.execute(
                "SELECT account_type FROM users WHERE id = ?",
                (user_id,),
            ).fetchone()

            if user:
                account_type = user["account_type"]

        return {
            "unread_notifications": unread,
            "is_admin_user": is_admin(),
            "account_type": account_type,
        }
    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://unpkg.com; "
            "style-src 'self' 'unsafe-inline' https://unpkg.com; "
            "img-src 'self' data: https://*.tile.openstreetmap.org https://unpkg.com; "
            "connect-src 'self' ws: wss:; "
            "form-action 'self'; frame-ancestors 'none'"
        )
        if app.config.get("SESSION_COOKIE_SECURE"):
            response.headers["Strict-Transport-Security"] = (
                "max-age=31536000; includeSubDomains"
            )
        return response

    @app.route("/health")
    def health():
        return jsonify({
            "status": "online",
            "application": "TenasShare",
            "message": "Backend is running",
        }), 200

    def wants_json_error():
        return request.path.startswith("/api/") or request.path == "/health"

    def render_error(code, title, message):
        if wants_json_error():
            return jsonify({"success": False, "message": message}), code
        return render_template(
            "error.html", code=code, title=title, message=message
        ), code

    @app.errorhandler(400)
    def bad_request(error):
        return render_error(
            400, "Request could not be verified",
            "Your session or form expired. Go back, refresh the page and try again.",
        )

    @app.errorhandler(403)
    def forbidden(error):
        return render_error(
            403, "Access denied", "You do not have permission to view this page."
        )

    @app.errorhandler(404)
    def not_found(error):
        return render_error(
            404, "Page not found", "The page you are looking for does not exist."
        )

    @app.errorhandler(413)
    def file_too_large(error):
        message = "File is too large. Maximum upload size is 10 MB."
        if request.path.endswith("/create"):
            flash(message, "error")
            return redirect(url_for("donations.create_donation"))
        return render_error(413, "File too large", message)

    @app.errorhandler(500)
    def server_error(error):
        return render_error(
            500, "Something went wrong",
            "An unexpected error occurred. Please try again later.",
        )

    return app


app = create_app()


if __name__ == "__main__":
    socketio.run(
        app,
        host="127.0.0.1",
        port=int(os.getenv("PORT", 5000)),
        debug=app.config.get("DEBUG", False),
    )
