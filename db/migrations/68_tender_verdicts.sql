-- Bid or skip per workspace and tender, so the opportunity list can show it
-- without recomputing. Written after each scoring run; the tender page always
-- computes its own, so a stored row may lag behind it until the next run.
CREATE TABLE IF NOT EXISTS tender_verdicts (
    tenant_id UUID NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
    process_id UUID NOT NULL REFERENCES procurement_processes(id) ON DELETE CASCADE,
    verdict TEXT NOT NULL CHECK (verdict IN ('GO', 'GO_WITH_PARTNER', 'CONSIDER', 'SKIP')),
    headline TEXT NOT NULL,
    decided_by TEXT NOT NULL,
    certainty TEXT NOT NULL CHECK (certainty IN ('HIGH', 'MEDIUM', 'LOW')),
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, process_id)
);
CREATE INDEX IF NOT EXISTS ix_tender_verdicts_process ON tender_verdicts (process_id);

ALTER TABLE tender_verdicts ENABLE ROW LEVEL SECURITY;
ALTER TABLE tender_verdicts FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_policies
        WHERE schemaname = 'public' AND tablename = 'tender_verdicts' AND policyname = 'tenant_isolation'
    ) THEN
        CREATE POLICY tenant_isolation ON tender_verdicts
            USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
    END IF;
END
$$;
GRANT SELECT, INSERT, UPDATE, DELETE ON tender_verdicts TO procintel_app;
