"""SQL for who may see and change which rows. Applied migrations use this, so its output must stay
the same; a different rule is a new migration with SQL of its own."""

from collections.abc import Iterable, Mapping

API = "ticketing_api"
WORKER = "ticketing_worker"
# Owns the functions in the schema "lookup", which are the only way to see across organisers. It
# cannot log in, and it can read the columns those functions need and nothing else.
LOOKUP = "ticketing_lookup"


def protect(table: str, *, column: str = "organiser_id") -> str:
    """The sub-select makes PostgreSQL read the setting once per query and not once per row.
    FORCE makes the rule hold for the table's owner too."""
    return f"""
        ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
        ALTER TABLE {table} FORCE ROW LEVEL SECURITY;
        CREATE POLICY {table}_of_current_organiser ON {table} TO {API}, {WORKER}
            USING ({column} = (SELECT current_organiser()))
            WITH CHECK ({column} = (SELECT current_organiser()));
    """


def grant(*, api: Mapping[str, str], worker: Mapping[str, str]) -> str:
    return "\n".join(
        f"GRANT {rights} ON {table} TO {role};"
        for role, tables in ((API, api), (WORKER, worker))
        for table, rights in tables.items()
    )


def as_lookup(sql: str) -> str:
    """The owner has none of the lookup role's rights until it switches to it."""
    return f"SET LOCAL ROLE {LOOKUP};\n{sql}\nRESET ROLE;"


def look_across(
    functions: str,
    *,
    reads: Mapping[str, str],
    api: Iterable[str] = (),
    worker: Iterable[str] = (),
) -> str:
    """Create `functions` as the lookup role and let the named roles call them.

    `reads` maps a table to the columns the functions use. Everything else stays out of reach of
    a mistake in them.
    """
    lines = []
    for table, columns in reads.items():
        lines.append(f"GRANT SELECT ({columns}) ON {table} TO {LOOKUP};")
        lines.append(
            f"CREATE POLICY {table}_lookup ON {table} FOR SELECT TO {LOOKUP} USING (true);"
        )
    script = [functions]
    for role, signatures in ((API, api), (WORKER, worker)):
        for signature in signatures:
            # Anybody may call a new function unless told otherwise.
            script.append(f"REVOKE ALL ON FUNCTION lookup.{signature} FROM PUBLIC;")
            script.append(f"GRANT EXECUTE ON FUNCTION lookup.{signature} TO {role};")
    return "\n".join([*lines, as_lookup("\n".join(script))])
