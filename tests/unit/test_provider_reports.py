"""Reading what providers say. Everything here comes from outside, so nothing in it is certain."""

import base64
import contextlib
import json
from typing import Any
from uuid import uuid4

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from ticketing.core.errors import ProviderRejectedError
from ticketing.core.payments import PaymentStatus, RefundStatus
from ticketing.providers.http import ProviderHttp
from ticketing.providers.liqpay import LiqPay
from ticketing.providers.monobank import Monobank
from ticketing.telemetry import Metrics

ID = uuid4()
LIQPAY: dict[str, Any] = {
    "order_id": str(ID),
    "payment_id": 7,
    "status": "success",
    "amount": 105.5,
    "currency": "UAH",
}
MONOBANK: dict[str, Any] = {
    "reference": str(ID),
    "invoiceId": "p2_9ZgpZVsl3",
    "status": "success",
    "amount": 10550,
    "ccy": 980,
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


@pytest.fixture(scope="module")
def monobank() -> Monobank:
    return Monobank(_http("monobank"), token="x", base_url="http://monobank.test")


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


@pytest.mark.parametrize(
    ("said", "status"),
    [
        ("created", PaymentStatus.PENDING),
        ("processing", PaymentStatus.PENDING),
        ("success", PaymentStatus.SUCCEEDED),
        ("reversed", PaymentStatus.SUCCEEDED),
        ("failure", PaymentStatus.FAILED),
        ("expired", PaymentStatus.EXPIRED),
    ],
)
def test_what_monobank_calls_a_payment(
    monobank: Monobank, said: str, status: PaymentStatus
) -> None:
    report = monobank.read(json.dumps(MONOBANK | {"status": said}))
    assert (report.payment_id, report.status, report.amount_kop) == (ID, status, 10550)


def test_refunds_at_monobank_carry_our_names(monobank: Monobank) -> None:
    refund = uuid4()
    cancelled = [
        {"status": "success", "amount": 100, "extRef": str(refund)},
        {"status": "processing", "amount": 200, "extRef": "made by hand"},
    ]
    report = monobank.read(json.dumps(MONOBANK | {"cancelList": cancelled}))
    assert report.refunded_kop == 100
    assert [(back.refund_id, back.status) for back in report.refunds] == [
        (refund, RefundStatus.SUCCEEDED),
        (None, RefundStatus.SENT),
    ]


@pytest.mark.parametrize(
    "changes",
    [
        {"currency": "USD", "ccy": 840},
        {"order_id": "42", "reference": "42"},
        {"order_id": None, "reference": None},
        {"amount": None},
        {"amount": "a lot"},
        {"amount": 10.555},
    ],
)
def test_what_is_signed_can_still_be_nothing_of_ours(
    liqpay: LiqPay, monobank: Monobank, changes: dict[str, Any]
) -> None:
    with pytest.raises(ProviderRejectedError):
        liqpay.read(_data(LIQPAY | changes))
    if changes != {"amount": 10.555}:
        with pytest.raises(ProviderRejectedError):
            monobank.read(json.dumps(MONOBANK | changes))


_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=20),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=8), inner),
    max_leaves=5,
)
_CONTENT = st.dictionaries(st.sampled_from([*LIQPAY, *MONOBANK, "cancelList"]), _JSON)


@given(content=_CONTENT | _JSON)
def test_nothing_a_provider_sends_breaks_the_reader(
    liqpay: LiqPay, monobank: Monobank, content: Any
) -> None:
    """It is understood or refused. Any other error would be tried again for ever."""
    for reader, text in ((liqpay, _data(content)), (monobank, json.dumps(content))):
        with contextlib.suppress(ProviderRejectedError):
            reader.read(text)
