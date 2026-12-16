-- Bidders named in award decisions (services/competitors/bidder_scan.py).
-- The bidders themselves go to process_participations with their evidence;
-- this table remembers which documents were read by which extractor version,
-- so a run only reads new documents and a better extractor can read again.
CREATE TABLE IF NOT EXISTS document_bidder_scans (
    document_id UUID PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    process_id UUID NOT NULL REFERENCES procurement_processes(id),
    extractor_version TEXT NOT NULL,
    bidders_found INTEGER NOT NULL DEFAULT 0,   -- 0: no list that names this tender's winner
    scanned_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Awards that carry the same bidder list are lots of one tender
-- (services/analytics/head_to_head.py).
CREATE INDEX IF NOT EXISTS ix_process_participations_list_key
    ON process_participations ((evidence->>'list_key')) WHERE evidence->>'list_key' IS NOT NULL;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'procintel_app') THEN
        GRANT SELECT, INSERT, UPDATE, DELETE ON document_bidder_scans TO procintel_app;
    END IF;
END $$;
