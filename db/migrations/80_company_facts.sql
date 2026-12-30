-- The company facts register: what the company has (turnover per year,
-- certificates, registration, guarantee limit, insurance, references), once,
-- for every tender. Public sources only suggest a fact; it counts in the
-- checks only after someone in the workspace confirms it.
--
-- A fact takes its number from the same sequence as the bid journal, so a
-- manual review on the decision desk can cite a register fact or a journal
-- capability with one kind of proof number.
CREATE TABLE company_facts (
    seq bigint PRIMARY KEY DEFAULT nextval('bid_journal_seq_seq'),
    tenant_id uuid NOT NULL REFERENCES tenants ON DELETE CASCADE,
    company_afm text NOT NULL CHECK (company_afm ~ '^[0-9]{9}$'),
    category text NOT NULL CHECK (category IN (
        'CERTIFICATE','TURNOVER','STAFF','REFERENCE','GUARANTEE','INSURANCE',
        'REGISTRATION','EQUIPMENT','DECLARATION','OTHER')),
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 500),
    value text NOT NULL CHECK (length(value) BETWEEN 1 AND 500),
    amount_eur numeric(16,2) CHECK (amount_eur >= 0),
    period_year integer CHECK (period_year BETWEEN 1900 AND 2200),
    valid_from date NOT NULL,
    expires date CHECK (expires IS NULL OR expires >= valid_from),
    available_hours integer CHECK (available_hours BETWEEN 0 AND 1000000),
    completed_on date,
    role text CHECK (role IS NULL OR length(role) BETWEEN 1 AND 500),
    status text NOT NULL CHECK (status IN ('SUGGESTED','CONFIRMED','RETIRED')),
    source text NOT NULL CHECK (source IN (
        'MANUAL','GEMI_REGISTRY','GEMI_FINANCIALS','KHMDHS_CONTRACT','CERTIFICATE_LIBRARY')),
    -- Where a suggested fact came from (a filing, a contract act, a certificate row).
    source_ref text CHECK (source_ref IS NULL OR length(source_ref) BETWEEN 1 AND 500),
    source_url text CHECK (source_url IS NULL OR length(source_url) <= 2000),
    note text CHECK (note IS NULL OR length(note) <= 1000),
    created_by uuid REFERENCES users,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    confirmed_by uuid REFERENCES users,
    confirmed_at timestamptz,
    retired_by uuid REFERENCES users,
    retired_at timestamptz,
    CHECK (source = 'MANUAL' OR source_ref IS NOT NULL),
    CHECK (source <> 'MANUAL' OR created_by IS NOT NULL),
    CHECK (status <> 'CONFIRMED' OR confirmed_at IS NOT NULL),
    CHECK ((confirmed_at IS NULL) = (confirmed_by IS NULL)),
    CHECK ((status = 'RETIRED') = (retired_at IS NOT NULL))
);
-- A source suggests each fact once, also after it was retired.
CREATE UNIQUE INDEX company_facts_source ON company_facts (tenant_id, company_afm, source, source_ref)
    WHERE source <> 'MANUAL';
CREATE INDEX company_facts_scope ON company_facts (tenant_id, company_afm, status, category);

ALTER TABLE company_facts ENABLE ROW LEVEL SECURITY;
ALTER TABLE company_facts FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON company_facts
    USING (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid);
-- A fact's content never changes: a correction retires it and adds a new one.
-- Confirming may fill in what a suggestion could not know (completion, role, expiry).
-- New tables give the app every right by default (migration 16): take back
-- changing and deleting first, then grant only what confirming needs.
REVOKE UPDATE, DELETE, TRUNCATE ON company_facts FROM procintel_app;
GRANT SELECT, INSERT ON company_facts TO procintel_app;
GRANT UPDATE (status, confirmed_by, confirmed_at, retired_by, retired_at, completed_on, role, expires)
    ON company_facts TO procintel_app;

-- A confirmed fact counts in every tender's checks, so confirming or
-- retiring one makes all the workspace's stored verdicts stale. Suggestions
-- do not count and leave them alone.
CREATE OR REPLACE FUNCTION invalidate_bid_advice() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    affected_tenant uuid;
    affected_process uuid;
BEGIN
    IF TG_TABLE_NAME='bid_requirements' THEN
        SELECT tenant_id,process_id INTO affected_tenant,affected_process
        FROM bid_workspaces WHERE id=CASE WHEN TG_OP='DELETE' THEN OLD.bid_workspace_id ELSE NEW.bid_workspace_id END;
    ELSIF TG_TABLE_NAME IN ('business_profiles','company_facts') THEN
        DELETE FROM tender_verdicts WHERE tenant_id=NEW.tenant_id;
        RETURN NULL;
    ELSE
        affected_tenant := NEW.tenant_id;
        affected_process := NEW.process_id;
    END IF;
    DELETE FROM tender_verdicts WHERE tenant_id=affected_tenant AND process_id=affected_process;
    RETURN NULL;
END $$;

CREATE TRIGGER invalidate_confirmed_fact AFTER INSERT ON company_facts
FOR EACH ROW WHEN (NEW.status = 'CONFIRMED') EXECUTE FUNCTION invalidate_bid_advice();
CREATE TRIGGER invalidate_fact_change AFTER UPDATE ON company_facts
FOR EACH ROW WHEN (OLD.status = 'CONFIRMED' OR NEW.status = 'CONFIRMED')
EXECUTE FUNCTION invalidate_bid_advice();
