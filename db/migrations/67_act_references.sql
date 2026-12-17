-- The ΑΔΑΜ each ΚΗΜΔΗΣ record names: its own, and those of the request,
-- notice, award, contract or payment it belongs with
-- (services/linkage/khmdhs_references.py). Acts that share an ΑΔΑΜ are one
-- procurement, so grouping needs no adamChain lookup. A reference to a record
-- not loaded yet stays here and works when that record arrives.
CREATE TABLE IF NOT EXISTS act_references (
    act_id UUID NOT NULL REFERENCES procurement_acts(id) ON DELETE CASCADE,
    adam TEXT NOT NULL,
    field TEXT NOT NULL,          -- source field; 'referenceNumber' is the record's own ΑΔΑΜ
    PRIMARY KEY (act_id, adam, field)
);
CREATE INDEX IF NOT EXISTS ix_act_references_adam ON act_references (adam);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procintel_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON act_references TO procintel_app;
    END IF;
END $$;
