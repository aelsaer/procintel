import inspect
from types import SimpleNamespace

from services.analytics.opportunity_scoring import (
    _load_candidates,
    candidate_taxonomy_scope,
    profile_taxonomy_match_mode,
)


def test_scoring_selects_recent_candidate_processes_before_enrichment() -> None:
    source = inspect.getsource(_load_candidates)

    assert "candidate_processes AS MATERIALIZED" in source
    assert "opportunity.act_type IN ('REQUEST', 'APPROVED_REQUEST', 'NOTICE')" in source
    assert "LEFT JOIN LATERAL" in source
    assert "procintel_act_is_analytics_eligible(opportunity.id)" in source
    assert "procintel_taxonomy_match" in source


def test_candidate_taxonomy_scope_preserves_keyword_required_semantics() -> None:
    cpv_likes, keyword_patterns = candidate_taxonomy_scope([
        SimpleNamespace(filters={
            "cpv_prefixes": ["72"],
            "keywords": ["GIS"],
            "taxonomy_match_mode": "KEYWORD_REQUIRED",
        })
    ])

    assert cpv_likes == []
    assert keyword_patterns


def test_candidate_taxonomy_scope_keeps_confirmed_exact_cpvs_in_mixed_profile() -> None:
    cpv_likes, keyword_patterns = candidate_taxonomy_scope([
        SimpleNamespace(filters={
            "cpv_prefixes": ["72", "38221000"],
            "keywords": ["GIS"],
            "taxonomy_match_mode": "KEYWORD_REQUIRED",
        })
    ])

    assert cpv_likes == ["38221000%"]
    assert keyword_patterns


def test_candidate_taxonomy_scope_disables_prefilter_for_unscoped_rule() -> None:
    cpv_likes, keyword_patterns = candidate_taxonomy_scope([
        SimpleNamespace(filters={"cpv_prefixes": ["72"]}),
        SimpleNamespace(filters={}),
    ])

    assert cpv_likes == []
    assert keyword_patterns == []


def test_exact_profile_cpv_does_not_require_literal_keyword() -> None:
    assert profile_taxonomy_match_mode(["38221000"], ["GIS"]) == "ANY"


def test_broad_profile_cpv_requires_keyword_precision() -> None:
    assert profile_taxonomy_match_mode(["72"], ["GIS"]) == "KEYWORD_REQUIRED"
