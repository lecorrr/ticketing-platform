"""Every question here goes to the simulators, and with `make contract` to the providers' own test
environments as well. The simulators were written from SDKs and excerpts of the documentation.
Where one of them answers differently from the real thing, the misunderstanding is ours, and this
shows it."""

import os
from collections.abc import AsyncIterator, Callable, Mapping
from typing import Any

import httpx
import pytest

from tests.support.settings import make_settings
from tests.support.simulators import ENVIRONMENT, Providers
from ticketing.container import Container, utc_now
from ticketing.core.payments import Provider
from ticketing.providers.checkbox import Checkbox
from ticketing.providers.contract import PaymentProvider

KEYS = {
    Provider.LIQPAY: ("LIQPAY_PUBLIC_KEY", "LIQPAY_PRIVATE_KEY"),
    Provider.MONOBANK: ("MONOBANK_TOKEN",),
    "checkbox": ("CHECKBOX_LICENSE_KEY", "CHECKBOX_PIN_CODE"),
}
Side = Callable[..., Container]


def _test_account(names: tuple[str, ...]) -> Mapping[str, str]:
    """A test account's keys, under names of their own: LIVE_LIQPAY_PUBLIC_KEY and so on. So a
    shell that has a running shop's settings in it cannot be mistaken for one."""
    keys = {name: os.environ.get(f"LIVE_{name}", "") for name in names}
    if missing := [f"LIVE_{name}" for name, value in keys.items() if not value]:
        pytest.skip(f"not set: {', '.join(missing)}")
    if "LIQPAY_PUBLIC_KEY" in keys and not keys["LIQPAY_PUBLIC_KEY"].startswith("sandbox_"):
        pytest.fail("LIVE_LIQPAY_PUBLIC_KEY is not a test key; those begin with sandbox_")
    return keys


@pytest.fixture(params=["simulated", pytest.param("real", marks=pytest.mark.live)])
async def side(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Side]:
    """The program wired to one side or the other, with the right keys or with wrong ones."""
    opened: list[Container] = []
    for name in ENVIRONMENT:
        monkeypatch.delenv(name, raising=False)

    def wired(whose: str, **wrong: str) -> Container:
        transport: httpx.AsyncBaseTransport | None = None
        environment: Mapping[str, Any]
        if request.param == "simulated":
            transport, environment = Providers().transport, ENVIRONMENT
        else:
            environment = _test_account(KEYS[Provider(whose) if whose != "checkbox" else whose])
        for name, value in {**environment, **wrong}.items():
            monkeypatch.setenv(name, value)
        settings = make_settings("ticketing_api")
        if whose != "checkbox":
            settings = settings.model_copy(update={"payment_providers": (Provider(whose),)})
        container = Container(settings, clock=utc_now, transport=transport)
        opened.append(container)
        return container

    yield wired
    for container in opened:
        await container.close()


@pytest.fixture(params=list(Provider))
def name(request: pytest.FixtureRequest) -> Provider:
    provider: Provider = request.param
    return provider


@pytest.fixture
def shop(side: Side, name: Provider) -> Container:
    return side(name)


@pytest.fixture
def provider(shop: Container, name: Provider) -> PaymentProvider:
    return shop.providers[name]


@pytest.fixture
def registrar(side: Side) -> Checkbox:
    return side("checkbox").registrar
