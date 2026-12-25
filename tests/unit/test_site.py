"""The certificate of our own address: noticed before browsers do."""

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ticketing.core.errors import ProviderRejectedError, ProviderUnavailableError
from ticketing.db.session import Database
from ticketing.providers.site import certificate_ends
from ticketing.services.upkeep import Upkeep
from ticketing.telemetry import Metrics

NOW = datetime.now(tz=UTC).replace(microsecond=0)


def make_certificate(folder: Path, *, ends: datetime) -> Path:
    """For localhost, signed by itself, with its key in the same file."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    itself = x509.SubjectKeyIdentifier.from_public_key(key.public_key())
    no_other_use = {
        "content_commitment": False,
        "key_encipherment": False,
        "data_encipherment": False,
        "key_agreement": False,
        "crl_sign": False,
        "encipher_only": False,
        "decipher_only": False,
    }
    certificate = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=100))
        .not_valid_after(ends)
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, key_cert_sign=True, **no_other_use),
            critical=True,
        )
        .add_extension(itself, critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(itself), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    file = folder / "site.pem"
    file.write_bytes(
        certificate.public_bytes(serialization.Encoding.PEM)
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return file


@asynccontextmanager
async def site(certificate: Path) -> AsyncIterator[str]:
    server_side = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_side.load_cert_chain(certificate)

    async def hang_up(_: asyncio.StreamReader, connection: asyncio.StreamWriter) -> None:
        connection.close()

    server = await asyncio.start_server(hang_up, "localhost", 0, ssl=server_side)
    async with server:
        yield f"https://localhost:{server.sockets[0].getsockname()[1]}"


async def test_the_end_of_a_good_certificate_is_read(tmp_path: Path) -> None:
    ends = NOW + timedelta(days=20)
    file = make_certificate(tmp_path, ends=ends)
    async with site(file) as url:
        trusted = ssl.create_default_context(cafile=file)
        assert await certificate_ends(url, trusted=trusted) == ends


async def test_a_certificate_that_browsers_refuse_is_an_answer_of_its_own(tmp_path: Path) -> None:
    async with site(make_certificate(tmp_path, ends=NOW + timedelta(days=20))) as url:
        with pytest.raises(ProviderRejectedError, match="self-signed certificate"):
            await certificate_ends(url)
    old = make_certificate(tmp_path, ends=NOW - timedelta(days=1))
    async with site(old) as url:
        with pytest.raises(ProviderRejectedError, match="has expired"):
            await certificate_ends(url, trusted=ssl.create_default_context(cafile=old))
    with pytest.raises(ProviderUnavailableError, match=url.removeprefix("https://")):
        await certificate_ends(url)


async def test_the_metric_tells_a_refused_certificate_from_a_site_without_one() -> None:
    ends = {"https://good": NOW}

    async def look(address: str) -> datetime:
        if address not in ends:
            raise ProviderRejectedError("no")
        return ends[address]

    metrics = Metrics()
    for address in ("https://good", "https://refused", "http://localhost"):
        await Upkeep(
            database=cast(Database, None),
            metrics=metrics,
            clock=lambda: NOW,
            site=address,
            certificate_ends=look,
        ).look_at_certificate()
    name = "ticketing_certificate_ends_timestamp_seconds"
    seen = {site: metrics.registry.get_sample_value(name, {"site": site}) for site in ends}
    assert seen == {"https://good": NOW.timestamp()}
    assert metrics.registry.get_sample_value(name, {"site": "https://refused"}) == 0
    assert metrics.registry.get_sample_value(name, {"site": "http://localhost"}) is None
