"""TLS verification for sources whose servers send an incomplete chain.

Some public servers send only their own certificate and leave out the
intermediate that issued it. Browsers fetch the missing intermediate on their
own; Python does not, so every request fails with CERTIFICATE_VERIFY_FAILED.
anaptyxi.gov.gr has done this since its December 2026 renewal onto Let's
Encrypt's Generation Y chain (YR2 -> Root YR -> ISRG Root X1).

`source_ssl_context()` adds Let's Encrypt's public Generation Y intermediates
(certs/letsencrypt-generation-y.pem) as intermediates only. Partial-chain
verification is switched off, so a chain must still end at a self-signed root
from the normal trust store (certifi, as httpx uses by default). Hostname
checks and every other verification rule stay as they are.
"""

from __future__ import annotations

import ssl
from functools import lru_cache
from pathlib import Path

import certifi

GENERATION_Y_INTERMEDIATES = Path(__file__).with_name("certs") / "letsencrypt-generation-y.pem"


def build_ssl_context(*, cafile: str | Path, intermediates: str | Path) -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=str(cafile))
    # Without this flag a certificate in the store is only trusted when the
    # chain reaches a self-signed root, so the added intermediates can help
    # build a chain but can never be its trust anchor.
    context.verify_flags &= ~getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
    context.load_verify_locations(cafile=str(intermediates))
    return context


@lru_cache(maxsize=1)
def source_ssl_context() -> ssl.SSLContext:
    return build_ssl_context(cafile=certifi.where(), intermediates=GENERATION_Y_INTERMEDIATES)
