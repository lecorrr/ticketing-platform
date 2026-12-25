import asyncio
from uuid import UUID, uuid4

import pytest

from tests.contract.conftest import Side
from ticketing.core.errors import ProviderRejectedError
from ticketing.core.fiscal import NewReceipt, ReceiptReport, ReceiptStatus, goods_of
from ticketing.providers.checkbox import Checkbox


def _receipt(returns: UUID | None = None) -> NewReceipt:
    tickets = [("Партер", 450_00, 22_50), ("Партер", 450_00, 22_50), ("Балкон", 250_00, 12_50)]
    return NewReceipt(uuid4(), goods_of("«Перевірка»", tickets), "buyer@example.com", returns)


async def _outcome(registrar: Checkbox, receipt_id: UUID) -> ReceiptReport:
    """What the tax service says takes it a moment."""
    for _ in range(30):
        report = await registrar.report(receipt_id)
        assert report is not None
        if report.status is not ReceiptStatus.SENT:
            return report
        await asyncio.sleep(1)
    raise AssertionError("no answer from the tax service within half a minute")


async def test_a_sale_and_its_return_are_registered_once_each(registrar: Checkbox) -> None:
    sale = _receipt()
    await registrar.register(sale)
    registered = await _outcome(registrar, sale.receipt_id)
    assert registered.status is ReceiptStatus.DONE, registered.failure
    assert registered.fiscal_code

    # Everything rests on this: a receipt whose answer got lost may be handed in again.
    with pytest.raises(ProviderRejectedError):
        await registrar.register(sale)
    assert await registrar.report(sale.receipt_id) == registered

    back = _receipt(returns=sale.receipt_id)
    await registrar.register(back)
    assert (await _outcome(registrar, back.receipt_id)).status is ReceiptStatus.DONE

    assert await registrar.close_day()


async def test_a_receipt_it_has_never_heard_of_is_not_an_error(registrar: Checkbox) -> None:
    assert await registrar.report(uuid4()) is None


async def test_a_wrong_pin_code_is_noticed(side: Side) -> None:
    with pytest.raises(ProviderRejectedError):
        await side("checkbox", CHECKBOX_PIN_CODE="0000000000").registrar.report(uuid4())
