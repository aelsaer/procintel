-- 72_tender_requirement_readings.sql
-- "Can I bid?": the participation terms the AI model read in a tender's
-- documents, compared with the workspace's company. One reading per
-- workspace and tender; the job worker fills it.

CREATE TABLE IF NOT EXISTS tender_requirement_readings (
    tenant_id      UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    process_id     UUID NOT NULL REFERENCES procurement_processes(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'QUEUED'
                   CHECK (status IN ('QUEUED', 'RUNNING', 'READ', 'NO_DOCUMENTS', 'NO_MODEL', 'FAILED')),
    -- OPENED: someone opened the tender; RECOMMENDED: read ahead for a Go or Consider verdict.
    reason         TEXT NOT NULL DEFAULT 'OPENED' CHECK (reason IN ('OPENED', 'RECOMMENDED')),
    requested_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at     TIMESTAMPTZ,
    finished_at    TIMESTAMPTZ,
    attempts       INTEGER NOT NULL DEFAULT 0,
    -- Which documents were read and how many pages each had.
    documents_key  TEXT,
    pages_total    INTEGER NOT NULL DEFAULT 0,
    pages_read     INTEGER NOT NULL DEFAULT 0,
    model          TEXT,
    input_tokens   INTEGER NOT NULL DEFAULT 0,
    output_tokens  INTEGER NOT NULL DEFAULT 0,
    result         JSONB,
    error          TEXT,
    PRIMARY KEY (tenant_id, process_id)
);
CREATE INDEX IF NOT EXISTS ix_tender_requirement_readings_pending
    ON tender_requirement_readings (requested_at)
    WHERE status IN ('QUEUED', 'RUNNING');

ALTER TABLE tender_requirement_readings ENABLE ROW LEVEL SECURITY;
ALTER TABLE tender_requirement_readings FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'tender_requirement_readings' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON tender_requirement_readings
            USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
    END IF;
END
$$;
GRANT SELECT, INSERT, UPDATE, DELETE ON tender_requirement_readings TO procintel_app;
