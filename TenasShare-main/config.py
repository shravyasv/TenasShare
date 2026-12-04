"""Application configuration, loaded from environment variables / .env."""
import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


def _flag(name, default="False"):
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY")

    if not SECRET_KEY:
        raise RuntimeError(
            "SECRET_KEY is missing. Copy .env.example to .env and set it."
        )

    DATABASE = Path(
        os.getenv("DATABASE_PATH", str(BASE_DIR / "instance" / "tenasshare.db"))
    )

    ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()

    MAX_CONTENT_LENGTH = 10 * 1024 * 1024
    ALLOWED_IMAGE_EXTENSIONS = {"jpg", "jpeg", "png", "webp"}
    FOOD_UPLOAD_FOLDER = BASE_DIR / "uploads" / "food"
    PRIVATE_UPLOAD_FOLDER = BASE_DIR / "uploads" / "private"

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _flag("COOKIE_SECURE")
    PERMANENT_SESSION_LIFETIME = timedelta(days=7)

    MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = int(os.getenv("MAIL_PORT", 587))
    MAIL_USE_TLS = _flag("MAIL_USE_TLS", "True")
    MAIL_USE_SSL = _flag("MAIL_USE_SSL")
    MAIL_USERNAME = os.getenv("TENASSHARE_EMAIL")
    MAIL_PASSWORD = os.getenv("TENASSHARE_EMAIL_PASSWORD")
    MAIL_DEFAULT_SENDER = os.getenv("TENASSHARE_EMAIL")

    DEBUG = _flag("FLASK_DEBUG")
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()
