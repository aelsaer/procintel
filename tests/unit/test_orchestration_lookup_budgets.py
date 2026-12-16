"""A daily lookup budget of 0 switches a provider off without failing the scheduler."""

from __future__ import annotations

import pytest

from services.ingestion.orchestration.jobs import _lookup_budget_env, _positive_int_env


def test_zero_lookup_budget_is_allowed_and_means_off(monkeypatch):
    monkeypatch.setenv("DAILY_MEF_MAX_LOOKUPS", "0")
    assert _lookup_budget_env("DAILY_MEF_MAX_LOOKUPS", 500) == 0
    monkeypatch.delenv("DAILY_MEF_MAX_LOOKUPS")
    assert _lookup_budget_env("DAILY_MEF_MAX_LOOKUPS", 500) == 500


@pytest.mark.parametrize("raw", ["-1", "many"])
def test_invalid_lookup_budget_still_fails(monkeypatch, raw):
    monkeypatch.setenv("DAILY_MEF_MAX_LOOKUPS", raw)
    with pytest.raises(RuntimeError):
        _lookup_budget_env("DAILY_MEF_MAX_LOOKUPS", 500)


def test_other_settings_stay_positive(monkeypatch):
    monkeypatch.setenv("DAILY_VIES_MAX_LOOKUPS", "0")
    with pytest.raises(RuntimeError):
        _positive_int_env("DAILY_VIES_MAX_LOOKUPS", 500)


def test_default_jobs_accept_mef_switched_off(monkeypatch, tmp_path):
    from services.ingestion.orchestration.jobs import default_jobs

    monkeypatch.setenv("DAILY_MEF_MAX_LOOKUPS", "0")
    jobs, _ = default_jobs(raw_root=str(tmp_path))  # must not raise
    assert isinstance(jobs, list)
