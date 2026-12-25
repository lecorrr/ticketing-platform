"""The line in front of a sale.

For every event: the number each visitor got, who of them is waiting right now, when each was last
heard of, and who is inside and until when. A script does each step as a whole inside Redis, so
two visitors never get the same free slot however many web processes ask at once.

Nobody runs through the line in the background. A visitor who asks "is it my turn?" is let in if
it is, and in passing the script steps past those who have not asked for a while. They keep their
number: somebody whose phone went to sleep comes back to the same place in the line, and has not
held up anybody behind them.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from uuid import UUID

from redis.asyncio import Redis

from ticketing.store.client import redis_needed

ABSENT_AFTER = timedelta(seconds=75)
_KEEP = timedelta(days=2)

_JOIN = """
local numbers, line, seen, counter = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
local visitor, now, drawn, keep_s = ARGV[1], ARGV[2], ARGV[3], ARGV[4]
local number = drawn
if number == '' then number = 1 + redis.call('INCR', counter) end
redis.call('HSET', numbers, visitor, number)
redis.call('ZADD', line, number, visitor)
redis.call('ZADD', seen, now, visitor)
for _, key in ipairs(KEYS) do redis.call('EXPIRE', key, keep_s) end
"""

_ASK = """
local numbers, line, seen, inside = KEYS[1], KEYS[2], KEYS[3], KEYS[4]
local visitor, now = ARGV[1], tonumber(ARGV[2])
local slots, shopping_ms, absent_ms = tonumber(ARGV[3]), tonumber(ARGV[4]), tonumber(ARGV[5])
local open, keep_s = ARGV[6] == '1', ARGV[7]

local leaves_at = tonumber(redis.call('ZSCORE', inside, visitor) or 0)
if leaves_at > now then return {'inside', leaves_at} end
local number = redis.call('HGET', numbers, visitor)
if not number then return {'unknown', 0} end
redis.call('ZADD', line, number, visitor)
redis.call('ZADD', seen, now, visitor)
if not open then return {'early', redis.call('HLEN', numbers)} end

redis.call('ZREMRANGEBYSCORE', inside, '-inf', now)
local absent = redis.call('ZRANGEBYSCORE', seen, '-inf', now - absent_ms, 'LIMIT', 0, 200)
for _, gone in ipairs(absent) do
    redis.call('ZREM', line, gone)
    redis.call('ZREM', seen, gone)
end
local ahead = redis.call('ZRANK', line, visitor)
if ahead >= slots - redis.call('ZCARD', inside) then return {'waiting', ahead} end
redis.call('HDEL', numbers, visitor)
redis.call('ZREM', line, visitor)
redis.call('ZREM', seen, visitor)
redis.call('ZADD', inside, now + shopping_ms, visitor)
redis.call('EXPIRE', inside, keep_s)
return {'inside', now + shopping_ms}
"""


class Turn(StrEnum):
    EARLY = "early"  # the sale has not opened yet
    WAITING = "waiting"
    INSIDE = "inside"
    UNKNOWN = "unknown"  # never joined, or was inside and has run out of time


@dataclass(frozen=True, slots=True)
class Standing:
    turn: Turn
    # How many are ahead when waiting, how many are here in all when early.
    count: int = 0
    # When the visitor has to be done, once inside.
    until: datetime | None = None


class WaitingRoom:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis
        self._join = redis.register_script(_JOIN)
        self._ask = redis.register_script(_ASK)

    async def join(
        self, event_id: UUID, visitor: UUID, *, now: datetime, drawn: float | None
    ) -> None:
        """Get in line. `drawn` is a random number below 1 for those who come before the sale
        opens: their order is drawn and does not depend on who was first by a millisecond. Those
        who come later stand behind them in the order they came."""
        with redis_needed():
            await self._join(
                keys=_keys(event_id, "numbers", "line", "seen", "counter"),
                args=[
                    str(visitor),
                    _ms(now),
                    "" if drawn is None else repr(drawn),
                    int(_KEEP.total_seconds()),
                ],
            )

    async def ask(
        self,
        event_id: UUID,
        visitor: UUID,
        *,
        now: datetime,
        shoppers: int,
        shopping: timedelta,
        is_open: bool,
    ) -> Standing:
        with redis_needed():
            turn, number = await self._ask(
                keys=_keys(event_id, "numbers", "line", "seen", "inside"),
                args=[
                    str(visitor),
                    _ms(now),
                    shoppers,
                    int(shopping.total_seconds() * 1000),
                    int(ABSENT_AFTER.total_seconds() * 1000),
                    "1" if is_open else "0",
                    int(_KEEP.total_seconds()),
                ],
            )
        if turn == Turn.INSIDE:
            return Standing(
                Turn.INSIDE, until=datetime.fromtimestamp(int(number) / 1000, tz=now.tzinfo)
            )
        return Standing(Turn(turn), count=int(number))

    async def leave(self, event_id: UUID, visitor: UUID) -> None:
        """Give the slot to the next in line. Not worth failing over: it would run out anyway."""
        with redis_needed():
            await self._redis.zrem(_keys(event_id, "inside")[0], str(visitor))


def _keys(event_id: UUID, *names: str) -> list[str]:
    # The braces keep an event's keys on one node of a Redis cluster, which a script needs.
    return [f"room:{{{event_id}}}:{name}" for name in names]


def _ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)
