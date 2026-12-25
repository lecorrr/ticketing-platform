"""Statements that look after the tables themselves."""

from datetime import date

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def keep_partitions(
    session: AsyncSession,
    *,
    today: date,
    outbox_days_ahead: int,
    outbox_days_kept: int,
    audit_months_ahead: int,
    audit_months_kept: int,
) -> list[tuple[str, str]]:
    rows = await session.execute(
        text("SELECT change, partition FROM keep_partitions(:today, :a, :b, :c, :d)"),
        {
            "today": today,
            "a": outbox_days_ahead,
            "b": outbox_days_kept,
            "c": audit_months_ahead,
            "d": audit_months_kept,
        },
    )
    return [(row.change, row.partition) for row in rows]


async def overdue(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(text("SELECT kind, how_many FROM lookup.overdue()"))
    return {row.kind: row.how_many for row in rows}
