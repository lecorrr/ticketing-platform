"""LiqPay, version 3 of its API.

A payment starts in the buyer's browser: a signed form posted to LiqPay. Everything LiqPay says
about it later names our payment id as `order_id`. A message is base64 of JSON with a signature
next to it, SHA-1 over the private key, the message and the private key again. That is LiqPay's
scheme and not a choice of ours, so nothing else is trusted on its strength: the amount and the
currency are compared with what was asked for.
"""

import base64
import hmac
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from hashlib import sha1
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID
from zoneinfo import ZoneInfo

from ticketing.core.errors import (
    AuthenticationError,
    ProviderRejectedError,
)
from ticketing.core.money import CURRENCY, from_hryvnias, to_hryvnias
from ticketing.core.payments import PayForm, PaymentReport, PaymentStatus, Provider, RefundStatus
from ticketing.providers.contract import NewPayment, RefundRequest, Settled, Started
from ticketing.providers.http import ProviderHttp, read_json, understanding

log = logging.getLogger(__name__)

VERSION = 3
KYIV = ZoneInfo("Europe/Kyiv")
_PAID = frozenset({"success", "reversed"})
_FAILED = frozenset({"failure", "error"})


class LiqPay:
    name = Provider.LIQPAY

    def __init__(
        self,
        http: ProviderHttp,
        *,
        public_key: str,
        private_key: str,
        base_url: str,
        page_url: str,
    ) -> None:
        self._http = http
        self._public_key = public_key
        self._private_key = private_key.encode()
        self._api = f"{base_url}/api/request"
        self._checkout = f"{page_url}/api/3/checkout"

    async def start(self, payment: NewPayment) -> Started:
        fields = self._sign(
            {
                "action": "pay",
                "amount": str(to_hryvnias(payment.amount_kop)),
                "currency": CURRENCY,
                "description": payment.description,
                "order_id": str(payment.payment_id),
                "language": payment.language,
                "result_url": payment.return_url,
                "server_url": payment.callback_url,
                "expired_date": payment.pay_until.astimezone(KYIV).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
        return Started(PayForm("POST", self._checkout, fields))

    async def report(self, payment_id: UUID, provider_ref: str | None) -> PaymentReport | None:
        answer = await self._ask("status", {"order_id": str(payment_id)}, repeatable=True)
        if answer.get("payment_id") is None:
            if answer.get("err_code") == "payment_not_found":
                return None  # the buyer has not got as far as trying
            raise _refused("status", answer)
        with understanding("LiqPay"):
            return _report(answer)

    async def refund(self, request: RefundRequest) -> RefundStatus:
        answer = await self._ask(
            "refund",
            {
                "order_id": str(request.payment_id),
                "amount": str(to_hryvnias(request.amount_kop)),
            },
            repeatable=False,
        )
        if answer.get("result") == "error" or answer.get("status") in _FAILED:
            raise _refused("refund", answer)
        # `wait_amount`: there is not enough on the shop's account, and LiqPay does it later.
        return RefundStatus.SENT if answer.get("wait_amount") else RefundStatus.SUCCEEDED

    async def settled(self, since: datetime, until: datetime) -> Sequence[Settled]:
        answer = await self._ask(
            "reports",
            {"date_from": _ms(since), "date_to": _ms(until), "resp_format": "json"},
            repeatable=True,
        )
        lines = answer.get("data")
        if not isinstance(lines, list):
            raise _refused("reports", answer)
        with understanding("LiqPay"):
            return [
                Settled(
                    payment_id=_uuid(line.get("shop_order_id")),
                    provider_ref=str(line["payment_id"]),
                    amount_kop=from_hryvnias(line["amount"]),
                    refunded_kop=_refunded(line),
                )
                for line in lines
                if line.get("status") in _PAID
            ]

    async def signed_body(self, body: bytes, headers: Mapping[str, str]) -> str:
        fields = parse_qs(body.decode("ascii", errors="replace"), max_num_fields=10)
        data, signature = fields.get("data", [""])[0], fields.get("signature", [""])[0]
        if not data or not hmac.compare_digest(self._signature(data), signature.encode()):
            raise AuthenticationError("LiqPay did not send this")
        return data

    def read(self, signed_body: str) -> PaymentReport:
        with understanding("LiqPay", ProviderRejectedError):
            return _report(json.loads(base64.b64decode(signed_body), parse_float=Decimal))

    async def _ask(
        self, action: str, params: dict[str, Any], *, repeatable: bool
    ) -> dict[str, Any]:
        response = await self._http.request(
            action,
            "POST",
            self._api,
            repeatable=repeatable,
            data=self._sign({"action": action, **params}),
        )
        return read_json(response, "LiqPay")

    def _sign(self, params: dict[str, Any]) -> dict[str, str]:
        content = {"version": VERSION, "public_key": self._public_key, **params}
        data = base64.b64encode(json.dumps(content, ensure_ascii=False).encode()).decode()
        return {"data": data, "signature": self._signature(data).decode()}

    def _signature(self, data: str) -> bytes:
        digest = sha1(self._private_key + data.encode() + self._private_key)  # noqa: S324
        return base64.b64encode(digest.digest())


def _report(content: dict[str, Any]) -> PaymentReport:
    payment_id = _uuid(content.get("order_id"))
    if payment_id is None or content.get("currency") != CURRENCY:
        raise ProviderRejectedError("LiqPay reports a payment that is not one of ours")
    status = str(content.get("status"))
    if status == "wait_accept":
        # The money is taken and LiqPay keeps it until it has checked the shop.
        log.error("LiqPay has not accepted the shop yet", extra={"payment_id": payment_id})
    failure = content.get("err_code") or content.get("err_description")
    return PaymentReport(
        provider=Provider.LIQPAY,
        payment_id=payment_id,
        provider_ref=str(content["payment_id"]),
        status=(
            PaymentStatus.SUCCEEDED
            if status in _PAID
            else PaymentStatus.FAILED
            if status in _FAILED
            else PaymentStatus.PENDING
        ),
        amount_kop=from_hryvnias(content["amount"]),
        failure=str(failure or status) if status in _FAILED else None,
        refunded_kop=_refunded(content),
    )


def _refunded(content: dict[str, Any]) -> int:
    """How much of a payment has gone back in all."""
    if content.get("refund_amount"):
        return from_hryvnias(content["refund_amount"])
    return from_hryvnias(content["amount"]) if content.get("status") == "reversed" else 0


def _uuid(text: object) -> UUID | None:
    try:
        return UUID(str(text))
    except ValueError:
        return None


def _refused(operation: str, answer: dict[str, Any]) -> ProviderRejectedError:
    code = answer.get("err_code") or answer.get("code") or answer.get("status")
    return ProviderRejectedError(f"LiqPay refused {operation}: {code}")


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)
