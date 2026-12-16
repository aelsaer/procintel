-- Recover conservatively identifiable framework agreements in existing data.
-- Future source records are classified from authoritative payload fields by
-- the ΚΗΜΔΗΣ/TED normalizers; the retained-raw backfill handles the remainder.

UPDATE procurement_acts
SET agreement_type = 'CALL_OFF',
    updated_at = now()
WHERE agreement_type = 'STANDARD'
  AND is_current = TRUE
  AND act_type IN ('AWARD', 'CONTRACT', 'PAYMENT')
  AND (
      procintel_normalize_lexical(title) ~ 'εκτελεστικ.*συμφωνια.*πλαισι'
      OR procintel_normalize_lexical(title) ~ 'call off'
  );

UPDATE procurement_acts
SET agreement_type = 'FRAMEWORK_AGREEMENT',
    framework_ceiling_amount = COALESCE(framework_ceiling_amount, amount_net),
    updated_at = now()
WHERE agreement_type = 'STANDARD'
  AND is_current = TRUE
  AND act_type IN ('REQUEST', 'APPROVED_REQUEST', 'NOTICE', 'AWARD', 'CONTRACT', 'TED_NOTICE')
  AND (
      procintel_normalize_lexical(title) ~ 'συμφωνια πλαισι'
      OR procintel_normalize_lexical(title) ~ 'framework agreement'
      OR procintel_normalize_lexical(title) ~ '(single|multi) (party|supplier) framework'
  )
  AND procintel_normalize_lexical(title) !~ 'εκτελεστικ|call off';

CREATE INDEX IF NOT EXISTS ix_procurement_acts_framework_current
ON procurement_acts (agreement_type, end_date, publication_date)
WHERE is_current = TRUE AND agreement_type IN ('FRAMEWORK_AGREEMENT', 'CALL_OFF');
