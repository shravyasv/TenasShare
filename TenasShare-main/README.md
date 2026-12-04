# TenasShare

A community food-sharing web app. Verified donors list surplus food, receivers
request it, and donors accept, decline and confirm handovers. Built with Flask
and SQLite.

## Features

- **Accounts**: email OTP verification, password reset, login rate limiting,
  7-day sessions, instant effect when an admin suspends an account
- **Donor verification (KYC)**: ID document upload (private storage), document
  number stored only as an HMAC hash, admin review with notes
- **Donations**: photo upload with content-type checks, food-safety agreement,
  expiry handling (stale listings are auto-marked `expired`), cancel anytime
- **Requests**: request / accept / decline / cancel / mark collected, with
  automatic handling of competing requests and re-requesting after a cancel
- **Privacy**: exact pickup address is hidden from anonymous visitors, and from
  receivers until their request is accepted
- **Alerts**: in-app notifications for every request and verification event
- **Browse**: search, category filter and pagination
- **Admin console** (`/admin`): overview, KYC history, donations, requests, and
  user suspend/reactivate (all actions are audit-logged)
- **Security**: CSRF protection, CSP and other security headers, parameterised
  SQL, validated uploads, friendly error pages

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env             # then edit SECRET_KEY, email settings, ADMIN_EMAIL
python app.py                    # http://127.0.0.1:5000
```

Register with the email you set as `ADMIN_EMAIL` to get the admin console.

### Gmail setup for OTP emails

Turn on 2-step verification for the Gmail account, create an **App Password**,
and put it in `TENASSHARE_EMAIL_PASSWORD`. Without working mail settings,
registration and password reset cannot send codes.

## How it works

1. Register, verify the email OTP, set a password.
2. Submit donor verification at **Dashboard → Open verification**; the admin
   approves it from `/admin`.
3. Approved donors publish food from **Donate Food**.
4. Anyone logged in can request a donation; the donor sees it under
   **Received** and accepts or declines.
5. On acceptance the receiver sees the pickup address; after handover the donor
   clicks **Mark as collected**.

## Project layout

| File | Purpose |
| --- | --- |
| `app.py` | Application factory, error pages, security headers |
| `config.py` | Settings from environment variables |
| `helpers.py` | Login/admin decorators, notifications, expiry sweep |
| `database.py` | SQLite connection and schema |
| `auth.py` | Register, OTP, login, password reset |
| `kyc.py` | Donor verification API |
| `donations.py` | Donation API (create, list, edit, cancel) |
| `food_requests.py` | Request workflow API |
| `admin.py` | Admin console |
| `pages.py` | Server-rendered pages |
| `templates/`, `static/` | Jinja templates and CSS |
| `tests/` | Test suite |

## Tests

```bash
python -m unittest discover -s tests -v
```

## JSON API (session cookie + `X-CSRFToken` header for writes)

| Method & path | Description |
| --- | --- |
| `GET /api/donations` | List (`q`, `category`, `page`, `per_page`) |
| `POST /api/donations` | Create (multipart form) |
| `PUT /api/donations/<id>` | Edit own available donation |
| `POST /api/donations/<id>/cancel` | Cancel own donation |
| `POST /api/requests` | Request a donation |
| `POST /api/requests/<id>/accept` / `decline` / `complete` | Donor actions |
| `POST /api/requests/<id>/cancel` | Receiver cancels |
| `GET /api/requests/my` / `received` | List requests |
| `GET /api/kyc/status` | Current verification status |
| `GET /health` | Health check |

Times are stored and shown in UTC.

## Deploying

Set `FLASK_DEBUG=False`, `COOKIE_SECURE=True`, a strong `SECRET_KEY`, and run
behind HTTPS with a production server, for example
`gunicorn -w 2 app:app` (Linux/macOS). Back up `instance/tenasshare.db` and
`uploads/`.

## Known limitations / next ideas

- SQLite suits a single server; move to PostgreSQL to scale out
- Email is only used for OTPs; request alerts are in-app only
- Volunteer delivery, chat and safety-report tables exist in the schema but
  have no screens yet
