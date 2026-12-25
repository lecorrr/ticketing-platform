"""What the database refuses by itself, whatever the program gets wrong."""

import asyncio
from typing import Any

import asyncpg
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection

from tests.integration.conftest import SERVICES
from tests.support.settings import DATABASE
from ticketing.db.engine import open_engine
from ticketing.db.migrations import config_for, upgrade
from ticketing.db.models import Base

NEVER = [
    ("ticketing_api", "SELECT", "provider_events"),
    ("ticketing_api", "SELECT", "outbox"),
    ("ticketing_api", "INSERT", "tickets"),
    ("ticketing_api", "INSERT", "ledger_entries"),
    ("ticketing_api", "INSERT", "ledger_transactions"),
    *(
        (role, right, table)
        for role in ("ticketing_api", "ticketing_worker")
        for right in ("UPDATE", "DELETE", "TRUNCATE")
        for table in (
            "ledger_entries",
            "ledger_transactions",
            "audit_log",
            "scans",
        )
    ),
]


@pytest.mark.parametrize(("role", "right", "table"), NEVER)
async def test_nobody_has_rights_that_nobody_needs(
    superuser: asyncpg.Connection, migrated: str, role: str, right: str, table: str
) -> None:
    assert not await superuser.fetchval(
        "SELECT has_table_privilege($1, $2, $3)", role, table, right
    )


async def test_the_program_does_not_run_as_somebody_powerful(
    superuser: asyncpg.Connection,
) -> None:
    roles = await superuser.fetch(
        """
        SELECT rolname, rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb AS powerful,
               has_schema_privilege(rolname, 'public', 'CREATE') AS creates,
               EXISTS (SELECT FROM pg_class c WHERE c.relowner = r.oid) AS owns
        FROM pg_roles r WHERE rolname IN ('ticketing_api', 'ticketing_worker')
        """
    )
    assert len(roles) == 2
    assert not any(row["powerful"] or row["creates"] or row["owns"] for row in roles)


async def test_migrations_and_models_agree_and_lead_there_and_back(
    superuser: asyncpg.Connection,
) -> None:
    database = f"{DATABASE}_schema"
    await superuser.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
    await superuser.execute(f"CREATE DATABASE {database} OWNER ticketing_owner")
    owner = f"postgresql://ticketing_owner:test@{SERVICES['PostgreSQL']}/{database}"
    await asyncio.to_thread(upgrade, owner)
    assert await _differences(owner) == []
    await asyncio.to_thread(command.downgrade, config_for(owner), "base")
    left = await asyncpg.connect(f"postgresql://postgres:test@{SERVICES['PostgreSQL']}/{database}")
    tables = await left.fetch(
        """
        SELECT relname FROM pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p', 'v')
        """
    )
    await left.close()
    assert {row["relname"] for row in tables} == {"alembic_version"}
    await asyncio.to_thread(upgrade, owner)


async def _differences(owner: str) -> list[Any]:
    def compare(connection: Connection) -> list[Any]:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                # Partitions are made by a job and not by the models.
                "include_name": lambda name, kind, _: (
                    kind != "table"
                    or not str(name).startswith(("outbox_", "audit_log_", "alembic"))
                ),
            },
        )
        return list(compare_metadata(context, Base.metadata))

    engine = open_engine(owner)
    async with engine.connect() as connection:
        found = await connection.run_sync(compare)
    await engine.dispose()
    return found
