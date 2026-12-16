import smtplib

from services.alerts.email_delivery import _format_email, _is_permanent_rejection, is_valid_email_address
from services.alerts.formatting import format_alert


def test_digest_email_lists_events_instead_of_a_raw_dump(monkeypatch):
    monkeypatch.setenv("PROCINTEL_WEB_ORIGIN", "https://app.procintel.test")
    subject, body = _format_email(event_type="alert.digest", payload={
        "rule_name": "IT tenders",
        "schedule": "DAILY_DIGEST",
        "period_started_at": "2026-11-30T09:00:00+00:00",
        "period_ended_at": "2026-12-01T09:00:00+00:00",
        "event_count": 25,
        "events": [
            {"event_type": "opportunity.created", "object_id": "a", "triggered_at": "2026-11-30T10:15:00+00:00", "title": "Servers"},
            {"event_type": "contract.created", "object_id": "b", "triggered_at": "2026-11-30T11:00:00+00:00", "title": None},
        ],
    })
    assert subject == "[ProcIntel] IT tenders: 25 new alerts"
    assert "{" not in body and "'event_type'" not in body
    assert "1. Untitled record" in body  # newest first
    assert "2. Servers" in body
    assert "New opportunity · 2026-11-30 10:15" in body
    assert "Showing the latest 2 of 25." in body
    assert "Open ProcIntel: https://app.procintel.test/" in body


def test_immediate_alert_shows_title_and_changed_fields():
    message = format_alert(event_type="opportunity.updated", payload={
        "title": "Hospital beds", "deadline": ["2026-12-01", "2026-12-15"], "object_id": "x",
    })
    assert message.subject == "[ProcIntel] Opportunity updated: Hospital beds"
    assert message.facts == [("Deadline", "2026-12-01 → 2026-12-15")]


def test_only_a_5xx_recipient_refusal_is_permanent():
    assert _is_permanent_rejection(smtplib.SMTPRecipientsRefused({"a@b.gr": (550, b"no such user")}))
    assert not _is_permanent_rejection(smtplib.SMTPRecipientsRefused({"a@b.gr": (451, b"try later")}))
    assert not _is_permanent_rejection(smtplib.SMTPSenderRefused(550, b"bad sender", "alerts@x.gr"))
    assert not _is_permanent_rejection(smtplib.SMTPServerDisconnected("gone"))


def test_email_address_validation():
    assert is_valid_email_address("analyst@company.gr")
    for value in ["analyst", "a@b", "a b@c.gr", "a@b.gr, c@d.gr", " a@b.gr", "a@b.gr\nBcc: x@y.gr"]:
        assert not is_valid_email_address(value)
