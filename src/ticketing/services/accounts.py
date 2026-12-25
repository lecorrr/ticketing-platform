"""An organiser's staff: who is invited, what they may do and when that ends."""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal, Role
from ticketing.core.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
)
from ticketing.core.passwords import problem_with
from ticketing.db import letters, people
from ticketing.db.models import AuditEntry, Organiser, Staff
from ticketing.db.session import Database, violated
from ticketing.security.passwords import Passwords
from ticketing.security.tokens import InvitationTokens

log = logging.getLogger(__name__)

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

    async def invite(self, principal: Principal, *, email: str, name: str, role: Role) -> UUID:
        try:
            async with self._database.as_organiser(principal.organiser_id) as session:
                token = await self._add(
                    session,
                    principal.organiser_id,
                    email=email,
                    name=name,
                    role=role,
                    by=principal.staff_id,
                )
                return self._invitations.ids(token)[1]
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

    async def invite_again(self, principal: Principal, staff_id: UUID) -> None:
        """For an invitation that ran out and for a forgotten password. The old password, the old
        link, the second factor and every session end here."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            staff = await self._somebody_else(session, principal, staff_id)
            await self._start_over(session, staff)
            await self._record(session, principal, "staff_invited_again", staff)

    async def reset_access(self, email: str) -> str:
        """The same from the command line, for an owner who has no other owner to ask. Returns
        the new invitation."""
        email = email.strip().lower()
        async with self._database.as_nobody() as session:
            organiser_id = await people.organiser_of_staff(session, email)
        if organiser_id is None:
            raise NotFoundError("nobody has an account with this address")
        async with self._database.as_organiser(organiser_id) as session:
            staff = await people.staff_by_email(session, email)
            if staff is None or staff.disabled_at is not None:
                raise NotFoundError("nobody has an account with this address")
            await self._start_over(session, staff)
            await people.record(
                session,
                "access_reset_by_platform",
                organiser_id=organiser_id,
                staff_id=None,
                object_id=staff.id,
            )
            return self._invitations.issue(organiser_id, staff.id, staff.invitation)

    async def _start_over(self, session: AsyncSession, staff: Staff) -> None:
        now = self._clock()
        staff.invitation += 1
        staff.invitation_expires_at = now + INVITATION_LIFETIME
        staff.password_hash = None
        staff.totp_secret = staff.totp_confirmed_at = staff.totp_last_step = None
        await people.end_sessions(session, staff.id, because="access_changed", now=now)
        await letters.write(
            session, "invitation", organiser_id=staff.organiser_id, about_id=staff.id
        )

    async def change_role(self, principal: Principal, staff_id: UUID, role: Role) -> Staff:
        async with self._database.as_organiser(principal.organiser_id) as session:
            staff = await self._somebody_else(session, principal, staff_id)
            if staff.role != role:
                await self._record(
                    session, principal, "role_changed", staff, {"from": staff.role, "to": role}
                )
                staff.role = role
                # Their tokens still carry the old role.
                await people.end_sessions(
                    session, staff.id, because="access_changed", now=self._clock()
                )
            return staff

    async def disable(self, principal: Principal, staff_id: UUID) -> None:
        now = self._clock()
        async with self._database.as_organiser(principal.organiser_id) as session:
            staff = await self._somebody_else(session, principal, staff_id)
            if staff.disabled_at is None:
                staff.disabled_at = now
                await people.end_sessions(session, staff.id, because="access_changed", now=now)
                await self._record(session, principal, "staff_disabled", staff)

    async def _somebody_else(
        self, session: AsyncSession, principal: Principal, staff_id: UUID
    ) -> Staff:
        """Nobody changes their own access, and whoever changes somebody else's has to have theirs
        at this very moment. So an organiser always keeps an owner, also when two of them disable
        each other at once: the second one finds out here that it is too late."""
        if staff_id == principal.staff_id:
            raise ConflictError("another owner has to change your access")
        found = await people.lock_staff(session, {principal.staff_id, staff_id})
        if not await people.session_goes_on(session, principal.session_id, now=self._clock()):
            raise AuthenticationError("this session is over; sign in again")
        if staff_id not in found:
            raise NotFoundError("no such member of staff")
        return found[staff_id]

    async def _record(
        self,
        session: AsyncSession,
        principal: Principal,
        action: str,
        staff: Staff,
        details: dict[str, str] | None = None,
    ) -> None:
        await people.record(
            session,
            action,
            organiser_id=staff.organiser_id,
            staff_id=principal.staff_id,
            object_id=staff.id,
            details=details,
        )

    async def everybody(self, principal: Principal) -> list[Staff]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await people.all_staff(session)

    async def audit(
        self, principal: Principal, *, before: tuple[datetime, int] | None, how_many: int
    ) -> list[AuditEntry]:
        async with self._database.as_organiser(principal.organiser_id) as session:
            return await people.audit_page(session, before=before, how_many=how_many)


def _taken(error: IntegrityError) -> Exception:
    if violated(error) == "staff_one_per_email":
        return ConflictError("somebody with this email address has an account already")
    return error
