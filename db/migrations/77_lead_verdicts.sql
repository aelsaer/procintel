ALTER TABLE tender_verdicts DROP CONSTRAINT IF EXISTS tender_verdicts_verdict_check;
ALTER TABLE tender_verdicts ADD CONSTRAINT tender_verdicts_verdict_check
  CHECK (verdict IN ('GO','GO_WITH_PARTNER','CONSIDER','SKIP','WATCH','CHECK_INVITATION'));

-- Recompute cached advice under the new eligibility and lead rules.
DELETE FROM tender_verdicts;
