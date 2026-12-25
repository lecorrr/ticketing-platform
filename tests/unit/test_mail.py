"""Sending letters, as far as it can go wrong before anything is sent."""

from uuid import uuid4

import pytest

from tests.support.smtp import SmtpServer
from ticketing.core.errors import ConfigError, ProviderRejectedError, ProviderUnavailableError
from ticketing.providers.mail import Mail, Mailer

MAIL = Mail("buyer@example.com", "Concerts", "Tickets", "text", "<p>text</p>")


async def test_nothing_is_sent_unencrypted_if_encryption_was_asked_for() -> None:
    """Somebody between us and the server can leave STARTTLS out of what it offers."""
    async with SmtpServer() as server:
        mailer = Mailer(f"smtp+starttls://user:password@{server.address}", "a@example.com")
        with pytest.raises(ProviderUnavailableError, match="SMTPNotSupportedError"):
            await mailer.send(MAIL, letter_id=uuid4())
        with pytest.raises(ProviderUnavailableError, match="STARTTLS"):
            await mailer.greet()
    assert {line.split()[0].upper() for line in server.heard} == {"EHLO"}
    assert server.letters == 0


async def test_a_password_that_cannot_be_used_stops_the_letter() -> None:
    async with SmtpServer() as server:
        mailer = Mailer(f"smtp://user:password@{server.address}", "a@example.com")
        with pytest.raises(ProviderUnavailableError):
            await mailer.send(MAIL, letter_id=uuid4())
    assert server.letters == 0


@pytest.mark.parametrize(
    ("answer", "error"),
    [("550 no such person", ProviderRejectedError), ("451 later", ProviderUnavailableError)],
)
async def test_never_and_not_now_are_different_answers(answer: str, error: type[Exception]) -> None:
    async with SmtpServer() as server:
        server.to_recipients = answer
        with pytest.raises(error, match="address"):
            await Mailer(f"smtp://{server.address}", "a@example.com").send(MAIL, letter_id=uuid4())


async def test_a_server_that_is_away_is_no_reason_to_give_up() -> None:
    mailer = Mailer("smtp://127.0.0.1:1", "a@example.com")
    with pytest.raises(ProviderUnavailableError, match="mail server: ConnectionRefusedError"):
        await mailer.send(MAIL, letter_id=uuid4())
    with pytest.raises(ProviderUnavailableError, match=r"127\.0\.0\.1:1"):
        await mailer.greet()


@pytest.mark.parametrize("url", ["", "http://mail.example.com", "smtp://", "smtps:mail"])
def test_an_address_that_is_none_is_refused_at_the_start(url: str) -> None:
    with pytest.raises(ConfigError, match="TICKETING_SMTP_URL"):
        Mailer(url, "a@example.com")
