-- Staff and reference projects that cover experience and staff terms.
--
-- A tender's experience or staff term needs judgement: is this project
-- "similar", does this person fit the role? The owner answers once. The
-- answer is kept as a match: the term's words (without the count, the period
-- and the amount, which are checked again every time) and the register facts
-- that cover them. Any later term in the same words, or fewer, is settled by
-- the same facts, as long as they still pass the count, period and amount.

-- What a reference or a staff member needs for those checks.
ALTER TABLE company_facts
    -- Staff: years of experience in the role.
    ADD COLUMN experience_years integer CHECK (experience_years BETWEEN 0 AND 70),
    -- Reference: the company's share of the contract when it was one of several contractors.
    ADD COLUMN share_pct numeric(5,2) CHECK (share_pct > 0 AND share_pct <= 100),
    -- Reference: the client was a public body.
    ADD COLUMN public_client boolean;
-- Confirming a suggested contract may fill in the company's share.
GRANT UPDATE (share_pct) ON company_facts TO procintel_app;

CREATE TABLE fact_matches (
    seq bigint PRIMARY KEY DEFAULT nextval('bid_journal_seq_seq'),
    tenant_id uuid NOT NULL REFERENCES tenants ON DELETE CASCADE,
    company_afm text NOT NULL CHECK (company_afm ~ '^[0-9]{9}$'),
    kind text NOT NULL CHECK (kind IN ('EXPERIENCE','STAFF')),
    -- The term's words, normalised, without what is checked separately.
    subject text[] NOT NULL CHECK (cardinality(subject) BETWEEN 1 AND 200),
    -- The term as the owner saw it, and where.
    requirement text NOT NULL CHECK (length(requirement) BETWEEN 1 AND 2000),
    process_id uuid NOT NULL REFERENCES procurement_processes,
    term_key text NOT NULL CHECK (length(term_key) BETWEEN 1 AND 100),
    -- Register facts (company_facts.seq) that cover the term.
    facts bigint[] NOT NULL CHECK (cardinality(facts) BETWEEN 1 AND 50),
    status text NOT NULL DEFAULT 'CONFIRMED' CHECK (status IN ('CONFIRMED','RETIRED')),
    confirmed_by uuid NOT NULL REFERENCES users,
    confirmed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    retired_by uuid REFERENCES users,
    retired_at timestamptz,
    CHECK ((status = 'RETIRED') = (retired_at IS NOT NULL)),
    CHECK ((retired_at IS NULL) = (retired_by IS NULL))
);
CREATE INDEX fact_matches_scope ON fact_matches (tenant_id, company_afm, status, kind);
ALTER TABLE fact_matches ENABLE ROW LEVEL SECURITY;
ALTER TABLE fact_matches FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON fact_matches
    USING (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid);
-- A match never changes; withdrawing it retires it. New tables give the app
-- every right by default (migration 16): take back changing and deleting first.
REVOKE UPDATE, DELETE, TRUNCATE ON fact_matches FROM procintel_app;
GRANT SELECT, INSERT ON fact_matches TO procintel_app;
GRANT UPDATE (status, retired_by, retired_at) ON fact_matches TO procintel_app;

-- A match counts in every tender's checks, like a confirmed fact.
CREATE OR REPLACE FUNCTION invalidate_bid_advice() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    affected_tenant uuid;
    affected_process uuid;
BEGIN
    IF TG_TABLE_NAME='bid_requirements' THEN
        SELECT tenant_id,process_id INTO affected_tenant,affected_process
        FROM bid_workspaces WHERE id=CASE WHEN TG_OP='DELETE' THEN OLD.bid_workspace_id ELSE NEW.bid_workspace_id END;
    ELSIF TG_TABLE_NAME IN ('business_profiles','company_facts','fact_matches') THEN
        DELETE FROM tender_verdicts WHERE tenant_id=NEW.tenant_id;
        RETURN NULL;
    ELSE
        affected_tenant := NEW.tenant_id;
        affected_process := NEW.process_id;
    END IF;
    DELETE FROM tender_verdicts WHERE tenant_id=affected_tenant AND process_id=affected_process;
    RETURN NULL;
END $$;

CREATE TRIGGER invalidate_fact_match AFTER INSERT OR UPDATE ON fact_matches
FOR EACH ROW EXECUTE FUNCTION invalidate_bid_advice();
