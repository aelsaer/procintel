-- One-off data fix, 19 December 2026, approved by the product owner.
--
-- The demo company 00000000-0000-0000-0000-000000000202 ("ΑΛΦΑ ΚΑΘΑΡΙΣΜΟΙ ΙΚΕ")
-- was seeded with ΔΕΗ's real ΑΦΜ 090000045, so every real ΔΕΗ record loaded
-- later attached to it and ΔΕΗ's awards showed under the demo name. This moves
-- everything real to a ΔΕΗ entity named as in ΓΕΜΗ and leaves the demo company
-- only the demo tender's participations (process ...0301), which the browser
-- tests use.
--
-- Safe to run again: it reuses the ΔΕΗ entity once it exists and moves rows
-- that landed on the demo company in the meantime (the loaders keep adding).
DO $$
DECLARE
    demo CONSTANT uuid := '00000000-0000-0000-0000-000000000202';
    demo_process CONSTANT uuid := '00000000-0000-0000-0000-000000000301';
    dei uuid;
    moved jsonb := '{}'::jsonb;
    n integer;
BEGIN
    SELECT entity_id INTO dei FROM entity_identifiers
    WHERE scheme = 'AFM' AND value_normalized = '090000045' AND entity_id <> demo AND is_current
    LIMIT 1;
    IF dei IS NULL THEN
        dei := gen_random_uuid();
        INSERT INTO entities (id, entity_type, canonical_name, normalized_name, country_code, status)
        VALUES (dei, 'COMPANY', 'ΔΗΜΟΣΙΑ ΕΠΙΧΕΙΡΗΣΗ ΗΛΕΚΤΡΙΣΜΟΥ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ',
                'ΔΗΜΟΣΙΑ ΕΠΙΧΕΙΡΗΣΗ ΗΛΕΚΤΡΙΣΜΟΥ ΑΝΩΝΥΜΗ ΕΤΑΙΡΕΙΑ', 'GR', 'ACTIVE');
    END IF;

    UPDATE entity_identifiers SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('entity_identifiers', n);
    UPDATE act_parties SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('act_parties', n);
    UPDATE company_filings SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('company_filings', n);
    UPDATE company_web_facts SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('company_web_facts', n);
    IF NOT EXISTS (SELECT 1 FROM company_websites WHERE entity_id = dei) THEN
        UPDATE company_websites SET entity_id = dei WHERE entity_id = demo;
        GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('company_websites', n);
    END IF;
    UPDATE entity_addresses SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('entity_addresses', n);
    UPDATE entity_company_snapshots SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('entity_company_snapshots', n);
    UPDATE entity_contacts SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('entity_contacts', n);
    UPDATE framework_supplier_memberships SET supplier_entity_id = dei WHERE supplier_entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('framework_supplier_memberships', n);
    UPDATE funding_project_participations SET entity_id = dei WHERE entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('funding_project_participations', n);
    UPDATE mef_expenses SET recipient_entity_id = dei WHERE recipient_entity_id = demo;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('mef_expenses', n);
    UPDATE process_participations SET entity_id = dei WHERE entity_id = demo AND process_id <> demo_process;
    GET DIAGNOSTICS n = ROW_COUNT; moved := moved || jsonb_build_object('process_participations', n);

    INSERT INTO audit_log (action, object_type, object_id, details)
    VALUES ('entity.split', 'entities', dei, jsonb_build_object(
        'from_entity_id', demo, 'reason', 'demo company held ΔΕΗ''s real ΑΦΜ 090000045',
        'script', 'scripts/data_fixes/2026-12-19_split_dei_from_demo_company.sql', 'moved', moved));
    RAISE NOTICE 'ΔΕΗ entity %, moved %', dei, moved;
END $$;
