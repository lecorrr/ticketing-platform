"""Signing in, staying signed in, and the second factor."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.core.access import Principal, Role
from ticketing.core.errors import (
    AuthenticationError,
    ConflictError,
    InvalidRequestError,
    PermissionDeniedError,
)
from ticketing.db import people
from ticketing.db.models import RefreshToken, Staff, StaffSession
from ticketing.db.session import Database
from ticketing.security import totp
from ticketing.security.passwords import Passwords
from ticketing.security.seal import SecretBox
from ticketing.security.tokens import (
    ACCESS_LIFETIME,
    AccessTokens,
    hash_token,
    new_refresh_token,
    organiser_in,
)

log = logging.getLogger(__name__)

SESSION_LIFETIME = timedelta(days=14)
FRESH_FOR = timedelta(minutes=10)
ISSUER = "Ticketing"
_WRONG = "wrong email, password or code"


class CodeNeededError(AuthenticationError):
    """The password was right, and this account also wants a code."""

    code = "code_needed"


@dataclass(frozen=True, slots=True)
class SignedIn:
    access_token: str
    refresh_token: str
    expires_in_s: int
    principal: Principal


class SessionService:
    def __init__(
        self,
        *,
        database: Database,
        passwords: Passwords,
        access: AccessTokens,
        box: SecretBox,
        clock: Callable[[], datetime],
    ) -> None:
        self._database = database
        self._passwords = passwords
        self._access = access
        self._box = box
        self._clock = clock

    async def sign_in(self, email: str, password: str, code: str | None) -> SignedIn:
        """The answer is the same, and takes as long, whether the address or the password is
        wrong. The caller limits how often this can be tried."""
        email = email.strip().lower()
        async with self._database.as_nobody() as session:
            organiser_id = await people.organiser_of_staff(session, email)
        staff = None
        if organiser_id is not None:
            async with self._database.as_organiser(organiser_id) as session:
                staff = await people.staff_by_email(session, email)
        # Outside any transaction: this takes a tenth of a second on purpose.
        usable = staff is not None and staff.disabled_at is None
        right = await self._passwords.matches(password, staff.password_hash if staff else None)
        if staff is None or not usable or not right:
            log.warning("sign-in refused", extra={"staff_id": staff.id if staff else None})
            raise AuthenticationError(_WRONG)
        return await self._begin(staff.organiser_id, staff.id, code)

    async def _begin(self, organiser_id: UUID, staff_id: UUID, code: str | None) -> SignedIn:
        now = self._clock()
        async with self._database.as_organiser(organiser_id) as session:
            staff = await people.staff_member(session, staff_id, lock=True)
            if staff is None or staff.disabled_at is not None:
                raise AuthenticationError(_WRONG)
            with_code = staff.totp_confirmed_at is not None
            if with_code:
                if not code:
                    raise CodeNeededError("this account also needs a code")
                await self._spend_code(session, staff, code, now)
            row = StaffSession(
                organiser_id=organiser_id,
                staff_id=staff.id,
                created_at=now,
                last_used_at=now,
                expires_at=now + SESSION_LIFETIME,
                second_factor_at=now if with_code else None,
            )
            session.add(row)
            await session.flush()
            await people.record(
                session, "signed_in", organiser_id=organiser_id, staff_id=staff.id, object_id=row.id
            )
            return await self._tokens_for(session, staff, row, now)

    async def refresh(self, refresh_token: str) -> SignedIn:
        now = self._clock()
        organiser_id = organiser_in(refresh_token)
        token_hash = hash_token(refresh_token)
        async with self._database.as_organiser(organiser_id) as session:
            session_id = await people.spend_refresh_token(session, token_hash, now=now)
            if session_id is None:
                copied = await people.session_of_token(session, token_hash)
                if copied is not None:
                    # Two people hold this token, and there is no telling which of them is ours.
                    await people.end_session(session, copied, because="token_reused", now=now)
                    await people.record(
                        session,
                        "refresh_token_reused",
                        organiser_id=organiser_id,
                        staff_id=None,
                        object_id=copied,
                    )
            else:
                row = await session.get(StaffSession, session_id, with_for_update=True)
                staff = await people.staff_member(session, row.staff_id) if row else None
                if (
                    row is not None
                    and staff is not None
                    and row.ended_at is None
                    and row.expires_at > now
                    and staff.disabled_at is None
                ):
                    row.last_used_at = now
                    return await self._tokens_for(session, staff, row, now)
        raise AuthenticationError("this session is over; sign in again")

    async def refuse_ended(self, principal: Principal) -> None:
        """An access token is good until it runs out, whatever has happened to the session since.
        What moves money or gives access does not rely on that."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            if not await people.session_goes_on(session, principal.session_id, now=self._clock()):
                raise AuthenticationError("this session is over; sign in again")

    async def sign_out(self, principal: Principal) -> None:
        async with self._database.as_organiser(principal.organiser_id) as session:
            await people.end_session(
                session, principal.session_id, because="signed_out", now=self._clock()
            )

    async def give_code(self, principal: Principal, code: str) -> SignedIn:
        """Prove the second factor again, for something that moves money."""
        now = self._clock()
        async with self._database.as_organiser(principal.organiser_id) as session:
            staff = await self._member(session, principal)
            if staff.totp_confirmed_at is None:
                raise ConflictError("set up a second factor first")
            await self._spend_code(session, staff, code, now)
            row = await session.get(StaffSession, principal.session_id, with_for_update=True)
            if row is None or row.ended_at is not None:
                raise AuthenticationError("this session is over; sign in again")
            row.second_factor_at = now
            return await self._tokens_for(session, staff, row, now)

    async def begin_second_factor(self, principal: Principal, password: str) -> str:
        """The link behind the QR. It counts for nothing until a code from it has come back."""
        async with self._database.as_organiser(principal.organiser_id) as session:
            stored = (await self._member(session, principal, lock=False)).password_hash
        if not await self._passwords.matches(password, stored):
            raise PermissionDeniedError("wrong password")
        async with self._database.as_organiser(principal.organiser_id) as session:
            staff = await self._member(session, principal)
            if staff.totp_confirmed_at is not None:
                raise ConflictError("there is a second factor already")
            secret = totp.new_secret()
            staff.totp_secret = self._box.seal(secret, belongs_to=f"totp/{staff.id}")
            return totp.setup_link(secret, account=staff.email, issuer=ISSUER)

    async def confirm_second_factor(self, principal: Principal, code: str) -> list[str]:
        """Turn it on, and return the recovery codes. They are shown this once."""
        now = self._clock()
        async with self._database.as_organiser(principal.organiser_id) as session:
            staff = await self._member(session, principal)
            if staff.totp_secret is None or staff.totp_confirmed_at is not None:
                raise ConflictError("there is no second factor waiting to be confirmed")
            step = totp.step_of(code, self._secret_of(staff), now=now, after_step=None)
            if step is None:
                raise InvalidRequestError("this code is wrong; check the phone's clock")
            staff.totp_confirmed_at, staff.totp_last_step = now, step
            row = await session.get(StaffSession, principal.session_id)
            if row is not None:
                row.second_factor_at = now
            codes = totp.new_recovery_codes()
            hashes = [totp.hash_recovery_code(code) for code in codes]
            await people.replace_recovery_codes(session, staff, hashes)
            # Whoever else is signed in as this person got in without a second factor.
            await people.end_sessions(
                session, staff.id, because="access_changed", now=now, but=principal.session_id
            )
            await people.record(
                session,
                "second_factor_on",
                organiser_id=staff.organiser_id,
                staff_id=staff.id,
                object_id=staff.id,
            )
            return codes

    async def _spend_code(
        self, session: AsyncSession, staff: Staff, code: str, now: datetime
    ) -> None:
        step = totp.step_of(code, self._secret_of(staff), now=now, after_step=staff.totp_last_step)
        if step is not None:
            staff.totp_last_step = step
            return
        spent = await people.spend_recovery_code(
            session, staff.id, totp.hash_recovery_code(code), now=now
        )
        if not spent:
            log.warning("second factor refused", extra={"staff_id": staff.id})
            raise AuthenticationError(_WRONG)
        await people.record(
            session,
            "recovery_code_used",
            organiser_id=staff.organiser_id,
            staff_id=staff.id,
            object_id=staff.id,
        )

    def _secret_of(self, staff: Staff) -> bytes:
        if staff.totp_secret is None:
            raise RuntimeError("a confirmed second factor has no secret")
        return self._box.open(staff.totp_secret, belongs_to=f"totp/{staff.id}")

    async def _member(
        self, session: AsyncSession, principal: Principal, *, lock: bool = True
    ) -> Staff:
        staff = await people.staff_member(session, principal.staff_id, lock=lock)
        if staff is None or staff.disabled_at is not None:
            raise AuthenticationError("this session is over; sign in again")
        return staff

    async def _tokens_for(
        self, session: AsyncSession, staff: Staff, row: StaffSession, now: datetime
    ) -> SignedIn:
        refresh_token = new_refresh_token(staff.organiser_id)
        session.add(
            RefreshToken(
                token_hash=hash_token(refresh_token),
                organiser_id=staff.organiser_id,
                session_id=row.id,
                created_at=now,
            )
        )
        principal = Principal(
            staff_id=staff.id,
            organiser_id=staff.organiser_id,
            session_id=row.id,
            role=Role(staff.role),
            fresh_until=row.second_factor_at + FRESH_FOR if row.second_factor_at else None,
        )
        return SignedIn(
            access_token=self._access.issue(principal, now=now),
            refresh_token=refresh_token,
            expires_in_s=int(ACCESS_LIFETIME.total_seconds()),
            principal=principal,
        )
