"""Initialize the Render demo over its private connection, then start FastAPI."""
import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo

SQL_DIR = Path(__file__).resolve().parents[1] / "database"
ROLES = (
    ("sterilink_app", "RENDER_APP_DB_PASSWORD", "app_role.sql", "sterilink_app_pw"),
    ("sterilink_readonly", "RENDER_READONLY_DB_PASSWORD", "roles.sql", "readonly_change_me"),
)


def initialize_database(owner_url, role_passwords):
    with psycopg.connect(owner_url, connect_timeout=10) as conn:
        # Hold until commit so concurrent starts cannot initialize the same database twice.
        conn.execute("SELECT pg_advisory_xact_lock(7208135105)")
        if conn.execute("SELECT to_regclass('public.users')").fetchone()[0] is not None:
            migration = SQL_DIR / "migrations" / "006_equipment_peak_availability.sql"
            conn.execute(migration.read_text(encoding="utf-8"))
            return
        if role_passwords is None:
            raise SystemExit("Initialize PostgreSQL before starting with custom database URLs.")
        role_names = [role for role, *_ in ROLES]
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = ANY(%s)", (role_names,)).fetchone():
            raise SystemExit("Sterilink database roles already exist. Use a fresh demo database or configure the existing runtime URLs.")

        for filename in ("schema.sql", "triggers.sql", "views.sql"):
            conn.execute((SQL_DIR / filename).read_text(encoding="utf-8"))
        for role, _, filename, placeholder in ROLES:
            role_sql = (SQL_DIR / filename).read_text(encoding="utf-8")
            password = sql.Literal(role_passwords[role]).as_string(conn)
            conn.execute(role_sql.replace(f"'{placeholder}'", password))
    print("Sterilink PostgreSQL schema initialized.", flush=True)


def main():
    owner_url = os.environ["ADMIN_DATABASE_URL"]
    if os.getenv("DATABASE_URL") and os.getenv("READONLY_DATABASE_URL"):
        initialize_database(owner_url, None)
    else:
        passwords = {role: os.environ[key] for role, key, *_ in ROLES}
        initialize_database(owner_url, passwords)
        os.environ["DATABASE_URL"] = make_conninfo(owner_url, user="sterilink_app", password=passwords["sterilink_app"])
        os.environ["READONLY_DATABASE_URL"] = make_conninfo(
            owner_url, user="sterilink_readonly", password=passwords["sterilink_readonly"],
        )

    from scripts.seed import USERS, main as seed

    seed(hosted_demo=True, skip_existing=True)

    # Give the serving process only the restricted database connections.
    os.environ.pop("ADMIN_DATABASE_URL")
    for _, key, *_ in ROLES:
        os.environ.pop(key, None)
    for username, *_ in USERS:
        os.environ.pop(f"DEMO_{username.upper()}_PASSWORD", None)
    sys.stdout.flush()
    os.execv(sys.executable, [
        sys.executable, "-m", "uvicorn", "app.main:app",
        "--host", "0.0.0.0", "--port", os.environ["PORT"],
    ])


if __name__ == "__main__":
    main()
