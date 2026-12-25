import math
from dataclasses import dataclass

from redis.asyncio import Redis

from ticketing.core.errors import TooManyRequestsError
from ticketing.store.client import redis_needed

# Generic cell rate algorithm: one timestamp a key says when the bucket will be empty again. All
# of it happens inside Redis, so two processes cannot both take the last token.
_TAKE = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local interval, burst = tonumber(ARGV[1]), tonumber(ARGV[2])
local empty_at = math.max(tonumber(redis.call('GET', KEYS[1]) or now), now)
local wait = empty_at + interval - burst * interval - now
if wait > 0 then return math.ceil(wait) end
redis.call('SET', KEYS[1], empty_at + interval, 'PX', math.ceil(empty_at + interval - now))
return 0
"""


@dataclass(frozen=True, slots=True)
class Limit:
    """`times` at once, after which one more becomes available every `per_s / times` seconds."""

    name: str
    times: int
    per_s: int


SIGN_IN_FROM_ADDRESS = Limit("sign-in:address", 30, 900)
SIGN_IN_TO_ACCOUNT = Limit("sign-in:account", 10, 900)
SECOND_FACTOR = Limit("second-factor", 5, 300)
INVITATION = Limit("invitation", 10, 900)
JOIN_QUEUE = Limit("queue:join", 30, 60)
MAKE_ORDER = Limit("order:make", 20, 60)
START_PAYMENT = Limit("payment:start", 10, 60)
RETURNED = Limit("payment:returned", 6, 60)
DOWNLOAD_TICKETS = Limit("tickets:download", 20, 60)


class Limiter:
    def __init__(self, redis: Redis) -> None:
        self._take = redis.register_script(_TAKE)

    async def take(self, limit: Limit, who: str) -> None:
        """Count one attempt, or refuse it and say when the next one is possible."""
        with redis_needed():
            wait_ms = await self._take(
                keys=[f"limit:{limit.name}:{who}"],
                args=[limit.per_s * 1000 // limit.times, limit.times],
            )
        if wait_ms:
            raise TooManyRequestsError(
                "too many attempts; wait a little", retry_after_s=math.ceil(int(wait_ms) / 1000)
            )
