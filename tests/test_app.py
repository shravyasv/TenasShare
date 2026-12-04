import os
import re
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="tenasshare-test-"))
os.environ["SECRET_KEY"] = "unit-test-secret-key"
os.environ["DATABASE_PATH"] = str(TMP / "app.db")
os.environ["ADMIN_EMAIL"] = "admin@example.com"
os.environ["TENASSHARE_EMAIL"] = "noreply@example.com"
os.environ["COOKIE_SECURE"] = "False"
os.environ["FLASK_DEBUG"] = "False"

from app import create_app
from database import get_db


PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
    b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00"
    b"\x00\x0cIDATx\x9cc\xf8\xcf\xc0\x00\x00\x00\x03\x00\x01"
    b"\x00\x05\xfe\x02\xfe\x00\x00\x00\x00IEND\xaeB`\x82"
)


def csrf_token(response_or_html):
    if not isinstance(response_or_html, str):
        response_or_html = response_or_html.get_data(as_text=True)
    match = re.search(r'name="csrf_token" value="([^"]+)"', response_or_html)
    if not match:
        raise AssertionError(response_or_html[:800])
    return match.group(1)


class TenaShareTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app({
            "TESTING": True,
            "MAIL_SUPPRESS_SEND": True,
            "DATABASE": str(TMP / "app.db"),
            "FOOD_UPLOAD_FOLDER": str(TMP / "food"),
            "PRIVATE_UPLOAD_FOLDER": str(TMP / "private"),
        })
        cls.client = cls.app.test_client()

    def test_health_home_and_static_css(self):
        health = self.client.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.get_json()["status"], "online")

        home = self.client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("text/html", home.content_type)
        body = home.get_data(as_text=True)
        self.assertIn("another chance", body)
        self.assertIn("static/style.css", body)

        css = self.client.get("/static/style.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn(".navbar", css.get_data(as_text=True))

    def test_public_pages_and_auth_guards(self):
        for path in ("/login", "/register", "/forgot-password", "/donations"):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200, path)
            self.assertIn("text/html", response.content_type)

        dashboard = self.client.get("/dashboard")
        self.assertEqual(dashboard.status_code, 302)
        self.assertIn("/login", dashboard.headers["Location"])

        api = self.client.get("/api/donations")
        self.assertEqual(api.status_code, 200)
        self.assertTrue(api.get_json()["success"])

        kyc = self.client.get("/api/kyc/status")
        self.assertEqual(kyc.status_code, 401)

        missing = self.client.post("/api/donations", data={"food_name": "Rice"})
        self.assertEqual(missing.status_code, 400)

    def test_signup_login_reset_kyc_donation_and_request(self):
        donor = self.app.test_client()
        receiver = self.app.test_client()
        admin = self.app.test_client()

        with patch("auth.secrets.randbelow", return_value=123456):
            self.signup(donor, "Asha Donor", "asha@example.com")
            self.signup(receiver, "Ravi Receiver", "ravi@example.com")
            self.signup(admin, "Admin User", "admin@example.com")

            forgot = donor.get("/forgot-password")
            reset = donor.post(
                "/forgot-password",
                data={
                    "csrf_token": csrf_token(forgot),
                    "email": "asha@example.com",
                },
                follow_redirects=True,
            )
            self.assertIn("Reset code", reset.get_data(as_text=True))
            donor.post(
                "/reset-password",
                data={
                    "csrf_token": csrf_token(reset),
                    "otp": "123456",
                    "password": "new-password-1",
                    "confirm_password": "new-password-1",
                },
                follow_redirects=True,
            )

        self.login(donor, "asha@example.com", "new-password-1")
        kyc_form = donor.get("/kyc")
        self.assertEqual(kyc_form.status_code, 200)
        self.assertIn("Donor verification", kyc_form.get_data(as_text=True))
        self.login(receiver, "ravi@example.com", "password123")
        self.login(admin, "admin@example.com", "password123")

        blocked = donor.get("/api/donations/create")
        self.assertEqual(blocked.status_code, 200)
        donation_form = donor.post(
            "/api/donations/create",
            data={
                "csrf_token": csrf_token(blocked),
                "food_name": "Vegetable rice",
                "category": "Cooked Meals",
                "quantity": "4 boxes",
                "description": "Fresh rice",
                "prepared_at": "2020-01-01T08:00",
                "expiry_time": "2099-01-01T10:00",
                "pickup_location": "Kochi",
                "food_safety_confirmed": "yes",
                "food_image": (BytesIO(PNG), "meal.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn(
            "Donor KYC approval is required",
            donation_form.get_data(as_text=True),
        )

        kyc_page = donor.get("/dashboard")
        submitted = donor.post(
            "/api/kyc/submit",
            data={
                "csrf_token": csrf_token(kyc_page),
                "legal_name": "Asha Donor",
                "document_type": "aadhaar",
                "document_number": "ABC123456",
                "address": "Kochi",
                "document": (BytesIO(PNG), "id.png"),
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(submitted.status_code, 201, submitted.get_data(as_text=True))

        with self.app.app_context():
            record = get_db().execute(
                "SELECT document_number_hash FROM donor_kyc WHERE legal_name = ?",
                ("Asha Donor",),
            ).fetchone()
        self.assertNotEqual(record["document_number_hash"], "ABC123456")
        self.assertEqual(len(record["document_number_hash"]), 64)

        pending = admin.get("/api/kyc/admin/pending")
        self.assertEqual(pending.status_code, 200)
        kyc_id = pending.get_json()[0]["id"]
        review = admin.post(
            f"/api/kyc/admin/{kyc_id}/review",
            json={"status": "approved", "notes": "Looks valid"},
            headers={"X-CSRFToken": csrf_token(admin.get("/dashboard"))},
        )
        self.assertEqual(review.status_code, 200, review.get_data(as_text=True))

        created = donor.post(
            "/api/donations/create",
            data={
                "csrf_token": csrf_token(donor.get("/api/donations/create")),
                "food_name": "Vegetable rice",
                "category": "Cooked Meals",
                "quantity": "4 boxes",
                "description": "Fresh rice",
                "prepared_at": "2020-01-01T08:00",
                "expiry_time": "2099-01-01T10:00",
                "pickup_location": "Kochi",
                "food_safety_confirmed": "yes",
                "food_image": (BytesIO(PNG), "meal.png"),
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("published successfully", created.get_data(as_text=True))

        listing = self.client.get("/donations")
        self.assertIn("Vegetable rice", listing.get_data(as_text=True))
        payload = self.client.get("/api/donations").get_json()
        donation = payload["donations"][0]
        self.assertEqual(donation["food_name"], "Vegetable rice")
        image = donor.get(donation["images"][0]["image"])
        self.assertEqual(image.status_code, 200)
        self.assertIn("image/", image.content_type)

        detail = receiver.get(f"/donations/{donation['id']}")
        self.assertEqual(detail.status_code, 200)
        requested = receiver.post(
            "/api/requests",
            data={
                "csrf_token": csrf_token(detail),
                "response_format": "html",
                "donation_id": donation["id"],
                "request_message": "I can collect this today.",
            },
            follow_redirects=True,
        )
        body = requested.get_data(as_text=True)
        self.assertIn("My Requests", body)
        self.assertIn("Vegetable rice", body)

        api_request = receiver.post(
            "/api/requests",
            json={
                "donation_id": donation["id"],
                "request_message": "again",
            },
            headers={"X-CSRFToken": csrf_token(receiver.get("/my-requests"))},
        )
        self.assertEqual(api_request.status_code, 409)

        mine = donor.get("/my-donations")
        self.assertIn("Vegetable rice", mine.get_data(as_text=True))
        self.assertEqual(donor.get("/admin").status_code, 302)
        self.assertEqual(admin.get("/admin").status_code, 200)

    def signup(self, client, username, email):
        register = client.get("/register")
        verified = client.post(
            "/register",
            data={
                "csrf_token": csrf_token(register),
                "username": username,
                "email": email,
            },
            follow_redirects=True,
        )
        self.assertIn("Verify your email", verified.get_data(as_text=True))
        password_page = client.post(
            "/verify-signup",
            data={"csrf_token": csrf_token(verified), "otp": "123456"},
            follow_redirects=True,
        )
        self.assertIn("Set your password", password_page.get_data(as_text=True))
        done = client.post(
            "/set-password",
            data={
                "csrf_token": csrf_token(password_page),
                "password": "password123",
                "confirm_password": "password123",
            },
            follow_redirects=True,
        )
        self.assertIn("Forgot password", done.get_data(as_text=True))

    def login(self, client, email, password):
        page = client.get("/login")
        response = client.post(
            "/login",
            data={
                "csrf_token": csrf_token(page),
                "email": email,
                "password": password,
            },
            follow_redirects=True,
        )
        self.assertIn("Donate Food", response.get_data(as_text=True))
        return response


if __name__ == "__main__":
    unittest.main()
