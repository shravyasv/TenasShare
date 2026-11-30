import os
from pathlib import Path
from auth import auth_bp
from flask import Flask, flash, jsonify, redirect, request, url_for
from donations import donations_bp
from config import Config
from extensions import mail, csrf
from database import init_db, close_db
from requests import requests_bp
from kyc import kyc_bp
from pages import register_pages
from admin import admin_bp
def create_app(test_config=None):

    app = Flask(__name__, instance_relative_config=True)

    app.config.from_object(Config)

    if test_config:
        app.config.update(test_config)

    # Create required directories
    Path(app.instance_path).mkdir(parents=True, exist_ok=True)

    Path(app.config["FOOD_UPLOAD_FOLDER"]).mkdir(
        parents=True, exist_ok=True
    )

    Path(app.config["PRIVATE_UPLOAD_FOLDER"]).mkdir(
        parents=True, exist_ok=True
    )

    # Initialize extensions
    mail.init_app(app)
    csrf.init_app(app)
    app.register_blueprint(auth_bp)
    app.register_blueprint(kyc_bp)
    app.register_blueprint(donations_bp)
    app.register_blueprint(requests_bp)
    app.register_blueprint(admin_bp)
    register_pages(app)

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        return response

    # Database
    with app.app_context():
        init_db()

    app.teardown_appcontext(close_db)

    # Health check
    @app.route("/health")
    def health():
        return jsonify({
            "status": "online",
            "application": "TenasShare",
            "message": "Backend is running"
        }), 200

    # File size error
    @app.errorhandler(413)
    def file_too_large(error):
        if request.path.endswith("/create"):
            flash("File is too large. Maximum upload size is 10 MB.", "error")
            return redirect(url_for("donations.create_donation"))

        return jsonify({
            "error": "File is too large. Maximum upload size is 10 MB."
        }), 413

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host="127.0.0.1",
        port=5000,
        debug=os.getenv("FLASK_DEBUG", "False").lower() == "true"
    )