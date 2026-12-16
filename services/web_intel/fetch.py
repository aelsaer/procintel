"""Polite, safe HTTP fetching for public websites and publisher feeds.

Every request:

* is allowed by the site's robots.txt for our user agent (cached per origin;
  a robots.txt that cannot be read because of a server error, a refusal
  (401/403) or a network failure counts as "do not crawl");
* waits at least `min_delay_seconds` (or the site's Crawl-delay, if longer)
  since the previous request to the same site (www. or not);
* after a 429, a 503 or a bot-protection 403, sends nothing more to that
  site for the rest of the run;
* goes to an address checked to be public, pinned so DNS cannot change it
  between the check and the connection; redirects are followed by hand and
  each hop is checked again, robots included;
* stops reading at `max_bytes`.

The crawler identifies itself with a product name and an information URL,
never a person's contact details.
"""

from __future__ import annotations

import asyncio
import time
import urllib.robotparser
from dataclasses import dataclass, field
from urllib.parse import urljoin, urlsplit

import httpx

from packages.network_safety import AddressResolver, PinnedDestination, pin_public_http_url, resolve_host
from packages.source_clients.tls import source_ssl_context

DEFAULT_USER_AGENT = "ProcIntelBot/1.0 (+https://procintel.gr/bot)"
ROBOTS_AGENT = "ProcIntelBot"
DEFAULT_MIN_DELAY_SECONDS = 3.0
MAX_CRAWL_DELAY_SECONDS = 30.0
DEFAULT_MAX_BYTES = 1_500_000
MAX_ROBOTS_BYTES = 500_000
REDIRECT_STATUSES = {301, 302, 303, 307, 308}

# Outcomes a caller can act on (they map to company_websites.status).
OK = "OK"
ROBOTS_DISALLOWED = "ROBOTS_DISALLOWED"
UNREACHABLE = "UNREACHABLE"
BLOCKED_ADDRESS = "BLOCKED_ADDRESS"
TOO_LARGE = "TOO_LARGE"
HTTP_ERROR = "HTTP_ERROR"
THROTTLED = "THROTTLED"


@dataclass(frozen=True)
class FetchResult:
    url: str
    final_url: str
    outcome: str
    status_code: int | None = None
    content_type: str | None = None
    body: bytes = b""
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.outcome == OK

    @property
    def is_html(self) -> bool:
        return (self.content_type or "").split(";")[0].strip().lower() in {"text/html", "application/xhtml+xml"}

    def text(self) -> str:
        charset = None
        for part in (self.content_type or "").split(";")[1:]:
            key, _, value = part.strip().partition("=")
            if key.lower() == "charset" and value:
                charset = value.strip("\"' ")
        for encoding in (charset, "utf-8", "windows-1253", "iso-8859-7"):
            if not encoding:
                continue
            try:
                return self.body.decode(encoding)
            except (LookupError, UnicodeDecodeError):
                continue
        return self.body.decode("utf-8", errors="replace")


@dataclass
class _OriginState:
    """robots.txt is per origin (scheme, host, port)."""

    robots: urllib.robotparser.RobotFileParser | None = None
    robots_blocked: bool = False
    robots_error: str | None = None  # robots.txt could not be fetched at all (not a refusal)
    robots_error_detail: str | None = None


@dataclass
class _SiteState:
    """Pacing is per site: www.example.gr and example.gr share one clock."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_request: float = 0.0
    crawl_delay: float = 0.0
    throttled: str | None = None  # set when the site asks us to slow down; no more requests this run


@dataclass
class _AddressState:
    """Pacing per destination IP as well: sites behind one CDN address share it."""

    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    last_request: float = 0.0


def origin_of(url: str) -> str:
    parts = urlsplit(url)
    return f"{parts.scheme}://{(parts.hostname or '').lower()}" + (f":{parts.port}" if parts.port else "")


def registrable_host(url: str) -> str:
    """Host without a leading www., for same-site checks."""
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return host[4:] if host.startswith("www.") else host


def _is_throttle(status: int, headers: httpx.Headers) -> bool:
    """429/503, or a 403 from a bot-protection layer, means "slow down"."""
    if status in (429, 503):
        return True
    return status == 403 and ("cf-mitigated" in headers or "cloudflare" in headers.get("server", "").lower())


class PoliteFetcher:
    def __init__(
        self,
        *,
        user_agent: str = DEFAULT_USER_AGENT,
        robots_agent: str = ROBOTS_AGENT,
        min_delay_seconds: float = DEFAULT_MIN_DELAY_SECONDS,
        max_bytes: int = DEFAULT_MAX_BYTES,
        timeout_seconds: float = 20.0,
        max_redirects: int = 5,
        resolver: AddressResolver = resolve_host,
        transport: httpx.AsyncBaseTransport | None = None,
        validate_destinations: bool = True,
        clock=time.monotonic,
        sleep=asyncio.sleep,
    ) -> None:
        self.user_agent = user_agent
        self.robots_agent = robots_agent
        self.min_delay_seconds = min_delay_seconds
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self._resolver = resolver
        self._validate = validate_destinations
        self._clock = clock
        self._sleep = sleep
        self._origins: dict[str, _OriginState] = {}
        self._sites: dict[str, _SiteState] = {}
        self._addresses: dict[str, _AddressState] = {}
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds,
            transport=transport,
            # completes chains of sites that omit their Let's Encrypt intermediate
            verify=source_ssl_context(),
            headers={
                "User-Agent": user_agent,
                "Accept-Language": "el,en;q=0.7",
            },
            follow_redirects=False,
        )
        self.requests_made = 0

    async def aclose(self) -> None:
        await self._client.aclose()

    async def __aenter__(self) -> "PoliteFetcher":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def _origin(self, url: str) -> _OriginState:
        return self._origins.setdefault(origin_of(url), _OriginState())

    def _site(self, url: str) -> _SiteState:
        return self._sites.setdefault(registrable_host(url), _SiteState())

    async def _pin(self, url: str) -> PinnedDestination:
        if not self._validate:
            return PinnedDestination(url=url)
        return await pin_public_http_url(url, resolver=self._resolver)

    async def _wait_turn(self, site: _SiteState) -> None:
        delay = max(self.min_delay_seconds, min(site.crawl_delay, MAX_CRAWL_DELAY_SECONDS))
        wait = site.last_request + delay - self._clock()
        if site.last_request and wait > 0:
            await self._sleep(wait)
        site.last_request = self._clock()

    async def _wait_address(self, destination_url: str) -> None:
        """Space requests to one IP address, whichever site they are for.

        Regional publishers behind the same Cloudflare address answered 403 to
        requests a second or two apart for different sites (December 2026),
        although each site's own pacing was respected; 4 s apart they all
        answered 200."""
        state = self._addresses.setdefault(httpx.URL(destination_url).host, _AddressState())
        async with state.lock:
            wait = state.last_request + self.min_delay_seconds - self._clock()
            if state.last_request and wait > 0:
                await self._sleep(wait)
            state.last_request = self._clock()

    async def _raw_get(
        self, url: str, *, limit: int, timeout: float | None = None,
    ) -> tuple[int, httpx.Headers, bytes, bool]:
        destination = await self._pin(url)
        await self._wait_address(destination.url)
        self.requests_made += 1
        options = {"timeout": timeout} if timeout else {}
        async with self._client.stream(
            "GET", destination.url, headers=destination.headers, extensions=destination.extensions, **options,
        ) as response:
            body = bytearray()
            truncated = False
            if response.status_code not in REDIRECT_STATUSES:
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        truncated = True
                        break
            return response.status_code, response.headers, bytes(body), truncated

    async def _robots(self, url: str, site: _SiteState) -> _OriginState:
        """Load robots.txt once per origin (caller holds the site lock)."""
        state = self._origin(url)
        if state.robots is not None or state.robots_blocked:
            return state
        current = origin_of(url) + "/robots.txt"
        try:
            for _ in range(self.max_redirects + 1):
                await self._wait_turn(site)
                status, headers, body, _ = await self._raw_get(current, limit=MAX_ROBOTS_BYTES)
                if status in REDIRECT_STATUSES and headers.get("location"):
                    current = urljoin(current, headers["location"])
                    continue
                break
        except ValueError as exc:  # the site resolves to a non-public address
            state.robots_blocked = True
            state.robots_error = BLOCKED_ADDRESS
            state.robots_error_detail = str(exc)
            return state
        except (OSError, httpx.HTTPError) as exc:  # DNS failure, refused connection, timeout
            state.robots_blocked = True
            state.robots_error = UNREACHABLE
            state.robots_error_detail = type(exc).__name__
            return state
        if _is_throttle(status, headers):
            site.throttled = f"HTTP {status} on robots.txt"
            state.robots_blocked = True
            state.robots_error = THROTTLED
            state.robots_error_detail = site.throttled
            return state
        if status in (401, 403) or status >= 500 or status in REDIRECT_STATUSES:
            state.robots_blocked = True
            return state
        parser = urllib.robotparser.RobotFileParser()
        if status >= 400:
            parser.parse([])  # no robots.txt: everything allowed
        else:
            parser.parse(body.decode("utf-8", errors="replace").splitlines())
        state.robots = parser
        crawl_delay = parser.crawl_delay(self.robots_agent)
        if crawl_delay:
            site.crawl_delay = max(site.crawl_delay, float(crawl_delay))
        return state

    async def allowed(self, url: str) -> bool:
        site = self._site(url)
        async with site.lock:
            state = await self._robots(url, site)
        if state.robots_blocked or state.robots is None:
            return False
        return state.robots.can_fetch(self.robots_agent, url)

    async def get(self, url: str, *, max_bytes: int | None = None, timeout: float | None = None) -> FetchResult:
        limit = max_bytes or self.max_bytes
        current = url
        for _ in range(self.max_redirects + 1):
            site = self._site(current)
            async with site.lock:
                if site.throttled:
                    return FetchResult(url, current, THROTTLED, error=site.throttled)
                state = await self._robots(current, site)
                if state.robots_error:
                    return FetchResult(url, current, state.robots_error, error=state.robots_error_detail)
                if state.robots_blocked or state.robots is None or not state.robots.can_fetch(self.robots_agent, current):
                    return FetchResult(url, current, ROBOTS_DISALLOWED)
                await self._wait_turn(site)
                try:
                    status, headers, body, truncated = await self._raw_get(current, limit=limit, timeout=timeout)
                except ValueError as exc:
                    return FetchResult(url, current, BLOCKED_ADDRESS, error=str(exc))
                except (httpx.HTTPError, OSError) as exc:
                    return FetchResult(url, current, UNREACHABLE, error=type(exc).__name__)
                if _is_throttle(status, headers):
                    site.throttled = f"HTTP {status}"
                    return FetchResult(url, current, THROTTLED, status_code=status, error=site.throttled)
            if status in REDIRECT_STATUSES:
                location = headers.get("location")
                if not location:
                    return FetchResult(url, current, HTTP_ERROR, status_code=status, error="redirect without location")
                current = urljoin(current, location)
                if urlsplit(current).scheme not in {"http", "https"}:
                    return FetchResult(url, current, BLOCKED_ADDRESS, error="redirect to a non-HTTP address")
                continue
            content_type = headers.get("content-type")
            if truncated:
                return FetchResult(url, current, TOO_LARGE, status_code=status, content_type=content_type)
            if status >= 400:
                return FetchResult(url, current, HTTP_ERROR, status_code=status, content_type=content_type)
            return FetchResult(url, current, OK, status_code=status, content_type=content_type, body=body)
        return FetchResult(url, current, HTTP_ERROR, error="too many redirects")
