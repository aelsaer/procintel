"""DB-free checks: the app must be importable and its schema/routes buildable
without DATABASE_URL set (apps/api/db.py creates its engine lazily), and the
one DB-free endpoint (/health) must actually work end-to-end."""

import httpx

from apps.api.main import app

EXPECTED_PATHS = {
    "/health",
    "/health/ready",
    "/v1/account/members",
    "/v1/account/members/{membership_id}",
    "/v1/account/invitations",
    "/v1/account/invitations/{invitation_id}",
    "/v1/account/invitations/accept",
    "/v1/account/api-keys",
    "/v1/account/api-keys/{key_id}",
    "/v1/contracts/{identifier}",
    "/v1/document-intelligence/search",
    "/v1/document-intelligence/ask",
    "/v1/document-intelligence/{process_id}/extract-requirements",
    "/v1/processes/{process_id}",
    "/v1/processes/{process_id}/timeline",
    "/v1/search",
    "/v1/buyers/{buyer_id}",
    "/v1/buyers/{buyer_id}/suppliers",
    "/v1/companies/{company_id}",
    "/v1/companies/{company_id}/contracts",
    "/v1/companies/registry/search",
    "/v1/companies/registry/resolve/{gemi_number}",
    "/v1/alert-rules",
    "/v1/search/fulltext",
    "/v1/search/catalogs",
    "/v1/search/catalogs/opportunities",
    "/v1/fetch-requests",
    "/v1/fetch-requests/{request_id}",
    "/v1/analytics/top-suppliers",
    "/v1/analytics/top-buyers",
    "/v1/analytics/market-overview",
    "/v1/analytics/opportunities",
    "/v1/analytics/region-activity",
    "/v1/analytics/regions",
    "/v1/analytics/locations",
    "/v1/analytics/data-coverage",
    "/v1/analytics/reference-sources",
    "/v1/competitors/discover",
    "/v1/competitors/{company_id}",
    "/v1/processes/{process_id}/competition",
    "/v1/processes/{process_id}/similar-contracts",
    "/v1/alert-rules/{rule_id}",
    "/v1/alert-rules/{rule_id}/preview",
    "/v1/alert-rules/events",
    "/v1/alert-rules/events/{event_id}/read",
    "/v1/alert-rules/delivery-history",
    "/v1/alert-rules/digest-history",
    "/v1/business-profile",
    "/v1/business-profile/classify",
    "/v1/business-profile/scoring-status",
    "/v1/business-profile/relevance-feedback",
    "/v1/business-profile/relevance-feedback/{process_id}",
    "/v1/bids",
    "/v1/bids/{process_id}",
    "/v1/bids/{process_id}/tasks",
    "/v1/bids/{process_id}/tasks/{task_id}",
    "/v1/bids/{process_id}/requirements",
    "/v1/bids/{process_id}/requirements/{requirement_id}",
    "/v1/bids/certificates",
    "/v1/bids/certificates/{certificate_id}",
    "/v1/bids/{process_id}/certificates",
    "/v1/bids/{process_id}/certificates/{link_id}",
    "/v1/bids/{process_id}/comments",
    "/v1/bids/{process_id}/comments/{comment_id}",
    "/v1/bids/{process_id}/reminders",
    "/v1/bids/{process_id}/reminders/{reminder_id}",
    "/v1/bids/{process_id}/reminders/{reminder_id}/retry",
    "/v1/bids/{process_id}/crm-handoffs",
    "/v1/workspace/me",
    "/v1/workspace/login",
    "/v1/workspace/saved-searches",
    "/v1/workspace/saved-searches/{item_id}",
    "/v1/workspace/pipeline",
    "/v1/workspace/pipeline/{item_id}",
    "/v1/workspace/notes",
    "/v1/workspace/notes/{note_id}",
    "/v1/workspace/tags",
    "/v1/workspace/tags/links",
    "/v1/workspace/tags/{tag_id}/links",
    "/v1/workspace/tags/{tag_id}/links/{object_type}/{object_id}",
    "/v1/workspace/watches",
    "/v1/workspace/watches/{watch_id}",
    "/v1/evidence/methodologies",
    "/v1/evidence/methodologies/{metric}",
    "/v1/evidence/{object_type}/{object_id}",
    "/v1/entity-review/candidates",
    "/v1/entity-review/candidates/{candidate_id}/review",
    "/v1/entity-review/generate",
    "/v1/entity-review/merges",
    "/v1/entity-review/merges/{merge_id}/undo",
    "/v1/intelligence/markets",
    "/v1/intelligence/market-dashboard",
    "/v1/intelligence/opportunities",
    "/v1/intelligence/buyers/{buyer_id}",
    "/v1/intelligence/suppliers/{supplier_id}",
    "/v1/intelligence/renewals",
    "/v1/intelligence/risk-indicators",
    "/v1/intelligence/funding",
    "/v1/intelligence/funding/{project_id}",
    "/v1/intelligence/funding-links/review",
    "/v1/intelligence/funding-links/{link_id}/review",
    "/v1/intelligence/relationships",
    "/v1/intelligence/assistant",
    "/v1/intelligence/signals",
    "/v1/exports",
    "/v1/exports/{job_id}/download",
    "/v1/exports/{job_id}/retry",
    "/v1/document-intelligence/{process_id}/compliance",
    "/v1/document-intelligence/{process_id}/extract-compliance",
    "/v1/document-intelligence/{process_id}/comparisons",
    "/v1/document-intelligence/{process_id}/compare",
}

MARKET_READINESS_PATHS = {
    "/v1/onboarding/status",
    "/v1/onboarding/suggest",
    "/v1/onboarding/complete",
    "/v1/bid-reports/{process_id}",
    "/v1/bid-reports/{process_id}/pdf",
    "/v1/bid-reports/{process_id}/verdict",
    "/v1/buyers/{buyer_id}/decision-makers",
    "/v1/decision-makers/watches",
    "/v1/decision-makers/{decision_maker_id}/watch",
    "/v1/frameworks",
    "/v1/frameworks/{framework_act_id}/watch",
    "/v1/proposals/library",
    "/v1/proposals/library/{content_id}",
    "/v1/proposals/process/{process_id}",
    "/v1/proposals/process/{process_id}/generate",
    "/v1/proposals/sections/{section_id}",
    "/v1/proposals/sections/{section_id}/versions",
    "/v1/proposals/process/{process_id}/export.docx",
    "/v1/commercial/plans",
    "/v1/commercial/provision",
    "/v1/commercial/subscription",
    "/v1/commercial/checkout",
    "/v1/support/tickets",
    "/v1/account-success/tasks",
    "/v1/account-success/tasks/{task_id}",
    "/v1/status",
    "/v1/help/articles",
    "/v1/sector-profiles",
    "/v1/document-tools/phrase-monitors",
    "/v1/document-tools/phrase-monitors/{monitor_id}",
    "/v1/document-tools/phrase-monitors/{monitor_id}/evaluate",
    "/v1/document-tools/process/{process_id}/bulk.zip",
    "/v1/document-tools/documents/{document_id}/convert.docx",
    "/v1/europe/benchmarks",
    "/v1/europe/opportunities",
}


def test_openapi_schema_builds_without_a_database():
    schema = app.openapi()
    paths = set(schema["paths"].keys())
    assert EXPECTED_PATHS <= paths
    assert MARKET_READINESS_PATHS <= paths


async def test_health_endpoint_works_without_a_database(monkeypatch):
    monkeypatch.delenv("PROCINTEL_COMMIT", raising=False)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "commit": "unknown"}


async def test_health_shows_the_commit_the_image_was_built_from(monkeypatch):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        monkeypatch.setenv("PROCINTEL_COMMIT", "50E5FB6")
        built = (await client.get("/health")).json()
        # Anything that is not a commit is not repeated back.
        monkeypatch.setenv("PROCINTEL_COMMIT", "<script>")
        odd = (await client.get("/health")).json()
    assert built == {"status": "ok", "commit": "50e5fb6"}
    assert odd["commit"] == "unknown"
