"""SOAP client for the VIES `checkVat` operation (spec §3.9, §7.2)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from xml.sax.saxutils import escape

import httpx

from packages.source_clients.shared_rate_limit import configured_rate_limiter
from packages.source_clients.retry import CircuitBreaker, raise_for_retryable_status, retrying

from .config import ViesConnectorConfig

_SOAP_ENVELOPE = """<?xml version="1.0" encoding="UTF-8"?>
<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" \
xmlns:urn="urn:ec.europa.eu:taxud:vies:services:checkVat:types">
  <soapenv:Header/>
  <soapenv:Body>
    <urn:checkVat>
      <urn:countryCode>{country_code}</urn:countryCode>
      <urn:vatNumber>{vat_number}</urn:vatNumber>
    </urn:checkVat>
  </soapenv:Body>
</soapenv:Envelope>"""

_VALID_PATTERN = re.compile(r"<(?:\w+:)?valid>(true|false)</(?:\w+:)?valid>", re.IGNORECASE)
_FAULT_PATTERN = re.compile(r"<(?:\w+:)?faultstring>\s*([^<]*?)\s*</(?:\w+:)?faultstring>", re.IGNORECASE)
# VIES reports every error as a SOAP fault with HTTP 500. These describe the
# request itself, so retrying cannot help and they say nothing about whether
# the service is healthy. All other faults (MS_UNAVAILABLE, *_MAX_CONCURRENT_REQ,
# TIMEOUT, SERVICE_UNAVAILABLE) are temporary.
PERMANENT_FAULTS = frozenset({"INVALID_INPUT", "INVALID_REQUESTER_INFO", "VAT_BLOCKED", "IP_BLOCKED"})


def soap_fault(body: str) -> str | None:
    match = _FAULT_PATTERN.search(body)
    return match.group(1).strip().upper() if match else None


@dataclass(frozen=True)
class ViesCheckResponse:
    country_code: str
    vat_number: str
    valid: bool | None  # None if the response couldn't be parsed — genuinely unknown, not "invalid"
    raw_body: bytes
    http_status: int
    fault: str | None = None  # a permanent VIES fault such as INVALID_INPUT


class ViesClient:
    def __init__(
        self,
        config: ViesConnectorConfig,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self._config = config
        self._http = http_client or httpx.AsyncClient(
            base_url=config.base_url, timeout=config.request_timeout_seconds
        )
        self._owns_http_client = http_client is None
        self._rate_limiter = configured_rate_limiter(
            config.rate_limit_per_minute,
            config.rate_limit_state_path,
        )
        self._circuit_breaker = CircuitBreaker()

    async def aclose(self) -> None:
        if self._owns_http_client:
            await self._http.aclose()

    async def check_vat(self, *, country_code: str, vat_number: str) -> ViesCheckResponse:
        self._circuit_breaker.raise_if_open()
        envelope = _SOAP_ENVELOPE.format(country_code=escape(country_code), vat_number=escape(vat_number))

        @retrying(max_attempts=self._config.max_retry_attempts)
        async def _do_request() -> httpx.Response:
            await self._rate_limiter.acquire()
            response = await self._http.post(
                "/checkVatService",
                content=envelope,
                headers={"Content-Type": "text/xml; charset=utf-8"},
            )
            if response.status_code >= 500 and soap_fault(response.text) in PERMANENT_FAULTS:
                return response
            raise_for_retryable_status(response)
            return response

        try:
            response = await _do_request()
        except Exception:
            self._circuit_breaker.record_failure()
            raise
        self._circuit_breaker.record_success()

        fault = soap_fault(response.text)
        if fault in PERMANENT_FAULTS:
            return ViesCheckResponse(
                country_code=country_code,
                vat_number=vat_number,
                valid=None,
                raw_body=response.content,
                http_status=response.status_code,
                fault=fault,
            )
        response.raise_for_status()
        match = _VALID_PATTERN.search(response.text)
        valid = (match.group(1).lower() == "true") if match else None

        return ViesCheckResponse(
            country_code=country_code,
            vat_number=vat_number,
            valid=valid,
            raw_body=response.content,
            http_status=response.status_code,
        )
