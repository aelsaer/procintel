"""TLS for servers that omit their intermediate: complete the chain, never trust it."""

from __future__ import annotations

import datetime as dt
import ssl

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from packages.source_clients.tls import GENERATION_Y_INTERMEDIATES, build_ssl_context, source_ssl_context

HOST = "source.example.test"


def _name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


def _certificate(subject, key, issuer, issuer_key, *, ca: bool, host: str | None = None):
    now = dt.datetime.now(dt.timezone.utc)
    builder = (
        x509.CertificateBuilder()
        .subject_name(_name(subject))
        .issuer_name(_name(issuer))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False
        )
        .add_extension(
            x509.KeyUsage(
                digital_signature=not ca, content_commitment=False, key_encipherment=False,
                data_encipherment=False, key_agreement=False, key_cert_sign=ca, crl_sign=ca,
                encipher_only=False, decipher_only=False,
            ),
            critical=True,
        )
    )
    if host:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
        builder = builder.add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256())


@pytest.fixture()
def pki(tmp_path):
    """root -> intermediate -> leaf; the server sends the leaf only."""
    root_key, mid_key, leaf_key, other_key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(4))
    root = _certificate("Test Root", root_key, "Test Root", root_key, ca=True)
    other_root = _certificate("Unrelated Root", other_key, "Unrelated Root", other_key, ca=True)
    mid = _certificate("Test Intermediate", mid_key, "Test Root", root_key, ca=True)
    leaf = _certificate(HOST, leaf_key, "Test Intermediate", mid_key, ca=False, host=HOST)

    def write(name, data):
        path = tmp_path / name
        path.write_bytes(data)
        return path

    pem = serialization.Encoding.PEM
    paths = {
        "root": write("root.pem", root.public_bytes(pem)),
        "mid": write("mid.pem", mid.public_bytes(pem)),
        "leaf": write("leaf.pem", leaf.public_bytes(pem)),
        "key": write("leaf.key", leaf_key.private_bytes(
            pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())),
        "other_root": write("other_root.pem", other_root.public_bytes(pem)),
    }
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(paths["leaf"], paths["key"])
    return paths, server


def _handshake(client: ssl.SSLContext, server: ssl.SSLContext) -> None:
    c_in, c_out, s_in, s_out = (ssl.MemoryBIO() for _ in range(4))
    client_side = client.wrap_bio(c_in, c_out, server_hostname=HOST)
    server_side = server.wrap_bio(s_in, s_out, server_side=True)
    finished = set()
    for _ in range(20):
        for name, side in (("client", client_side), ("server", server_side)):
            if name in finished:
                continue
            try:
                side.do_handshake()
                finished.add(name)
            except ssl.SSLWantReadError:
                pass
        s_in.write(c_out.read())
        c_in.write(s_out.read())
        if finished == {"client", "server"}:
            return
    raise AssertionError("handshake did not finish")


def test_server_without_intermediate_fails_by_default(pki):
    paths, server = pki
    with pytest.raises(ssl.SSLCertVerificationError):
        _handshake(ssl.create_default_context(cafile=str(paths["root"])), server)


def test_bundled_intermediate_completes_the_chain(pki):
    paths, server = pki
    _handshake(build_ssl_context(cafile=paths["root"], intermediates=paths["mid"]), server)


def test_intermediate_is_never_a_trust_anchor(pki):
    paths, server = pki
    with pytest.raises(ssl.SSLCertVerificationError):
        # the intermediate is loaded but its root is not trusted
        _handshake(build_ssl_context(cafile=paths["other_root"], intermediates=paths["mid"]), server)


def test_wrong_hostname_still_fails(pki):
    paths, server = pki
    context = build_ssl_context(cafile=paths["root"], intermediates=paths["mid"])
    c_in, c_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    s_in, s_out = ssl.MemoryBIO(), ssl.MemoryBIO()
    client_side = context.wrap_bio(c_in, c_out, server_hostname="other.example.test")
    server_side = server.wrap_bio(s_in, s_out, server_side=True)
    with pytest.raises(ssl.SSLCertVerificationError):
        for _ in range(20):
            for side in (client_side, server_side):
                try:
                    side.do_handshake()
                except ssl.SSLWantReadError:
                    pass
            s_in.write(c_out.read())
            c_in.write(s_out.read())


def test_bundle_holds_only_lets_encrypt_intermediates():
    certificates = x509.load_pem_x509_certificates(GENERATION_Y_INTERMEDIATES.read_bytes())
    assert len(certificates) == 8
    for certificate in certificates:
        assert certificate.subject != certificate.issuer  # none is self-signed, so none can be a root
        assert certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
        organisation = certificate.issuer.get_attributes_for_oid(NameOID.ORGANIZATION_NAME)[0].value
        assert organisation in {"ISRG", "Internet Security Research Group"}
    context = source_ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
    assert not context.verify_flags & getattr(ssl, "VERIFY_X509_PARTIAL_CHAIN", 0)
