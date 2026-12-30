-- Add patient records and preserve existing operations without a patient.
BEGIN;

CREATE TABLE IF NOT EXISTS patients (
    patient_id     SERIAL PRIMARY KEY,
    patient_number VARCHAR(50) NOT NULL CHECK (btrim(patient_number) <> ''),
    full_name      VARCHAR(120) NOT NULL CHECK (btrim(full_name) <> '')
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_patients_number ON patients (lower(patient_number));

ALTER TABLE scheduled_operations
    ADD COLUMN IF NOT EXISTS patient_id INTEGER REFERENCES patients(patient_id);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sterilink_app') THEN
        GRANT SELECT, INSERT ON patients TO sterilink_app;
        GRANT USAGE ON SEQUENCE patients_patient_id_seq TO sterilink_app;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sterilink_readonly') THEN
        REVOKE SELECT ON patients, scheduled_operations FROM sterilink_readonly;
        GRANT SELECT (operation_id, procedure_id, user_id, scheduled_start, status)
            ON scheduled_operations TO sterilink_readonly;
    END IF;
END $$;

COMMIT;
