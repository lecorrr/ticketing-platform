"""All simulators in one application. Their addresses do not overlap."""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic_settings import BaseSettings, SettingsConfigDict

from simulators.bank import Bank
from simulators.checkbox import CheckboxRefusedError, CheckboxSimulator
from simulators.faults import Faults, Trouble
from simulators.liqpay import LiqPaySimulator
from simulators.monobank import MonobankSimulator, RefusedError


class SimulatorSettings(BaseSettings):
    """The same variables the program reads, so the two always fit together."""

    model_config = SettingsConfigDict(extra="ignore")

    liqpay_public_key: str
    liqpay_private_key: str
    monobank_token: str
    checkbox_license_key: str
    checkbox_pin_code: str
    checkbox_requests_in_10_s: int = 15
    # Where a browser finds the simulators.
    liqpay_page_url: str = "http://localhost:8090"
    simulator_retry_after_s: float = 5
    # A folder for payments and receipts while the simulators are not running.
    simulator_memory: Path | None = None


class Simulators:
    def __init__(
        self,
        settings: SimulatorSettings,
        *,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        seed: int | None = None,
    ) -> None:
        self._memory = settings.simulator_memory
        self.trouble = Trouble(seed)
        self.client = client or httpx.AsyncClient()
        self.bank = Bank(
            self.trouble,
            self.client,
            retry_after_s=settings.simulator_retry_after_s,
            sleep=sleep,
        )
        self.liqpay = LiqPaySimulator(
            self.bank,
            public_key=settings.liqpay_public_key,
            private_key=settings.liqpay_private_key,
        )
        self.monobank = MonobankSimulator(
            self.bank, token=settings.monobank_token, page_url=settings.liqpay_page_url
        )
        self.checkbox = CheckboxSimulator(
            self.trouble,
            license_key=settings.checkbox_license_key,
            pin_code=settings.checkbox_pin_code,
            requests_in_10_s=settings.checkbox_requests_in_10_s,
        )

    def app(self) -> FastAPI:
        @asynccontextmanager
        async def lifespan(app: FastAPI) -> AsyncIterator[None]:
            if self._memory:
                self.bank.recall(self._memory / "bank.json")
                self.checkbox.recall(self._memory / "checkbox.json")
            yield
            if self._memory:
                self.bank.write_down(self._memory / "bank.json")
                self.checkbox.write_down(self._memory / "checkbox.json")
            with contextlib.suppress(RuntimeError):
                await self.client.aclose()

        app = FastAPI(title="Provider simulators", lifespan=lifespan, openapi_url=None)
        for provider in (self.liqpay, self.monobank, self.checkbox):
            app.include_router(provider.router)
        app.add_exception_handler(RefusedError, _monobank_error)
        app.add_exception_handler(CheckboxRefusedError, _checkbox_error)
        app.get("/health")(self.health)
        app.get("/sim/faults")(self.faults)
        app.put("/sim/faults")(self.set_faults)
        app.get("/sim/state")(self.state)
        return app

    async def health(self) -> dict[str, str]:
        return {"status": "ok"}

    async def faults(self) -> Faults:
        return self.trouble.faults

    async def set_faults(self, faults: Faults) -> Faults:
        self.trouble.faults = faults
        return faults

    async def state(self) -> dict[str, Any]:
        """The other side's truth, for comparing it with the ledger after a drill."""
        payments = self.bank.payments.values()
        return {
            "payments": {
                name: {
                    "paid": sum(
                        1 for p in payments if p.provider == name and p.status == "success"
                    ),
                    "paid_kop": sum(
                        p.amount_kop
                        for p in payments
                        if p.provider == name and p.status == "success"
                    ),
                    "refunded_kop": sum(p.refunded_kop for p in payments if p.provider == name),
                }
                for name in ("liqpay", "monobank")
            },
            "callbacks": vars(self.bank.callbacks),
            "receipts": {
                status: sum(1 for r in self.checkbox.receipts.values() if r["status"] == status)
                for status in ("CREATED", "DONE", "ERROR")
            },
        }


async def _monobank_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RefusedError)  # noqa: S101
    return JSONResponse({"errCode": error.code, "errText": error.text}, status_code=error.status)


async def _checkbox_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, CheckboxRefusedError)  # noqa: S101
    return JSONResponse({"message": error.message}, status_code=error.status)


def create_app() -> FastAPI:
    return Simulators(SimulatorSettings()).app()
