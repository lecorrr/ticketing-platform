"""Writing and sending the letters that wait."""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.errors import NotFoundError, ProviderRejectedError, ProviderUnavailableError
from ticketing.core.money import format_uah
from ticketing.core.retry import backoff
from ticketing.db import letters, payments, people
from ticketing.db.models import Letter
from ticketing.db.session import Database
from ticketing.documents.letters import compose
from ticketing.documents.pdf import TicketPage
from ticketing.documents.words import Language, say_moment, say_seat
from ticketing.providers.mail import Attachment, Mail, Mailer
from ticketing.security.tokens import InvitationTokens
from ticketing.services.links import Links
from ticketing.services.orders import OrderView, read_order
from ticketing.services.papers import Papers, language_of
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

# With the waits in between, that is about a day.
_MOST_ATTEMPTS = 14
_SLACK = timedelta(seconds=5)


@dataclass(frozen=True, slots=True)
class _Draft:
    """All that a letter says, read in one transaction. It is written and sent after that."""

    to: str
    language: Language
    sender: str
    link: str
    about: dict[str, Any]
    pages: list[TicketPage] = field(default_factory=list)


class LetterService:
    def __init__(
        self,
        *,
        database: Database,
        mailer: Mailer,
        papers: Papers,
        links: Links,
        invitations: InvitationTokens,
        metrics: Metrics,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._mailer = mailer
        self._papers = papers
        self._links = links
        self._invitations = invitations
        self._metrics = metrics
        self._clock = clock

    async def send_due(self, *, how_many: int = 200) -> int:
        async with self._database.as_nobody() as session:
            due = await letters.due(session, how_many=how_many)
        for organiser_id, letter_id in due:
            await self.send(organiser_id, letter_id)
        return len(due)

    async def send(self, organiser_id: UUID, letter_id: UUID) -> None:
        """If this process dies after the mail server took the letter and before that is written
        down, the letter goes out twice. The other way round it might not go out at all."""
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            letter = await letters.take(session, letter_id)
            if (
                letter is None
                or letter.next_attempt_at is None
                or letter.next_attempt_at > now + _SLACK
            ):
                return
            letter.attempts += 1
            wait = backoff(letter.attempts, first_s=60, longest_s=4 * 3600, jitter=lambda: 0)
            letter.next_attempt_at = now + wait
            draft = await self._draft(session, letter)
        failure = await self._write_and_send(letter, draft)
        if failure is not None and letter.attempts < _MOST_ATTEMPTS and not failure[1]:
            return
        async with self._database.as_organiser(organiser_id) as session:
            row = await letters.take(session, letter_id, wait=True)
            # Asked for once more in the meantime, an invitation with a new link for example? Then
            # what has just gone out is not the letter that is wanted now.
            if row is None or row.next_attempt_at != letter.next_attempt_at:
                return
            row.next_attempt_at = None
            row.status = "sent" if failure is None else "failed"
            row.sent_at = self._clock() if failure is None else None
            row.failure = failure[0] if failure else None
        if row.sent_at is not None:
            # PostgreSQL's clock and this machine's may differ a little.
            waited_s = max(0.0, (row.sent_at - row.asked_at).total_seconds())
            self._metrics.letter_seconds.labels(row.kind).observe(waited_s)

    async def _write_and_send(self, letter: Letter, draft: _Draft) -> tuple[str, bool] | None:
        """None if it went out, otherwise what went wrong and whether that is for good."""
        kind: Any = letter.kind
        composed = compose(
            kind, draft.language, link=draft.link, sender=draft.sender, about=draft.about
        )
        attachments = []
        if draft.pages:
            name = "kvytky.pdf" if draft.language == "uk" else "tickets.pdf"
            attachments = [Attachment(name, await self._papers.draw(draft.pages, draft.language))]
        mail = Mail(
            to=draft.to,
            from_name=draft.sender,
            subject=composed.subject,
            text=composed.text,
            html=composed.html,
            attachments=attachments,
        )
        try:
            await self._mailer.send(mail, letter_id=letter.id)
        except (ProviderUnavailableError, ProviderRejectedError) as error:
            log.warning(
                "a letter did not go out", extra={"letter_id": letter.id, "problem": str(error)}
            )
            return str(error), isinstance(error, ProviderRejectedError)
        return None

    async def _draft(self, session: AsyncSession, letter: Letter) -> _Draft:
        organiser = await people.organiser(session, letter.organiser_id)
        if organiser is None:
            raise NotFoundError("no such organiser")
        if letter.kind == "invitation":
            return await self._invitation(session, letter, organiser.name)
        if letter.kind == "refunded":
            return await self._refunded(session, letter, organiser.name)
        view = await read_order(session, letter.about_id)
        if letter.kind == "event_cancelled":
            return self._about_order(
                view, organiser.name, paid=any(line.ticket_id for line in view.lines)
            )
        return self._about_order(
            view, organiser.name, pages=await self._papers.pages(session, view)
        )

    def _about_order(
        self, view: OrderView, sender: str, *, pages: list[TicketPage] | None = None, **more: Any
    ) -> _Draft:
        language = language_of(view)
        return _Draft(
            to=view.order.email,
            language=language,
            sender=sender,
            link=self._links.order(view.order.id),
            about={
                "title": view.event.title,
                "name": view.order.buyer_name,
                "number": view.order.number,
                "when": say_moment(view.event.starts_at, language),
                "where": f"{view.hall}, {view.address}, {view.city}",
                "seats": [
                    say_seat(line.section, line.row, line.seat, language) for line in view.lines
                ],
                **more,
            },
            pages=pages or [],
        )

    async def _refunded(self, session: AsyncSession, letter: Letter, sender: str) -> _Draft:
        refund = await payments.find_refund(session, letter.about_id)
        if refund is None:
            raise NotFoundError("no such refund")
        view = await read_order(session, refund.order_id)
        amount = format_uah(refund.tickets_kop + refund.fee_kop)
        return self._about_order(view, sender, amount=amount, reason=refund.reason)

    async def _invitation(self, session: AsyncSession, letter: Letter, organiser: str) -> _Draft:
        staff = await people.staff_member(session, letter.about_id)
        if staff is None:
            raise NotFoundError("no such member of staff")
        token = self._invitations.issue(letter.organiser_id, staff.id, staff.invitation)
        until = staff.invitation_expires_at or self._clock()
        return _Draft(
            to=staff.email,
            language="uk",
            sender=organiser,
            link=self._links.invitation(token),
            about={
                "organiser": organiser,
                "name": staff.name,
                "until": say_moment(until, "uk"),
            },
        )
