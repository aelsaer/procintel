-- Company websites, facts found on them, publisher media mentions and ΓΕΜΗ
-- filings (docs/architecture/web-intelligence.md). Public company-level data,
-- shared across workspaces like the procurement records. Every fact keeps the
-- page it came from and a short quote; pages themselves are not stored.
-- Media keeps title, date, link, the publisher's summary and a snippet
-- around the match; article bodies are read for matching only.

CREATE TABLE IF NOT EXISTS company_websites (
    entity_id UUID PRIMARY KEY REFERENCES entities(id),
    url TEXT NOT NULL,
    final_url TEXT,
    discovered_from TEXT NOT NULL CHECK (discovered_from IN ('GEMI_WEBSITE', 'GEMI_EMAIL_DOMAIN', 'MANUAL')),
    verification TEXT NOT NULL DEFAULT 'UNVERIFIED'
        CHECK (verification IN ('AFM_ON_SITE', 'REGISTRY_DECLARED', 'NAME_ON_SITE', 'UNVERIFIED')),
    status TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (status IN ('PENDING', 'OK', 'ROBOTS_DISALLOWED', 'UNREACHABLE', 'NOT_HTML', 'BLOCKED_ADDRESS', 'ERROR')),
    pages_crawled INTEGER NOT NULL DEFAULT 0,
    last_crawled_at TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS company_web_facts (
    id UUID PRIMARY KEY,
    entity_id UUID NOT NULL REFERENCES entities(id),
    fact_type TEXT NOT NULL CHECK (fact_type IN ('CERTIFICATION', 'OFFICE', 'REFERENCE', 'SERVICE', 'SOCIAL_PROFILE')),
    value TEXT NOT NULL,
    normalized_value TEXT NOT NULL,
    postal_code TEXT,
    nuts_code TEXT,
    related_entity_id UUID REFERENCES entities(id),   -- the buyer a REFERENCE names, when it matches one
    evidence_url TEXT NOT NULL,
    evidence_quote TEXT,
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    UNIQUE (entity_id, fact_type, normalized_value)
);
CREATE INDEX IF NOT EXISTS ix_company_web_facts_entity ON company_web_facts (entity_id, fact_type) WHERE is_current;
CREATE INDEX IF NOT EXISTS ix_company_web_facts_related ON company_web_facts (related_entity_id) WHERE related_entity_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS media_articles (
    id UUID PRIMARY KEY,
    url TEXT NOT NULL UNIQUE,
    source_domain TEXT NOT NULL,
    scope TEXT NOT NULL,              -- NATIONAL, SECTOR or a NUTS-2 code
    discovered_via TEXT NOT NULL CHECK (discovered_via IN ('FEED', 'SEARCH')),
    title TEXT NOT NULL,
    summary TEXT,                     -- publisher's feed summary, trimmed
    published_at TIMESTAMPTZ,
    fetched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    matched_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_media_articles_unmatched ON media_articles (fetched_at) WHERE matched_at IS NULL;

CREATE TABLE IF NOT EXISTS media_mentions (
    id UUID PRIMARY KEY,
    article_id UUID NOT NULL REFERENCES media_articles(id) ON DELETE CASCADE,
    entity_id UUID NOT NULL REFERENCES entities(id),
    matched_name TEXT NOT NULL,
    snippet TEXT,
    category TEXT NOT NULL DEFAULT 'OTHER' CHECK (category IN ('AWARD', 'PROJECT', 'DISPUTE', 'CORPORATE', 'OTHER')),
    confidence NUMERIC(4, 3) NOT NULL,
    region_nuts TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (article_id, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_media_mentions_entity ON media_mentions (entity_id);

-- One row per (company, publisher) search so repeat runs only refresh stale ones.
CREATE TABLE IF NOT EXISTS media_searches (
    entity_id UUID NOT NULL REFERENCES entities(id),
    source_domain TEXT NOT NULL,
    query TEXT NOT NULL,
    searched_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    results INTEGER NOT NULL DEFAULT 0,
    mentions INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (entity_id, source_domain)
);

CREATE TABLE IF NOT EXISTS company_filings (
    id UUID PRIMARY KEY,
    entity_id UUID NOT NULL REFERENCES entities(id),
    source TEXT NOT NULL DEFAULT 'GEMI',
    reference TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('FINANCIAL_STATEMENTS', 'BOARD', 'CAPITAL', 'STATUTES', 'OTHER')),
    fiscal_year INTEGER,
    subject TEXT,
    summary TEXT,
    decided_on DATE,
    registered_on DATE,
    document_url TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (entity_id, source, reference)
);
CREATE INDEX IF NOT EXISTS ix_company_filings_entity ON company_filings (entity_id, registered_on DESC);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procintel_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE
            ON company_websites, company_web_facts, media_articles, media_mentions, media_searches, company_filings
            TO procintel_app;
    END IF;
END $$;
