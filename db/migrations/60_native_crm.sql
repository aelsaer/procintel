CREATE TABLE crm_connections (
    id UUID PRIMARY KEY,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    provider TEXT NOT NULL CHECK (provider IN ('HUBSPOT', 'SALESFORCE')),
    credentials_encrypted TEXT NOT NULL,
    settings JSONB NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE(tenant_id, provider)
);
ALTER TABLE crm_connections ENABLE ROW LEVEL SECURITY;
ALTER TABLE crm_connections FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON crm_connections
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT, UPDATE, DELETE ON crm_connections TO procintel_app;

ALTER TABLE crm_handoffs ADD COLUMN connection_id UUID REFERENCES crm_connections(id);
ALTER TABLE crm_handoffs ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE crm_handoffs ADD COLUMN next_retry_at TIMESTAMPTZ;
ALTER TABLE crm_handoffs ADD COLUMN sync_state JSONB NOT NULL DEFAULT '{}';
CREATE UNIQUE INDEX uq_native_crm_workspace ON crm_handoffs(connection_id, bid_workspace_id)
    WHERE connection_id IS NOT NULL;
CREATE INDEX ix_native_crm_due ON crm_handoffs(next_retry_at) WHERE connection_id IS NOT NULL;
