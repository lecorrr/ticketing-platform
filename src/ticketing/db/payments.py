"""Statements about payments, refunds, callbacks and the ledger."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy import CursorResult, delete, exists, func, insert, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.ledger import Booking, Entry
from ticketing.db.models import (
    LedgerEntry,
    LedgerTransaction,
    Payment,
    ProviderEvent,
    Refund,
)


@dataclass(frozen=True, slots=True)
class Callback:
    id: int
    provider: str
    body: str


async def organiser_of_payment(session: AsyncSession, payment_id: UUID) -> UUID | None:
    found: UUID | None = await session.scalar(
        text("SELECT lookup.organiser_of_payment(:payment)"), {"payment": payment_id}
    )
    return found


async def _due(session: AsyncSession, function: str, how_many: int) -> list[tuple[UUID, UUID]]:
    rows = await session.execute(
        text(f"SELECT organiser_id, id FROM lookup.{function}(:n)"),  # noqa: S608 - our own names
        {"n": how_many},
    )
    return [(row.organiser_id, row.id) for row in rows]


async def due_for_check(session: AsyncSession, *, how_many: int) -> list[tuple[UUID, UUID]]:
    return await _due(session, "payments_due_for_check", how_many)


async def refunds_due(session: AsyncSession, *, how_many: int) -> list[tuple[UUID, UUID]]:
    return await _due(session, "refunds_due", how_many)


async def events_to_refund(session: AsyncSession) -> list[tuple[UUID, UUID]]:
    rows = await session.execute(text("SELECT organiser_id, id FROM lookup.events_to_refund()"))
    return [(row.organiser_id, row.id) for row in rows]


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


async def may_have_succeeded(session: AsyncSession, order_id: UUID) -> list[UUID]:
    """Payments of which we do not know it. A declined one is among them: the buyer may have tried
    another card on the same page since."""
    return list(
        await session.scalars(
            select(Payment.id)
            .where(
                Payment.order_id == order_id,
                Payment.status.in_(("created", "pending", "failed")),
            )
            .order_by(Payment.id)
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


async def the_one_that_bought(session: AsyncSession, order_id: UUID) -> Payment | None:
    """The payment the tickets were issued for. An order that was paid twice has others too."""
    return await session.scalar(
        select(Payment)
        .where(
            Payment.order_id == order_id,
            exists().where(
                LedgerTransaction.payment_id == Payment.id, LedgerTransaction.kind == Booking.SALE
            ),
        )
        .with_for_update()
    )


async def refund_by_key(session: AsyncSession, order_id: UUID, key: UUID) -> Refund | None:
    return await session.scalar(
        select(Refund).where(Refund.order_id == order_id, Refund.idempotency_key == key)
    )


async def find_refund(
    session: AsyncSession, refund_id: UUID, *, lock: bool = False
) -> Refund | None:
    return await session.get(Refund, refund_id, with_for_update=lock, populate_existing=lock)


async def refunds_of(session: AsyncSession, order_id: UUID) -> list[Refund]:
    return list(
        await session.scalars(select(Refund).where(Refund.order_id == order_id).order_by(Refund.id))
    )


async def refunds_of_payment(session: AsyncSession, payment_id: UUID) -> list[Refund]:
    return list(await session.scalars(select(Refund).where(Refund.payment_id == payment_id)))


async def another_in_flight(session: AsyncSession, refund: Refund) -> bool:
    found = await session.scalar(
        select(Refund.id).where(
            Refund.payment_id == refund.payment_id,
            Refund.status == "sent",
            Refund.id != refund.id,
        )
    )
    return found is not None


async def refunded_before(session: AsyncSession, refund: Refund) -> int:
    """What other refunds of the same payment have given back, by our books."""
    total = await session.scalar(
        select(func.coalesce(func.sum(Refund.amount_kop), 0)).where(
            Refund.payment_id == refund.payment_id,
            Refund.status == "succeeded",
            Refund.id != refund.id,
        )
    )
    return int(total or 0)


async def book(
    session: AsyncSession,
    kind: Booking,
    entries: Sequence[Entry],
    *,
    payment: Payment,
    event_id: UUID,
    refund_id: UUID | None = None,
) -> None:
    """Write to the ledger. The database checks at commit that the entries add up to zero."""
    transaction_id = await session.scalar(
        insert(LedgerTransaction)
        .values(
            organiser_id=payment.organiser_id,
            event_id=event_id,
            kind=kind,
            payment_id=payment.id,
            refund_id=refund_id,
        )
        .returning(LedgerTransaction.id)
    )
    await session.execute(
        insert(LedgerEntry),
        [
            {
                "transaction_id": transaction_id,
                "organiser_id": payment.organiser_id,
                "account": entry.account,
                "amount_kop": entry.amount_kop,
            }
            for entry in entries
        ],
    )


async def keep_callback(session: AsyncSession, provider: str, body: str) -> bool:
    """False if this very callback has come before."""
    result = await session.execute(
        pg_insert(ProviderEvent)
        .values(provider=provider, body=body, body_hash=sha256(body.encode()).digest())
        .on_conflict_do_nothing()
        # The web processes may write callbacks and not read them.
        .inline()
    )
    assert isinstance(result, CursorResult)  # noqa: S101 - an INSERT has a row count
    return result.rowcount > 0


async def take_callback(session: AsyncSession, *, after: int) -> Callback | None:
    """The oldest one that nobody has handled or is handling. It is ours until the transaction
    ends."""
    rows = await session.execute(
        select(ProviderEvent.id, ProviderEvent.provider, ProviderEvent.body)
        .where(ProviderEvent.handled_at.is_(None), ProviderEvent.id > after)
        .order_by(ProviderEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    row = rows.one_or_none()
    return Callback(*row) if row else None


async def callback_handled(session: AsyncSession, callback_id: int) -> None:
    await session.execute(
        update(ProviderEvent)
        .where(ProviderEvent.id == callback_id)
        .values(handled_at=func.now())
        .execution_options(synchronize_session=False)
    )


async def forget_old_callbacks(session: AsyncSession, *, before: datetime) -> int:
    gone = await session.execute(
        delete(ProviderEvent)
        .where(ProviderEvent.handled_at < before)
        .returning(ProviderEvent.id)
        .execution_options(synchronize_session=False)
    )
    return len(gone.all())


async def succeeded_between(
    session: AsyncSession, provider: str, since: datetime, until: datetime
) -> list[Payment]:
    return list(
        await session.scalars(
            select(Payment).where(
                Payment.provider == provider,
                Payment.succeeded_at >= since,
                Payment.succeeded_at < until,
            )
        )
    )
