import sqlite3
from pathlib import Path
from flask import g, current_app


def get_db():
    if "db" not in g:
        db_path = current_app.config["DATABASE"]

        connection = sqlite3.connect(
            db_path,
            timeout=20,
            isolation_level=None
        )

        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 20000")

        g.db = connection

    return g.db


def close_db(error=None):
    db = g.pop("db", None)

    if db is not None:
        if db.in_transaction:
            db.rollback()
        db.close()


def init_db():
    database_path = Path(current_app.config["DATABASE"])
    database_path.parent.mkdir(parents=True, exist_ok=True)

    db = sqlite3.connect(
        database_path,
        timeout=20
    )

    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA journal_mode = WAL")
    db.execute("PRAGMA busy_timeout = 20000")

    db.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        email TEXT NOT NULL UNIQUE COLLATE NOCASE,
        password_hash TEXT,
        phone TEXT,
        email_verified INTEGER NOT NULL DEFAULT 0
            CHECK (email_verified IN (0,1)),
        kyc_status TEXT NOT NULL DEFAULT 'not_submitted'
            CHECK (kyc_status IN (
                'not_submitted','pending','approved','rejected'
            )),
        account_status TEXT NOT NULL DEFAULT 'active'
            CHECK (account_status IN (
                'active','suspended','blocked'
            )),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS otp_codes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL COLLATE NOCASE,
        purpose TEXT NOT NULL
            CHECK (purpose IN ('signup','reset_password')),
        code_hash TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 0,
        expires_at TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_otp_email_purpose
    ON otp_codes(email, purpose);

    CREATE TABLE IF NOT EXISTS login_attempts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        email TEXT NOT NULL COLLATE NOCASE,
        success INTEGER NOT NULL DEFAULT 0
            CHECK (success IN (0,1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    );

    CREATE INDEX IF NOT EXISTS idx_login_attempts_email
    ON login_attempts(email, created_at);

    CREATE TABLE IF NOT EXISTS donor_kyc (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL UNIQUE,
        legal_name TEXT NOT NULL,
        document_type TEXT NOT NULL,
        document_number_hash TEXT,
        document_path TEXT,
        address TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN ('pending','approved','rejected')),
        admin_notes TEXT,
        reviewed_by INTEGER,
        reviewed_at TEXT,
        submitted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
        FOREIGN KEY (reviewed_by) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_donor_kyc_status
    ON donor_kyc(status);

    CREATE TABLE IF NOT EXISTS organizations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        owner_user_id INTEGER NOT NULL,
        organization_name TEXT NOT NULL,
        organization_type TEXT NOT NULL,
        registration_number TEXT,
        address TEXT NOT NULL,
        latitude REAL,
        longitude REAL,
        contact_person TEXT,
        contact_phone TEXT,
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN (
                'pending','approved','rejected','suspended'
            )),
        verification_notes TEXT,
        reviewed_by INTEGER,
        reviewed_at TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (owner_user_id) REFERENCES users(id),
        FOREIGN KEY (reviewed_by) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_organizations_status
    ON organizations(status);

    CREATE TABLE IF NOT EXISTS organization_documents (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        organization_id INTEGER NOT NULL,
        document_type TEXT NOT NULL,
        file_path TEXT NOT NULL,
        uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (organization_id) REFERENCES organizations(id)
            ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS food_safety_agreements (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        agreement_type TEXT NOT NULL
            CHECK (agreement_type IN ('donor','receiver')),
        agreement_version TEXT NOT NULL,
        accepted INTEGER NOT NULL
            CHECK (accepted IN (0,1)),
        accepted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        ip_address TEXT,
        FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_safety_agreements_user
    ON food_safety_agreements(user_id, agreement_type);

    CREATE TABLE IF NOT EXISTS donations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        donor_id INTEGER NOT NULL,
        food_name TEXT NOT NULL,
        food_category TEXT NOT NULL,
        food_description TEXT,
        quantity TEXT NOT NULL,
        preparation_time TEXT,
        consume_by TEXT NOT NULL,
        storage_instructions TEXT,
        allergens TEXT,
        pickup_place TEXT NOT NULL,
        pickup_latitude REAL,
        pickup_longitude REAL,
        status TEXT NOT NULL DEFAULT 'available'
            CHECK (status IN (
                'available','reserved','in_delivery',
                'collected','expired','cancelled'
            )),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (donor_id) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_donations_status
    ON donations(status);

    CREATE INDEX IF NOT EXISTS idx_donations_donor
    ON donations(donor_id);

    CREATE INDEX IF NOT EXISTS idx_donations_expiry
    ON donations(consume_by);

    CREATE TABLE IF NOT EXISTS donation_images (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        donation_id INTEGER NOT NULL,
        image_path TEXT NOT NULL,
        is_primary INTEGER NOT NULL DEFAULT 0
            CHECK (is_primary IN (0,1)),
        uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (donation_id) REFERENCES donations(id)
            ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_donation_images_donation
    ON donation_images(donation_id);

    CREATE TABLE IF NOT EXISTS food_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        donation_id INTEGER NOT NULL,
        receiver_id INTEGER NOT NULL,
        donor_id INTEGER NOT NULL,
        request_message TEXT,
        delivery_mode TEXT NOT NULL DEFAULT 'receiver'
        CHECK ( delivery_mode IN ('donor','receiver')),
        delivery_address TEXT, 
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN (
                'pending','accepted','declined','cancelled','completed'
            )),
       
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (donation_id) REFERENCES donations(id),
        FOREIGN KEY (receiver_id) REFERENCES users(id),
        FOREIGN KEY (donor_id) REFERENCES users(id),
        UNIQUE (donation_id, receiver_id)
    );

    CREATE INDEX IF NOT EXISTS idx_requests_donor_status
    ON food_requests(donor_id, status);

    CREATE INDEX IF NOT EXISTS idx_requests_receiver
    ON food_requests(receiver_id);

    CREATE INDEX IF NOT EXISTS idx_requests_donation
    ON food_requests(donation_id);

    CREATE TABLE IF NOT EXISTS deliveries (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id INTEGER NOT NULL UNIQUE,
        volunteer_id INTEGER,
        pickup_place TEXT NOT NULL,
        pickup_latitude REAL,
        pickup_longitude REAL,
        destination TEXT NOT NULL,
        destination_latitude REAL,
        destination_longitude REAL,
        delivery_mode TEXT NOT NULL DEFAULT 'donor'
            CHECK (delivery_mode IN (
                'donor','receiver','volunteer','team'
            )),
        status TEXT NOT NULL DEFAULT 'pending'
            CHECK (status IN (
                'pending','assigned','picked_up','in_transit',
                'delivered','cancelled'
            )),
        tracking_enabled INTEGER NOT NULL DEFAULT 0
            CHECK (tracking_enabled IN (0,1)),
        started_at TEXT,
        completed_at TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (request_id) REFERENCES food_requests(id),
        FOREIGN KEY (volunteer_id) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_deliveries_status
    ON deliveries(status);

    CREATE INDEX IF NOT EXISTS idx_deliveries_volunteer
    ON deliveries(volunteer_id);

    CREATE TABLE IF NOT EXISTS delivery_locations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        delivery_id INTEGER NOT NULL,
        user_id INTEGER NOT NULL,
        latitude REAL NOT NULL,
        longitude REAL NOT NULL,
        recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (delivery_id) REFERENCES deliveries(id)
            ON DELETE CASCADE,
        FOREIGN KEY (user_id) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_delivery_location_latest
    ON delivery_locations(delivery_id, recorded_at);

    CREATE TABLE IF NOT EXISTS volunteers (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL UNIQUE,
        availability TEXT NOT NULL DEFAULT 'unavailable'
            CHECK (availability IN ('available','unavailable')),
        approved INTEGER NOT NULL DEFAULT 0
            CHECK (approved IN (0,1)),
        skills TEXT,
        service_area TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id)
            ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_volunteers_availability
    ON volunteers(availability, approved);

    CREATE TABLE IF NOT EXISTS conversations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        request_id INTEGER NOT NULL UNIQUE,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (request_id) REFERENCES food_requests(id)
            ON DELETE CASCADE
    );

    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        conversation_id INTEGER NOT NULL,
        sender_id INTEGER NOT NULL,
        message TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        read_at TEXT,
        FOREIGN KEY (conversation_id) REFERENCES conversations(id)
            ON DELETE CASCADE,
        FOREIGN KEY (sender_id) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_messages_conversation
    ON messages(conversation_id, id);

    CREATE TABLE IF NOT EXISTS notifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER NOT NULL,
        title TEXT NOT NULL,
        message TEXT NOT NULL,
        notification_type TEXT NOT NULL DEFAULT 'general',
        related_id INTEGER,
        is_read INTEGER NOT NULL DEFAULT 0
            CHECK (is_read IN (0,1)),
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (user_id) REFERENCES users(id)
            ON DELETE CASCADE
    );

    CREATE INDEX IF NOT EXISTS idx_notifications_user
    ON notifications(user_id, is_read);

    CREATE TABLE IF NOT EXISTS safety_reports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        donation_id INTEGER NOT NULL,
        request_id INTEGER,
        reporter_id INTEGER NOT NULL,
        donor_id INTEGER NOT NULL,
        report_type TEXT NOT NULL,
        description TEXT NOT NULL,
        symptoms TEXT,
        incident_time TEXT,
        status TEXT NOT NULL DEFAULT 'submitted'
            CHECK (status IN (
                'submitted','under_review','evidence_requested',
                'substantiated','unsubstantiated','inconclusive','closed'
            )),
        admin_notes TEXT,
        reviewed_by INTEGER,
        reviewed_at TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (donation_id) REFERENCES donations(id),
        FOREIGN KEY (request_id) REFERENCES food_requests(id),
        FOREIGN KEY (reporter_id) REFERENCES users(id),
        FOREIGN KEY (donor_id) REFERENCES users(id),
        FOREIGN KEY (reviewed_by) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_safety_reports_status
    ON safety_reports(status);

    CREATE INDEX IF NOT EXISTS idx_safety_reports_donor
    ON safety_reports(donor_id);

    CREATE TABLE IF NOT EXISTS safety_report_evidence (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        report_id INTEGER NOT NULL,
        file_path TEXT NOT NULL,
        description TEXT,
        uploaded_by INTEGER NOT NULL,
        uploaded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (report_id) REFERENCES safety_reports(id)
            ON DELETE CASCADE,
        FOREIGN KEY (uploaded_by) REFERENCES users(id)
    );

    CREATE TABLE IF NOT EXISTS outreach_cases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_by INTEGER NOT NULL,
        beneficiary_group TEXT,
        estimated_people INTEGER,
        description TEXT NOT NULL,
        location TEXT NOT NULL,
        latitude REAL,
        longitude REAL,
        status TEXT NOT NULL DEFAULT 'open'
            CHECK (status IN (
                'open','assigned','completed','cancelled'
            )),
        assigned_volunteer_id INTEGER,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (created_by) REFERENCES users(id),
        FOREIGN KEY (assigned_volunteer_id) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_outreach_status
    ON outreach_cases(status);

    CREATE TABLE IF NOT EXISTS outreach_donations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        outreach_case_id INTEGER NOT NULL,
        donation_id INTEGER NOT NULL,
        assigned_quantity TEXT,
        status TEXT NOT NULL DEFAULT 'assigned',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (outreach_case_id) REFERENCES outreach_cases(id),
        FOREIGN KEY (donation_id) REFERENCES donations(id)
    );

    CREATE TABLE IF NOT EXISTS audit_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        actor_id INTEGER,
        action TEXT NOT NULL,
        entity_type TEXT NOT NULL,
        entity_id INTEGER,
        details TEXT,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        FOREIGN KEY (actor_id) REFERENCES users(id)
    );

    CREATE INDEX IF NOT EXISTS idx_audit_logs_created
    ON audit_logs(created_at);
    """)

    # Add account_type to existing databases without deleting user data.
    # Add GPS coordinates to existing donations tables.
    # This preserves all existing donation records.

    donation_columns = {
        row[1]
        for row in db.execute(
            "PRAGMA table_info(donations)"
        ).fetchall()
    }

    if "pickup_latitude" not in donation_columns:
        db.execute("""
            ALTER TABLE donations
            ADD COLUMN pickup_latitude REAL
        """)

    if "pickup_longitude" not in donation_columns:
        db.execute("""
            ALTER TABLE donations
            ADD COLUMN pickup_longitude REAL
        """)
    # Existing users will receive the default value 'donor'.
    user_columns = {
        row[1]
        for row in db.execute("PRAGMA table_info(users)").fetchall()
    }

    if "account_type" not in user_columns:
        db.execute("""
            ALTER TABLE users
            ADD COLUMN account_type TEXT NOT NULL DEFAULT 'donor'
        """)
    request_columns = {
        row[1]
        for row in db.execute(
            "PRAGMA table_info(food_requests)"
        ).fetchall()
    }

    if "delivery_mode" not in request_columns:
        db.execute("""
            ALTER TABLE food_requests
            ADD COLUMN delivery_mode TEXT NOT NULL DEFAULT 'receiver'
            CHECK (delivery_mode IN ('donor', 'receiver'))
        """)

    if "delivery_address" not in request_columns:
        db.execute("""
            ALTER TABLE food_requests
            ADD COLUMN delivery_address TEXT
        """)

    if "delivery_adress" in request_columns:
        db.execute("""
            UPDATE food_requests
            SET delivery_address = delivery_adress
            WHERE delivery_address IS NULL
              AND delivery_adress IS NOT NULL
        """)
    db.commit()
    db.close()