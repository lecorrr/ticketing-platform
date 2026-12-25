"""Events to sell tickets for."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx

from tests.support.people import Organiser

PLAN: list[dict[str, Any]] = [
    {
        "name": "Партер",
        "rows": [
            {"label": "1", "seats": ["1-5", "6-10"]},
            {"label": "2", "seats": ["1-10"]},
            {"label": "3", "seats": ["1-10"]},
        ],
    },
    {"name": "Фан-зона", "standing": 50},
]
SEATS = [*range(1, 6), *range(7, 12), *range(13, 23), *range(24, 34)]


@dataclass(frozen=True)
class Show:
    organiser: Organiser
    id: UUID
    seated: UUID
    standing: UUID


async def put_on(organiser: Organiser, **changes: Any) -> Show:
    """A published event with thirty seats at 500 hryvnias and fifty standing places at 200."""
    owner, now = organiser.owner, organiser.container.clock()
    hall = await owner.post(
        "/v1/organiser/halls",
        {
            "name": f"Hall {uuid4().hex[:8]}",
            "city": "Львів",
            "address": "пл. Ринок, 1",
            "plan": PLAN,
        },
    )
    assert hall.status_code == 201, hall.text
    body = {
        "hall_id": hall.json()["id"],
        "title": "Океан Ельзи",
        "starts_at": (now + timedelta(days=30)).isoformat(),
        "sale_opens_at": (now - timedelta(minutes=1)).isoformat(),
        "sale_closes_at": (now + timedelta(days=30)).isoformat(),
        "zones": [
            {"name": "Сидячі", "price_kop": 50000, "covers": [{"section": "Партер"}]},
            {"name": "Стоячі", "price_kop": 20000, "covers": [{"section": "Фан-зона"}]},
        ],
    } | changes
    event = await owner.post("/v1/organiser/events", body)
    assert event.status_code == 201, event.text
    event_id = event.json()["id"]
    published = await owner.post(f"/v1/organiser/events/{event_id}/publish")
    assert published.status_code == 204, published.text
    zones = (await owner.get(f"/v1/organiser/events/{event_id}")).json()["zones"]
    return Show(organiser, UUID(event_id), UUID(zones[0]["id"]), UUID(zones[1]["id"]))


async def order(
    api: httpx.AsyncClient,
    show: Show,
    *,
    places: list[int] | None = None,
    zone: UUID | None = None,
    quantity: int = 0,
    email: str | None = None,
    key: UUID | None = None,
    visitor_pass: str | None = None,
) -> httpx.Response:
    body: dict[str, Any] = {"email": email or f"{uuid4().hex}@example.com", "name": "Леся Українка"}
    body |= {"places": places} if places else {"zone_id": str(zone), "quantity": quantity}
    headers = {"idempotency-key": str(key or uuid4())}
    if visitor_pass:
        headers["x-pass"] = visitor_pass
    return await api.post(f"/v1/events/{show.id}/orders", json=body, headers=headers)


async def see(api: httpx.AsyncClient, made: httpx.Response) -> dict[str, Any]:
    """The order as its buyer sees it."""
    answer = await api.get(
        f"/v1/orders/{made.json()['id']}", headers={"x-order-token": made.json()["token"]}
    )
    assert answer.status_code == 200, answer.text
    found: dict[str, Any] = answer.json()
    return found


def taken_places(availability: dict[str, Any]) -> set[int]:
    import base64

    bits = base64.b64decode(availability["taken"])
    return {
        byte * 8 + bit for byte, value in enumerate(bits) for bit in range(8) if value >> bit & 1
    }
