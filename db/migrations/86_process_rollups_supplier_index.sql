-- 86_process_rollups_supplier_index.sql
-- The tender verdict looks up the awards of a handful of companies in
-- process_rollups: the likely competitors' wins, and whether the winners of
-- comparable awards had won from that buyer before. Without an index on the
-- winner lists each lookup read the whole view from disk (about 0.25 s each,
-- 30,000 pages, on every tender page). The queries add
-- `supplier_entity_ids && <the ids>` so this index can be used.
--
-- The view is created by db/marts/analytics_marts.sql, which runs after the
-- migrations on a new database and creates the same index; here it is added
-- to an existing view. CREATE INDEX takes a SHARE lock: pages keep reading
-- the view while it builds, only a refresh would wait.
DO $$
BEGIN
    IF to_regclass('public.process_rollups') IS NOT NULL THEN
        CREATE INDEX IF NOT EXISTS ix_process_rollups_suppliers
            ON process_rollups USING gin (supplier_entity_ids);
    END IF;
END $$;
