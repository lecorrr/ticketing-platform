"""Changes on seat maps, as they happen, from whichever process made them to every browser that
follows the event. It is a hint: a lost message is put right by the browser's next full look, and
whether a place is really free is decided when somebody takes it."""

import asyncio
import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from uuid import UUID

from redis.asyncio import Redis
from redis.exceptions import RedisError

from ticketing.core.errors import BusyError
from ticketing.telemetry import Metrics

log = logging.getLogger(__name__)

_CHANNEL = "live:"
_BUFFER = 200
_RECONNECT_S = 1.0


class LiveMap:
    """One subscription a process, however many browsers it serves."""

    def __init__(self, redis: Redis, metrics: Metrics, *, max_clients: int = 5000) -> None:
        self._redis = redis
        self._metrics = metrics
        self._max_clients = max_clients
        self._followers: defaultdict[str, set[asyncio.Queue[str | None]]] = defaultdict(set)
        self._count = 0
        self._ended = False

    async def announce(
        self, event_id: UUID, *, taken: Sequence[int] = (), freed: Sequence[int] = ()
    ) -> None:
        """Called after the change is committed. If Redis is down the sale goes on without it."""
        if not taken and not freed:
            return
        message = json.dumps({"taken": list(taken), "freed": list(freed)}, separators=(",", ":"))
        try:
            await self._redis.publish(f"{_CHANNEL}{event_id}", message)
        except RedisError as error:
            log.warning("a seat map change was not announced", extra={"problem": str(error)})

    def refuse_if_full(self) -> None:
        if self._count >= self._max_clients:
            raise BusyError("too many people follow seat maps right now")

    @property
    def ended(self) -> bool:
        """Streams end here. A browser connects again by itself, to another process."""
        return self._ended

    def end(self) -> None:
        self._ended = True
        self._tell_everybody_to_look_again()

    @asynccontextmanager
    async def follow(self, event_id: UUID) -> AsyncIterator[asyncio.Queue[str | None]]:
        """The changes of one event. None in the queue means some were missed and the browser
        should look at the whole map again."""
        self.refuse_if_full()
        queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=_BUFFER)
        followers = self._followers[str(event_id)]
        followers.add(queue)
        self._count += 1
        self._metrics.live_clients.inc()
        try:
            yield queue
        finally:
            followers.discard(queue)
            if not followers:
                self._followers.pop(str(event_id), None)
            self._count -= 1
            self._metrics.live_clients.dec()

    async def run(self) -> None:
        """Pass on what the other processes announce, for as long as this process lives."""
        while True:
            try:
                await self._listen()
            except RedisError as error:
                log.warning("live maps lost Redis, connecting again", extra={"problem": str(error)})
                self._tell_everybody_to_look_again()
                await asyncio.sleep(_RECONNECT_S)

    async def _listen(self) -> None:
        async with self._redis.pubsub(ignore_subscribe_messages=True) as subscription:
            await subscription.psubscribe(f"{_CHANNEL}*")
            while True:
                message = await subscription.get_message(timeout=30)
                if message is not None:
                    self._pass_on(message["channel"].removeprefix(_CHANNEL), message["data"])

    def _pass_on(self, event: str, change: str) -> None:
        for queue in self._followers.get(event, ()):
            _put(queue, change)

    def _tell_everybody_to_look_again(self) -> None:
        for followers in self._followers.values():
            for queue in followers:
                _put(queue, None)


def _put(queue: asyncio.Queue[str | None], change: str | None) -> None:
    """A browser that cannot keep up loses the details and is told to look again. Its queue never
    grows and nobody waits for it."""
    try:
        queue.put_nowait(change)
    except asyncio.QueueFull:
        with contextlib.suppress(asyncio.QueueEmpty):
            while True:
                queue.get_nowait()
        queue.put_nowait(None)
