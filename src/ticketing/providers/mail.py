"""Letters, over SMTP."""

import asyncio
import smtplib
import ssl
from collections.abc import Sequence
from dataclasses import dataclass
from email.headerregistry import Address
from email.message import EmailMessage
from urllib.parse import unquote, urlsplit
from uuid import UUID

from ticketing.core.errors import ConfigError, ProviderRejectedError, ProviderUnavailableError

_TIMEOUT_S = 15
_PORTS = {"smtp": 25, "smtp+starttls": 587, "smtps": 465}


@dataclass(frozen=True, slots=True)
class Attachment:
    name: str
    content: bytes
    subtype: str = "pdf"


@dataclass(frozen=True, slots=True)
class Mail:
    to: str
    from_name: str
    subject: str
    text: str
    html: str
    attachments: Sequence[Attachment] = ()


class Mailer:
    """`url` is smtp+starttls://user:password@host:port, or smtps://. Plain smtp:// is for a mail
    catcher on the same machine."""

    def __init__(self, url: str, sender: str) -> None:
        parts = urlsplit(url)
        if parts.scheme not in _PORTS or not parts.hostname:
            raise ConfigError("TICKETING_SMTP_URL has to start with smtp+starttls:// or smtps://")
        self._scheme = parts.scheme
        self._host = parts.hostname
        self._port = parts.port or _PORTS[parts.scheme]
        self._user = unquote(parts.username or "")
        self._password = unquote(parts.password or "")
        self._sender = sender

    async def send(self, mail: Mail, *, letter_id: UUID) -> None:
        message = self._message(mail, letter_id)
        try:
            await asyncio.to_thread(self._deliver, message)
        except smtplib.SMTPRecipientsRefused as error:
            # 5xx means never, 4xx means not now.
            if all(code >= 500 for code, _ in error.recipients.values()):
                raise ProviderRejectedError("the mail server refused the address") from error
            raise ProviderUnavailableError("the mail server put the address off") from error
        except (smtplib.SMTPException, OSError) as error:
            raise ProviderUnavailableError(f"mail server: {type(error).__name__}") from error

    async def greet(self) -> str:
        """Connect and sign in, send nothing. Returns where that was."""
        try:
            async with asyncio.timeout(_TIMEOUT_S):
                await asyncio.to_thread(self._connect_and_leave)
        except (smtplib.SMTPException, OSError) as error:
            raise ProviderUnavailableError(f"{self._host}:{self._port}: {error}") from error
        return f"{self._scheme}://{self._host}:{self._port}"

    def _connect_and_leave(self) -> None:
        with self._connect() as server:
            server.noop()

    def _message(self, mail: Mail, letter_id: UUID) -> EmailMessage:
        message = EmailMessage()
        message["Subject"] = mail.subject
        message["From"] = Address(display_name=mail.from_name, addr_spec=self._sender)
        message["To"] = mail.to
        # The same for every attempt, so a letter that is sent twice can be recognised.
        message["Message-ID"] = f"<{letter_id}@{self._sender.rpartition('@')[2]}>"
        message["Auto-Submitted"] = "auto-generated"
        message.set_content(mail.text)
        message.add_alternative(mail.html, subtype="html")
        for item in mail.attachments:
            message.add_attachment(
                item.content, maintype="application", subtype=item.subtype, filename=item.name
            )
        return message

    def _deliver(self, message: EmailMessage) -> None:
        with self._connect() as server:
            server.send_message(message)

    def _connect(self) -> smtplib.SMTP:
        """Signed in, and encrypted if the scheme says so. A server that does not offer STARTTLS
        gets neither the password nor the letter."""
        if self._scheme == "smtps":
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                self._host, self._port, timeout=_TIMEOUT_S, context=ssl.create_default_context()
            )
        else:
            server = smtplib.SMTP(self._host, self._port, timeout=_TIMEOUT_S)
        try:
            if self._scheme == "smtp+starttls":
                server.starttls(context=ssl.create_default_context())
            if self._user:
                server.login(self._user, self._password)
        except BaseException:
            server.close()
            raise
        return server
