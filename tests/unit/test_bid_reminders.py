from datetime import datetime, timezone

from services.bids.reminders import RETRY_CAP_SECONDS, _next_retry_at


def test_reminder_retry_uses_bounded_exponential_backoff():
    now = datetime(2026, 8, 13, tzinfo=timezone.utc)

    assert (_next_retry_at(now, 1) - now).total_seconds() == 60
    assert (_next_retry_at(now, 4) - now).total_seconds() == 480
    assert (_next_retry_at(now, 99) - now).total_seconds() == RETRY_CAP_SECONDS


def _reminder_row():
    import uuid
    from datetime import datetime, timezone

    return {"id": uuid.uuid4(), "tenant_id": uuid.uuid4(), "process_id": uuid.uuid4(),
            "recipient_email": "owner@company.gr", "task_title": "Upload the guarantee letter",
            "requirement_title": None, "remind_at": datetime(2026, 12, 3, 9, 0, tzinfo=timezone.utc)}


async def test_reminder_webhook_is_signed(monkeypatch):
    import hashlib
    import hmac

    import httpx

    from services.bids.reminders import _deliver_external

    monkeypatch.setenv("BID_REMINDER_WEBHOOK_URL", "https://hooks.company.test/reminders")
    monkeypatch.setenv("BID_REMINDER_WEBHOOK_SECRET", "shared")
    seen = {}

    def handler(request):
        seen["signature"] = request.headers["X-Procintel-Signature"]
        seen["body"] = request.content
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await _deliver_external(client, "WEBHOOK", _reminder_row()) == (True, False, None)
    expected = hmac.new(b"shared", seen["body"], hashlib.sha256).hexdigest()
    assert seen["signature"] == f"sha256={expected}"


async def test_email_reminder_uses_smtp_when_no_relay_is_configured(monkeypatch):
    import httpx

    from services.bids import reminders

    monkeypatch.delenv("BID_REMINDER_EMAIL_WEBHOOK_URL", raising=False)
    monkeypatch.setenv("SMTP_HOST", "smtp.company.test")
    sent = []
    monkeypatch.setattr(reminders, "_send_sync", lambda config, **kwargs: sent.append(kwargs))
    async with httpx.AsyncClient() as client:
        assert await reminders._deliver_external(client, "EMAIL", _reminder_row()) == (True, False, None)
    assert sent[0]["to_address"] == "owner@company.gr"
    assert sent[0]["subject"] == "[ProcIntel] Bid reminder: Upload the guarantee letter"

    monkeypatch.delenv("SMTP_HOST")
    async with httpx.AsyncClient() as client:
        delivered, terminal, message = await reminders._deliver_external(client, "EMAIL", _reminder_row())
    assert (delivered, terminal, message) == (False, True, "EMAIL reminder delivery is not configured")
