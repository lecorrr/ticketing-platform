"""Our own address, the way a browser comes to it."""

import asyncio
import ssl
from datetime import UTC, datetime
from urllib.parse import urlsplit

from ticketing.core.errors import ProviderRejectedError, ProviderUnavailableError

_TIMEOUT_S = 10


async def certificate_ends(url: str, *, trusted: ssl.SSLContext | None = None) -> datetime:
    """When browsers stop accepting the certificate at `url`. ProviderRejectedError says that they
    refuse it now, and why."""
    address = urlsplit(url)
    host, port = address.hostname, address.port or 443
    try:
        async with asyncio.timeout(_TIMEOUT_S):
            _, connection = await asyncio.open_connection(
                host, port, ssl=trusted or ssl.create_default_context()
            )
    except ssl.SSLCertVerificationError as error:
        raise ProviderRejectedError(f"{host}: {error.verify_message}") from error
    except OSError as error:
        raise ProviderUnavailableError(f"{host}:{port}: {error or type(error).__name__}") from error
    certificate = connection.get_extra_info("peercert")
    connection.close()
    return datetime.fromtimestamp(ssl.cert_time_to_seconds(certificate["notAfter"]), tz=UTC)
