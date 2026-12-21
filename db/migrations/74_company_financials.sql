-- Figures read from a company's financial statements filed in ΓΕΜΗ (the
-- income statement of the Greek accounting standards, Ν. 4308/2014). Each
-- statement gives its year and the year before; a later statement's figures
-- for a year replace an earlier one's, since they may be restated.
--
-- The verdict uses them for the workspace's own company: what it keeps from
-- a contract (profit before tax over all income) and whether it meets a
-- tender's turnover requirement. Amounts in euros, as filed.
CREATE TABLE IF NOT EXISTS company_financials (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id UUID NOT NULL REFERENCES entities(id),
    fiscal_year INTEGER NOT NULL,
    turnover NUMERIC(16, 2),
    other_income NUMERIC(16, 2),
    gross_profit NUMERIC(16, 2),
    profit_before_tax NUMERIC(16, 2),
    profit_after_tax NUMERIC(16, 2),
    statement_year INTEGER NOT NULL,   -- the statement these figures were read from
    filing_reference TEXT,             -- company_filings.reference
    document_url TEXT,
    read_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    CONSTRAINT uq_company_financials_year UNIQUE (entity_id, fiscal_year),
    CONSTRAINT ck_company_financials_years CHECK (fiscal_year <= statement_year)
);

GRANT SELECT, INSERT, UPDATE, DELETE ON company_financials TO procintel_app;

-- What one working day of the people preparing an offer costs. With it the
-- cost of each offer is estimated from the tender itself when the profile
-- gives no fixed cost per offer. Optional.
ALTER TABLE business_profiles ADD COLUMN IF NOT EXISTS bid_day_rate NUMERIC(10, 2);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_business_profiles_bid_day_rate') THEN
        ALTER TABLE business_profiles ADD CONSTRAINT ck_business_profiles_bid_day_rate
            CHECK (bid_day_rate IS NULL OR bid_day_rate >= 0);
    END IF;
END $$;
