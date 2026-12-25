"""monobank acquiring.

An invoice is made here first, and the buyer is sent to its page. Its number is monobank's; ours
travels along as `reference`. Callbacks are the same JSON as an answer about the invoice, signed
with ECDSA by a key that monobank publishes. They come out of order, up to three times, and never
for an invoice that ran out.
"""

import base64
import binascii
import json
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ec import ECDSA, EllipticCurvePublicKey
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import load_pem_public_key

from ticketing.core.errors import (
    AuthenticationError,
    ProviderRejectedError,
    ProviderUnavailableError,
)
from ticketing.core.money import CURRENCY_NUMBER
from ticketing.core.payments import (
    PayForm,
    PaymentReport,
    PaymentStatus,
    Provider,
    RefundReport,
    RefundStatus,
)
from ticketing.providers.contract import NewPayment, RefundRequest, Settled, Started
from ticketing.providers.http import ProviderHttp, read_json, understanding

# How often the key may be asked for again after a signature that does not match it.
_KEY_AGAIN_S = 600

_STATUS = {
    "created": PaymentStatus.PENDING,
    "processing": PaymentStatus.PENDING,
    "hold": PaymentStatus.PENDING,
    "success": PaymentStatus.SUCCEEDED,
    # Every kopiyka went back. It had succeeded before that.
    "reversed": PaymentStatus.SUCCEEDED,
    "failure": PaymentStatus.FAILED,
    "expired": PaymentStatus.EXPIRED,
}
_REFUND_STATUS = {
    "processing": RefundStatus.SENT,
    "success": RefundStatus.SUCCEEDED,
    "failure": RefundStatus.FAILED,
}


class Monobank:
    name = Provider.MONOBANK

    def __init__(
        self,
        http: ProviderHttp,
        *,
        token: str,
        base_url: str,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._token = {"X-Token": token}
        self._merchant = f"{base_url}/api/merchant"
        self._monotonic = monotonic
        self._key: EllipticCurvePublicKey | None = None
        self._key_read_at = 0.0

    async def start(self, payment: NewPayment) -> Started:
        answer = await self._ask(
            "create",
            "POST",
            "invoice/create",
            # If the answer is lost, an invoice stays behind that nobody has the address of. It
            # takes no money and runs out by itself.
            repeatable=True,
            json={
                "amount": payment.amount_kop,
                "ccy": CURRENCY_NUMBER,
                "merchantPaymInfo": {
                    "reference": str(payment.payment_id),
                    "destination": payment.description,
                },
                "redirectUrl": payment.return_url,
                "webHookUrl": payment.callback_url,
                "validity": max(60, int((payment.pay_until - payment.now).total_seconds())),
                "paymentType": "debit",
            },
        )
        with understanding("monobank"):
            page = str(answer["pageUrl"])
            return Started(PayForm("GET", page, {}), str(answer["invoiceId"]), page)

    async def report(self, payment_id: UUID, provider_ref: str | None) -> PaymentReport | None:
        if provider_ref is None:
            return None  # the invoice was never made
        invoice = {"invoiceId": provider_ref}
        try:
            answer = await self._ask(
                "status", "GET", "invoice/status", repeatable=True, params=invoice
            )
        except _NotThereError:
            return None
        with understanding("monobank"):
            return _report(answer)

    async def refund(self, request: RefundRequest) -> RefundStatus:
        answer = await self._ask(
            "refund",
            "POST",
            "invoice/cancel",
            repeatable=False,
            json={
                "invoiceId": request.provider_ref,
                "extRef": str(request.refund_id),
                "amount": request.amount_kop,
            },
        )
        return _REFUND_STATUS.get(str(answer.get("status")), RefundStatus.SENT)

    async def settled(self, since: datetime, until: datetime) -> Sequence[Settled]:
        answer = await self._ask(
            "statement",
            "GET",
            "statement",
            repeatable=True,
            params={"from": int(since.timestamp()), "to": int(until.timestamp())},
        )
        with understanding("monobank"):
            return [
                Settled(
                    payment_id=_uuid(line.get("reference")),
                    provider_ref=str(line["invoiceId"]),
                    amount_kop=int(line["amount"]),
                    refunded_kop=sum(int(back["amount"]) for back in line.get("cancelList") or ()),
                )
                for line in answer.get("list") or ()
                if line.get("status") in {"success", "reversed"}
            ]

    async def signed_body(self, body: bytes, headers: Mapping[str, str]) -> str:
        try:
            signature = base64.b64decode(headers.get("x-sign", ""), validate=True)
        except (binascii.Error, ValueError):
            signature = b""
        if not signature:
            raise AuthenticationError("monobank did not send this")
        if not _signed(await self._public_key(), signature, body):
            # monobank may have changed its key. A forger may also be trying, so the new one is
            # not asked for with every request.
            if self._monotonic() - self._key_read_at < _KEY_AGAIN_S:
                raise AuthenticationError("monobank did not send this")
            self._key = None
            if not _signed(await self._public_key(), signature, body):
                raise AuthenticationError("monobank did not send this")
        return body.decode()

    def read(self, signed_body: str) -> PaymentReport:
        with understanding("monobank", ProviderRejectedError):
            return _report(json.loads(signed_body, parse_float=Decimal))

    async def _public_key(self) -> EllipticCurvePublicKey:
        if self._key is None:
            answer = await self._ask("pubkey", "GET", "pubkey", repeatable=True)
            self._key_read_at = self._monotonic()
            with understanding("monobank"):
                key = load_pem_public_key(base64.b64decode(str(answer["key"])))
            if not isinstance(key, EllipticCurvePublicKey):
                raise ProviderUnavailableError("monobank's public key is of another kind")
            self._key = key
        return self._key

    async def _ask(
        self, operation: str, method: str, path: str, *, repeatable: bool, **options: Any
    ) -> dict[str, Any]:
        response = await self._http.request(
            operation,
            method,
            f"{self._merchant}/{path}",
            repeatable=repeatable,
            headers=self._token,
            **options,
        )
        content = read_json(response, "monobank")
        if response.status_code != httpx.codes.OK:
            code = content.get("errCode") or response.status_code
            missing = response.status_code == httpx.codes.NOT_FOUND
            error = _NotThereError if missing else ProviderRejectedError
            raise error(f"monobank refused {operation}: {code}")
        return content


class _NotThereError(ProviderRejectedError):
    pass


def _signed(key: EllipticCurvePublicKey, signature: bytes, body: bytes) -> bool:
    try:
        key.verify(signature, body, ECDSA(SHA256()))
    except InvalidSignature:
        return False
    return True


def _report(content: dict[str, Any]) -> PaymentReport:
    payment_id = _uuid(content.get("reference"))
    status = _STATUS.get(str(content.get("status")))
    if payment_id is None or content.get("ccy") != CURRENCY_NUMBER:
        raise ProviderRejectedError("monobank reports an invoice that is not one of ours")
    if status is None:
        raise ProviderRejectedError(f"monobank reports an unknown status: {content.get('status')}")
    refunds = tuple(
        RefundReport(
            refund_id=_uuid(back.get("extRef")),
            status=_REFUND_STATUS.get(str(back.get("status")), RefundStatus.SENT),
            amount_kop=int(back["amount"]),
        )
        for back in content.get("cancelList") or ()
    )
    return PaymentReport(
        provider=Provider.MONOBANK,
        payment_id=payment_id,
        provider_ref=str(content["invoiceId"]),
        status=status,
        amount_kop=int(content["amount"]),
        failure=_failure(content) if status is PaymentStatus.FAILED else None,
        refunded_kop=sum(
            back.amount_kop for back in refunds if back.status is RefundStatus.SUCCEEDED
        ),
        refunds=refunds,
    )


def _failure(content: dict[str, Any]) -> str:
    return str(content.get("failureReason") or content.get("errCode") or "declined")[:200]


def _uuid(text: object) -> UUID | None:
    try:
        return UUID(str(text))
    except ValueError:
        return None
