"""A program that is set up wrongly says so at once, says which setting, and does not repeat it."""

import pytest

from tests.support.processes import KEY
from ticketing import config
from ticketing.container import Container
from ticketing.core.errors import ConfigError
from ticketing.core.payments import Provider

GOOD = {
    "TICKETING_PUBLIC_URL": "https://tickets.example.com",
    "TICKETING_DATABASE_URL": "postgresql://ticketing_api:secret@db/ticketing",
    "TICKETING_REDIS_URL": "redis://redis/0",
    "TICKETING_SECRET_KEY": KEY,
    "TICKETING_TICKET_KEY": KEY,
}


@pytest.fixture(autouse=True)
def _good(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in GOOD.items():
        monkeypatch.setenv(name, value)


def test_lists_are_written_with_commas(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TICKETING_TRUSTED_PROXIES", "10.1.0.0/16, 127.0.0.1,")
    monkeypatch.setenv("TICKETING_PAYMENT_PROVIDERS", "monobank")
    settings = config.load(config.Settings)
    assert list(map(str, settings.trusted_proxies)) == ["10.1.0.0/16", "127.0.0.1/32"]
    assert settings.payment_providers == (Provider.MONOBANK,)


def test_an_empty_setting_is_one_that_is_not_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TICKETING_OTLP_URL", "")
    assert config.load(config.Settings).otlp_url is None
    monkeypatch.setenv("TICKETING_PUBLIC_URL", "")
    with pytest.raises(ConfigError, match="TICKETING_PUBLIC_URL: Field required"):
        config.load(config.Settings)


@pytest.mark.parametrize(
    ("name", "value", "problem"),
    [
        ("TICKETING_PUBLIC_URL", None, "TICKETING_PUBLIC_URL: Field required"),
        ("TICKETING_PUBLIC_URL", "http://tickets.example.com", "public_url has to be https://"),
        ("TICKETING_PUBLIC_URL", "https://tickets.example.com/", "TICKETING_PUBLIC_URL"),
        ("TICKETING_DATABASE_URL", "mysql://a:hidden@db/x", "TICKETING_DATABASE_URL"),
        ("TICKETING_SECRET_KEY", "hidden", "TICKETING_SECRET_KEY"),
        # A star would let everybody say who they are.
        ("TICKETING_TRUSTED_PROXIES", "*", "TICKETING_TRUSTED_PROXIES_0"),
        ("TICKETING_PAYMENT_PROVIDERS", "cash", "TICKETING_PAYMENT_PROVIDERS_0"),
        ("TICKETING_POOL_SIZE", "0", "TICKETING_POOL_SIZE"),
        ("TICKETING_TRACE_RATIO", "2", "TICKETING_TRACE_RATIO"),
        ("TICKETING_PAYMENT_PROVIDER", "hidden", "no such setting: TICKETING_PAYMENT_PROVIDER"),
        ("TICKETING_MAIL_FROM", "CHANGE-ME", "still to be filled in: TICKETING_MAIL_FROM"),
    ],
)
def test_a_wrong_setting_is_named(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str | None, problem: str
) -> None:
    if value is None:
        monkeypatch.delenv(name)
    else:
        monkeypatch.setenv(name, value)
    with pytest.raises(ConfigError) as refused:
        config.load(config.Settings)
    assert problem in str(refused.value)
    assert "hidden" not in str(refused.value)


def test_secrets_do_not_show_when_settings_are_printed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert KEY not in repr(config.load(config.Settings))
    monkeypatch.setenv("CHECKBOX_LICENSE_KEY", "secret-1")
    monkeypatch.setenv("CHECKBOX_PIN_CODE", "secret-2")
    assert "secret-" not in repr(config.load(config.CheckboxSettings))


def test_test_keys_are_refused_where_tickets_are_real(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TICKETING_PAYMENT_PROVIDERS", "liqpay")
    monkeypatch.setenv("LIQPAY_PUBLIC_KEY", "sandbox_i00000000000")
    monkeypatch.setenv("LIQPAY_PRIVATE_KEY", "sandbox_x")
    with pytest.raises(ConfigError, match="LIQPAY_PUBLIC_KEY is a test key"):
        _ = Container(config.load(config.Settings)).providers
    monkeypatch.setenv("TICKETING_ENVIRONMENT", "staging")
    assert Provider.LIQPAY in Container(config.load(config.Settings)).providers
