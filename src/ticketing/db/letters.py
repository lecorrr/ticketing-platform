"""Letters to be sent. Each has a row, so it is sent once and can be asked about."""

from typing import Literal
from uuid import UUID

from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import Letter
from ticketing.db.outbox import Topic, announce

LetterKind = Literal["tickets", "refunded", "event_cancelled", "invitation"]


async def write(
    session: AsyncSession, kind: LetterKind, *, organiser_id: UUID, about_id: UUID
) -> None:
    """Have a letter sent. A second one of the same kind about the same thing replaces the first,
    which is how an invitation is sent again."""
    row = insert(Letter).values(
        organiser_id=organiser_id, kind=kind, about_id=about_id, next_attempt_at=func.now()
    )
    letter_id = await session.scalar(
        row.on_conflict_do_update(
            constraint="letters_once",
            set_={
                "status": "waiting",
                "asked_at": func.now(),
                "attempts": 0,
                "next_attempt_at": func.now(),
                "sent_at": None,
                "failure": None,
            },
        ).returning(Letter.id)
    )
    await announce(session, Topic.SEND_LETTER, organiser_id=organiser_id, object_id=letter_id)
