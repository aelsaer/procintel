-- What one offer costs the company to prepare and what it keeps from a
-- contract it wins. With them the verdict says whether a tender can pay back
-- the cost of bidding. Both are optional.
ALTER TABLE business_profiles
    ADD COLUMN IF NOT EXISTS bid_cost NUMERIC(12, 2),
    ADD COLUMN IF NOT EXISTS margin_pct NUMERIC(5, 2);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_business_profiles_bid_economics') THEN
        ALTER TABLE business_profiles ADD CONSTRAINT ck_business_profiles_bid_economics
            CHECK ((bid_cost IS NULL OR bid_cost >= 0) AND (margin_pct IS NULL OR margin_pct BETWEEN 0 AND 100));
    END IF;
END $$;
