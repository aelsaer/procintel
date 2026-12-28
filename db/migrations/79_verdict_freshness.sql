-- Manual edits can otherwise leave a positive recommendation on the list
-- after the detailed review has already changed. Invoker rights preserve RLS.
CREATE OR REPLACE FUNCTION invalidate_bid_advice() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    affected_tenant uuid;
    affected_process uuid;
BEGIN
    IF TG_TABLE_NAME='bid_requirements' THEN
        SELECT tenant_id,process_id INTO affected_tenant,affected_process
        FROM bid_workspaces WHERE id=CASE WHEN TG_OP='DELETE' THEN OLD.bid_workspace_id ELSE NEW.bid_workspace_id END;
    ELSIF TG_TABLE_NAME='business_profiles' THEN
        DELETE FROM tender_verdicts WHERE tenant_id=NEW.tenant_id;
        RETURN NULL;
    ELSE
        affected_tenant := NEW.tenant_id;
        affected_process := NEW.process_id;
    END IF;
    DELETE FROM tender_verdicts WHERE tenant_id=affected_tenant AND process_id=affected_process;
    RETURN NULL;
END $$;

CREATE TRIGGER invalidate_terms AFTER INSERT OR UPDATE OR DELETE ON bid_requirements
FOR EACH ROW EXECUTE FUNCTION invalidate_bid_advice();
CREATE TRIGGER invalidate_deadline AFTER UPDATE OF submission_due_at ON bid_workspaces
FOR EACH ROW WHEN (OLD.submission_due_at IS DISTINCT FROM NEW.submission_due_at)
EXECUTE FUNCTION invalidate_bid_advice();
CREATE TRIGGER invalidate_profile AFTER UPDATE OF company_afm,classification_version,bid_cost,margin_pct,bid_day_rate
ON business_profiles FOR EACH ROW EXECUTE FUNCTION invalidate_bid_advice();
CREATE TRIGGER invalidate_reading AFTER UPDATE OF result ON tender_requirement_readings
FOR EACH ROW WHEN (OLD.result IS DISTINCT FROM NEW.result) EXECUTE FUNCTION invalidate_bid_advice();
