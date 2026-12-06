-- Migration 004: shared Demo Mode simulation clock (time acceleration).
-- Idempotent: safe to run more than once.
--   docker exec -i sterilink-pg psql -U postgres -d sterilink < database/migrations/004_simulation_clock.sql
BEGIN;

CREATE TABLE IF NOT EXISTS simulation_clock (
    clock_id     SMALLINT PRIMARY KEY DEFAULT 1 CHECK (clock_id = 1),
    speed        INTEGER NOT NULL DEFAULT 1 CHECK (speed IN (1, 100)),
    anchor_real  TIMESTAMPTZ NOT NULL DEFAULT now(),
    anchor_sim   TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_by   VARCHAR(50),           -- username; no FK so reseeding users keeps the clock
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
INSERT INTO simulation_clock (clock_id) VALUES (1) ON CONFLICT DO NOTHING;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sterilink_app') THEN
        GRANT SELECT, UPDATE ON simulation_clock TO sterilink_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sterilink_readonly') THEN
        GRANT SELECT ON simulation_clock TO sterilink_readonly;
    END IF;
END $$;

COMMIT;
