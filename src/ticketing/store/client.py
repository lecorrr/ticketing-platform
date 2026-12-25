from collections.abc import Iterator
from contextlib import contextmanager

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from redis.exceptions import TimeoutError as RedisTimeoutError

from ticketing.core.errors import UnavailableError


def open_redis(url: str) -> Redis:
    """Answers within a second or fails: everything here is on the path of a request."""
    return Redis.from_url(
        url,
        socket_timeout=1.0,
        socket_connect_timeout=1.0,
        retry=Retry(NoBackoff(), 1),
        retry_on_error=[RedisConnectionError, RedisTimeoutError],
        max_connections=100,
        decode_responses=True,
    )


@contextmanager
def redis_needed() -> Iterator[None]:
    """For what cannot be done without Redis: the answer is "try again", never "go ahead"."""
    try:
        yield
    except RedisError as error:
        raise UnavailableError("the waiting room and limits are not available") from error
