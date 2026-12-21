-- Rows moved from one company to another by a merge, so the merge can be
-- undone exactly. A merge marks the duplicate MERGED (entities.merged_into_id)
-- and also moves its awards, participations, payments and other records to the
-- surviving company, because the analytics read those rows by entity id and do
-- not follow merged_into_id. An undo moves back exactly the rows listed here.
--
-- row_key identifies the moved row afterwards: its id, or for the two tables
-- keyed otherwise, company_websites (the entity id) and media_searches (the
-- source domain). previous holds what else the move changed, such as an ΑΦΜ
-- identifier kept on the survivor as scheme AFM_ALIAS.
CREATE TABLE IF NOT EXISTS entity_merge_moves (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    merge_log_id UUID NOT NULL REFERENCES entity_merge_log(id) ON DELETE CASCADE,
    table_name TEXT NOT NULL,
    column_name TEXT NOT NULL,
    row_key TEXT NOT NULL,
    previous JSONB
);

CREATE INDEX IF NOT EXISTS ix_entity_merge_moves_log ON entity_merge_moves (merge_log_id, table_name, column_name);

-- A merge looks these up for every company it merges.
CREATE INDEX IF NOT EXISTS ix_entities_merged_into ON entities (merged_into_id) WHERE merged_into_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_funding_project_bodies_entity ON funding_project_bodies (entity_id);

GRANT SELECT, INSERT, UPDATE, DELETE ON entity_merge_moves TO procintel_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON entity_merge_log TO procintel_app;
