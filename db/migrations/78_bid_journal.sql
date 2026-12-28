-- Private, append-only facts for one company, process and lot.
CREATE TABLE bid_journal (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL REFERENCES tenants ON DELETE CASCADE,
    company_afm text NOT NULL CHECK (company_afm ~ '^[0-9]{9}$'),
    process_id uuid NOT NULL REFERENCES procurement_processes ON DELETE CASCADE,
    lot text NOT NULL CHECK (length(lot) BETWEEN 1 AND 80),
    actor_id uuid NOT NULL REFERENCES users,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    kind text NOT NULL,
    payload jsonb NOT NULL CHECK (jsonb_typeof(payload)='object'),
    FOREIGN KEY (tenant_id, process_id) REFERENCES bid_workspaces (tenant_id, process_id) ON DELETE CASCADE
);
CREATE INDEX bid_journal_scope ON bid_journal(tenant_id,company_afm,process_id,lot,seq);
CREATE UNIQUE INDEX bid_journal_result ON bid_journal(tenant_id,company_afm,process_id,lot,kind)
    WHERE kind IN ('SUBMISSION','OUTCOME');
ALTER TABLE bid_journal ENABLE ROW LEVEL SECURITY;
ALTER TABLE bid_journal FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON bid_journal
    USING (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid);
GRANT SELECT, INSERT ON bid_journal TO procintel_app;
GRANT USAGE ON SEQUENCE bid_journal_seq_seq TO procintel_app;
