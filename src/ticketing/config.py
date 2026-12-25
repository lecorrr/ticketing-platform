"""Settings, from the environment. A missing or malformed one stops the program at startup and is
named in the message."""

from os import environ
from typing import Annotated, Literal, Self

from pydantic import (
    Field,
    IPvAnyNetwork,
    PostgresDsn,
    RedisDsn,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from ticketing.core.errors import ConfigError
from ticketing.core.payments import Provider

Url = Annotated[str, Field(pattern=r"^https?://[^\s]+[^/]$")]


class LiqPaySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LIQPAY_", extra="ignore", env_ignore_empty=True)

    public_key: str = Field(min_length=1)
    private_key: SecretStr = Field(min_length=1)
    base_url: Url = "https://www.liqpay.ua"
    # Where the buyer's browser finds LiqPay. The same address, except next to a simulator.
    page_url: Url = "https://www.liqpay.ua"


class MonobankSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MONOBANK_", extra="ignore", env_ignore_empty=True)

    token: SecretStr = Field(min_length=1)
    base_url: Url = "https://api.monobank.ua"


class CheckboxSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="CHECKBOX_", extra="ignore", env_ignore_empty=True)

    license_key: SecretStr = Field(min_length=1)
    pin_code: SecretStr = Field(min_length=1)
    base_url: Url = "https://api.checkbox.ua"
    # What their own SDK allows itself. Two go into each receipt.
    requests_in_10_s: int = Field(default=15, ge=1)


class OwnerSettings(BaseSettings):
    """Only for migrations. The program itself never sees this account."""

    model_config = SettingsConfigDict(
        env_prefix="TICKETING_", extra="ignore", env_ignore_empty=True
    )

    owner_url: PostgresDsn


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TICKETING_", extra="ignore", env_ignore_empty=True
    )

    environment: Literal["production", "staging", "demo", "test"] = "production"
    # Where buyers and staff reach the program from outside.
    public_url: Url
    # Where payment providers reach it, if that is another address: a tunnel, or a name that only
    # the simulators' network knows.
    callback_url: Url | None = None
    # Each needs its own settings below. Naming them here is what makes a forgotten key an error
    # at startup and not a payment method that is quietly missing.
    payment_providers: Annotated[tuple[Provider, ...], NoDecode] = (
        Provider.LIQPAY,
        Provider.MONOBANK,
    )
    database_url: PostgresDsn
    redis_url: RedisDsn
    broker_url: SecretStr | None = None
    # A job can need two at once: one keeps a callback locked while the other settles it.
    pool_size: int = Field(default=10, ge=2, le=100)
    # How many requests a web process works on at a time. Visitors on top of that are told to come
    # back in a few seconds. Measured with `make load`: one processor answers a hundred a second,
    # so the last of forty has waited half a second.
    requests_at_once: int = Field(default=40, ge=1)
    # Addresses or networks of reverse proxies whose X-Forwarded-For is believed. Without them,
    # everybody behind the proxy shares one limit.
    trusted_proxies: Annotated[tuple[IPvAnyNetwork, ...], NoDecode] = ()

    # Everything the program signs or encrypts is derived from this, each use with a key of its
    # own. Changing it signs everybody out and voids the links in letters already sent.
    secret_key: SecretStr = Field(min_length=43, description="32 random bytes in base64url")
    # Signs tickets. Doors keep the public half, so this one changes only between events.
    ticket_key: SecretStr = Field(min_length=43, description="an Ed25519 private key, base64url")

    smtp_url: SecretStr = SecretStr("smtp://localhost:1025")
    mail_from: str = Field(default="tickets@example.com", pattern=r"^[^@\s]+@[^@\s]+$")
    metrics_port: int = Field(default=9000, ge=0, le=65535)
    otlp_url: Url | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # How long places are held for somebody filling in the form, and for somebody paying.
    hold_minutes: int = Field(default=10, ge=1, le=60)
    payment_minutes: int = Field(default=15, ge=5, le=60)

    # The share of requests whose way through the system is recorded.
    trace_ratio: float = Field(default=0.1, ge=0, le=1)

    @field_validator("trusted_proxies", "payment_providers", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        """Lists are written with commas."""
        if isinstance(value, str):
            return tuple(filter(None, map(str.strip, value.split(","))))
        return value

    @model_validator(mode="after")
    def _public_means_https(self) -> Self:
        if self.environment == "production" and not self.public_url.startswith("https://"):
            raise ValueError("public_url has to be https:// in production")
        return self


def load[T: BaseSettings](kind: type[T]) -> T:
    """Read one group of settings, or say which variables are wrong without repeating values. One
    that is there and empty counts as not set."""
    _refuse_unknown(kind.model_config.get("env_prefix", ""))
    _refuse_unfinished(kind.model_config.get("env_prefix", ""))
    try:
        return kind()
    except ValidationError as error:
        prefix = kind.model_config.get("env_prefix", "")
        problems = "; ".join(
            f"{prefix}{'_'.join(map(str, item['loc'])).upper()}: {item['msg']}"
            if item["loc"]
            else str(item["msg"])
            for item in error.errors(include_input=False, include_url=False)
        )
        raise ConfigError(problems) from None


def _refuse_unknown(prefix: str) -> None:
    """A misspelt name would otherwise change nothing and say nothing."""
    groups = (Settings, OwnerSettings, LiqPaySettings, MonobankSettings, CheckboxSettings)
    known = {
        f"{prefix}{name.upper()}"
        for group in groups
        if group.model_config.get("env_prefix") == prefix
        for name in group.model_fields
    }
    unknown = sorted(name for name in environ if name.startswith(prefix) and name not in known)
    if unknown:
        raise ConfigError(f"no such setting: {', '.join(unknown)}")


def _refuse_unfinished(prefix: str) -> None:
    """`make env FOR=server` writes CHANGE-ME where only the shop's owner knows the value."""
    unfinished = sorted(
        name for name, value in environ.items() if name.startswith(prefix) and "CHANGE-ME" in value
    )
    if unfinished:
        raise ConfigError(f"still to be filled in: {', '.join(unfinished)}")
