import os
from pathlib import Path
from datetime import timedelta
from dotenv import load_dotenv

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


class Config:
    SECRET_KEY = os.getenv("SECRET_KEY")
    ADMIN_EMAIL = os.getenv("ADMIN_EMAIL", "").strip().lower()

    if not SECRET_KEY:
        raise RuntimeError("SECRET_KEY is missing in .env")

    DATABASE = Path(
        os.getenv(
            "DATABASE_PATH",
            str(BASE_DIR / "instance" / "tenasshare.db")
        )
    )

    MAX_CONTENT_LENGTH = 10 * 1024 * 1024

    ALLOWED_IMAGE_EXTENSIONS = {
        "jpg",
        "jpeg",
        "png",
        "webp"
    }

    FOOD_UPLOAD_FOLDER = BASE_DIR / "uploads" / "food"
    PRIVATE_UPLOAD_FOLDER = BASE_DIR / "uploads" / "private"

    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = (
        os.getenv("COOKIE_SECURE", "False").lower() == "true"
    )

    PERMANENT_SESSION_LIFETIME = timedelta(days=7)

    MAIL_SERVER = os.getenv("MAIL_SERVER", "smtp.gmail.com")
    MAIL_PORT = int(os.getenv("MAIL_PORT", 587))
    MAIL_USE_TLS = os.getenv("MAIL_USE_TLS", "True").lower() == "true"
    MAIL_USE_SSL = os.getenv("MAIL_USE_SSL", "False").lower() == "true"

    MAIL_USERNAME = os.getenv("TENASSHARE_EMAIL")
    MAIL_PASSWORD = os.getenv("TENASSHARE_EMAIL_PASSWORD")
    MAIL_DEFAULT_SENDER = os.getenv("TENASSHARE_EMAIL")