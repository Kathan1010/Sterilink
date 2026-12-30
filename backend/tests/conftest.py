"""Test fixtures: a throwaway PostgreSQL database built from the real
database/schema.sql + database/triggers.sql, so every test runs against the
actual constraints and triggers (nothing is mocked)."""
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from app.auth import hash_password  # noqa: E402
from app.config import settings  # noqa: E402

TEST_DB = "sterilink_test"
# Fixed simulated "now" so scheduling assertions are deterministic.
NOW = datetime(2031, 3, 3, 8, 0, tzinfo=timezone.utc)

TABLES = ("audit_log, notification_reads, user_settings, notifications, batch_contents, sterilisation_batches, scheduled_operations, "
          "patients, procedure_requirements, autoclaves, equipments, sterilisation_processes, procedures, users")


def _with_db(url: str, dbname: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{dbname}"))


@pytest.fixture(scope="session", autouse=True)
def test_database():
    original = settings.database_url
    # Tests create, own and drop a throwaway database and load the schema, which
    # needs the superuser (the least-privilege runtime role cannot). Use
    # ADMIN_DATABASE_URL, falling back to DATABASE_URL for setups that still run
    # the app as a superuser.
    base = settings.admin_database_url or settings.database_url
    # Isolate the MongoDB event log too, so tests never touch the real
    # sterilink_events collection.
    original_mongo_db = settings.mongo_db
    settings.mongo_db = "sterilink_events_test"
    admin_url = _with_db(base, "postgres")
    test_url = _with_db(base, TEST_DB)
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {TEST_DB}")
    with psycopg.connect(test_url, autocommit=True) as conn:
        conn.execute((ROOT / "database" / "schema.sql").read_text())
        conn.execute((ROOT / "database" / "triggers.sql").read_text())
    settings.database_url = test_url
    yield test_url
    settings.database_url = original
    with psycopg.connect(admin_url, autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {TEST_DB} WITH (FORCE)")
    try:
        from app.mongo import get_client
        get_client().drop_database("sterilink_events_test")
    except Exception:
        pass
    settings.mongo_db = original_mongo_db


_PASSWORD_HASH = {}


def _hash(pw):
    if pw not in _PASSWORD_HASH:
        _PASSWORD_HASH[pw] = hash_password(pw)
    return _PASSWORD_HASH[pw]


@pytest.fixture
def ids(test_database):
    """Reset to a small, known hospital:
    instruments: A1, A2 (STEAM_134, cap 5)   linen: L1 (cap 8), L2 (cap 2)."""
    with psycopg.connect(test_database, row_factory=dict_row) as conn:
        conn.execute(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE")
        out = {}

        def one(sql, params):
            return conn.execute(sql, params).fetchone()

        out["patient"] = one(
            "INSERT INTO patients (patient_number, full_name) VALUES (%s, %s) RETURNING patient_id",
            ("TEST-001", "Test Patient"),
        )["patient_id"]

        for key, username, role in [("scheduler", "sched", "ENT_SCHEDULER"),
                                    ("staff", "staff", "STERILISATION_STAFF"),
                                    ("admin", "admin", "ADMIN")]:
            out[key] = one("INSERT INTO users (username, name, password_hash, role) VALUES (%s,%s,%s,%s) RETURNING user_id",
                           (username, username.title(), _hash("pw"), role))["user_id"]

        out["steam"] = one("INSERT INTO sterilisation_processes (process_name, temperature_c, duration_min) VALUES ('STEAM_134',134,30) RETURNING process_id", None)["process_id"]
        out["linen_proc"] = one("INSERT INTO sterilisation_processes (process_name, temperature_c, duration_min) VALUES ('STEAM_LINEN',121,45) RETURNING process_id", None)["process_id"]

        for key, name, cat, proc, qty in [("basic", "ENT Basic Set", "INSTRUMENT", "steam", 6),
                                          ("tonsil", "Tonsillectomy Set", "INSTRUMENT", "steam", 3),
                                          ("linen", "OT Linen Pack", "LINEN", "linen_proc", 20)]:
            out[key] = one("INSERT INTO equipments (equipment_name, category, process_id, total_quantity) VALUES (%s,%s,%s,%s) RETURNING equipment_id",
                           (name, cat, out[proc], qty))["equipment_id"]

        out["tonsillectomy"] = one("INSERT INTO procedures (procedure_name, duration_min) VALUES ('Tonsillectomy', 60) RETURNING procedure_id", None)["procedure_id"]
        for eq, q in [("basic", 1), ("tonsil", 1), ("linen", 1)]:
            conn.execute("INSERT INTO procedure_requirements VALUES (%s,%s,%s)", (out["tonsillectomy"], out[eq], q))
        out["bulky"] = one("INSERT INTO procedures (procedure_name, duration_min) VALUES ('Bulky Linen Case', 90) RETURNING procedure_id", None)["procedure_id"]
        for eq, q in [("basic", 1), ("linen", 4)]:
            conn.execute("INSERT INTO procedure_requirements VALUES (%s,%s,%s)", (out["bulky"], out[eq], q))

        for key, name, proc, cap in [("A1", "Autoclave-1", "steam", 5), ("A2", "Autoclave-2", "steam", 5),
                                     ("L1", "Linen-1", "linen_proc", 8), ("L2", "Linen-2", "linen_proc", 2)]:
            out[key] = one("INSERT INTO autoclaves (autoclave_name, process_id, capacity) VALUES (%s,%s,%s) RETURNING autoclave_id",
                           (name, out[proc], cap))["autoclave_id"]
        conn.commit()
    return out


@pytest.fixture
def conn(test_database, ids):
    with psycopg.connect(test_database, row_factory=dict_row) as c:
        yield c
