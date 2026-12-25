"""Messages written in the same transaction as the change they announce."""

from enum import StrEnum
from uuid import UUID

from sqlalchemy import insert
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
