-- Where a supplier is established, as declared in each ΚΗΜΔΗΣ award
-- (contractingMembersDataList[].nutsCode, NUTS-3) or contract (country).
-- Kept per record, so a company that moves keeps its dated history; the
-- regional-strength rating uses the most frequent recent declaration.
ALTER TABLE act_parties ADD COLUMN IF NOT EXISTS nuts_code TEXT;
ALTER TABLE act_parties ADD COLUMN IF NOT EXISTS country_code TEXT;
CREATE INDEX IF NOT EXISTS ix_act_parties_entity_nuts
    ON act_parties (entity_id, nuts_code) WHERE nuts_code IS NOT NULL;
