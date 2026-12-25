"""No card is charged here. Payments are started and left, the way a buyer does who changes their
mind."""

import base64
from datetime import timedelta
from uuid import uuid4

import pytest

from tests.contract.conftest import Side
from ticketing.container import Container, utc_now
from ticketing.core.errors import AuthenticationError, ProviderRejectedError
from ticketing.core.payments import PaymentStatus, Provider
from ticketing.providers.contract import NewPayment, PaymentProvider, RefundRequest

WRONG_KEY = {
    Provider.LIQPAY: ("LIQPAY_PRIVATE_KEY", "sandbox_wrong"),
    Provider.MONOBANK: ("MONOBANK_TOKEN", "wrong"),
}


def _new_payment() -> NewPayment:
    now = utc_now()
    return NewPayment(
        payment_id=uuid4(),
        amount_kop=105_50,
        description="Квитки, замовлення TEST: «Перевірка»",
        language="uk",
        return_url="https://example.com/order.html",
        callback_url="https://example.com/v1/callbacks",
        pay_until=now + timedelta(minutes=15),
        now=now,
    )


async def test_a_payment_starts_on_a_page_the_provider_shows(
    shop: Container, provider: PaymentProvider
) -> None:
    started = await provider.start(_new_payment())
    page = await shop.http.request(
        started.form.method, started.form.url, data=dict(started.form.fields) or None
    )
    assert page.status_code < 400, page.text[:300]


async def test_a_payment_nobody_has_paid_yet_is_no_success(provider: PaymentProvider) -> None:
    payment = _new_payment()
    started = await provider.start(payment)
    report = await provider.report(payment.payment_id, started.provider_ref)
    if provider.name is Provider.LIQPAY:
        assert report is None, "LiqPay hears of a payment from the buyer's browser"
        return
    assert report is not None
    assert report.status is PaymentStatus.PENDING
    assert report.payment_id == payment.payment_id
    assert (report.amount_kop, report.refunded_kop) == (payment.amount_kop, 0)


async def test_a_payment_it_has_never_heard_of_is_not_an_error(provider: PaymentProvider) -> None:
    assert await provider.report(uuid4(), "p2_9ZgpZVsl3Nothing") is None


async def test_what_was_never_paid_cannot_go_back(provider: PaymentProvider) -> None:
    payment = _new_payment()
    started = await provider.start(payment)
    refund = RefundRequest(uuid4(), payment.payment_id, started.provider_ref or "", 105_50)
    with pytest.raises(ProviderRejectedError):
        await provider.refund(refund)


async def test_the_list_of_payments_can_be_read(provider: PaymentProvider) -> None:
    now = utc_now()
    for payment in await provider.settled(now - timedelta(days=1), now):
        assert payment.amount_kop > 0


async def test_a_message_from_somebody_else_is_refused(provider: PaymentProvider) -> None:
    signature = base64.b64encode(b"not a signature").decode()
    with pytest.raises(AuthenticationError):
        await provider.signed_body(
            b"data=e30%3D&signature=" + signature.encode(), {"x-sign": signature}
        )


async def test_a_wrong_key_is_noticed(side: Side, name: Provider) -> None:
    setting, value = WRONG_KEY[name]
    now = utc_now()
    with pytest.raises(ProviderRejectedError):
        await side(name, **{setting: value}).providers[name].settled(now - timedelta(hours=1), now)
