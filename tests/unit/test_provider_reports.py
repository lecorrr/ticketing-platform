"""Reading what providers say. Everything here comes from outside, so nothing in it is certain."""

import base64
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest

from ticketing.core.payments import PaymentStatus
from ticketing.providers.http import ProviderHttp
from ticketing.providers.liqpay import LiqPay
from ticketing.telemetry import Metrics

ID = uuid4()
LIQPAY: dict[str, Any] = {
    "order_id": str(ID),
    "payment_id": 7,
    "status": "success",
    "amount": 105.5,
    "currency": "UAH",
}


def _data(content: Any) -> str:
    """LiqPay signs base64 of JSON, monobank the JSON itself."""
    return base64.b64encode(json.dumps(content).encode()).decode()


def _http(name: str) -> ProviderHttp:
    return ProviderHttp(name, httpx.AsyncClient(), Metrics())


@pytest.fixture(scope="module")
def liqpay() -> LiqPay:
    address = "http://liqpay.test"
    return LiqPay(
        _http("liqpay"), public_key="i1", private_key="x", base_url=address, page_url=address
    )


@pytest.mark.parametrize(
    ("said", "status"),
    [
        ("success", PaymentStatus.SUCCEEDED),
        ("reversed", PaymentStatus.SUCCEEDED),
        ("failure", PaymentStatus.FAILED),
        ("error", PaymentStatus.FAILED),
        ("processing", PaymentStatus.PENDING),
        ("3ds_verify", PaymentStatus.PENDING),
        # Taken from the buyer and not ours yet: LiqPay is still checking the shop.
        ("wait_accept", PaymentStatus.PENDING),
        ("something new", PaymentStatus.PENDING),
    ],
)
def test_what_liqpay_calls_a_payment(liqpay: LiqPay, said: str, status: PaymentStatus) -> None:
    report = liqpay.read(_data(LIQPAY | {"status": said}))
    assert (report.payment_id, report.status, report.amount_kop) == (ID, status, 10550)
    assert (report.failure is not None) == (status is PaymentStatus.FAILED)


def test_how_much_went_back_by_liqpays_account(liqpay: LiqPay) -> None:
    part = liqpay.read(_data(LIQPAY | {"refund_amount": 50.25}))
    assert (part.status, part.refunded_kop) == (PaymentStatus.SUCCEEDED, 5025)
    whole = liqpay.read(_data(LIQPAY | {"status": "reversed"}))
    assert whole.refunded_kop == whole.amount_kop
