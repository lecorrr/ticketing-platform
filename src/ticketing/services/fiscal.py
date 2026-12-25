"""Registering sales and returns with the tax service."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.errors import ProviderRejectedError, ProviderUnavailableError
from ticketing.core.fiscal import NewReceipt, ReceiptReport, ReceiptStatus, goods_of
from ticketing.core.retry import backoff
from ticketing.db import payments, receipts
from ticketing.db.models import FiscalReceipt
from ticketing.db.session import Database
from ticketing.providers.contract import FiscalRegistrar
from ticketing.services.orders import read_order

log = logging.getLogger(__name__)

_OPEN = frozenset({ReceiptStatus.REQUESTED, ReceiptStatus.SENT})
_SALE_FIRST = timedelta(minutes=2)
# What a clock in the database and one in a worker may differ by.
_SLACK = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class _Attempt:
    receipt: NewReceipt
    # It was sent before, and nobody knows how that ended.
    in_doubt: bool


class FiscalService:
    def __init__(
        self, *, database: Database, registrar: FiscalRegistrar, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._registrar = registrar
        self._clock = clock

    async def register_due(self, *, how_many: int = 50) -> int:
        async with self._database.as_nobody() as session:
            due = await receipts.due(session, how_many=how_many)
        for organiser_id, receipt_id in due:
            await self.register(organiser_id, receipt_id)
        return len(due)

    async def register(self, organiser_id: UUID, receipt_id: UUID) -> None:
        """Bring one receipt a step further: hand it in, or ask what became of it. This can be
        called at any time, any number of times."""
        attempt = await self._begin(organiser_id, receipt_id)
        if attempt is None:
            return
        try:
            report = await self._registrar.report(receipt_id) if attempt.in_doubt else None
            if report is None:
                report = await self._registrar.register(attempt.receipt)
        except ProviderUnavailableError as error:
            log.warning(
                "a receipt has no answer yet",
                extra={"receipt_id": receipt_id, "problem": str(error)},
            )
            return
        except ProviderRejectedError as error:
            report = ReceiptReport(ReceiptStatus.FAILED, failure=str(error))
        await self._write_down(organiser_id, receipt_id, report)

    async def _begin(self, organiser_id: UUID, receipt_id: UUID) -> _Attempt | None:
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            row = await receipts.find(session, receipt_id, lock=True)
            if row is None or ReceiptStatus(row.status) not in _OPEN:
                return None
            in_doubt = row.status == ReceiptStatus.SENT
            if in_doubt and row.next_attempt_at is not None and row.next_attempt_at > now + _SLACK:
                return None  # another worker is at it right now
            sale = await receipts.of_sale(session, row.order_id) if row.kind == "return" else None
            if row.kind == "return" and (sale is None or sale.status != ReceiptStatus.DONE):
                # A return names the receipt of the sale, so that one has to be registered first.
                row.next_attempt_at = now + _SALE_FIRST
                return None
            receipt = await self._receipt(session, row, returns=sale.id if sale else None)
            row.status = ReceiptStatus.SENT
            row.attempts += 1
            wait = backoff(row.attempts, first_s=60, longest_s=3600, jitter=lambda: 0)
            row.next_attempt_at = now + wait
            return _Attempt(receipt, in_doubt)

    async def _receipt(
        self, session: AsyncSession, row: FiscalReceipt, *, returns: UUID | None
    ) -> NewReceipt:
        view = await read_order(session, row.order_id)
        lines = view.lines
        if row.refund_id is not None:
            refund = await payments.find_refund(session, row.refund_id)
            if refund is None:
                raise RuntimeError(f"receipt {row.id} has lost its refund")
            lines = [line for line in lines if line.place in refund.places]
        return NewReceipt(
            receipt_id=row.id,
            goods=goods_of(
                view.event.title, [(line.zone, line.price_kop, line.fee_kop) for line in lines]
            ),
            email=view.order.email,
            returns=returns,
        )

    async def _write_down(
        self, organiser_id: UUID, receipt_id: UUID, report: ReceiptReport
    ) -> None:
        async with self._database.as_organiser(organiser_id) as session:
            row = await receipts.find(session, receipt_id, lock=True)
            if row is None or ReceiptStatus(row.status) not in _OPEN:
                return
            if report.status in _OPEN:
                # Handed in. Whoever waited here for the tax service would hold up the next ones.
                wait = backoff(row.attempts, first_s=5, longest_s=600, jitter=lambda: 0)
                row.next_attempt_at = self._clock() + wait
                return
            row.status = report.status
            row.fiscal_code = report.fiscal_code
            row.failure = report.failure
            row.next_attempt_at = None
            if report.status is ReceiptStatus.DONE:
                row.done_at = self._clock()
            else:
                log.error(
                    "a receipt was refused",
                    extra={"receipt_id": receipt_id, "problem": report.failure},
                )

    async def close_day(self) -> bool:
        """The law ends a cash register's shift after 24 hours. The next receipt opens another."""
        return await self._registrar.close_day()

    async def retry_failed(self, organiser_id: UUID) -> int:
        """After a person has put right why they failed, say a licence that had run out."""
        async with self._database.as_organiser(organiser_id) as session:
            return await receipts.ask_again_for_failed(session)
