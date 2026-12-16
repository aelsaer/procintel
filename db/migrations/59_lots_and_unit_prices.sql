-- Lot observations belong to their source act, even before process resolution.
ALTER TABLE procurement_lots ALTER COLUMN process_id DROP NOT NULL;
ALTER TABLE procurement_lots ADD COLUMN act_id UUID REFERENCES procurement_acts(id) ON DELETE CASCADE;
ALTER TABLE procurement_lots ADD COLUMN source_record_id UUID REFERENCES source_records(id);
ALTER TABLE procurement_lots ADD COLUMN cpv_codes TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE procurement_lots ADD COLUMN suppliers JSONB NOT NULL DEFAULT '[]';
ALTER TABLE procurement_lots ADD COLUMN evidence JSONB NOT NULL DEFAULT '{}';
CREATE UNIQUE INDEX uq_lot_source_act ON procurement_lots(act_id, source_lot_id);

CREATE TABLE procurement_line_items (
    id UUID PRIMARY KEY,
    act_id UUID NOT NULL REFERENCES procurement_acts(id) ON DELETE CASCADE,
    lot_id UUID REFERENCES procurement_lots(id) ON DELETE SET NULL,
    source_record_id UUID NOT NULL REFERENCES source_records(id),
    source_line_id TEXT NOT NULL,
    description TEXT NOT NULL,
    specification_key TEXT NOT NULL,
    cpv_code TEXT,
    quantity NUMERIC(24,6),
    unit TEXT,
    unit_price NUMERIC(24,6),
    total_net NUMERIC(24,6),
    currency CHAR(3),
    tax_basis TEXT NOT NULL DEFAULT 'NET',
    evidence JSONB NOT NULL,
    UNIQUE (act_id, source_line_id),
    CHECK (quantity IS NULL OR quantity > 0),
    CHECK (unit_price IS NULL OR unit_price >= 0)
);
CREATE INDEX ix_line_items_comparable ON procurement_line_items(specification_key, unit, currency, cpv_code);
GRANT SELECT, INSERT, UPDATE, DELETE ON procurement_line_items TO procintel_app;

CREATE FUNCTION procintel_sync_lot_process() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE procurement_lots SET process_id = NEW.process_id WHERE act_id = NEW.id;
    RETURN NEW;
END;
$$;
CREATE TRIGGER sync_lot_process AFTER UPDATE OF process_id ON procurement_acts
FOR EACH ROW WHEN (OLD.process_id IS DISTINCT FROM NEW.process_id)
EXECUTE FUNCTION procintel_sync_lot_process();
