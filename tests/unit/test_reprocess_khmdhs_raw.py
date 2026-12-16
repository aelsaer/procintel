from scripts import reprocess_khmdhs_raw as module


def test_payloads_resolve_from_relative_and_container_paths(tmp_path):
    host_raw = tmp_path / "project" / "raw"
    volume_raw = tmp_path / "volume" / "raw"
    relative = host_raw / "khmdhs" / "contract" / "a.json"
    absolute = volume_raw / "khmdhs" / "auction" / "b.json"
    for path in (relative, absolute):
        path.parent.mkdir(parents=True)
        path.write_text("{}")
    roots = [volume_raw, host_raw]
    assert module.resolve_payload_path("raw/khmdhs/contract/a.json", roots) == relative
    assert module.resolve_payload_path("/var/lib/procintel/raw/khmdhs/auction/b.json", roots) == absolute
    assert module.resolve_payload_path("file://" + str(absolute), roots) == absolute
    assert module.resolve_payload_path("mem://contract/x", roots) is None
    assert module.resolve_payload_path("raw/khmdhs/missing.json", roots) is None


def test_default_selection_targets_acts_without_suppliers():
    sql = str(module.build_selection(resources=["contract"], all_acts=False, after_id=None, batch_size=10))
    assert "NOT (EXISTS" in sql and "act_parties.party_role IN" in sql
    sql_all = str(module.build_selection(resources=["contract"], all_acts=True, after_id=None, batch_size=10))
    assert "act_parties" not in sql_all
