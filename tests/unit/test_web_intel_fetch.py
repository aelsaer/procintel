"""PoliteFetcher: robots.txt, pacing, address safety, redirects, size cap."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from services.web_intel.fetch import (
    BLOCKED_ADDRESS,
    OK,
    ROBOTS_DISALLOWED,
    THROTTLED,
    TOO_LARGE,
    UNREACHABLE,
    PoliteFetcher,
)

PUBLIC_IP = "93.184.216.34"


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(round(seconds, 3))
        self.now += seconds


def make_fetcher(routes: dict[tuple[str, str], httpx.Response], *, resolver_ip: str = PUBLIC_IP, log=None, **kwargs):
    clock = FakeClock()

    def handler(request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host", request.url.host)
        if log is not None:
            log.append((host, request.url.path, request.headers.get("user-agent")))
        key = (host, request.url.raw_path.decode())
        if key in routes:
            return routes[key]
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(404, text="missing")

    async def resolver(hostname: str, port: int) -> list[str]:
        if hostname.startswith("dead."):
            raise OSError("Name or service not known")
        return ["10.0.0.5"] if hostname.startswith("intranet.") else [resolver_ip]

    fetcher = PoliteFetcher(
        transport=httpx.MockTransport(handler), resolver=resolver, clock=clock, sleep=clock.sleep, **kwargs,
    )
    return fetcher, clock


def html(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, text=body, headers={"content-type": "text/html; charset=utf-8"})


def test_robots_disallow_is_respected_and_robots_read_once():
    log: list = []
    routes = {
        ("example.gr", "/robots.txt"): httpx.Response(200, text="User-agent: ProcIntelBot\nDisallow: /private\n"),
        ("example.gr", "/"): html("<p>home</p>"),
    }

    async def run():
        fetcher, _ = make_fetcher(routes, log=log)
        allowed = await fetcher.get("https://example.gr/")
        blocked = await fetcher.get("https://example.gr/private/page")
        await fetcher.aclose()
        return allowed, blocked

    allowed, blocked = asyncio.run(run())
    assert allowed.outcome == OK and allowed.is_html
    assert blocked.outcome == ROBOTS_DISALLOWED
    assert [path for _, path, _ in log].count("/robots.txt") == 1
    assert all(agent.startswith("ProcIntelBot/") for _, _, agent in log)


def test_robots_refusal_or_server_error_means_do_not_crawl():
    routes = {
        ("refuse.gr", "/robots.txt"): httpx.Response(401),
        ("broken.gr", "/robots.txt"): httpx.Response(500),
        ("refuse.gr", "/"): html("x"),
        ("broken.gr", "/"): html("x"),
    }

    async def run():
        fetcher, _ = make_fetcher(routes)
        results = [await fetcher.get("https://refuse.gr/"), await fetcher.get("https://broken.gr/")]
        await fetcher.aclose()
        return results

    assert [r.outcome for r in asyncio.run(run())] == [ROBOTS_DISALLOWED, ROBOTS_DISALLOWED]


def test_requests_to_one_site_are_spaced_and_crawl_delay_wins():
    routes = {
        ("slow.gr", "/robots.txt"): httpx.Response(200, text="User-agent: *\nCrawl-delay: 10\n"),
        ("slow.gr", "/a"): html("a"),
        ("slow.gr", "/b"): html("b"),
        ("www.fast.gr", "/a"): html("a"),
        ("fast.gr", "/b"): html("b"),
    }

    async def run():
        fetcher, clock = make_fetcher(routes, min_delay_seconds=3)
        await fetcher.get("https://slow.gr/a")
        await fetcher.get("https://slow.gr/b")
        slow = list(clock.sleeps)
        clock.sleeps.clear()
        await fetcher.get("https://www.fast.gr/a")
        await fetcher.get("https://fast.gr/b")  # same site as www.fast.gr: shares the clock
        await fetcher.aclose()
        return slow, list(clock.sleeps)

    slow, fast = asyncio.run(run())
    assert slow == [10.0, 10.0]  # crawl-delay 10 s applies from the first page on
    assert all(wait >= 3.0 for wait in fast) and len(fast) >= 3


def test_private_addresses_and_dead_hosts_are_not_fetched():
    async def run():
        fetcher, _ = make_fetcher({})
        results = [await fetcher.get("https://intranet.example.gr/"), await fetcher.get("https://dead.example.gr/")]
        await fetcher.aclose()
        return results

    blocked, dead = asyncio.run(run())
    assert blocked.outcome == BLOCKED_ADDRESS
    assert dead.outcome == UNREACHABLE


def test_redirects_are_checked_hop_by_hop():
    routes = {
        ("www.site.gr", "/"): httpx.Response(301, headers={"location": "https://site.gr/home"}),
        ("site.gr", "/home"): html("<p>ok</p>"),
        ("evil.gr", "/"): httpx.Response(302, headers={"location": "https://intranet.evil.gr/admin"}),
        ("ftp.gr", "/"): httpx.Response(302, headers={"location": "file:///etc/passwd"}),
    }

    async def run():
        fetcher, _ = make_fetcher(routes)
        results = [await fetcher.get(url) for url in ("https://www.site.gr/", "https://evil.gr/", "https://ftp.gr/")]
        await fetcher.aclose()
        return results

    followed, private, scheme = asyncio.run(run())
    assert followed.outcome == OK and followed.final_url == "https://site.gr/home"
    assert private.outcome == BLOCKED_ADDRESS
    assert scheme.outcome == BLOCKED_ADDRESS


def test_size_cap_and_throttling():
    routes = {
        ("big.gr", "/"): html("x" * 5000),
        ("cf.gr", "/a"): httpx.Response(403, headers={"server": "cloudflare"}),
        ("cf.gr", "/b"): html("never asked"),
    }
    log: list = []

    async def run():
        fetcher, _ = make_fetcher(routes, log=log, max_bytes=1000)
        results = [await fetcher.get("https://big.gr/"), await fetcher.get("https://cf.gr/a"),
                   await fetcher.get("https://cf.gr/b")]
        await fetcher.aclose()
        return results

    big, first, second = asyncio.run(run())
    assert big.outcome == TOO_LARGE and big.body == b""
    assert first.outcome == THROTTLED and second.outcome == THROTTLED
    assert ("cf.gr", "/b", pytest.approx) not in log
    assert [path for host, path, _ in log if host == "cf.gr"] == ["/robots.txt", "/a"]


def test_text_decoding_uses_declared_charset_then_greek_fallbacks():
    from services.web_intel.fetch import FetchResult

    greek = "Δήμος Ηρακλείου"
    utf8 = FetchResult("u", "u", OK, 200, "text/html; charset=utf-8", greek.encode("utf-8"))
    win = FetchResult("u", "u", OK, 200, "text/html", greek.encode("windows-1253"))
    assert utf8.text() == greek
    assert win.text() == greek


def test_sites_sharing_an_address_are_spaced_but_others_are_not():
    clock = FakeClock()
    seen: list[tuple[str, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.headers["host"], clock.now))
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return html("ok")

    async def resolver(hostname: str, port: int) -> list[str]:
        return ["93.184.216.40"] if hostname == "elsewhere.gr" else [PUBLIC_IP]  # a.gr and b.gr share a CDN address

    async def run():
        fetcher = PoliteFetcher(
            transport=httpx.MockTransport(handler), resolver=resolver, clock=clock, sleep=clock.sleep,
            min_delay_seconds=3,
        )
        await asyncio.gather(fetcher.get("https://a.gr/x"), fetcher.get("https://b.gr/y"))
        last_shared = clock.now
        await fetcher.get("https://elsewhere.gr/z")
        await fetcher.aclose()
        return last_shared

    last_shared = asyncio.run(run())
    shared = sorted(at for host, at in seen if host in {"a.gr", "b.gr"})
    assert len(shared) == 4 and all(later - earlier >= 3 for earlier, later in zip(shared, shared[1:]))
    elsewhere = [at for host, at in seen if host == "elsewhere.gr"]
    assert elsewhere[0] == last_shared  # another address goes straight away
