"""Messages written in the same transaction as the change they announce."""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from sqlalchemy import func, insert, select, text, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import OutboxMessage
from ticketing.telemetry import trace_parent


class Topic(StrEnum):
    """What a message asks for. Each has one task in jobs/tasks.py; a test compares the two."""

    HANDLE_CALLBACKS = "payments.handle_callbacks"
    CHECK_PAYMENT = "payments.check"
    SEND_REFUND = "refunds.send"
    REGISTER_RECEIPT = "fiscal.register"
    SEND_LETTER = "letters.send"
    REFUND_EVENT = "events.refund"


@dataclass(frozen=True, slots=True)
class Message:
    at: datetime
    id: int
    topic: Topic
    organiser_id: UUID | None
    object_id: UUID | None
    trace_parent: str | None

    @property
    def ids(self) -> list[UUID]:
        """What it is about. That callbacks have come is about nobody in particular."""
        return [name for name in (self.organiser_id, self.object_id) if name is not None]


async def announce(
    session: AsyncSession,
    topic: Topic,
    *,
    organiser_id: UUID | None = None,
    object_id: UUID | None = None,
) -> None:
    await session.execute(
        insert(OutboxMessage)
        .values(
            topic=topic,
            organiser_id=organiser_id,
            object_id=object_id,
            trace_parent=trace_parent(),
        )
        # The web processes may add messages and not read them, so nothing is asked back.
        .inline()
    )


_CLAIM = text("""
    UPDATE outbox SET claimed_until = now() + make_interval(secs => :lease_s)
    WHERE (at, id) IN (
        SELECT at, id FROM outbox
        WHERE published_at IS NULL AND (claimed_until IS NULL OR claimed_until < now())
        ORDER BY at, id LIMIT :how_many FOR UPDATE SKIP LOCKED
    )
    RETURNING at, id, topic, organiser_id, object_id, trace_parent
""")


async def claim(session: AsyncSession, *, how_many: int, lease_s: int) -> list[Message]:
    """Take the oldest messages for `lease_s` seconds. They are handed over outside the
    transaction; if this process dies before saying so, they are claimed again and sent twice,
    which every task has to be able to take."""
    rows = await session.execute(_CLAIM, {"how_many": how_many, "lease_s": lease_s})
    messages = [
        Message(row.at, row.id, Topic(row.topic), row.organiser_id, row.object_id, row.trace_parent)
        for row in rows
    ]
    return sorted(messages, key=lambda message: (message.at, message.id))


async def mark_published(session: AsyncSession, messages: list[Message]) -> None:
    keys = [(message.at, message.id) for message in messages]
    await session.execute(
        update(OutboxMessage)
        .where(tuple_(OutboxMessage.at, OutboxMessage.id).in_(keys))
        .values(published_at=func.now())
        .execution_options(synchronize_session=False)
    )


async def release(session: AsyncSession, messages: list[Message]) -> None:
    """Give back what was claimed and not sent, so that it need not wait for the lease to end."""
    keys = [(message.at, message.id) for message in messages]
    await session.execute(
        update(OutboxMessage)
        .where(tuple_(OutboxMessage.at, OutboxMessage.id).in_(keys))
        .values(claimed_until=None)
        .execution_options(synchronize_session=False)
    )


async def backlog(session: AsyncSession) -> tuple[int, float]:
    """How many messages wait, and for how many seconds the oldest has."""
    row = (
        await session.execute(
            select(
                func.count(),
                func.coalesce(func.extract("epoch", func.now() - func.min(OutboxMessage.at)), 0),
            ).where(OutboxMessage.published_at.is_(None))
        )
    ).one()
    return int(row[0]), max(0.0, float(row[1]))
