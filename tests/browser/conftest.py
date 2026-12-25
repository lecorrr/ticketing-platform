"""A real browser in front of the running demo. The events are made for the occasion."""

from collections.abc import AsyncIterator
from datetime import timedelta
from random import randrange
from typing import Any
from uuid import uuid4

import httpx
import pytest
from playwright.async_api import Browser, ConsoleMessage, Page, async_playwright

from scripts.stand import SHOP, demo_only, new_organiser
from simulators.organiser import Organiser

HALL: list[dict[str, Any]] = [
    {
        "name": "Партер",
        "rows": [
            {"label": "1", "seats": ["1-5", "6-10"]},
            {"label": "2", "seats": ["1-5", "6-10"]},
        ],
    },
    {"name": "Фан-зона", "standing": 20},
]
ZONES: list[dict[str, Any]] = [
    {"name": "Партер", "price_kop": 50000, "covers": [{"section": "Партер"}]},
    {"name": "Фан-зона", "price_kop": 20000, "covers": [{"section": "Фан-зона"}]},
]


def from_elsewhere() -> dict[str, str]:
    """The shop counts attempts by address, and a demo believes this header. Without it, running the
    tests a few times in a row would be too many attempts."""
    return {"x-forwarded-for": f"10.{randrange(256)}.{randrange(256)}.{randrange(1, 255)}"}


@pytest.fixture(scope="session")
async def api() -> AsyncIterator[httpx.AsyncClient]:
    demo_only()
    async with httpx.AsyncClient(base_url=SHOP, headers=from_elsewhere(), timeout=20) as client:
        yield client


@pytest.fixture(scope="session")
async def owner() -> AsyncIterator[Organiser]:
    demo_only()
    async with new_organiser("Сторінки") as somebody:
        yield somebody


@pytest.fixture(scope="session")
async def hall(owner: Organiser) -> str:
    return await owner.add_hall(f"Hall {uuid4().hex[:6]}", "Київ", "вул. Проби, 1", HALL)


@pytest.fixture
def title() -> str:
    # Whatever an organiser writes has to come out as text.
    return f"Вистава <b>{uuid4().hex[:8]}</b>"


@pytest.fixture
async def event(owner: Organiser, hall: str, title: str) -> str:
    return await owner.put_on(title, hall, ZONES, starts_in=timedelta(hours=2))


@pytest.fixture(scope="session")
async def browser() -> AsyncIterator[Browser]:
    async with async_playwright() as playwright:
        chromium = await playwright.chromium.launch()
        yield chromium
        await chromium.close()


@pytest.fixture
async def page(browser: Browser) -> AsyncIterator[Page]:
    """Fails the test for any error in our own pages, and for anything that the
    Content-Security-Policy had to stop."""
    context = await browser.new_context(base_url=SHOP, extra_http_headers=from_elsewhere())
    context.set_default_timeout(15_000)
    page = await context.new_page()
    problems: list[str] = []

    def note(message: ConsoleMessage) -> None:
        # A refusal by the API is an answer like others; the browser reports every one.
        expected = message.text.startswith("Failed to load resource")
        if message.type == "error" and not expected and page.url.startswith(SHOP):
            problems.append(message.text)

    page.on("console", note)
    page.on("pageerror", lambda error: problems.append(str(error)))
    yield page
    await context.close()
    assert problems == []
