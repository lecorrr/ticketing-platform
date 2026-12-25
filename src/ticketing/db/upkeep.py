"""Statements that look after the tables themselves."""

from datetime import date
from math import inf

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


async def partition_days_left(session: AsyncSession, today: date) -> dict[str, int]:
    rows = await session.execute(text("SELECT parent, until FROM partitions_until()"))
    return {row.parent: (row.until - today).days for row in rows}


async def log_archive_fails(session: AsyncSession) -> bool:
    """Whether PostgreSQL's last try to copy its log away was in vain. From then on a restore
    would lose what has happened since."""
    fails: bool = (
        await session.scalar(
            text(
                "SELECT last_failed_time > coalesce(last_archived_time, '-infinity')"
                " FROM pg_stat_archiver"
            )
        )
        or False
    )
    return fails


async def backup_age_s(session: AsyncSession) -> float:
    """Of the last base backup, in seconds. Infinite if there never was one."""
    age: float | None = await session.scalar(
        text("SELECT extract(epoch FROM now() - max(finished_at))::float8 FROM base_backups")
    )
    return inf if age is None else age


async def offsite_age_s(session: AsyncSession) -> float:
    """Since the backups were last sent away from this machine, in seconds. Infinite if never."""
    age: float | None = await session.scalar(
        text("SELECT extract(epoch FROM now() - sent_at)::float8 FROM offsite_copy")
    )
    return inf if age is None else age


async def overdue(session: AsyncSession) -> dict[str, int]:
    rows = await session.execute(text("SELECT kind, how_many FROM lookup.overdue()"))
    return {row.kind: row.how_many for row in rows}
