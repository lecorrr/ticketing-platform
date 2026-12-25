"""Statements about fiscal receipts."""

from uuid import UUID

from sqlalchemy import func, select, text, update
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


async def due(session: AsyncSession, *, how_many: int) -> list[tuple[UUID, UUID]]:
    rows = await session.execute(
        text("SELECT organiser_id, id FROM lookup.fiscal_receipts_due(:n)"), {"n": how_many}
    )
    return [(row.organiser_id, row.id) for row in rows]


async def find(
    session: AsyncSession, receipt_id: UUID, *, lock: bool = False
) -> FiscalReceipt | None:
    return await session.get(
        FiscalReceipt, receipt_id, with_for_update=lock, populate_existing=lock
    )


async def of_order(session: AsyncSession, order_id: UUID) -> list[FiscalReceipt]:
    return list(
        await session.scalars(
            select(FiscalReceipt)
            .where(FiscalReceipt.order_id == order_id)
            .order_by(FiscalReceipt.created_at, FiscalReceipt.id)
        )
    )


async def of_sale(session: AsyncSession, order_id: UUID) -> FiscalReceipt | None:
    return await session.scalar(
        select(FiscalReceipt).where(
            FiscalReceipt.order_id == order_id, FiscalReceipt.kind == "sale"
        )
    )


async def ask_again_for_failed(session: AsyncSession) -> int:
    """With new ids: the registrar does not take a second receipt under an old one."""
    again = await session.execute(
        update(FiscalReceipt)
        .where(FiscalReceipt.status == "failed")
        .values(
            id=func.gen_random_uuid(),
            status="requested",
            attempts=0,
            failure=None,
            next_attempt_at=func.now(),
        )
        .returning(FiscalReceipt.id)
        .execution_options(synchronize_session=False)
    )
    return len(again.all())
