-- Changes to tracked tenders reach the owner the same night (plan item 1.4).
-- A tender is tracked while it is in the pipeline (watching to bidding) or
-- has an open bid workspace. After the night's acts are stored and linked,
-- services/alerts/tracked.py compares each tracked tender's official events
-- with what it saw the night before and alerts on the new ones: amendment,
-- extension, cancellation, a moved deadline (old and new date), award,
-- contract.

-- The rule that carries these alerts, one per user, made by the nightly step
-- (alerts on tracked tenders need no rule of the owner's own). The user can
-- pause it like any rule; editing its form does not detach it.
ALTER TABLE alert_rules ADD COLUMN system_kind text CHECK (system_kind IN ('TRACKED_TENDERS'));
CREATE UNIQUE INDEX alert_rules_system_kind ON alert_rules (tenant_id, user_id, system_kind)
    WHERE system_kind IS NOT NULL;

-- What was already seen of each tracked tender: the event keys (kind and
-- act) and the deadline. The first check only records them, so tracking a
-- tender does not replay its history as alerts.
CREATE TABLE tracked_tender_checks (
    tenant_id uuid NOT NULL REFERENCES tenants ON DELETE CASCADE,
    process_id uuid NOT NULL REFERENCES procurement_processes ON DELETE CASCADE,
    seen text[] NOT NULL DEFAULT '{}',
    deadline timestamptz,
    first_checked_at timestamptz NOT NULL DEFAULT now(),
    checked_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, process_id)
);
ALTER TABLE tracked_tender_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE tracked_tender_checks FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tracked_tender_checks
    USING (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid)
    WITH CHECK (tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid);
REVOKE DELETE, TRUNCATE ON tracked_tender_checks FROM procintel_app;
GRANT SELECT, INSERT, UPDATE ON tracked_tender_checks TO procintel_app;
