"""LiqPay: a signed form from the browser, one address for everything else."""

import base64
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import sha1
from typing import Any
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from simulators.bank import Bank, Payment
from simulators.pages import SentForm, pay_page

_NAME = "liqpay"
_REQUIRED = {"version", "public_key", "action", "amount", "currency", "description", "order_id"}


class LiqPaySimulator:
    def __init__(self, bank: Bank, *, public_key: str, private_key: str) -> None:
        self._bank = bank
        self._public_key = public_key
        self._private_key = private_key.encode()
        self._actions: dict[str, Callable[[dict[str, Any], BackgroundTasks], Awaitable[Any]]] = {
            "status": self._status,
            "refund": self._refund,
            "reports": self._reports,
        }
        self.router = APIRouter()
        self.router.post("/api/3/checkout", response_model=None)(self.checkout)
        self.router.post("/api/request", response_model=None)(self.request)
        self.router.post("/sim/liqpay/pay", response_model=None)(self.pay)

    def _signature(self, data: str) -> str:
        digest = sha1(self._private_key + data.encode() + self._private_key)  # noqa: S324
        return base64.b64encode(digest.digest()).decode()

    def _open(self, form: dict[str, str]) -> dict[str, Any]:
        data = form.get("data", "")
        if form.get("signature") != self._signature(data):
            raise HTTPException(400, "invalid_signature")
        content: dict[str, Any] = json.loads(base64.b64decode(data), parse_float=Decimal)
        if content.get("version") != 3 or content.get("public_key") != self._public_key:
            raise HTTPException(400, "err_auth")
        return content

    async def checkout(self, form: SentForm) -> Response:
        self._bank.trouble.refuse_if_down(_NAME)
        payment = self._payment(self._open(form))
        return HTMLResponse(
            pay_page(
                "LiqPay",
                amount_kop=payment.amount_kop,
                description=payment.description,
                action="/sim/liqpay/pay",
                fields={"data": form["data"], "signature": form["signature"]},
            )
        )

    def _payment(self, order: dict[str, Any]) -> Payment:
        """LiqPay hears of a payment when the buyer's browser brings the form."""
        if missing := _REQUIRED - order.keys():
            raise HTTPException(400, f"missing: {sorted(missing)}")
        if order["action"] != "pay" or order["currency"] != "UAH":
            raise HTTPException(400, "err_param")
        known = self._bank.by_reference(_NAME, order["order_id"])
        if known is not None:
            return known
        until = datetime.fromisoformat(order["expired_date"])
        return self._bank.add(
            Payment(
                provider=_NAME,
                ref=str(self._bank.new_ref()),
                reference=order["order_id"],
                amount_kop=int(Decimal(order["amount"]) * 100),
                callback_url=order["server_url"],
                return_url=order["result_url"],
                description=order["description"],
                until=until.replace(tzinfo=ZoneInfo("Europe/Kyiv")),
            )
        )

    async def pay(self, request: Request, later: BackgroundTasks, form: SentForm) -> Response:
        self._bank.trouble.refuse_if_down(_NAME)
        payment = self._payment(self._open(form))
        if payment.status != "success":
            if payment.until < datetime.now(tz=UTC):
                raise HTTPException(410, "the time to pay is over")
            if form.get("outcome") == "failure":
                self._bank.change(payment, "failure")
            else:
                self._bank.take(payment)
            later.add_task(self._call_back, payment)
        if "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(payment.return_url, status_code=303, background=later)
        return Response(
            json.dumps({"status": payment.status}),
            media_type="application/json",
            background=later,
        )

    async def _call_back(self, payment: Payment) -> None:
        data = base64.b64encode(json.dumps(self._describe(payment)).encode()).decode()
        body = urlencode({"data": data, "signature": self._signature(data)}).encode()
        await self._bank.call_back(
            payment.callback_url, body, {"content-type": "application/x-www-form-urlencoded"}
        )

    async def request(self, form: SentForm) -> Response:
        self._bank.trouble.refuse_if_down(_NAME)
        content = self._open(form)
        action = self._actions.get(content["action"])
        if action is None:
            raise HTTPException(400, "err_action")
        later = BackgroundTasks()
        answer = await action(content, later)
        return Response(json.dumps(answer), media_type="application/json", background=later)

    async def _status(self, content: dict[str, Any], _: BackgroundTasks) -> dict[str, Any]:
        payment = self._bank.by_reference(_NAME, content["order_id"])
        if payment is None:
            return _error("payment_not_found", "Payment not found")
        self._bank.finish_refunds(payment)
        return {"result": "ok"} | self._describe(payment)

    async def _refund(self, content: dict[str, Any], later: BackgroundTasks) -> dict[str, Any]:
        payment = self._bank.by_reference(_NAME, content["order_id"])
        if payment is None:
            return _error("payment_not_found", "Payment not found")
        refund = self._bank.give_back(payment, int(Decimal(content["amount"]) * 100), None)
        if refund is None:
            return _error("err_amount", "Not enough left of the payment")
        later.add_task(self._call_back, payment)
        self._bank.trouble.lose_answer()
        return {
            "result": "ok",
            "payment_id": int(payment.ref),
            "status": self._describe(payment)["status"],
            "wait_amount": not refund.done,
        }

    async def _reports(self, content: dict[str, Any], _: BackgroundTasks) -> dict[str, Any]:
        since, until = content["date_from"], content["date_to"]
        return {
            "result": "success",
            "data": [
                self._describe(payment) | {"shop_order_id": payment.reference}
                for payment in self._bank.payments.values()
                if payment.provider == _NAME and since <= _ms(payment.created_at) < until
            ],
        }

    def _describe(self, payment: Payment) -> dict[str, Any]:
        described: dict[str, Any] = {
            "action": "pay",
            "payment_id": int(payment.ref),
            "status": "processing" if payment.status == "created" else payment.status,
            "version": 3,
            "type": "buy",
            "public_key": self._public_key,
            "order_id": payment.reference,
            "liqpay_order_id": f"SIM{payment.ref}",
            "description": payment.description,
            "sender_card_mask2": "444455*55",
            "amount": payment.amount_kop / 100,
            "currency": "UAH",
            "create_date": _ms(payment.created_at),
            "end_date": _ms(payment.changed_at),
        }
        if payment.status == "failure":
            described |= {"err_code": "limit", "err_description": "Card limit exceeded"}
        if payment.refunded_kop:
            described["refund_amount"] = payment.refunded_kop / 100
            described["refund_date_last"] = _ms(payment.refunds[-1].at)
            if payment.refunded_kop == payment.amount_kop:
                described["status"] = "reversed"
        return described


def _error(code: str, text: str) -> dict[str, Any]:
    return {
        "result": "error",
        "status": "error",
        "code": code,
        "err_code": code,
        "err_description": text,
    }


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)
