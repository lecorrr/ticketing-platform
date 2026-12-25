"""Statements about organisers, their staff and their sessions."""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from ticketing.db.models import (
    AuditEntry,
    Staff,
)


async def staff_member(
    session: AsyncSession, staff_id: UUID, *, lock: bool = False
) -> Staff | None:
    return await session.get(Staff, staff_id, with_for_update=lock)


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
