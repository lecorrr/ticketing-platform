"""Checkbox, which registers receipts with the tax service.

A receipt's id is ours, and Checkbox refuses a second receipt with the same id, so asking again
after a lost answer cannot register a sale twice. Receipts belong to a shift, which the law allows
to last 24 hours. One is opened when a receipt needs it and closed at night, or else by the first
receipt that finds it 23 hours old.

Checkbox's own SDK holds itself to fifteen requests in ten seconds, and so does this client. After
a rush the receipts take a while, therefore as few requests as possible go into each.
"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx

from ticketing.core.errors import ProviderRejectedError, ProviderUnavailableError
from ticketing.core.fiscal import NewReceipt, ReceiptReport, ReceiptStatus
from ticketing.providers.http import ProviderHttp, read_json, understanding

_PIECE = 1000  # quantities are in thousandths
_POLLS = 10
_POLL_S = 0.5
_SIGNED_IN = timedelta(hours=1)
_SHIFT_KNOWN = timedelta(minutes=10)
_SHIFT_LASTS = timedelta(hours=23)
_NEVER = datetime.min.replace(tzinfo=UTC)


class Checkbox:
    def __init__(
        self,
        http: ProviderHttp,
        *,
        license_key: str,
        pin_code: str,
        base_url: str,
        version: str,
        clock: Callable[[], datetime],
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._http = http
        self._pin_code = pin_code
        self._api = f"{base_url}/api/v1"
        self._headers = {
            "X-Client-Name": "ticketing-platform",
            "X-Client-Version": version,
            "X-License-Key": license_key,
        }
        self._clock = clock
        self._sleep = sleep
        self._token = ""
        self._token_until = _NEVER
        self._shift_open_until = _NEVER

    async def register(self, receipt: NewReceipt) -> ReceiptReport:
        """Hand a receipt in. The tax service takes a second or two; `report` tells what it said."""
        remembered = self._clock() < self._shift_open_until
        if not remembered:
            await self._have_a_shift()
        try:
            return await self._sell(receipt)
        except ProviderRejectedError:
            if not remembered:
                raise
        # Perhaps the shift was closed since we last looked.
        await self._have_a_shift()
        return await self._sell(receipt)

    async def _sell(self, receipt: NewReceipt) -> ReceiptReport:
        content: dict[str, Any] = {
            "id": str(receipt.receipt_id),
            "goods": [
                {
                    "good": {"code": item.code, "name": item.name, "price": item.price_kop},
                    "quantity": item.quantity * _PIECE,
                    "is_return": receipt.returns is not None,
                }
                for item in receipt.goods
            ],
            "payments": [{"type": "CASHLESS", "value": receipt.total_kop}],
            "delivery": {"email": receipt.email},
        }
        if receipt.returns is not None:
            content["related_receipt_id"] = str(receipt.returns)
        return _report(
            await self._ask("sell", "POST", "receipts/sell", repeatable=False, json=content)
        )

    async def report(self, receipt_id: UUID) -> ReceiptReport | None:
        try:
            answer = await self._ask("receipt", "GET", f"receipts/{receipt_id}", repeatable=True)
        except _NotThereError:
            return None
        return _report(answer)

    async def close_day(self) -> bool:
        self._shift_open_until = _NEVER
        shift = await self._shift()
        if shift is None or shift.get("status") == "CLOSING":
            return False
        await self._ask("close shift", "POST", "shifts/close", repeatable=False, json={})
        return True

    async def _shift(self) -> dict[str, Any] | None:
        shift = await self._ask("shift", "GET", "cashier/shift", repeatable=True)
        return shift if shift.get("id") and shift.get("status") != "CLOSED" else None

    async def _have_a_shift(self) -> None:
        shift = await self._shift()
        if shift is not None and self._clock() >= _has_to_end(shift):
            await self.close_day()
            shift = await self._shift()
        if shift is not None and shift.get("status") == "CLOSING":
            await self._wait_until_closed()
            shift = None
        await self._wait_until_open(shift or await self._new_shift())

    async def _new_shift(self) -> dict[str, Any]:
        try:
            return await self._ask(
                "open shift", "POST", "shifts", repeatable=False, json={"id": str(uuid4())}
            )
        except ProviderRejectedError:
            # Somebody else may have opened one since we looked.
            shift = await self._shift()
            if shift is None:
                raise
            return shift

    async def _wait_until_open(self, shift: dict[str, Any]) -> None:
        for _ in range(_POLLS):
            if shift.get("status") == "OPENED":
                self._shift_open_until = min(self._clock() + _SHIFT_KNOWN, _has_to_end(shift))
                return
            if shift.get("status") == "CLOSED":
                raise ProviderRejectedError(f"Checkbox did not open the shift: {_problem(shift)}")
            await self._sleep(_POLL_S)
            shift = await self._ask("shift", "GET", f"shifts/{shift.get('id')}", repeatable=True)
        raise ProviderUnavailableError("Checkbox is still opening the shift")

    async def _wait_until_closed(self) -> None:
        for _ in range(_POLLS):
            if await self._shift() is None:
                return
            await self._sleep(_POLL_S)
        raise ProviderUnavailableError("Checkbox is still closing the shift")

    async def _sign_in(self) -> str:
        if not self._token or self._clock() > self._token_until:
            answer = await self._send(
                "sign in",
                "POST",
                "cashier/signinPinCode",
                repeatable=True,
                json={"pin_code": self._pin_code},
            )
            with understanding("Checkbox"):
                self._token = str(answer["access_token"])
            self._token_until = self._clock() + _SIGNED_IN
        return self._token

    async def _ask(
        self, operation: str, method: str, path: str, *, repeatable: bool, **options: Any
    ) -> dict[str, Any]:
        for last_try in (False, True):
            token = await self._sign_in()
            try:
                return await self._send(
                    operation,
                    method,
                    path,
                    repeatable=repeatable,
                    headers={"Authorization": f"Bearer {token}"},
                    **options,
                )
            except _SignedOutError:
                self._token = ""
                if last_try:
                    raise
        raise AssertionError("unreachable")

    async def _send(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        repeatable: bool,
        headers: dict[str, str] | None = None,
        **options: Any,
    ) -> dict[str, Any]:
        response = await self._http.request(
            operation,
            method,
            f"{self._api}/{path}",
            repeatable=repeatable,
            headers=self._headers | (headers or {}),
            **options,
        )
        if response.content.strip() in {b"", b"null"} and response.is_success:
            return {}
        content = read_json(response, "Checkbox")
        if response.is_success:
            return content
        problem = f"Checkbox refused {operation}: {content.get('message') or response.status_code}"
        if response.status_code in {httpx.codes.UNAUTHORIZED, httpx.codes.FORBIDDEN}:
            raise _SignedOutError(problem)
        if response.status_code == httpx.codes.NOT_FOUND:
            raise _NotThereError(problem)
        raise ProviderRejectedError(problem)


class _SignedOutError(ProviderRejectedError):
    pass


class _NotThereError(ProviderRejectedError):
    pass


def _has_to_end(shift: dict[str, Any]) -> datetime:
    opened_at = shift.get("opened_at")
    if opened_at is None:
        return datetime.max.replace(tzinfo=UTC)
    with understanding("Checkbox"):
        return datetime.fromisoformat(opened_at).astimezone(UTC) + _SHIFT_LASTS


def _report(receipt: dict[str, Any]) -> ReceiptReport:
    status = receipt.get("status")
    if status == "DONE":
        return ReceiptReport(ReceiptStatus.DONE, fiscal_code=receipt.get("fiscal_code"))
    if status == "ERROR":
        return ReceiptReport(ReceiptStatus.FAILED, failure=_problem(receipt))
    return ReceiptReport(ReceiptStatus.SENT)


def _problem(content: dict[str, Any]) -> str:
    transaction = content.get("transaction") or content.get("initial_transaction") or {}
    return str(transaction.get("response_error_message") or "no reason given")[:300]
