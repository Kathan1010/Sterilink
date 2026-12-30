"""Seed a local development database or a fresh hosted demo."""
import argparse
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import psycopg
from psycopg.rows import dict_row

from app.auth import hash_password
from app.config import settings
from app.services.planner import plan_operation
from app.services.recovery import evaluate_operations

TRUNCATE_SQL = """
TRUNCATE audit_log, notification_reads, user_settings, notifications, batch_contents, sterilisation_batches, scheduled_operations,
  procedure_requirements, autoclaves, equipments, sterilisation_processes,
  procedures, users RESTART IDENTITY CASCADE;
"""

USERS = [
    ("scheduler1", "Dr. Rao", "sched123", "ENT_SCHEDULER"),
    ("staff1", "Nurse Kumar", "staff123", "STERILISATION_STAFF"),
    ("admin1", "Admin User", "admin123", "ADMIN"),
]

PROCESSES = [
    ("STEAM_134", 134.0, 30),       # instruments
    ("STEAM_LINEN", 121.0, 45),     # linen
]

EQUIPMENTS = [
    # name, category, process_name, total_quantity
    ("ENT Basic Instrument Set", "INSTRUMENT", "STEAM_134", 6),
    ("Tonsillectomy Set", "INSTRUMENT", "STEAM_134", 3),
    ("Microscope Attachments", "INSTRUMENT", "STEAM_134", 2),
    ("Sinus Endoscopy Set", "INSTRUMENT", "STEAM_134", 2),
    ("OT Linen Pack", "LINEN", "STEAM_LINEN", 6),
    ("Surgeon Gown Set", "LINEN", "STEAM_LINEN", 5),
]

PROCEDURES = [
    # name, duration_min, [(equipment_name, qty), ...]
    ("Tonsillectomy", 60, [
        ("ENT Basic Instrument Set", 1),
        ("Tonsillectomy Set", 1),
        ("OT Linen Pack", 1),
    ]),
    ("Septoplasty", 90, [
        ("ENT Basic Instrument Set", 1),
        ("Microscope Attachments", 1),
        ("OT Linen Pack", 1),
        ("Surgeon Gown Set", 1),
    ]),
    ("Myringotomy", 30, [
        ("ENT Basic Instrument Set", 1),
        ("OT Linen Pack", 1),
    ]),
    # Linen-heavy: its 4-item linen load does not fit the small linen autoclave.
    ("Endoscopic Sinus Surgery", 120, [
        ("ENT Basic Instrument Set", 1),
        ("Sinus Endoscopy Set", 1),
        ("OT Linen Pack", 2),
        ("Surgeon Gown Set", 2),
    ]),
]

AUTOCLAVES = [
    # name, process_name, capacity
    ("Autoclave-1", "STEAM_134", 5),
    ("Autoclave-2", "STEAM_134", 5),
    ("Autoclave-3", "STEAM_LINEN", 8),
    ("Autoclave-4", "STEAM_LINEN", 2),   # small benchtop unit
]


def main(hosted_demo=False, *, skip_existing=False):
    users = USERS
    if hosted_demo:
        url = os.environ.get("ADMIN_DATABASE_URL")
        if not url:
            raise SystemExit("Set ADMIN_DATABASE_URL to the hosted demo database owner's connection string.")
        passwords = [os.environ.get(f"DEMO_{username.upper()}_PASSWORD", "") for username, *_ in USERS]
        defaults = {password for _, _, password, _ in USERS}
        if (any(len(password) < 16 or len(password.encode()) > 72 or password in defaults for password in passwords)
                or len(set(passwords)) != len(USERS)):
            raise SystemExit("Set distinct demo passwords of at least 16 characters and at most 72 UTF-8 bytes.")
        users = [(username, name, password, role) for (username, name, _, role), password in zip(USERS, passwords)]
    else:
        url = settings.admin_database_url or settings.database_url

    conn = psycopg.connect(url, row_factory=dict_row, autocommit=False)
    with conn:
        if hosted_demo:
            conn.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
            if conn.execute("SELECT 1 FROM users LIMIT 1").fetchone():
                if skip_existing:
                    return
                raise SystemExit("The hosted database already has users. No demo data was changed.")
        else:
            conn.execute(TRUNCATE_SQL)

        user_ids = {}
        for username, name, password, role in users:
            row = conn.execute(
                """
                INSERT INTO users (username, name, password_hash, role)
                VALUES (%s, %s, %s, %s) RETURNING user_id
                """,
                (username, name, hash_password(password), role),
            ).fetchone()
            user_ids[username] = row["user_id"]

        process_ids = {}
        for name, temp, duration in PROCESSES:
            row = conn.execute(
                """
                INSERT INTO sterilisation_processes (process_name, temperature_c, duration_min)
                VALUES (%s, %s, %s) RETURNING process_id
                """,
                (name, temp, duration),
            ).fetchone()
            process_ids[name] = row["process_id"]

        equipment_ids = {}
        for name, category, process_name, qty in EQUIPMENTS:
            row = conn.execute(
                """
                INSERT INTO equipments (equipment_name, category, process_id, total_quantity)
                VALUES (%s, %s, %s, %s) RETURNING equipment_id
                """,
                (name, category, process_ids[process_name], qty),
            ).fetchone()
            equipment_ids[name] = row["equipment_id"]

        procedure_ids = {}
        for name, duration, requirements in PROCEDURES:
            row = conn.execute(
                """
                INSERT INTO procedures (procedure_name, duration_min)
                VALUES (%s, %s) RETURNING procedure_id
                """,
                (name, duration),
            ).fetchone()
            procedure_id = row["procedure_id"]
            procedure_ids[name] = procedure_id
            for equipment_name, qty in requirements:
                conn.execute(
                    """
                    INSERT INTO procedure_requirements (procedure_id, equipment_id, quantity)
                    VALUES (%s, %s, %s)
                    """,
                    (procedure_id, equipment_ids[equipment_name], qty),
                )

        for name, process_name, capacity in AUTOCLAVES:
            conn.execute(
                """
                INSERT INTO autoclaves (autoclave_name, process_id, capacity, status)
                VALUES (%s, %s, %s, 'AVAILABLE')
                """,
                (name, process_ids[process_name], capacity),
            )

        # A few operations later today, planned by the real EDF planner so the
        # simulation starts with a populated sterilisation plan.
        base = datetime.now(timezone.utc).replace(second=0, microsecond=0) + timedelta(hours=4)
        demo_operations = [
            ("Tonsillectomy", base),
            ("Myringotomy", base + timedelta(hours=1, minutes=30)),
            ("Septoplasty", base + timedelta(hours=2)),
            ("Endoscopic Sinus Surgery", base + timedelta(hours=3)),
        ]
        for procedure_name, scheduled_start in demo_operations:
            row = conn.execute(
                """
                INSERT INTO scheduled_operations (procedure_id, user_id, scheduled_start)
                VALUES (%s, %s, %s) RETURNING operation_id
                """,
                (procedure_ids[procedure_name], user_ids["scheduler1"], scheduled_start),
            ).fetchone()
            batch_ids = plan_operation(conn, row["operation_id"])
            evaluate_operations(conn, [row["operation_id"]], {})
            print(f"  planned {procedure_name} at {scheduled_start:%H:%M} UTC -> batches {batch_ids}")

    print("Seed complete.")
    for username, _, password, role in users:
        account = username if hosted_demo else f"{username} / {password}"
        print(f"  {account}  ({role})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hosted-demo", action="store_true", help="Seed fresh demo data using passwords supplied in the environment.")
    main(hosted_demo=parser.parse_args().hosted_demo)
