-- Least-privilege role the FastAPI backend connects as at runtime.
--
-- The application does not need to be a superuser: it only reads and writes
-- the application tables. This role has exactly that (SELECT/INSERT/UPDATE/
-- DELETE) and nothing more -- no DDL, no TRUNCATE, no role or database
-- management -- so a bug or injection cannot drop tables or alter the schema.
--
-- Maintenance tasks that need more (seed.py's TRUNCATE, the test harness
-- creating throwaway databases, loading schema.sql) keep using the superuser
-- via ADMIN_DATABASE_URL.

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'sterilink_app') THEN
        EXECUTE 'DROP OWNED BY sterilink_app';
        EXECUTE 'DROP ROLE sterilink_app';
    END IF;
END $$;

CREATE ROLE sterilink_app WITH LOGIN PASSWORD 'sterilink_app_pw'
    NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT CONNECT ON DATABASE sterilink TO sterilink_app;
GRANT USAGE ON SCHEMA public TO sterilink_app;

-- Read/write the application data (the app legitimately reads users, including
-- password_hash, to verify logins -- that is what the restricted
-- sterilink_readonly role is for by contrast).
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO sterilink_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sterilink_app;

-- Tables/sequences created later are usable automatically.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO sterilink_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO sterilink_app;

-- The audit trail is append-only for the application: it may add entries but
-- never rewrite or remove them.
REVOKE UPDATE, DELETE, TRUNCATE ON audit_log FROM sterilink_app;
