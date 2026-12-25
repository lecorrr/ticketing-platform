"""Halls and events, and what the public sees of them."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest

from tests.support.people import Organiser
from tests.support.shows import PLAN


async def add_hall(organiser: Organiser, **changes: Any) -> httpx.Response:
    hall = {"name": "Hall", "city": "Одеса", "address": "вул. Чайковського, 1", "plan": PLAN}
    return await organiser.owner.post("/v1/organiser/halls", hall | changes)


async def draft(organiser: Organiser, **changes: Any) -> httpx.Response:
    now = organiser.container.clock()
    hall = (await add_hall(organiser, name=f"Hall {uuid4()}")).json()["id"]
    body = {
        "hall_id": hall,
        "title": "Щедрик",
        "starts_at": (now + timedelta(days=5)).isoformat(),
        "sale_opens_at": (now + timedelta(days=1)).isoformat(),
        "sale_closes_at": (now + timedelta(days=5)).isoformat(),
        "zones": [
            {
                "name": "Усі",
                "price_kop": 10000,
                "covers": [{"section": "Партер"}],
            },
            {"name": "Стоячі", "price_kop": 5000, "covers": [{"section": "Фан-зона"}]},
        ],
    }
    return await organiser.owner.post("/v1/organiser/events", body | changes)


async def test_a_hall_is_drawn_from_its_plan(organiser: Organiser) -> None:
    added = await add_hall(organiser)
    assert added.status_code == 201
    [hall] = (await organiser.owner.get("/v1/organiser/halls")).json()
    assert (hall["id"], hall["capacity"]) == (added.json()["id"], 80)
    again = await add_hall(organiser)
    assert (again.status_code, again.json()["code"]) == (409, "conflict")


@pytest.mark.parametrize(
    ("plan", "code"),
    [
        ([], 422),
        ([{"name": "A"}], 422),
        ([{"name": "A", "standing": 5, "rows": [{"label": "1", "seats": ["1-5"]}]}], 422),
        ([{"name": "A", "rows": [{"label": "1", "seats": ["5-1"]}]}], 422),
        ([{"name": "A", "standing": 5}, {"name": "A", "standing": 5}], 422),
        ([{"name": "A", "standing": 5, "colour": "red"}], 422),
    ],
)
async def test_a_plan_that_makes_no_sense_is_refused(
    organiser: Organiser, plan: list[Any], code: int
) -> None:
    assert (await add_hall(organiser, plan=plan)).status_code == code


@pytest.mark.parametrize(
    "changes",
    [
        {"title": ""},
        {"title": "Two\r\nBcc: somebody@example.com"},
        {"starts_at": "2030-01-01T19:00:00"},
        {"sale_opens_at": "2031-01-01T19:00:00Z"},
        {"zones": []},
        {"zones": [{"name": "A", "price_kop": 99, "covers": [{"section": "Партер"}]}]},
        {"zones": [{"name": "A", "price_kop": 10000, "covers": [{"section": "Партер"}]}]},
        {"max_places": 21},
        {"fee_bps": 0},
    ],
)
async def test_an_event_that_cannot_be_is_refused(
    organiser: Organiser, changes: dict[str, Any]
) -> None:
    assert (await draft(organiser, **changes)).status_code == 422
