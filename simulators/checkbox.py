"""Checkbox: a cashier signs in, opens a shift and registers receipts."""

import json
import secrets
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from simulators.faults import Trouble

_NAME = "checkbox"


class SignIn(BaseModel):
    pin_code: str


class NewShift(BaseModel):
    id: UUID


class Good(BaseModel):
    code: Annotated[str, Field(min_length=1)]
    name: Annotated[str, Field(min_length=1)]
    price: Annotated[int, Field(ge=0)]


class Item(BaseModel):
    good: Good
    quantity: Annotated[int, Field(gt=0)]
    is_return: bool = False


class Payment(BaseModel):
    type: str
    value: int


class NewReceipt(BaseModel):
    id: UUID
    goods: Annotated[list[Item], Field(min_length=1)]
    payments: Annotated[list[Payment], Field(min_length=1)]
    delivery: dict[str, str] | None = None
    related_receipt_id: UUID | None = None

    @property
    def total(self) -> int:
        return sum(item.good.price * item.quantity // 1000 for item in self.goods)


class CheckboxRefusedError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status, self.message = status, message


class CheckboxSimulator:
    def __init__(
        self, trouble: Trouble, *, license_key: str, pin_code: str, requests_in_10_s: int
    ) -> None:
        self._trouble = trouble
        self._came: deque[float] = deque(maxlen=requests_in_10_s)
        self.asked = 0
        self._license_key = license_key
        self._pin_code = pin_code
        self._tokens: set[str] = set()
        self.shift: dict[str, Any] | None = None
        self.receipts: dict[UUID, dict[str, Any]] = {}
        cashier = APIRouter(prefix="/api/v1", dependencies=[Depends(self._check_token)])
        cashier.get("/cashier/shift", response_model=None)(self.current_shift)
        cashier.post("/shifts", status_code=202)(self.open_shift)
        cashier.get("/shifts/{shift_id}")(self.one_shift)
        cashier.post("/shifts/close", status_code=202)(self.close_shift)
        cashier.post("/receipts/sell", status_code=201)(self.sell)
        cashier.get("/receipts/{receipt_id}")(self.receipt)
        self.router = APIRouter()
        self.router.post("/api/v1/cashier/signinPinCode")(self.sign_in)
        self.router.include_router(cashier)

    def recall(self, file: Path) -> None:
        if file.exists():
            kept = json.loads(file.read_bytes())
            self.shift = kept["shift"]
            self.receipts = {UUID(receipt["id"]): receipt for receipt in kept["receipts"]}

    def write_down(self, file: Path) -> None:
        kept = {"shift": self.shift, "receipts": list(self.receipts.values())}
        file.write_text(json.dumps(kept))

    async def sign_in(
        self, body: SignIn, x_license_key: Annotated[str, Header()] = ""
    ) -> dict[str, str]:
        self._refuse_haste()
        if x_license_key != self._license_key or body.pin_code != self._pin_code:
            raise CheckboxRefusedError(403, "Невірний пін-код або ключ ліцензії")
        token = secrets.token_hex(16)
        self._tokens.add(token)
        return {"type": "bearer", "token_type": "bearer", "access_token": token}

    def sign_everybody_out(self) -> None:
        self._tokens.clear()

    def _refuse_haste(self) -> None:
        self._trouble.refuse_if_down(_NAME)
        now = time.monotonic()
        if len(self._came) == self._came.maxlen and now - self._came[0] < 10:
            raise CheckboxRefusedError(429, "Забагато запитів")
        self._came.append(now)
        self.asked += 1

    def _check_token(self, authorization: Annotated[str, Header()] = "") -> None:
        self._refuse_haste()
        if authorization.removeprefix("Bearer ") not in self._tokens:
            raise CheckboxRefusedError(401, "Необхідна авторизація")

    async def current_shift(self) -> Response:
        seen = self.shift
        if seen is not None and seen["status"] == "CLOSING":
            # The day's report goes to the tax service first; here, until somebody has asked.
            self.shift = None
        return JSONResponse(seen)

    async def open_shift(self, body: NewShift) -> dict[str, Any]:
        if self.shift is not None:
            raise CheckboxRefusedError(400, "Касир вже працює з даною касою")
        self.shift = {"id": str(body.id), "status": "CREATED", "opened_at": None}
        return dict(self.shift)

    async def one_shift(self, shift_id: UUID) -> dict[str, Any]:
        if self.shift is None or self.shift["id"] != str(shift_id):
            raise CheckboxRefusedError(404, "Зміну не знайдено")
        # It takes the tax service a moment; here, until somebody asks.
        self.shift |= {"status": "OPENED", "opened_at": datetime.now(tz=UTC).isoformat()}
        return self.shift

    async def close_shift(self) -> dict[str, Any]:
        if self.shift is None or self.shift["status"] != "OPENED":
            raise CheckboxRefusedError(400, "Зміну не відкрито")
        self.shift |= {"status": "CLOSING"}
        return dict(self.shift)

    async def sell(self, body: NewReceipt) -> dict[str, Any]:
        if self.shift is None or self.shift["status"] != "OPENED":
            raise CheckboxRefusedError(400, "Зміну не відкрито")
        if body.id in self.receipts:
            raise CheckboxRefusedError(400, "Чек з таким ідентифікатором вже існує")
        if sum(payment.value for payment in body.payments) != body.total:
            raise CheckboxRefusedError(422, "Сума оплат не дорівнює сумі чеку")
        returning = {item.is_return for item in body.goods}
        if len(returning) > 1 or (returning == {True} and body.related_receipt_id is None):
            raise CheckboxRefusedError(422, "Чек повернення має посилатися на чек продажу")
        self.receipts[body.id] = {
            "id": str(body.id),
            "type": "RETURN" if returning == {True} else "SELL",
            "status": "CREATED",
            "fiscal_code": None,
            "total_sum": body.total,
            "related_receipt_id": str(body.related_receipt_id) if body.related_receipt_id else None,
            "goods": [item.model_dump(mode="json") for item in body.goods],
            "transaction": {"status": "PENDING", "response_error_message": None},
        }
        answer = dict(self.receipts[body.id])
        self._trouble.lose_answer()
        return answer

    async def receipt(self, receipt_id: UUID) -> dict[str, Any]:
        found = self.receipts.get(receipt_id)
        if found is None:
            raise CheckboxRefusedError(404, "Чек не знайдено")
        if found["status"] == "CREATED":
            if self._trouble.happens(self._trouble.faults.tax_errors):
                found["status"] = "ERROR"
                found["transaction"] = {
                    "status": "ERROR",
                    "response_error_message": "ФСКО: дію ліцензії касового апарата зупинено",
                }
            else:
                found["status"] = "DONE"
                found["fiscal_code"] = f"SIM-{secrets.token_hex(5).upper()}"
        return found
