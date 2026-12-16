ALTER TABLE support_tickets ADD COLUMN assigned_agent_subject TEXT;
ALTER TABLE support_tickets ADD COLUMN escalated_at TIMESTAMPTZ;
ALTER TABLE support_tickets ADD COLUMN escalation_reason TEXT;
ALTER TABLE support_tickets ADD COLUMN first_response_at TIMESTAMPTZ;
ALTER TABLE support_tickets ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
CREATE TABLE support_messages (
    id UUID PRIMARY KEY,
    ticket_id UUID NOT NULL REFERENCES support_tickets(id) ON DELETE CASCADE,
    tenant_id UUID NOT NULL REFERENCES tenants(id),
    author_subject TEXT NOT NULL,
    author_role TEXT NOT NULL CHECK(author_role IN ('CUSTOMER', 'SUPPORT')),
    body TEXT NOT NULL,
    is_internal BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_support_thread ON support_messages(ticket_id, created_at);
ALTER TABLE support_messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE support_messages FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON support_messages
    USING (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid);
GRANT SELECT, INSERT ON support_messages TO procintel_app;
