import os
import re
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="tenasshare-test-"))
os.environ["SECRET_KEY"] = "92cf98fc7ae31102862fa8885b4297e6b868fcd9b0f2884113d21e2883976f1e"
os.environ["DATABASE_PATH"] = str(TMP / "app.db")
os.environ["ADMIN_EMAIL"] = "sshaaru@70gmail.com"
os.environ["TENASSHARE_EMAIL"] = "sshaaru@70gmail.com"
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
        payload = self.client.get("/api/donations?q=Vegetable").get_json()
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
        self.assertEqual(donor.get("/admin").status_code, 403)
        self.assertEqual(admin.get("/admin").status_code, 200)

    # ------------------------------------------------------------ helpers
    def post_html(self, client, path, **data):
        data.update(
            csrf_token=csrf_token(client.get("/dashboard")),
            response_format="html",
        )
        return client.post(path, data=data, follow_redirects=True)

    def query(self, sql, params=()):
        with self.app.app_context():
            return get_db().execute(sql, params).fetchall()

    def make_verified_donor(self, email):
        with self.app.app_context():
            db = get_db()
            uid = db.execute(
                "SELECT id FROM users WHERE email = ?", (email,)
            ).fetchone()["id"]
            db.execute("UPDATE users SET kyc_status = 'approved' WHERE id = ?", (uid,))
            db.execute(
                "INSERT INTO donor_kyc (user_id, legal_name, document_type, status) "
                "VALUES (?, 'Test Donor', 'id', 'approved')",
                (uid,),
            )

    def create_donation(self, donor, name, category="Cooked Meals"):
        response = donor.post(
            "/api/donations/create",
            data={
                "csrf_token": csrf_token(donor.get("/api/donations/create")),
                "food_name": name,
                "category": category,
                "quantity": "3 boxes",
                "prepared_at": "2020-01-01T08:00",
                "expiry_time": "2099-01-01T10:00",
                "pickup_location": "Kochi Fort",
                "food_safety_confirmed": "yes",
            },
            content_type="multipart/form-data",
            follow_redirects=True,
        )
        self.assertIn("published successfully", response.get_data(as_text=True))
        return self.query(
            "SELECT id FROM donations WHERE food_name = ?", (name,)
        )[0]["id"]

    def request_id(self, donation_id, email):
        return self.query(
            "SELECT fr.id FROM food_requests fr JOIN users u ON u.id = fr.receiver_id "
            "WHERE fr.donation_id = ? AND u.email = ?",
            (donation_id, email),
        )[0]["id"]

    def donation_status(self, donation_id):
        return self.query(
            "SELECT status FROM donations WHERE id = ?", (donation_id,)
        )[0]["status"]

    def request_status(self, request_id):
        return self.query(
            "SELECT status FROM food_requests WHERE id = ?", (request_id,)
        )[0]["status"]

    # ------------------------------------------------------------- tests
    def test_request_workflow_and_notifications(self):
        donor, one, two = (self.app.test_client() for _ in range(3))

        with patch("auth.secrets.randbelow", return_value=123456):
            self.signup(donor, "Wf Donor", "wf.donor@example.com")
            self.signup(one, "Wf One", "wf.one@example.com")
            self.signup(two, "Wf Two", "wf.two@example.com")
        for client, email in ((donor, "wf.donor@example.com"),
                              (one, "wf.one@example.com"),
                              (two, "wf.two@example.com")):
            self.login(client, email, "password123")
        self.make_verified_donor("wf.donor@example.com")

        donation_id = self.create_donation(donor, "Workflow soup")

        # Anonymous visitors never see the exact pickup address.
        anonymous = self.client.get(f"/api/donations/{donation_id}").get_json()
        self.assertIsNone(anonymous["donation"]["pickup_place"])
        self.assertNotIn("Kochi Fort", self.client.get("/donations").get_data(as_text=True))
        self.assertIn(
            "Kochi Fort",
            one.get(f"/donations/{donation_id}").get_data(as_text=True),
        )

        # Two receivers ask; donor is notified and sees both.
        for client in (one, two):
            self.post_html(client, "/api/requests", donation_id=donation_id,
                           request_message="Please")
        alerts = donor.get("/notifications").get_data(as_text=True)
        self.assertIn("New food request", alerts)
        received = donor.get("/received-requests").get_data(as_text=True)
        self.assertIn("Wf One", received)
        self.assertIn("Wf Two", received)

        one_req = self.request_id(donation_id, "wf.one@example.com")
        two_req = self.request_id(donation_id, "wf.two@example.com")

        # Receivers cannot act on the donor's requests.
        forbidden = self.post_html(one, f"/api/requests/{two_req}/accept")
        self.assertIn("Request not found", forbidden.get_data(as_text=True))
        self.assertEqual(self.request_status(two_req), "pending")

        # Accept one: donation reserved, the other request declined.
        accepted = self.post_html(donor, f"/api/requests/{one_req}/accept")
        self.assertIn("accepted", accepted.get_data(as_text=True))
        self.assertEqual(self.donation_status(donation_id), "reserved")
        self.assertEqual(self.request_status(two_req), "declined")
        self.assertIn("Request accepted", one.get("/notifications").get_data(as_text=True))
        self.assertIn("Kochi Fort", one.get("/my-requests").get_data(as_text=True))

        # Receiver cancels: food goes back to the pool and can be re-requested.
        self.post_html(one, f"/api/requests/{one_req}/cancel")
        self.assertEqual(self.donation_status(donation_id), "available")
        self.assertEqual(self.request_status(one_req), "cancelled")
        self.post_html(one, "/api/requests", donation_id=donation_id)
        self.assertEqual(self.request_status(one_req), "pending")

        # Accept again and confirm handover.
        self.post_html(donor, f"/api/requests/{one_req}/accept")
        self.post_html(donor, f"/api/requests/{one_req}/complete")
        self.assertEqual(self.donation_status(donation_id), "collected")
        self.assertEqual(self.request_status(one_req), "completed")

        # Donor cancels a second donation: open requests are closed.
        second = self.create_donation(donor, "Workflow bread", "Bakery")
        self.post_html(two, "/api/requests", donation_id=second)
        two_second = self.request_id(second, "wf.two@example.com")
        self.post_html(donor, f"/api/donations/{second}/cancel")
        self.assertEqual(self.donation_status(second), "cancelled")
        self.assertEqual(self.request_status(two_second), "cancelled")

        # Search and category filters on the public listing.
        third = self.create_donation(donor, "Workflow mangoes", "Fruits")
        fruit = self.client.get("/donations?category=Fruits").get_data(as_text=True)
        self.assertIn("Workflow mangoes", fruit)
        self.assertNotIn("Workflow soup", fruit)
        found = self.client.get("/donations?q=mango").get_data(as_text=True)
        self.assertIn("Workflow mangoes", found)
        self.assertEqual(self.donation_status(third), "available")

    def test_expired_donations_are_swept(self):
        donor = self.app.test_client()
        with patch("auth.secrets.randbelow", return_value=123456):
            self.signup(donor, "Exp Donor", "exp.donor@example.com")
        self.login(donor, "exp.donor@example.com", "password123")
        self.make_verified_donor("exp.donor@example.com")
        donation_id = self.create_donation(donor, "Expiring stew")

        with self.app.app_context():
            get_db().execute(
                "UPDATE donations SET consume_by = '2000-01-01 00:00:00' WHERE id = ?",
                (donation_id,),
            )
        self.assertNotIn("Expiring stew", self.client.get("/donations").get_data(as_text=True))
        self.assertEqual(self.donation_status(donation_id), "expired")

    def test_admin_console_and_suspension(self):
        admin, donor, victim = (self.app.test_client() for _ in range(3))
        previous = self.app.config["ADMIN_EMAIL"]
        self.app.config["ADMIN_EMAIL"] = "wf.admin@example.com"
        try:
            with patch("auth.secrets.randbelow", return_value=123456):
                self.signup(admin, "Wf Admin", "wf.admin@example.com")
                self.signup(donor, "Plain User", "plain@example.com")
                self.signup(victim, "Victim User", "victim@example.com")
            self.login(admin, "wf.admin@example.com", "password123")
            self.login(donor, "plain@example.com", "password123")
            self.login(victim, "victim@example.com", "password123")

            for path in ("/admin", "/admin/", "/admin/kyc", "/admin/donations",
                         "/admin/requests", "/admin/users"):
                response = admin.get(path)
                self.assertEqual(response.status_code, 200, path)
            self.assertEqual(donor.get("/admin/users").status_code, 403)
            self.assertEqual(self.client.get("/admin/users").status_code, 302)

            victim_id = self.query(
                "SELECT id FROM users WHERE email = 'victim@example.com'"
            )[0]["id"]
            self.assertEqual(victim.get("/dashboard").status_code, 200)

            token = csrf_token(admin.get("/admin/users"))
            admin.post(
                f"/admin/users/{victim_id}/status",
                data={"csrf_token": token, "status": "suspended"},
            )
            # Suspension ends the live session immediately.
            self.assertEqual(victim.get("/dashboard").status_code, 302)
            self.assertIn("restricted", self.login_attempt(
                victim, "victim@example.com", "password123"
            ))
        finally:
            self.app.config["ADMIN_EMAIL"] = previous

    def test_error_pages_and_security_headers(self):
        missing = self.client.get("/no-such-page")
        self.assertEqual(missing.status_code, 404)
        self.assertIn("Page not found", missing.get_data(as_text=True))
        self.assertEqual(self.client.get("/api/nope").get_json()["success"], False)
        headers = self.client.get("/").headers
        self.assertIn("default-src 'self'", headers["Content-Security-Policy"])
        self.assertEqual(headers["X-Frame-Options"], "DENY")

    def login_attempt(self, client, email, password):
        page = client.get("/login")
        return client.post(
            "/login",
            data={"csrf_token": csrf_token(page), "email": email, "password": password},
            follow_redirects=True,
        ).get_data(as_text=True)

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
