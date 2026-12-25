"""What the database refuses by itself, whatever the program gets wrong."""

import asyncpg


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
