-- Restricted read-only role for the future NL->SQL assistant.
-- Can SELECT from tables/views but cannot INSERT/UPDATE/DELETE or see
-- password hashes, keeping the LLM's blast radius to "read current state".

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'sterilink_readonly') THEN
        EXECUTE 'DROP OWNED BY sterilink_readonly';
        EXECUTE 'DROP ROLE sterilink_readonly';
    END IF;
END $$;

CREATE ROLE sterilink_readonly WITH LOGIN PASSWORD 'readonly_change_me' NOSUPERUSER NOCREATEDB NOCREATEROLE;

GRANT CONNECT ON DATABASE sterilink TO sterilink_readonly;
GRANT USAGE ON SCHEMA public TO sterilink_readonly;

-- Remove table-level access before granting only the permitted columns.
-- Patient records and the link from operations stay outside the assistant role.
GRANT SELECT ON ALL TABLES IN SCHEMA public TO sterilink_readonly;
REVOKE SELECT ON users FROM sterilink_readonly;
GRANT SELECT (user_id, username, name, role) ON users TO sterilink_readonly;
REVOKE SELECT ON patients, scheduled_operations FROM sterilink_readonly;
GRANT SELECT (operation_id, procedure_id, user_id, scheduled_start, status)
    ON scheduled_operations TO sterilink_readonly;

-- Any tables/views created later are readable automatically.
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO sterilink_readonly;
