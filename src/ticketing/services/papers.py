"""An order's tickets as a document."""

import asyncio
from collections.abc import Callable
from datetime import datetime
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.errors import ConflictError
from ticketing.core.money import format_uah
from ticketing.core.tickets import TicketClaim, TicketStatus
from ticketing.db import people
from ticketing.db.session import Database
from ticketing.documents.pdf import TicketPage, tickets_pdf
from ticketing.documents.words import Language, say_moment
from ticketing.security.tickets import TicketSigner
from ticketing.services.orders import OrderView, read_order


def language_of(view: OrderView) -> Language:
    return "en" if view.order.language == "en" else "uk"


class Papers:
    def __init__(
        self, *, database: Database, signer: TicketSigner, clock: Callable[[], datetime]
    ) -> None:
        self._database = database
        self._signer = signer
        self._clock = clock
        # Drawing takes a processor for a moment. More than this at once would slow everybody.
        self._drawing = asyncio.Semaphore(2)

    async def of_order(self, organiser_id: UUID, order_id: UUID) -> bytes:
        async with self._database.as_organiser(organiser_id) as session:
            view = await read_order(session, order_id)
            pages = await self.pages(session, view)
        if not pages:
            raise ConflictError("this order has no valid tickets")
        return await self.draw(pages, language_of(view))

    async def pages(self, session: AsyncSession, view: OrderView) -> list[TicketPage]:
        organiser = await people.organiser(session, view.order.organiser_id)
        return [
            TicketPage(
                title=view.event.title,
                when=say_moment(view.event.starts_at, language_of(view)),
                where=f"{view.hall}, {view.address}, {view.city}",
                organiser=organiser.name if organiser else "",
                section=line.section,
                row=line.row,
                seat=line.seat,
                price=format_uah(line.price_kop + line.fee_kop),
                order_number=view.order.number,
                code=self._signer.code(TicketClaim(line.ticket_id, view.event.id, line.place)),
            )
            for line in view.lines
            if line.ticket_id is not None and line.ticket_status != TicketStatus.VOID
        ]

    async def draw(self, pages: list[TicketPage], language: Language) -> bytes:
        async with self._drawing:
            return await asyncio.to_thread(
                tickets_pdf, pages, language=language, made_at=self._clock()
            )
