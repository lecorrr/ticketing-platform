"""One look at the database serves everybody who asks at the same time."""

import asyncio
from uuid import uuid4

import pytest

from ticketing.services.catalogue import FreshFor

KEY = uuid4()


class Source:
    """Something slow to look up. It answers with how often it was asked."""

    def __init__(self) -> None:
        self.asked = 0
        self.ready = asyncio.Event()
        self.broken = False

    async def look_up(self) -> int:
        self.asked += 1
        number = self.asked
        await self.ready.wait()
        if self.broken:
            raise RuntimeError(f"look-up {number} failed")
        return number


class Time:
    def __init__(self) -> None:
        self.now_s = 0.0

    def __call__(self) -> float:
        return self.now_s


async def test_a_crowd_shares_one_look_up() -> None:
    source, answers = Source(), FreshFor[int](1.0, Time())
    crowd = [asyncio.create_task(answers.get(KEY, source.look_up)) for _ in range(100)]
    await asyncio.sleep(0)
    source.ready.set()
    assert await asyncio.gather(*crowd) == [1] * 100


async def test_an_answer_is_kept_for_its_time_and_not_longer() -> None:
    source, time = Source(), Time()
    source.ready.set()
    answers = FreshFor[int](1.0, time)
    assert await answers.get(KEY, source.look_up) == 1
    time.now_s = 1.0
    assert await answers.get(KEY, source.look_up) == 1
    time.now_s = 1.01
    assert await answers.get(KEY, source.look_up) == 2
    assert await answers.get(uuid4(), source.look_up) == 3, "another event, another answer"


async def test_a_slow_look_up_is_not_joined_by_a_second_one() -> None:
    """When the database is slow, asking it more often makes it slower."""
    source, time = Source(), Time()
    answers = FreshFor[int](1.0, time)
    early = asyncio.create_task(answers.get(KEY, source.look_up))
    await asyncio.sleep(0)
    time.now_s = 5.0
    late = asyncio.create_task(answers.get(KEY, source.look_up))
    await asyncio.sleep(0)
    source.ready.set()
    assert (await early, await late) == (1, 1)


async def test_a_failure_is_told_to_those_who_waited_and_not_kept() -> None:
    source, answers = Source(), FreshFor[int](60.0, Time())
    source.ready.set()
    source.broken = True
    with pytest.raises(RuntimeError, match="look-up 1 failed"):
        await answers.get(KEY, source.look_up)
    source.broken = False
    assert await answers.get(KEY, source.look_up) == 2


async def test_the_first_visitor_leaves_and_the_others_still_get_an_answer() -> None:
    source, answers = Source(), FreshFor[int](1.0, Time())
    first = asyncio.create_task(answers.get(KEY, source.look_up))
    second = asyncio.create_task(answers.get(KEY, source.look_up))
    await asyncio.sleep(0)
    first.cancel()
    source.ready.set()
    assert await second == 1
    assert source.asked == 1


async def test_only_so_many_are_kept() -> None:
    source, answers = Source(), FreshFor[int](60.0, Time(), most=3)
    source.ready.set()
    keys = [uuid4() for _ in range(4)]
    for key in keys:
        await answers.get(key, source.look_up)
    assert len(answers) <= 3
    assert await answers.get(keys[-1], source.look_up) == 4, "the newest one is still there"
