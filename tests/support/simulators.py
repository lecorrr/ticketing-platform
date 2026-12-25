"""The simulated providers inside the test process: no ports, no waiting, and callbacks that have
arrived by the time a payment returns."""

import os
from typing import Any

import httpx

from simulators.app import Simulators, SimulatorSettings

ADDRESS = "http://providers.test"
ENVIRONMENT = {
    "LIQPAY_PUBLIC_KEY": "sandbox_i00000000000",
    "LIQPAY_PRIVATE_KEY": "sandbox_private",
    "LIQPAY_BASE_URL": ADDRESS,
    "LIQPAY_PAGE_URL": ADDRESS,
    "MONOBANK_TOKEN": "test-token",
    "MONOBANK_BASE_URL": ADDRESS,
    "CHECKBOX_LICENSE_KEY": "test-license",
    "CHECKBOX_PIN_CODE": "1234567890",
    "CHECKBOX_BASE_URL": ADDRESS,
    "CHECKBOX_REQUESTS_IN_10_S": "100000",
}


class Later(httpx.AsyncBaseTransport):
    """A connection whose other end is named after both sides exist."""

    def __init__(self) -> None:
        self.to: httpx.AsyncBaseTransport | None = None

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.to is None:
            raise httpx.ConnectError("nobody listens yet")
        return await self.to.handle_async_request(request)


async def _no_wait(_: float) -> None:
    return


class Providers:
    """The simulators, and a robot that behaves like a buyer's browser."""

    def __init__(self) -> None:
        os.environ.update(ENVIRONMENT)
        self.to_program = Later()
        self.simulators = Simulators(
            SimulatorSettings(),
            client=httpx.AsyncClient(transport=self.to_program),
            sleep=_no_wait,
            seed=1,
        )
        self.transport = httpx.ASGITransport(app=self.simulators.app())
        self.browser = httpx.AsyncClient(transport=self.transport, base_url=ADDRESS)

    def faults(self, **changes: Any) -> None:
        self.simulators.trouble.faults = self.simulators.trouble.faults.model_copy(update=changes)

    async def pay(self, form: dict[str, Any], outcome: str = "success") -> httpx.Response:
        if form["method"] == "POST":
            page = await self.browser.post(form["url"], data=form["fields"])
            assert page.status_code == 200, page.text
            fields = form["fields"] | {"outcome": outcome}
            return await self.browser.post("/sim/liqpay/pay", data=fields)
        invoice = form["url"].rpartition("/")[2]
        assert (await self.browser.get(form["url"])).status_code in {200, 303}
        return await self.browser.post(f"/sim/monobank/{invoice}/pay", data={"outcome": outcome})
