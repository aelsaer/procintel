-- 81_bid_journal_append_only.sql
-- The bid journal is append-only: a correction is a new entry that replaces
-- an earlier one (migration 78 grants the app only SELECT and INSERT). But
-- migration 16's default privileges gave the app UPDATE and DELETE on every
-- new table, so an entry could still be rewritten or removed. Nothing in the
-- app does either. Removing a workspace or a tenant still removes its
-- entries: foreign-key cascades run as the table owner.
REVOKE UPDATE, DELETE, TRUNCATE ON bid_journal FROM procintel_app;
