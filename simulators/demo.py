"""Something to look at on a laptop: one organiser, three halls and four events. Run again, it finds
them and changes nothing."""

import asyncio
import os
import sys
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from simulators.organiser import Organiser
from ticketing import config
from ticketing.container import Container
from ticketing.core.errors import ConflictError

EMAIL = "owner@example.com"
KYIV = ZoneInfo("Europe/Kyiv")


def rows(first: int, last: int, *blocks: str) -> list[dict[str, Any]]:
    return [{"label": str(number), "seats": list(blocks)} for number in range(first, last + 1)]


PHILHARMONIC: list[dict[str, Any]] = [
    {"name": "Партер", "rows": rows(1, 12, "1-10", "11-20")},
    {"name": "Балкон", "rows": rows(1, 4, "1-8", "9-16", "17-24")},
]
ROOFTOP: list[dict[str, Any]] = [
    {"name": "Фан-зона", "standing": 300},
    {"name": "Тераса", "rows": rows(1, 5, "1-12")},
]
ARENA: list[dict[str, Any]] = [
    {"name": "Партер", "rows": rows(1, 20, "1-15", "16-30")},
    {"name": "Сектор A", "rows": rows(1, 20, "1-15", "16-30")},
    {"name": "Сектор B", "rows": rows(1, 20, "1-15", "16-30")},
]


def until(days: int, hour: int = 19) -> timedelta:
    """From now to that hour in Kyiv, so many days from today."""
    now = datetime.now(tz=KYIV)
    then = (now + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return then - now


def zone(name: str, price_uah: int, section: str, *only: int) -> dict[str, Any]:
    covers: dict[str, Any] = {"section": section}
    if only:
        covers["rows"] = [str(number) for number in range(only[0], only[1] + 1)]
    return {"name": name, "price_kop": price_uah * 100, "covers": [covers]}


async def main() -> None:
    container = Container(config.load(config.Settings))
    try:
        invitation = await container.accounts.create_organiser(
            organiser_id=uuid4(), name="Концерти України", fee_bps=500, email=EMAIL, owner="Olena"
        )
    except ConflictError:
        print("The demo data is there already.")
        return
    finally:
        await container.close()
    async with httpx.AsyncClient(base_url=os.environ["DEMO_API"], timeout=30) as api:
        owner = await Organiser.enrol(
            api, invitation=invitation, email=EMAIL, password=os.environ["DEMO_PASSWORD"]
        )
        await _put_on(owner)
    print("Four events are on sale.")
    print(f"The organiser's owner is {EMAIL} with DEMO_PASSWORD from .env.")
    print(f"The secret of the second factor, for an authenticator app: {owner.secret}")


async def _put_on(owner: Organiser) -> None:
    city = "Київ"
    philharmonic = await owner.add_hall("Філармонія", city, "Володимирський узвіз, 2", PHILHARMONIC)
    rooftop = await owner.add_hall("Дах", "Львів", "вул. Городоцька, 36", ROOFTOP)
    arena = await owner.add_hall("Арена", "Дніпро", "вул. Набережна, 1", ARENA)
    await owner.put_on(
        "Щедрик: великий різдвяний концерт",
        philharmonic,
        [
            zone("Перші ряди", 1200, "Партер", 1, 4),
            zone("Партер", 800, "Партер", 5, 12),
            zone("Балкон", 450, "Балкон"),
        ],
        starts_in=until(9),
        description="Камерний хор і струнний квартет. Дві години з антрактом.",
    )
    await owner.put_on(
        "Акустика на даху",
        rooftop,
        [zone("Фан-зона", 350, "Фан-зона"), zone("Тераса", 700, "Тераса")],
        starts_in=until(16),
        description="Чотири гурти, один захід сонця. Двері відчиняються о 18:00.",
    )
    await owner.put_on(
        "Фінал кубка: Дніпро проти Львова",
        arena,
        [
            zone("Партер", 900, "Партер"),
            zone("Сектор A", 500, "Сектор A"),
            zone("Сектор B", 500, "Сектор B"),
        ],
        starts_in=until(23, hour=20),
        waiting_room=True,
        shoppers=50,
        max_places=4,
        description="Продаж іде через чергу: купують п'ятдесят людей одночасно.",
    )
    await owner.put_on(
        "Лісова пісня",
        philharmonic,
        [zone("Партер", 650, "Партер"), zone("Балкон", 400, "Балкон")],
        starts_in=until(40),
        opens_in=until(1, hour=10),
        description="Прем'єра. Продаж відкривається завтра.",
    )


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
