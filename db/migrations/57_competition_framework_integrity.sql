-- Payment acts may inherit a framework marker from the source contract, but
-- they are execution evidence rather than framework parents.
UPDATE procurement_acts
SET agreement_type = 'CALL_OFF',
    framework_ceiling_amount = NULL,
    updated_at = now()
WHERE is_current = TRUE
  AND act_type = 'PAYMENT'
  AND agreement_type = 'FRAMEWORK_AGREEMENT';

-- Competitor and profile taxonomy filters begin with CPV prefixes. The
-- original (act_id, cpv_code) primary key cannot support that access path.
CREATE INDEX IF NOT EXISTS ix_act_cpv_codes_code_pattern
ON act_cpv_codes (cpv_code text_pattern_ops, act_id);
