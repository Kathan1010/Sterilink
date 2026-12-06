-- Migration 003: real-time notifications, per-user read status and settings.
-- Idempotent: safe to run more than once.
--   psql -U postgres -d sterilink -f database/migrations/003_notification_settings.sql
BEGIN;

-- Read status is per user: a notification addressed to a role is read or
-- unread for each person in that role separately.
CREATE TABLE IF NOT EXISTS notification_reads (
    notification_id INTEGER NOT NULL REFERENCES notifications(notification_id) ON DELETE CASCADE,
    user_id         INTEGER NOT NULL REFERENCES users(user_id),
    read_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (notification_id, user_id)
);

-- Per-user alert preferences, kept on the server so they follow the user
-- across logouts, refreshes and devices.
CREATE TABLE IF NOT EXISTS user_settings (
    user_id          INTEGER PRIMARY KEY REFERENCES users(user_id),
    popups_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    sounds_enabled   BOOLEAN NOT NULL DEFAULT TRUE,
    desktop_enabled  BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------------
-- 8. Real-time delivery: announce each new notification on a channel the API
--    LISTENs to. pg_notify is delivered only when the transaction commits, so
--    a rolled-back change never produces a pop-up.
-- ---------------------------------------------------------------------------

CREATE OR REPLACE FUNCTION trg_notification_created_fn()
RETURNS TRIGGER AS $$
BEGIN
    PERFORM pg_notify('sterilink_notifications', json_build_object(
        'notification_id', NEW.notification_id,
        'recipient_role', NEW.recipient_role)::text);
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_notification_created ON notifications;
CREATE TRIGGER trg_notification_created
AFTER INSERT ON notifications
FOR EACH ROW
EXECUTE FUNCTION trg_notification_created_fn();

-- Notifications read before this migration stay read for the person who
-- acknowledged them.
INSERT INTO notification_reads (notification_id, user_id, read_at)
SELECT notification_id, acknowledged_by, acknowledged_at
FROM notifications
WHERE acknowledged_by IS NOT NULL AND acknowledged_at IS NOT NULL
ON CONFLICT DO NOTHING;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sterilink_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON notification_reads, user_settings TO sterilink_app;
    END IF;
END $$;

COMMIT;
