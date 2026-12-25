"""monobank acquiring: invoices, signed callbacks for every change, a statement."""

import base64
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from pydantic import BaseModel, Field

from simulators.bank import Bank, Payment
from simulators.pages import SentForm, pay_page

_NAME = "monobank"


class PaymInfo(BaseModel):
    reference: str
    destination: str


class NewInvoice(BaseModel):
    amount: Annotated[int, Field(gt=0)]
    ccy: Literal[980]
    merchantPaymInfo: PaymInfo
    redirectUrl: str
    webHookUrl: str
    validity: Annotated[int, Field(ge=60)]
    paymentType: Literal["debit"]


class Cancellation(BaseModel):
    invoiceId: str
    extRef: str | None = None
    amount: Annotated[int, Field(gt=0)]


class RefusedError(Exception):
    def __init__(self, status: int, code: str, text: str) -> None:
        super().__init__(text)
        self.status, self.code, self.text = status, code, text


class MonobankSimulator:
    def __init__(self, bank: Bank, *, token: str, page_url: str) -> None:
        self._bank = bank
        self._token = token
        self._page_url = page_url
        self.new_key()
        merchant = APIRouter(prefix="/api/merchant", dependencies=[Depends(self._check_token)])
        merchant.post("/invoice/create")(self.create)
        merchant.get("/invoice/status")(self.status)
        merchant.post("/invoice/cancel")(self.cancel)
        merchant.get("/pubkey")(self.public_key)
        merchant.get("/statement")(self.statement)
        self.router = APIRouter()
        self.router.include_router(merchant)
        self.router.get("/pay/{invoice_id}", response_model=None)(self.page)
        self.router.post("/sim/monobank/{invoice_id}/pay", response_model=None)(self.pay)
        self.router.post("/sim/monobank/new-key")(self.new_key)

    def new_key(self) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())

    def _check_token(self, x_token: Annotated[str, Header()] = "") -> None:
        self._bank.trouble.refuse_if_down(_NAME)
        if x_token != self._token:
            raise RefusedError(403, "FORBIDDEN", "invalid 'X-Token'")

    async def create(self, body: NewInvoice) -> dict[str, str]:
        ref = secrets.token_urlsafe(12)
        self._bank.add(
            Payment(
                provider=_NAME,
                ref=ref,
                reference=body.merchantPaymInfo.reference,
                amount_kop=body.amount,
                callback_url=body.webHookUrl,
                return_url=body.redirectUrl,
                description=body.merchantPaymInfo.destination,
                until=datetime.now(tz=UTC) + timedelta(seconds=body.validity),
            )
        )
        return {"invoiceId": ref, "pageUrl": f"{self._page_url}/pay/{ref}"}

    def _find(self, invoice_id: str) -> Payment:
        payment = self._bank.payments.get((_NAME, invoice_id))
        if payment is None:
            raise RefusedError(404, "NOT_FOUND", "invoice not found")
        if payment.status == "created" and payment.until < datetime.now(tz=UTC):
            # And no callback about it, like the real one.
            self._bank.change(payment, "expired")
        return payment

    async def status(self, invoiceId: str) -> dict[str, Any]:
        payment = self._find(invoiceId)
        self._bank.finish_refunds(payment)
        return self._describe(payment)

    async def cancel(self, body: Cancellation, later: BackgroundTasks) -> dict[str, str]:
        payment = self._find(body.invoiceId)
        refund = self._bank.give_back(payment, body.amount, body.extRef)
        if refund is None:
            raise RefusedError(400, "BAD_REQUEST", "not enough left of the payment")
        later.add_task(self._call_back, payment)
        self._bank.trouble.lose_answer()
        return {
            "status": "success" if refund.done else "processing",
            "createdDate": _text(refund.at),
            "modifiedDate": _text(refund.at),
        }

    async def public_key(self) -> dict[str, str]:
        pem = self._key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        return {"key": base64.b64encode(pem).decode()}

    async def statement(self, request: Request) -> dict[str, Any]:
        since = int(request.query_params["from"])
        until = int(request.query_params.get("to", datetime.now(tz=UTC).timestamp()))
        return {
            "list": [
                {
                    "invoiceId": payment.ref,
                    "status": self._describe(payment)["status"],
                    "maskedPan": "444403******1902",
                    "date": _text(payment.changed_at),
                    "amount": payment.amount_kop,
                    "ccy": 980,
                    "reference": payment.reference,
                    "cancelList": [
                        {"amount": back.amount_kop, "ccy": 980, "date": _text(back.at)}
                        for back in payment.refunds
                        if back.done
                    ],
                }
                for payment in self._bank.payments.values()
                if payment.provider == _NAME
                and payment.status not in {"created", "expired"}
                and since <= payment.created_at.timestamp() < until
            ]
        }

    async def page(self, invoice_id: str) -> Response:
        payment = self._find(invoice_id)
        if payment.status in {"success", "expired"}:
            return RedirectResponse(payment.return_url, status_code=303)
        return HTMLResponse(
            pay_page(
                "monobank",
                amount_kop=payment.amount_kop,
                description=payment.description,
                action=f"/sim/monobank/{invoice_id}/pay",
                fields={},
            )
        )

    async def pay(
        self, invoice_id: str, request: Request, later: BackgroundTasks, form: SentForm
    ) -> Response:
        payment = self._find(invoice_id)
        if payment.status == "expired":
            raise HTTPException(410, "the time to pay is over")
        if payment.status != "success":
            self._bank.change(payment, "processing")
            before = self._callback(payment)
            if form.get("outcome") == "failure":
                self._bank.change(payment, "failure")
            else:
                self._bank.take(payment)
            after = self._callback(payment)
            for body, headers in (before, after):
                later.add_task(self._bank.call_back, payment.callback_url, body, headers)
        if "text/html" in request.headers.get("accept", ""):
            return RedirectResponse(payment.return_url, status_code=303, background=later)
        return Response(
            json.dumps({"status": payment.status}),
            media_type="application/json",
            background=later,
        )

    async def _call_back(self, payment: Payment) -> None:
        body, headers = self._callback(payment)
        await self._bank.call_back(payment.callback_url, body, headers)

    def _callback(self, payment: Payment) -> tuple[bytes, dict[str, str]]:
        body = json.dumps(self._describe(payment)).encode()
        signature = self._key.sign(body, ec.ECDSA(SHA256()))
        return body, {
            "content-type": "application/json",
            "x-sign": base64.b64encode(signature).decode(),
        }

    def _describe(self, payment: Payment) -> dict[str, Any]:
        whole = payment.status == "success" and payment.refunded_kop == payment.amount_kop
        described: dict[str, Any] = {
            "invoiceId": payment.ref,
            "status": "reversed" if whole else payment.status,
            "amount": payment.amount_kop,
            "ccy": 980,
            "finalAmount": payment.amount_kop - payment.refunded_kop,
            "createdDate": _text(payment.created_at),
            "modifiedDate": _text(payment.changed_at),
            "reference": payment.reference,
            "destination": payment.description,
        }
        if payment.status == "failure":
            described |= {"failureReason": "Недостатньо коштів", "errCode": "59"}
        if payment.refunds:
            described["cancelList"] = [
                {
                    "status": "success" if back.done else "processing",
                    "amount": back.amount_kop,
                    "ccy": 980,
                    "createdDate": _text(back.at),
                    "modifiedDate": _text(back.at),
                    "extRef": back.reference,
                }
                for back in payment.refunds
            ]
        return described


def _text(moment: datetime) -> str:
    return moment.isoformat(timespec="microseconds").replace("+00:00", "Z")
