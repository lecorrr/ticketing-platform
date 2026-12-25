"""People who look at the seat map while others buy. Each has a stream open, the way every page with
a map does (web/js/event.js), and each seat that goes has to reach all of them."""

import asyncio
import contextlib
import json
import resource
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from random import uniform
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from scripts.stand import SHOP, Buyer, StandError, rows_of

ARRIVING_A_SECOND = 200
# One seat a second is taken by us, to see how long it takes until it is gone on every screen.
OURS = 60


class Audience:
    def __init__(self, event: str, size: int) -> None:
        self.size = size
        self.sent_away = 0
        self.streams_lost = 0
        self.told_to_look_again = 0
        # From the press of the button until a page showed the seat as gone, for every page.
        self.delays_ms: list[float] = []
        self._event = event
        self._looking = 0
        self._taken_at: dict[int, float] = {}
        # Many pages get the same line, and it is read once.
        self._ours_in: dict[bytes, list[int]] = {}

    @asynccontextmanager
    async def looking(self) -> AsyncIterator[None]:
        """Everybody is there when this begins."""
        if not self.size:
            yield
            return
        _allow_open_files(self.size + 500)
        async with httpx.AsyncClient(base_url=SHOP, timeout=20) as api:
            seats = [seat for row in await rows_of(api, self._event) for seat in row]
            tasks = [asyncio.create_task(self._page(api, n)) for n in range(self.size)]
            over = asyncio.Event()
            try:
                await self._all_are_here(tasks)
                # Few of the others want to sit in the last row.
                taking = asyncio.create_task(self._take(seats[-OURS:], over))
                tasks.append(taking)
                yield
                over.set()
                await taking
                # The last one is still under way.
                await asyncio.sleep(3)
            finally:
                for task in tasks:
                    task.cancel()
                for ended in await asyncio.gather(*tasks, return_exceptions=True):
                    if isinstance(ended, Exception):
                        raise ended

    def __str__(self) -> str:
        # Seats that went and that a page was not told about.
        missed = len(self._taken_at) * self.size - len(self.delays_ms)
        return (
            f"{self.size}; sent away {self.sent_away}, broken {self.streams_lost},"
            f" had to look again {self.told_to_look_again}, were not told {missed}"
        )

    async def _all_are_here(self, pages: list[asyncio.Task[None]]) -> None:
        limit_s = 30 + self.size / ARRIVING_A_SECOND
        end = time.monotonic() + limit_s
        while self._looking < self.size:
            if time.monotonic() > end or any(page.done() for page in pages):
                raise StandError(f"{self._looking} of {self.size} pages within {limit_s:.0f} s")
            await asyncio.sleep(0.1)

    async def _page(self, api: httpx.AsyncClient, number: int) -> None:
        """Comes back when it is sent away or the stream breaks, as the page does."""
        await asyncio.sleep(number / ARRIVING_A_SECOND)
        address = f"10.{100 + (number >> 16)}.{number >> 8 & 255}.{number & 255}"
        while True:
            try:
                async with self._stream(address) as lines:
                    if lines is None:
                        self.sent_away += 1
                    else:
                        await self._follow(api, address, lines)
            except (OSError, asyncio.IncompleteReadError, httpx.HTTPError):
                self.streams_lost += 1
            await asyncio.sleep(uniform(2, 6))  # noqa: S311 - no secret

    @asynccontextmanager
    async def _stream(self, address: str) -> AsyncIterator[asyncio.StreamReader | None]:
        """None if the shop is too full. Not with httpx: this side has to be cheaper than what it
        measures. HTTP/1.0, because then the lines come as they are and not in chunks."""
        shop = urlsplit(SHOP)
        reader, writer = await asyncio.open_connection(shop.hostname, shop.port)
        try:
            writer.write(
                f"GET /v1/events/{self._event}/live HTTP/1.0\r\nhost: {shop.netloc}\r\n"
                "accept: text/event-stream\r\naccept-encoding: gzip, deflate, br, zstd\r\n"
                f"x-forwarded-for: {address}\r\n\r\n".encode()
            )
            head = (await reader.readuntil(b"\r\n\r\n")).lower()
            if b"content-encoding" in head:
                raise StandError("the live map comes compressed, which costs the proxy its memory")
            yield reader if b" 200 " in head.partition(b"\r\n")[0] else None
        finally:
            writer.close()

    async def _follow(
        self, api: httpx.AsyncClient, address: str, lines: asyncio.StreamReader
    ) -> None:
        await self._look(api, address, within_s=0.3)
        self._looking += 1
        try:
            while line := await lines.readline():
                if line.startswith(b"event: resync"):
                    self.told_to_look_again += 1
                    await self._look(api, address, within_s=2)
                elif line.startswith(b'data: {"'):
                    self._note(line, time.monotonic())
            raise asyncio.IncompleteReadError(b"", None)
        finally:
            self._looking -= 1

    def _note(self, line: bytes, now: float) -> None:
        if line not in self._ours_in:
            taken = json.loads(line.removeprefix(b"data: "))["taken"]
            self._ours_in[line] = [place for place in taken if place in self._taken_at]
        for place in self._ours_in[line]:
            self.delays_ms.append((now - self._taken_at[place]) * 1000)

    async def _look(self, api: httpx.AsyncClient, address: str, *, within_s: float) -> None:
        """At the whole map."""
        await asyncio.sleep(uniform(0, within_s))  # noqa: S311 - no secret
        await api.get(
            f"/v1/events/{self._event}/availability", headers={"x-forwarded-for": address}
        )

    async def _take(self, places: list[int], over: asyncio.Event) -> None:
        for number, place in enumerate(places):
            address = {"x-forwarded-for": f"10.99.0.{number}"}
            async with httpx.AsyncClient(base_url=SHOP, headers=address, timeout=20) as api:
                self._taken_at[place] = time.monotonic()
                try:
                    await Buyer(api, f"{uuid4().hex}@example.com").hold(self._event, places=[place])
                except httpx.HTTPStatusError:
                    # Somebody else has it, or the shop is full.
                    del self._taken_at[place]
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(over.wait(), timeout=1)
                return


def _allow_open_files(how_many: int) -> None:
    """Each page is a connection of this one process, and a terminal allows it 1,024."""
    now, most = resource.getrlimit(resource.RLIMIT_NOFILE)
    if most < how_many:
        raise StandError(
            f"{how_many} files have to be open at once, and {most} may be (ulimit -Hn)"
        )
    resource.setrlimit(resource.RLIMIT_NOFILE, (max(now, how_many), most))
