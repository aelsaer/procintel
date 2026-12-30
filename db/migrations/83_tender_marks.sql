-- What the owner says about one tender from the tender page or the list,
-- without opening a bid workspace:
--   INVITATION  whether the buyer asked the company for an offer. A direct
--               award goes only to the companies the buyer asks.
--   OVERRIDE    that the company bids although the measured odds say the
--               buyer keeps this work for companies it already knows. It
--               needs a reason, and stays until withdrawn, so the bid's
--               outcome can be compared with the odds it set aside.
-- The numbers come from the bid journal's sequence, so a mark and a journal
-- entry (the decision desk's access review) can be ordered against each other.
CREATE TABLE tender_marks (
    seq bigint PRIMARY KEY DEFAULT nextval('bid_journal_seq_seq'),
    tenant_id uuid NOT NULL REFERENCES tenants ON DELETE CASCADE,
    company_afm text NOT NULL CHECK (company_afm ~ '^[0-9]{9}$'),
    process_id uuid NOT NULL REFERENCES procurement_processes ON DELETE CASCADE,
    lot text NOT NULL DEFAULT 'ALL' CHECK (length(lot) BETWEEN 1 AND 80),
    kind text NOT NULL CHECK (kind IN ('INVITATION','OVERRIDE')),
    status text NOT NULL,
    -- INVITATION: the version of the notice it was given for
    -- (services/product/notices.py, scope_info). A new act or file ends it.
    version text CHECK (length(version) BETWEEN 1 AND 100),
    -- OVERRIDE: the rule it set aside and the owner's reason.
    rule text CHECK (length(rule) BETWEEN 1 AND 60),
    reason text CHECK (length(reason) BETWEEN 1 AND 500),
    actor_id uuid NOT NULL REFERENCES users,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (kind <> 'INVITATION' OR (
        status IN ('CONFIRMED','REFUSED','UNKNOWN') AND version IS NOT NULL AND rule IS NULL AND reason IS NULL)),
    CHECK (kind <> 'OVERRIDE' OR (
        status IN ('ACTIVE','WITHDRAWN') AND rule IS NOT NULL AND version IS NULL
        AND (status = 'WITHDRAWN' OR reason IS NOT NULL)))
);
CREATE INDEX tender_marks_scope ON tender_marks (tenant_id, company_afm, process_id, lot, kind, seq);
ALTER TABLE tender_marks ENABLE ROW LEVEL SECURITY;
ALTER TABLE tender_marks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tender_marks
    USING (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid);
-- A mark is never changed: a new one replaces it. New tables give the app
-- every right by default (migration 16): take back changing and deleting.
REVOKE UPDATE, DELETE, TRUNCATE ON tender_marks FROM procintel_app;
GRANT SELECT, INSERT ON tender_marks TO procintel_app;

-- A mark changes that tender's advice (the function's last branch).
CREATE TRIGGER invalidate_tender_mark AFTER INSERT ON tender_marks
FOR EACH ROW EXECUTE FUNCTION invalidate_bid_advice();

-- The list shows the invitation question, and the answer in effect, on the
-- tenders where it decides.
ALTER TABLE tender_verdicts
    ADD COLUMN asks_invitation boolean NOT NULL DEFAULT false,
    ADD COLUMN invitation text CHECK (invitation IN ('CONFIRMED','REFUSED','UNKNOWN'));
