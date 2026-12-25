"""An organiser's staff: who is invited, what they may do and when that ends."""

from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Role
from ticketing.core.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
)
from ticketing.core.passwords import problem_with
from ticketing.db import letters, people
from ticketing.db.models import Organiser, Staff
from ticketing.db.session import Database, violated
from ticketing.security.passwords import Passwords
from ticketing.security.tokens import InvitationTokens

INVITATION_LIFETIME = timedelta(hours=72)


class AccountService:
    def __init__(
        self,
        *,
        database: Database,
        passwords: Passwords,
        invitations: InvitationTokens,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._passwords = passwords
        self._invitations = invitations
        self._clock = clock

    async def create_organiser(
        self, *, organiser_id: UUID, name: str, fee_bps: int, email: str, owner: str
    ) -> str:
        """For the platform's own people, from the command line. Returns the owner's invitation."""
        try:
            async with self._database.as_organiser(organiser_id) as session:
                session.add(Organiser(id=organiser_id, name=name, fee_bps=fee_bps))
                await session.flush()
                return await self._add(
                    session, organiser_id, email=email, name=owner, role=Role.OWNER, by=None
                )
        except IntegrityError as error:
            raise _taken(error) from error

    async def _add(
        self,
        session: AsyncSession,
        organiser_id: UUID,
        *,
        email: str,
        name: str,
        role: Role,
        by: UUID | None,
    ) -> str:
        staff = Staff(
            organiser_id=organiser_id,
            email=email.strip().lower(),
            name=name.strip(),
            role=role,
            invitation=1,
            invitation_expires_at=self._clock() + INVITATION_LIFETIME,
        )
        session.add(staff)
        await session.flush()
        await letters.write(session, "invitation", organiser_id=organiser_id, about_id=staff.id)
        await people.record(
            session,
            "staff_invited",
            organiser_id=organiser_id,
            staff_id=by,
            object_id=staff.id,
            details={"role": role},
        )
        return self._invitations.issue(organiser_id, staff.id, staff.invitation)

    async def accept_invitation(self, token: str, password: str) -> None:
        organiser_id, staff_id = self._invitations.ids(token)
        async with self._database.as_organiser(organiser_id) as session:
            staff = await people.staff_member(session, staff_id)
            self._refuse_unusable(staff, token)
            assert staff is not None  # noqa: S101 - the line above has made sure
            if problem := problem_with(password, email=staff.email):
                raise InvalidRequestError(problem)
        hashed = await self._passwords.hash(password)
        async with self._database.as_organiser(organiser_id) as session:
            staff = await people.staff_member(session, staff_id, lock=True)
            # Again, now that nobody else can use it at the same time.
            self._refuse_unusable(staff, token)
            assert staff is not None  # noqa: S101
            staff.password_hash = hashed
            staff.invitation_expires_at = None
            await people.record(
                session,
                "invitation_accepted",
                organiser_id=organiser_id,
                staff_id=staff_id,
                object_id=staff_id,
            )

    def _refuse_unusable(self, staff: Staff | None, token: str) -> None:
        if (
            staff is None
            or staff.disabled_at is not None
            or staff.invitation_expires_at is None
            or staff.invitation_expires_at <= self._clock()
            or not self._invitations.matches(token, staff.id, staff.invitation)
        ):
            raise AuthenticationError("this invitation is not valid any more")


def _taken(error: IntegrityError) -> Exception:
    if violated(error) == "staff_one_per_email":
        return ConflictError("somebody with this email address has an account already")
    return error
