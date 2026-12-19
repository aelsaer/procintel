-- The workspace's own company, by its ΑΦΜ. With it the verdict knows where the
-- company already works: a renewal of its own contract, a buyer that already
-- knows it, and that it is not its own rival. The ΑΦΜ is looked up in
-- entity_identifiers when needed, so merges and splits of company records do
-- not leave a stale link. Optional.
ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS company_afm TEXT;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_business_profiles_company_afm') THEN
        ALTER TABLE business_profiles ADD CONSTRAINT ck_business_profiles_company_afm
            CHECK (company_afm IS NULL OR company_afm ~ '^[0-9]{9}$');
    END IF;
END $$;
