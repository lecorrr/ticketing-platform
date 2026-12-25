import base64
import os

from pydantic import PostgresDsn, RedisDsn, SecretStr

from ticketing.config import Settings

# Tests run in several processes at once. Each has a database and a Redis of its own.
_PROCESS = int(os.environ.get("PYTEST_XDIST_WORKER", "gw0").removeprefix("gw"))
DATABASE = f"ticketing_test_{_PROCESS}"
_KEY = base64.urlsafe_b64encode(bytes(range(32))).decode().rstrip("=")


def make_settings(role: str) -> Settings:
    postgres = os.environ.get("TEST_POSTGRES", "127.0.0.1:55432")
    redis = os.environ.get("TEST_REDIS", "127.0.0.1:55379")
    return Settings(
        environment="test",
        public_url="http://test",
        database_url=PostgresDsn(f"postgresql://{role}:test@{postgres}/{DATABASE}"),
        redis_url=RedisDsn(f"redis://{redis}/{_PROCESS}"),
        secret_key=SecretStr(_KEY),
        ticket_key=SecretStr(_KEY),
        smtp_url=SecretStr("smtp://127.0.0.1:55025"),
        pool_size=20,
        # A crowd in a test is to meet the database and not the gate in front of it.
        requests_at_once=1000,
    )
