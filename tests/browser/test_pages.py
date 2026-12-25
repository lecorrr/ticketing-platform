"""What a buyer does with the pages: `make pages`, with the demo running."""

import re
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from playwright.async_api import Locator, Page, Route, expect

from scripts.stand import MAILPIT, SIMULATORS, Buyer, eventually, letters_to
from simulators.organiser import Organiser
from tests.browser.conftest import ZONES
from tests.support.papers import codes_in

pytestmark = pytest.mark.browser


def seat(page: Page, place: int) -> Locator:
    return page.locator(f'[data-place="{place}"]')


async def hold(page: Page) -> None:
    await page.get_by_label("Ім'я").fill("Леся Українка")
    await page.get_by_label("Пошта").fill(f"{uuid4().hex}@example.com")
    await page.get_by_role("button", name="Забронювати").click()
    await expect(page).to_have_url(re.compile(r"/order\.html#"))


async def test_two_seats_from_the_programme_to_the_tickets(
    page: Page, event: str, title: str, tmp_path: Path
) -> None:
    await page.goto("/")
    found = page.get_by_role("link", name=title)
    while not await found.count():
        async with page.expect_response(re.compile(r"/v1/events\?")):
            await page.get_by_role("button", name="Показати ще").click()
    await found.click()
    await expect(page.get_by_role("heading", name=title)).to_be_visible()
    await seat(page, 2).click()
    await seat(page, 3).click()
    await expect(page.locator("dd.total")).to_have_text(re.compile(r"1\s050\s₴"))
    await hold(page)
    await page.get_by_role("button", name="LiqPay").click()
    await page.get_by_role("button", name="Оплатити").click()
    await expect(page.get_by_role("heading", name="Квитки ваші")).to_be_visible()
    async with page.expect_download() as download:
        await page.get_by_role("button", name="Завантажити квитки").click()
    await (await download.value).save_as(tmp_path / "tickets.pdf")
    assert len(codes_in((tmp_path / "tickets.pdf").read_bytes())) == 2


async def test_a_declined_card_can_be_followed_by_a_good_one(page: Page, event: str) -> None:
    await page.goto(f"/event.html?id={event}")
    more = page.get_by_role("button", name="Фан-зона: більше")
    await more.click()
    await more.click()
    await expect(page.get_by_text("Фан-зона, 2 місця")).to_be_visible()
    await hold(page)
    await page.get_by_role("button", name="monobank").click()
    await page.get_by_role("button", name="Картку відхилено").click()
    await expect(page.get_by_text("Картку відхилено. Гроші не списано.")).to_be_visible()
    await page.get_by_role("button", name="LiqPay").click()
    await page.get_by_role("button", name="Оплатити").click()
    await expect(page.get_by_role("heading", name="Квитки ваші")).to_be_visible()


async def test_a_seat_that_somebody_takes_leaves_the_choice(
    page: Page, event: str, api: httpx.AsyncClient
) -> None:
    async with page.expect_response(re.compile(r"/live$")):
        await page.goto(f"/event.html?id={event}")
    await seat(page, 4).click()
    await seat(page, 5).click()
    await Buyer(api, f"{uuid4().hex}@example.com").hold(event, places=[5])
    await expect(page.get_by_text("Щойно купили: Партер, ряд 1, місце 5.")).to_be_visible()
    await expect(seat(page, 5)).to_have_class(re.compile("taken"))
    await expect(page.get_by_text("19 вільних")).to_be_visible()
    await expect(page.locator("ul.chosen li")).to_have_count(1)
    await hold(page)


async def test_a_page_that_a_full_shop_sends_away_sees_the_map_change_all_the_same(
    page: Page, event: str, api: httpx.AsyncClient
) -> None:
    async def full(route: Route) -> None:
        await route.fulfill(status=503, headers={"retry-after": "2"})

    await page.route(re.compile(r"/live$"), full, times=1)
    async with page.expect_response(re.compile(r"/live$")):
        await page.goto(f"/event.html?id={event}")
    await expect(seat(page, 5)).to_be_visible()
    await Buyer(api, f"{uuid4().hex}@example.com").hold(event, places=[5])
    await expect(seat(page, 5)).to_have_class(re.compile("taken"), timeout=15_000)


async def test_the_proxy_does_not_compress_the_live_map(api: httpx.AsyncClient, event: str) -> None:
    """It would keep more than a megabyte for every page that has a map open."""
    as_a_browser = {"accept-encoding": "gzip, deflate, br, zstd"}
    async with api.stream("GET", f"/v1/events/{event}/live", headers=as_a_browser) as live:
        assert live.status_code == 200
        assert "content-encoding" not in live.headers


async def test_a_bank_that_does_not_answer(page: Page, event: str) -> None:
    await page.goto(f"/event.html?id={event}")
    await seat(page, 8).click()
    await hold(page)
    async with httpx.AsyncClient(base_url=SIMULATORS, timeout=10) as banks:
        (await banks.put("/sim/faults", json={"down": ["monobank"]})).raise_for_status()
        try:
            await page.get_by_role("button", name="monobank").click()
            await expect(page.get_by_text("Цей банк зараз не відповідає.")).to_be_visible()
        finally:
            (await banks.put("/sim/faults", json={})).raise_for_status()
    await expect(page.locator(".state .ahead")).to_have_text(re.compile(r"\d+:\d\d"))
    await page.get_by_role("button", name="LiqPay").click()
    await page.get_by_role("button", name="Оплатити").click()
    await expect(page.get_by_role("heading", name="Квитки ваші")).to_be_visible()


async def test_an_order_that_is_cancelled_gives_the_places_back(page: Page, event: str) -> None:
    await page.goto(f"/event.html?id={event}")
    await seat(page, 7).click()
    await hold(page)
    await page.get_by_role("button", name="Скасувати замовлення").click()
    await expect(page.get_by_text("Замовлення скасовано.")).to_be_visible()
    await page.get_by_role("link", name="До зали").click()
    await expect(page.get_by_text("20 вільних").first).to_be_visible()


async def test_the_line_lets_a_visitor_in(
    page: Page, owner: Organiser, hall: str, title: str, api: httpx.AsyncClient
) -> None:
    event = await owner.put_on(
        title, hall, ZONES, starts_in=timedelta(hours=2), waiting_room=True, shoppers=1
    )
    first = (await api.post(f"/v1/events/{event}/queue")).json()
    path = f"/v1/events/{event}/queue/{first['visitor']}"

    async def let_in() -> str | None:
        visitor_pass: str | None = (await api.get(path)).json()["visitor_pass"]
        return visitor_pass

    ticket = await eventually("the first visitor gets in", let_in)
    await page.goto(f"/event.html?id={event}")
    await expect(page.get_by_role("heading", name="Ви в черзі")).to_be_visible()
    await expect(page.get_by_text("Місць у продажу: 40")).to_be_visible()
    # Whoever has an order makes room for the next one.
    answer = await api.post(
        f"/v1/events/{event}/orders",
        json={"email": f"{uuid4().hex}@example.com", "name": "Перша", "places": [1]},
        headers={"idempotency-key": str(uuid4()), "x-pass": ticket},
    )
    assert answer.status_code == 201, answer.text
    await seat(page, 2).click(timeout=30_000)
    await hold(page)


async def test_the_map_without_a_mouse_and_in_english(page: Page, event: str) -> None:
    await page.goto(f"/event.html?id={event}&lang=en")
    await page.locator(".hall svg").focus()
    for key in ("ArrowRight", "ArrowDown", "Enter"):
        await page.keyboard.press(key)
    await expect(page.get_by_text("Партер, row 2, seat 2, ₴500, free")).to_be_visible()
    await expect(page.locator("ul.chosen")).to_contain_text("Партер, row 2, seat 2")
    await page.goto("/")
    await expect(page.get_by_role("heading", name="Coming up")).to_be_visible()


async def test_an_invitation_becomes_a_password(page: Page, owner: Organiser) -> None:
    email, password = f"{uuid4().hex}@example.com", "seven quiet mountains"
    await owner.call(
        "POST", "/v1/staff/members", {"email": email, "name": "Касир", "role": "manager"}
    )
    async with httpx.AsyncClient(timeout=10) as outside:

        async def look() -> str | None:
            letters = await letters_to(outside, email)
            return letters[0]["ID"] if letters else None

        name = await eventually("the invitation comes", look)
        letter = (await outside.get(f"{MAILPIT}/api/v1/message/{name}")).json()["Text"]
    link = re.search(r"/invitation\.html#\S+", letter)
    assert link, letter
    await page.goto(link.group())
    await page.get_by_label("Пароль").fill(password)
    await page.get_by_role("button", name="Зберегти пароль").click()
    await expect(page.get_by_text("Пароль збережено.")).to_be_visible()
    await owner.call("POST", "/v1/staff/sign-in", {"email": email, "password": password})


@pytest.mark.parametrize(
    "path", ["/nowhere", f"/event.html?id={uuid4()}", "/event.html", "/order.html"]
)
async def test_an_address_that_leads_nowhere(page: Page, path: str) -> None:
    await page.goto(path)
    await expect(page.get_by_text("Такої сторінки немає.")).to_be_visible()
