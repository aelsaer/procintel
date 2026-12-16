import pytest

from packages.network_safety import validate_public_http_url


async def _public_resolver(hostname: str, port: int) -> list[str]:
    assert hostname == "documents.gov.gr"
    assert port == 443
    return ["8.8.8.8", "2001:4860:4860::8888"]


async def _mixed_resolver(hostname: str, port: int) -> list[str]:
    return ["8.8.8.8", "127.0.0.1"]


async def test_public_http_url_accepts_only_public_dns_answers():
    await validate_public_http_url(
        "https://documents.gov.gr/tender.pdf",
        resolver=_public_resolver,
    )


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/document",
        "http://169.254.169.254/latest/meta-data",
        "http://10.0.0.1/document",
        "http://[::1]/document",
        "http://localhost/document",
        "ftp://documents.gov.gr/file",
        "https://user:password@documents.gov.gr/file",
        "https://documents.gov.gr:8443/file",
    ],
)
async def test_remote_url_rejects_local_metadata_credentials_and_unsafe_ports(url):
    with pytest.raises(ValueError):
        await validate_public_http_url(url, resolver=_public_resolver)


async def test_remote_url_rejects_hostname_when_any_dns_answer_is_private():
    with pytest.raises(ValueError):
        await validate_public_http_url(
            "https://documents.gov.gr/tender.pdf",
            resolver=_mixed_resolver,
        )


async def test_test_domains_require_explicit_nonproduction_override():
    await validate_public_http_url("https://documents.example/file", allow_test_hosts=True)


async def test_pinned_destination_targets_the_validated_address_with_original_host_and_sni():
    import httpx

    from packages.network_safety import pin_public_http_url

    destination = await pin_public_http_url(
        "https://documents.gov.gr/tender.pdf?id=7",
        resolver=_public_resolver,
    )
    assert destination.url == "https://8.8.8.8/tender.pdf?id=7"
    assert destination.headers == {"Host": "documents.gov.gr"}
    assert destination.extensions == {"sni_hostname": "documents.gov.gr"}

    seen = {}

    def handler(request):
        seen.update(host=request.url.host, header=request.headers["Host"],
                    sni=request.extensions.get("sni_hostname"))
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await client.get(destination.url, headers=destination.headers, extensions=destination.extensions)
    assert seen == {"host": "8.8.8.8", "header": "documents.gov.gr", "sni": "documents.gov.gr"}


async def test_pinning_keeps_nondefault_port_in_host_header_and_leaves_test_hosts_alone():
    from packages.network_safety import pin_public_http_url

    async def resolver(hostname, port):
        return ["2001:4860:4860::8888"]

    destination = await pin_public_http_url(
        "http://hooks.example.org:443/in", resolver=resolver, allowed_ports=frozenset({443}),
    )
    assert destination.url == "http://[2001:4860:4860::8888]:443/in"
    assert destination.headers == {"Host": "hooks.example.org:443"}
    assert destination.extensions == {}

    unchanged = await pin_public_http_url("https://hooks.example.test/in", allow_test_hosts=True)
    assert (unchanged.url, unchanged.headers, unchanged.extensions) == ("https://hooks.example.test/in", {}, {})
