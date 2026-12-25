"""Statements about payments, refunds, callbacks and the ledger."""

from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import (
    Payment,
)


async def find(session: AsyncSession, payment_id: UUID, *, lock: bool = False) -> Payment | None:
    return await session.get(Payment, payment_id, with_for_update=lock, populate_existing=lock)


async def open_payment(session: AsyncSession, order_id: UUID, provider: str) -> Payment | None:
    return await session.scalar(
        select(Payment).where(
            Payment.order_id == order_id,
            Payment.provider == provider,
            Payment.status.in_(("created", "pending")),
        )
    )


async def remember_page(
    session: AsyncSession, payment_id: UUID, *, provider_ref: str | None, page_url: str | None
) -> bool:
    """False if another request has got there first and its page is the one to use."""
    changed = await session.scalar(
        update(Payment)
        .where(Payment.id == payment_id, Payment.status == "created")
        .values(status="pending", provider_ref=provider_ref, page_url=page_url)
        .returning(Payment.id)
        .execution_options(synchronize_session=False)
    )
    return changed is not None
