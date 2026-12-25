"""Schema changes, in order. `upgrade` is what the deploy runs before the new version starts."""

from pathlib import Path

from alembic import command, op
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.runtime.migration import MigrationContext, MigrationStep
from alembic.script import ScriptDirectory
from alembic.util import CommandError

# A migration that cannot get its lock gives up instead of queueing every request behind it.
LOCK_TIMEOUT = "5s"


def config_for(owner_url: str) -> Config:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent))
    config.attributes["owner_url"] = owner_url
    return config


def upgrade(owner_url: str, revision: str = "head") -> str | None:
    """Returns the revision of a database that is ahead of this version, and changes nothing there.

    That is so after a deploy was taken back. Every migration leaves the version before it
    working, so the schema can stay as it is."""
    config = config_for(owner_url)
    for there in _revisions(config):
        try:
            ScriptDirectory.from_config(config).get_revision(there)
        except CommandError:
            return there
    command.upgrade(config, revision)
    return None


def _revisions(config: Config) -> list[str]:
    """Where the database is: nowhere if it is empty."""
    found: list[str] = []

    def look(there: tuple[str, ...], _: MigrationContext) -> list[MigrationStep]:
        found.extend(there)
        return []

    scripts = ScriptDirectory.from_config(config)
    with EnvironmentContext(config, scripts, fn=look, dont_mutate=True):
        scripts.run_env()
    return found


def run_script(sql: str) -> None:
    """Run several statements at once. SQLAlchemy prepares each statement, and PostgreSQL prepares
    only one at a time, so a script goes to the driver directly."""
    # SQLAlchemy opens the transaction with the first statement of its own. Without one, the
    # script would run outside it and could be applied in part.
    op.execute(f"SET LOCAL lock_timeout = '{LOCK_TIMEOUT}'")
    connection = op.get_bind().connection.dbapi_connection
    if connection is None:
        raise RuntimeError("migrations run on a live connection")
    connection.run_async(lambda driver: driver.execute(sql))
