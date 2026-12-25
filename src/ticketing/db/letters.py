"""Letters to be sent. Each has a row, so it is sent once and can be asked about."""

from typing import Literal
from uuid import UUID

from sqlalchemy import func, text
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


async def due(session: AsyncSession, *, how_many: int) -> list[tuple[UUID, UUID]]:
    rows = await session.execute(
        text("SELECT organiser_id, id FROM lookup.letters_due(:n)"), {"n": how_many}
    )
    return [(row.organiser_id, row.id) for row in rows]


async def take(session: AsyncSession, letter_id: UUID, *, wait: bool = False) -> Letter | None:
    """The letter if it still has to go out, locked. One that another worker has locked is left
    to that worker, unless told to wait."""
    letter: Letter | None = await session.get(
        Letter, letter_id, with_for_update={"skip_locked": not wait}
    )
    return letter if letter is not None and letter.status == "waiting" else None
