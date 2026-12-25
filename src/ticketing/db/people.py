"""Statements about organisers, their staff and their sessions."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import (
    AuditEntry,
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


async def staff_by_email(session: AsyncSession, email: str) -> Staff | None:
    return await session.scalar(select(Staff).where(Staff.email == email))


async def staff_member(
    session: AsyncSession, staff_id: UUID, *, lock: bool = False
) -> Staff | None:
    return await session.get(Staff, staff_id, with_for_update=lock)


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
