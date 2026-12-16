"""Connector-level tests against mocked HTTP (respx); no live VIES call."""

import httpx
import pytest
import respx

from packages.source_clients.retry import TransientServerError
from services.ingestion.connectors.vies.client import ViesClient
from services.ingestion.connectors.vies.config import DEFAULT_BASE_URL, ViesConnectorConfig

BASE_URL = "https://vies.example.test"

VALID_RESPONSE_XML = """<?xml version="1.0"?>
<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/">
  <soap:Body>
    <checkVatResponse>
      <countryCode>DE</countryCode>
      <vatNumber>123456789</vatNumber>
      <valid>true</valid>
      <name>EXAMPLE TECH GMBH</name>
    </checkVatResponse>
  </soap:Body>
</soap:Envelope>"""

INVALID_RESPONSE_XML = VALID_RESPONSE_XML.replace("<valid>true</valid>", "<valid>false</valid>")
UNPARSEABLE_RESPONSE_XML = "<soap:Envelope><soap:Body>unexpected</soap:Body></soap:Envelope>"


def _config(**overrides) -> ViesConnectorConfig:
    return ViesConnectorConfig(
        base_url=BASE_URL,
        rate_limit_per_minute=6000,
        max_retry_attempts=overrides.pop("max_retry_attempts", 5),
        **overrides,
    )


def test_official_service_is_the_default(monkeypatch):
    monkeypatch.delenv("VIES_API_BASE_URL", raising=False)
    assert ViesConnectorConfig.from_env().base_url == DEFAULT_BASE_URL


@respx.mock
async def test_check_vat_parses_valid_true():
    route = respx.post(f"{BASE_URL}/checkVatService").mock(
        return_value=httpx.Response(200, content=VALID_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    )

    client = ViesClient(_config())
    try:
        response = await client.check_vat(country_code="DE", vat_number="123456789")
    finally:
        await client.aclose()

    assert response.valid is True
    sent_body = route.calls[0].request.content.decode()
    assert "<urn:countryCode>DE</urn:countryCode>" in sent_body
    assert "<urn:vatNumber>123456789</urn:vatNumber>" in sent_body


@respx.mock
async def test_check_vat_parses_valid_false():
    respx.post(f"{BASE_URL}/checkVatService").mock(
        return_value=httpx.Response(200, content=INVALID_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    )

    client = ViesClient(_config())
    try:
        response = await client.check_vat(country_code="DE", vat_number="123456789")
    finally:
        await client.aclose()

    assert response.valid is False


@respx.mock
async def test_check_vat_unparseable_response_is_none_not_false():
    respx.post(f"{BASE_URL}/checkVatService").mock(
        return_value=httpx.Response(200, content=UNPARSEABLE_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    )

    client = ViesClient(_config())
    try:
        response = await client.check_vat(country_code="DE", vat_number="123456789")
    finally:
        await client.aclose()

    assert response.valid is None


@respx.mock
async def test_5xx_is_retried_then_raises_on_exhaustion():
    respx.post(f"{BASE_URL}/checkVatService").mock(return_value=httpx.Response(503))

    client = ViesClient(_config(max_retry_attempts=2))
    try:
        with pytest.raises(TransientServerError):
            await client.check_vat(country_code="DE", vat_number="123456789")
    finally:
        await client.aclose()


def _fault(code: str) -> str:
    return ('<soap:Envelope xmlns:soap="http://schemas.xmlsoap.org/soap/envelope/"><soap:Body><soap:Fault>'
            f'<faultcode>soap:Server</faultcode><faultstring>{code}</faultstring></soap:Fault></soap:Body></soap:Envelope>')


@respx.mock
async def test_invalid_input_fault_is_not_retried_and_does_not_open_the_circuit():
    route = respx.post(f"{BASE_URL}/checkVatService").mock(return_value=httpx.Response(500, text=_fault("INVALID_INPUT")))
    client = ViesClient(_config(max_retry_attempts=3))
    try:
        for _ in range(6):  # more than the circuit breaker threshold
            response = await client.check_vat(country_code="DE", vat_number="??")
            assert (response.valid, response.fault) == (None, "INVALID_INPUT")
        assert route.call_count == 6
    finally:
        await client.aclose()


@respx.mock
async def test_temporary_fault_is_retried_and_vat_number_is_escaped():
    route = respx.post(f"{BASE_URL}/checkVatService").mock(side_effect=[
        httpx.Response(500, text=_fault("MS_MAX_CONCURRENT_REQ")),
        httpx.Response(200, text=VALID_RESPONSE_XML),
    ])
    client = ViesClient(_config(max_retry_attempts=3))
    try:
        response = await client.check_vat(country_code="DE", vat_number="1<2&3")
        assert response.valid is True
        assert b"1&lt;2&amp;3" in route.calls[0].request.content
    finally:
        await client.aclose()
