"""Statements about organisers, their staff and their sessions."""

from collections.abc import Collection
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, insert, or_, select, text, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import (
    AuditEntry,
    Organiser,
    RecoveryCode,
    RefreshToken,
    Staff,
    StaffSession,
)


async def organiser_of_staff(session: AsyncSession, email: str) -> UUID | None:
    found: UUID | None = await session.scalar(
        text("SELECT lookup.organiser_of_staff(:email)"), {"email": email}
    )
    return found


async def all_organisers(session: AsyncSession) -> list[UUID]:
    return list(await session.scalars(text("SELECT * FROM lookup.organisers()")))


async def organiser(session: AsyncSession, organiser_id: UUID) -> Organiser | None:
    return await session.get(Organiser, organiser_id)


async def staff_by_email(session: AsyncSession, email: str) -> Staff | None:
    return await session.scalar(select(Staff).where(Staff.email == email))


async def staff_member(
    session: AsyncSession, staff_id: UUID, *, lock: bool = False
) -> Staff | None:
    return await session.get(Staff, staff_id, with_for_update=lock)


async def all_staff(session: AsyncSession) -> list[Staff]:
    return list(await session.scalars(select(Staff).order_by(Staff.name, Staff.id)))


async def lock_staff(session: AsyncSession, staff_ids: Collection[UUID]) -> dict[UUID, Staff]:
    """Always in the same order, so that two people who change each other do not wait for ever."""
    found = await session.scalars(
        select(Staff).where(Staff.id.in_(staff_ids)).order_by(Staff.id).with_for_update()
    )
    return {staff.id: staff for staff in found}


async def session_goes_on(session: AsyncSession, session_id: UUID, *, now: datetime) -> bool:
    query = select(StaffSession.id).where(
        StaffSession.id == session_id,
        StaffSession.ended_at.is_(None),
        StaffSession.expires_at > now,
    )
    return await session.scalar(query) is not None


async def end_sessions(
    session: AsyncSession, staff_id: UUID, *, because: str, now: datetime, but: UUID | None = None
) -> None:
    query = update(StaffSession).where(
        StaffSession.staff_id == staff_id, StaffSession.ended_at.is_(None)
    )
    if but is not None:
        query = query.where(StaffSession.id != but)
    await session.execute(query.values(ended_at=now, ended_because=because))


async def end_session(
    session: AsyncSession, session_id: UUID, *, because: str, now: datetime
) -> None:
    await session.execute(
        update(StaffSession)
        .where(StaffSession.id == session_id, StaffSession.ended_at.is_(None))
        .values(ended_at=now, ended_because=because)
    )


async def spend_refresh_token(
    session: AsyncSession, token_hash: bytes, *, now: datetime
) -> UUID | None:
    """Mark it used and return its session. Two requests with one token cannot both get here."""
    found: UUID | None = await session.scalar(
        update(RefreshToken)
        .where(RefreshToken.token_hash == token_hash, RefreshToken.used_at.is_(None))
        .values(used_at=now)
        .returning(RefreshToken.session_id)
    )
    return found


async def session_of_token(session: AsyncSession, token_hash: bytes) -> UUID | None:
    return await session.scalar(
        select(RefreshToken.session_id).where(RefreshToken.token_hash == token_hash)
    )


async def spend_recovery_code(
    session: AsyncSession, staff_id: UUID, code_hash: bytes, *, now: datetime
) -> bool:
    spent = await session.scalar(
        update(RecoveryCode)
        .where(
            RecoveryCode.staff_id == staff_id,
            RecoveryCode.code_hash == code_hash,
            RecoveryCode.used_at.is_(None),
        )
        .values(used_at=now)
        .returning(RecoveryCode.staff_id)
    )
    return spent is not None


async def replace_recovery_codes(session: AsyncSession, staff: Staff, hashes: list[bytes]) -> None:
    await session.execute(delete(RecoveryCode).where(RecoveryCode.staff_id == staff.id))
    await session.execute(
        insert(RecoveryCode),
        [
            {"staff_id": staff.id, "organiser_id": staff.organiser_id, "code_hash": code_hash}
            for code_hash in hashes
        ],
    )


async def record(
    session: AsyncSession,
    action: str,
    *,
    organiser_id: UUID,
    staff_id: UUID | None,
    object_id: object = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Write to the audit log, in the transaction of the change itself."""
    session.add(
        AuditEntry(
            organiser_id=organiser_id,
            staff_id=staff_id,
            action=action,
            object_id=None if object_id is None else str(object_id),
            details=details or {},
        )
    )


async def audit_page(
    session: AsyncSession, *, before: tuple[datetime, int] | None, how_many: int
) -> list[AuditEntry]:
    query = select(AuditEntry).order_by(AuditEntry.at.desc(), AuditEntry.id.desc()).limit(how_many)
    if before is not None:
        query = query.where(tuple_(AuditEntry.at, AuditEntry.id) < before)
    return list(await session.scalars(query))


async def forget_old_sessions(session: AsyncSession, *, before: datetime) -> int:
    """Sessions that ended or ran out long ago. Their refresh tokens go with them."""
    result = await session.execute(
        delete(StaffSession)
        .where(or_(StaffSession.ended_at < before, StaffSession.expires_at < before))
        .returning(func.now())
    )
    return len(result.all())
