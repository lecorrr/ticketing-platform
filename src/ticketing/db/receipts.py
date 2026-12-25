"""Statements about fiscal receipts."""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import FiscalReceipt
from ticketing.db.outbox import Topic, announce


async def ask_for(
    session: AsyncSession, *, organiser_id: UUID, order_id: UUID, refund_id: UUID | None = None
) -> None:
    """Have a sale registered with the tax service, or a return if a refund is given. Once."""
    receipt_id = await session.scalar(
        insert(FiscalReceipt)
        .values(
            organiser_id=organiser_id,
            order_id=order_id,
            kind="sale" if refund_id is None else "return",
            refund_id=refund_id,
            next_attempt_at=func.now(),
        )
        .on_conflict_do_nothing(constraint="fiscal_receipts_once")
        .returning(FiscalReceipt.id)
    )
    if receipt_id is not None:
        await announce(
            session, Topic.REGISTER_RECEIPT, organiser_id=organiser_id, object_id=receipt_id
        )


async def of_order(session: AsyncSession, order_id: UUID) -> list[FiscalReceipt]:
    return list(
        await session.scalars(
            select(FiscalReceipt)
            .where(FiscalReceipt.order_id == order_id)
            .order_by(FiscalReceipt.created_at, FiscalReceipt.id)
        )
    )
