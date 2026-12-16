"""Network destination validation for server-side remote fetches."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

AddressResolver = Callable[[str, int], Awaitable[list[str]]]


def is_public_address(value: str) -> bool:
    address = ipaddress.ip_address(value)
    return bool(address.is_global)


async def resolve_host(hostname: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    records = await loop.getaddrinfo(
        hostname,
        port,
        family=socket.AF_UNSPEC,
        type=socket.SOCK_STREAM,
    )
    return list(dict.fromkeys(record[4][0] for record in records))


@dataclass(frozen=True)
class PinnedDestination:
    """Where to send a request so it reaches the address that was checked.

    `url` uses the validated IP address instead of the hostname, the Host
    header keeps the original name, and for HTTPS `sni_hostname` makes TLS
    send and verify the certificate for the original name. Resolving the
    name again at connect time (DNS rebinding) can then no longer redirect
    the request to a private address."""

    url: str
    headers: dict[str, str] = field(default_factory=dict)
    extensions: dict[str, str] = field(default_factory=dict)


async def pin_public_http_url(
    value: str,
    *,
    resolver: AddressResolver = resolve_host,
    allowed_ports: frozenset[int] = frozenset({80, 443}),
    allow_test_hosts: bool = False,
) -> PinnedDestination:
    parsed = urlparse(value)
    if parsed.scheme not in {"https", "http"} or not parsed.hostname:
        raise ValueError("remote URL must use HTTP or HTTPS")
    if parsed.username or parsed.password:
        raise ValueError("remote URL credentials are not allowed")
    if parsed.fragment:
        raise ValueError("remote URL fragments are not allowed")
    hostname = parsed.hostname.casefold().rstrip(".")
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".localhost"):
        raise ValueError("local network destinations are not allowed")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("remote URL port is not valid") from exc
    if port not in allowed_ports:
        raise ValueError("remote URL port is not allowed")
    if allow_test_hosts and hostname.endswith((".test", ".example")):
        return PinnedDestination(url=value)
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        addresses = await resolver(hostname, port)
        is_literal_ip = False
    else:
        addresses = [hostname]
        is_literal_ip = True
    if not addresses or any(not is_public_address(address) for address in addresses):
        raise ValueError("remote URL resolves to a non-public network address")
    if is_literal_ip:
        return PinnedDestination(url=value)
    pinned = httpx.URL(value).copy_with(host=addresses[0])
    default_port = 443 if parsed.scheme == "https" else 80
    host_header = hostname if port == default_port else f"{hostname}:{port}"
    extensions = {"sni_hostname": hostname} if parsed.scheme == "https" else {}
    return PinnedDestination(url=str(pinned), headers={"Host": host_header}, extensions=extensions)


async def validate_public_http_url(
    value: str,
    *,
    resolver: AddressResolver = resolve_host,
    allowed_ports: frozenset[int] = frozenset({80, 443}),
    allow_test_hosts: bool = False,
) -> None:
    """Check only. Use `pin_public_http_url` for the request itself."""
    await pin_public_http_url(
        value,
        resolver=resolver,
        allowed_ports=allowed_ports,
        allow_test_hosts=allow_test_hosts,
    )
