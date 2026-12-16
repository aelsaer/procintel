"""TED Search API v3 wire-contract tests with mocked HTTP."""

import json
from datetime import date
from pathlib import Path

import httpx
import pytest
import respx

from packages.source_clients.retry import TransientServerError
from services.ingestion.connectors.ted.client import TED_SEARCH_FIELDS, TedClient
from services.ingestion.connectors.ted.config import TedConnectorConfig
from services.ingestion.connectors.ted.normalize import normalize_ted_notice

FIXTURE_PATH = Path(__file__).resolve().parents[1] / "fixtures" / "ted" / "notice_sample.json"
SAMPLE_NOTICE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
SAMPLE_BODY = {
    "notices": [SAMPLE_NOTICE],
    "totalNoticeCount": 1,
    "iterationNextToken": None,
    "timedOut": False,
}
BASE_URL = "https://ted.example.test"


def _config(**overrides) -> TedConnectorConfig:
    return TedConnectorConfig(
        base_url=BASE_URL,
        rate_limit_per_minute=6000,
        max_retry_attempts=overrides.pop("max_retry_attempts", 5),
        **overrides,
    )


@respx.mock
async def test_search_notices_posts_official_v3_body_and_parses_total_count():
    route = respx.post(f"{BASE_URL}/v3/notices/search").mock(
        return_value=httpx.Response(200, json=SAMPLE_BODY)
    )
    client = TedClient(_config())
    try:
        page = await client.search_notices(
            country="GR", date_from=date(2025, 1, 1), date_to=date(2025, 1, 30), page=0
        )
    finally:
        await client.aclose()

    request_body = json.loads(route.calls[0].request.content)
    assert request_body == {
        "query": "buyer-country = GRC AND publication-date >= 20250101 AND publication-date <= 20250130",
        "fields": list(TED_SEARCH_FIELDS),
        "limit": 250,
        "scope": "ALL",
        "checkQuerySyntax": False,
        "paginationMode": "ITERATION",
        "onlyLatestVersions": False,
    }
    assert page.is_last_page is True
    assert page.notices[0]["publication-number"] == "123456-2025"


@respx.mock
async def test_iteration_token_drives_cursor_pagination():
    body = {
        "notices": [SAMPLE_NOTICE],
        "totalNoticeCount": 501,
        "iterationNextToken": "next-page-token",
    }
    route = respx.post(f"{BASE_URL}/v3/notices/search").mock(
        return_value=httpx.Response(200, json=body)
    )
    client = TedClient(_config())
    try:
        page = await client.search_notices(
            country="GR",
            date_from=date(2025, 1, 1),
            date_to=date(2025, 1, 30),
            page=1,
            iteration_next_token="current-page-token",
        )
    finally:
        await client.aclose()
    request_body = json.loads(route.calls[0].request.content)
    assert request_body["iterationNextToken"] == "current-page-token"
    assert "page" not in request_body
    assert page.iteration_next_token == "next-page-token"
    assert page.is_last_page is False


@pytest.mark.parametrize(("evidence", "agreement_type"), [
    ({"framework-agreement-lot": ["fa-w-rc"]}, "FRAMEWORK_AGREEMENT"),
    ({"framework-agreement-part": ["fa-wo-rc"]}, "FRAMEWORK_AGREEMENT"),
    ({"framework-agreement-lot": ["none", "fa-mix"]}, "FRAMEWORK_AGREEMENT"),
    ({"framework-agreement-lot": ["none"]}, "STANDARD"),
    ({"contract-framework-agreement": [True]}, "CALL_OFF"),
    ({"framework-agreement-lot": ["fa-w-rc"], "contract-framework-agreement": ["true"]}, "CALL_OFF"),
    ({"framework-agreement-lot": ["fa-w-rc"], "contract-framework-agreement": [False]}, "FRAMEWORK_AGREEMENT"),
    ({"contract-framework-agreement": ["false"]}, "STANDARD"),
])
@respx.mock
async def test_search_returns_requested_framework_evidence_to_normalizer(evidence, agreement_type):
    # Model the provider's projection: unrequested fields are never returned.
    notice = {
        "publication-number": "123456-2025",
        "notice-title": {"eng": ["Public transport services"]},
        **evidence,
    }

    def respond(request):
        fields = json.loads(request.content)["fields"]
        return httpx.Response(200, json={
            "notices": [{key: value for key, value in notice.items() if key in fields}],
        })

    respx.post(f"{BASE_URL}/v3/notices/search").mock(side_effect=respond)
    client = TedClient(_config())
    try:
        page = await client.search_notices(
            country="GR", date_from=date(2025, 1, 1), date_to=date(2025, 1, 30),
        )
    finally:
        await client.aclose()

    normalized = normalize_ted_notice(page.notices[0], ted_notice_id="123456-2025")
    assert normalized.agreement_type == agreement_type


@respx.mock
async def test_5xx_is_retried_then_raises_on_exhaustion():
    respx.post(f"{BASE_URL}/v3/notices/search").mock(return_value=httpx.Response(503))
    client = TedClient(_config(max_retry_attempts=2))
    try:
        with pytest.raises(TransientServerError):
            await client.search_notices(
                country="GR", date_from=date(2025, 1, 1), date_to=date(2025, 1, 30), page=0
            )
    finally:
        await client.aclose()
