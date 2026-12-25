"""Every route has a rule and every rule holds.

The tests walk over the routes themselves. A new route is tested from its first day, and if it
takes a body or an id that this file does not know, it fails here until somebody has thought
about it.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute

from tests.integration.conftest import NewOrganiser
from tests.support.people import Organiser, Person
from tests.support.sales import Purchase, Shop
from tests.support.shows import PLAN, SEATS, put_on
from tests.support.simulators import Providers
from ticketing.api.app import ROUTERS, create_app
from ticketing.api.deps import Allowed, OrderOwner, signed_in
from ticketing.container import Container
from ticketing.core.access import FRESH_SECOND_FACTOR, ROLE_PERMISSIONS, Permission, Role

# Open to anybody, each for a reason.
OPEN = {
    # What is on, and what is free: that is the shop window.
    "GET /v1/events",
    "GET /v1/events/{event_id}",
    "GET /v1/events/{event_id}/map",
    "GET /v1/events/{event_id}/availability",
    "GET /v1/events/{event_id}/live",
    "GET /v1/payment-methods",
    # Buyers have no accounts. An order's token is given to whoever makes the order.
    "POST /v1/events/{event_id}/queue",
    "GET /v1/events/{event_id}/queue/{visitor}",
    "POST /v1/events/{event_id}/orders",
    # These carry a secret of their own: a password, a refresh token, an invitation, a signature.
    "POST /v1/staff/sign-in",
    "POST /v1/staff/refresh",
    "POST /v1/staff/invitations/accept",
    "POST /v1/callbacks/{provider}",
    # For the load balancer. They say "ok" or not and nothing else.
    "GET /health/live",
    "GET /health/ready",
}

# A body that would be accepted, for every route that takes one and names an object in its path.
BODIES: dict[str, Any] = {
    "POST /v1/organiser/events/{event_id}/blocked-places": {"places": [1], "blocked": True},
    "POST /v1/organiser/orders/{order_id}/refunds": {"places": [1]},
    "POST /v1/door/events/{event_id}/scans": {
        "scans": [
            {
                "id": "6ff6e7a5-4b7c-4b1e-9a0f-9f9d1f7f6a10",
                "code": "T1.nonsense",
                "scanned_at": "2026-12-01T18:00:00Z",
            }
        ]
    },
    "PUT /v1/staff/members/{staff_id}/role": {"role": "door"},
    "POST /v1/orders/{order_id}/payments": {"provider": "liqpay"},
}


@dataclass(frozen=True)
class Route:
    name: str
    permission: Permission | None
    needs_sign_in: bool
    needs_order_token: bool
    takes_body: bool

    @property
    def method(self) -> str:
        return self.name.split()[0]

    def path(self, **ids: str) -> str:
        """With the ids given, and a random one for every other."""
        template = self.name.split()[1]
        return re.sub(r"\{(\w+)\}", lambda found: ids.get(found[1], str(uuid4())), template)

    @property
    def parameters(self) -> set[str]:
        return set(re.findall(r"\{(\w+)\}", self.name))


def _calls(dependant: Dependant) -> Iterator[object]:
    for one in dependant.dependencies:
        yield one.call
        yield from _calls(one)


def _routes() -> list[Route]:
    found = []
    for router in ROUTERS:
        for route in router.routes:
            assert isinstance(route, APIRoute)
            calls = list(_calls(route.dependant))
            permissions = [call.permission for call in calls if isinstance(call, Allowed)]
            found += [
                Route(
                    f"{method} {route.path}",
                    permissions[0] if permissions else None,
                    signed_in in calls,
                    any(isinstance(call, OrderOwner) for call in calls),
                    bool(route.dependant.body_params),
                )
                for method in route.methods or ()
            ]
    return found


ROUTES = _routes()
FOR_STAFF = [route for route in ROUTES if route.needs_sign_in]
WITH_PERMISSION = [route for route in ROUTES if route.permission]
FOR_BUYERS = [route for route in ROUTES if route.needs_order_token]


def named(route: object) -> str | None:
    return route.name if isinstance(route, Route) else None


def test_the_walk_misses_no_route(web: Container) -> None:
    paths = create_app(lambda: web).openapi()["paths"]
    published = {f"{method.upper()} {path}" for path, item in paths.items() for method in item}
    walked = {route.name for route in ROUTES}
    assert walked - published <= {"GET /v1/events/{event_id}/live"}
    assert published <= walked


def test_every_route_has_a_rule_or_a_reason() -> None:
    ruled = {route.name for route in ROUTES if route.needs_sign_in or route.needs_order_token}
    assert {route.name for route in ROUTES} - ruled == OPEN
    assert not ruled & OPEN


def test_every_permission_opens_something() -> None:
    assert {route.permission for route in WITH_PERMISSION} == set(Permission)


async def call(person: Person | None, api: httpx.AsyncClient, route: Route, **ids: str) -> Any:
    headers = person.headers if person else {}
    body = BODIES.get(route.name)
    if route.takes_body and route.parameters:
        assert body is not None, f"say in BODIES what {route.name} takes"
    if "refunds" in route.name:
        headers["idempotency-key"] = str(uuid4())
    return await api.request(route.method, route.path(**ids), json=body, headers=headers)


@pytest.mark.parametrize("route", FOR_STAFF, ids=named)
async def test_without_signing_in_there_is_no_answer(api: httpx.AsyncClient, route: Route) -> None:
    for headers in ({}, {"authorization": "Bearer nonsense"}):
        answer = await api.request(route.method, route.path(), json={}, headers=headers)
        assert (answer.status_code, answer.json()["code"]) == (401, "unauthenticated")


@pytest.mark.parametrize("role", Role)
@pytest.mark.parametrize("route", WITH_PERMISSION, ids=named)
async def test_a_role_reaches_only_what_it_may(
    theirs: "Theirs", api: httpx.AsyncClient, route: Route, role: Role
) -> None:
    answer = await call(theirs.members[role], api, route)
    if route.permission in ROLE_PERMISSIONS[role]:
        assert answer.status_code != 403, answer.text
    else:
        assert (answer.status_code, answer.json()["code"]) == (403, "forbidden")


@pytest.mark.parametrize("route", WITH_PERMISSION, ids=named)
async def test_money_and_access_need_a_second_factor_given_just_now(
    theirs: "Theirs", api: httpx.AsyncClient, route: Route
) -> None:
    answer = await call(theirs.tired_owner, api, route)
    if route.permission in FRESH_SECOND_FACTOR:
        assert (answer.status_code, answer.json()["code"]) == (403, "second_factor_needed")
    else:
        assert answer.status_code != 403, answer.text


@dataclass
class Theirs:
    """An organiser with one of everything."""

    organiser: Organiser
    members: dict[Role, Person]
    tired_owner: Person
    purchase: Purchase
    ids: dict[str, str]


@pytest.fixture(scope="module")
async def theirs(
    new_organiser: NewOrganiser,
    api: httpx.AsyncClient,
    worker: Container,
    all_providers: Providers,
) -> Theirs:
    organiser = await new_organiser()
    members = {role: await organiser.member(role) for role in Role}
    show = await put_on(organiser)
    purchase = await Shop(api, worker, all_providers).buy(show, [1, 2], email="hers@example.com")
    refund = (await purchase.refund([2])).json()
    halls = (await organiser.owner.get("/v1/organiser/halls")).json()
    return Theirs(
        organiser,
        members,
        await organiser.member(Role.OWNER, fresh=False),
        purchase,
        {
            "event_id": str(show.id),
            "order_id": str(purchase.id),
            "refund_id": refund["id"],
            "staff_id": str(members[Role.DOOR].principal.staff_id),
            "number": (await purchase.see())["number"],
            "hall_id": halls[0]["id"],
        },
    )


@pytest.fixture(scope="module")
async def stranger(new_organiser: NewOrganiser) -> Person:
    """The owner of another organisation. May do everything, there."""
    return (await new_organiser()).owner


@pytest.mark.parametrize("route", [route for route in FOR_STAFF if route.parameters], ids=named)
async def test_what_belongs_to_somebody_else_does_not_exist(
    theirs: Theirs, stranger: Person, api: httpx.AsyncClient, route: Route
) -> None:
    unknown = route.parameters - theirs.ids.keys()
    assert not unknown, f"give the test somebody's {unknown}"
    answer = await call(stranger, api, route, **theirs.ids)
    assert (answer.status_code, answer.json()["code"]) == (404, "not_found")


@pytest.mark.parametrize(
    "route",
    [route for route in FOR_STAFF if not route.parameters and route.method == "GET"],
    ids=named,
)
async def test_lists_hold_nothing_of_somebody_else(
    theirs: Theirs, stranger: Person, api: httpx.AsyncClient, route: Route
) -> None:
    answer = await call(stranger, api, route)
    assert answer.status_code == 200, answer.text
    assert not [name for name, value in theirs.ids.items() if value in answer.text]
    assert str(theirs.organiser.id) not in answer.text


async def test_a_buyer_is_not_found_among_somebody_elses(theirs: Theirs, stranger: Person) -> None:
    search = {"email": "hers@example.com"}
    ours = await theirs.organiser.owner.post("/v1/organiser/orders/search", search)
    assert [order["id"] for order in ours.json()["items"]] == [theirs.ids["order_id"]]
    assert (await stranger.post("/v1/organiser/orders/search", search)).json()["items"] == []


async def test_nobody_puts_an_event_into_somebody_elses_hall(
    theirs: Theirs, stranger: Person
) -> None:
    body = {
        "hall_id": theirs.ids["hall_id"],
        "title": "Uninvited",
        "starts_at": "2030-01-02T19:00:00+02:00",
        "sale_opens_at": "2029-01-02T19:00:00+02:00",
        "sale_closes_at": "2030-01-02T19:00:00+02:00",
        "zones": [
            {
                "name": "All",
                "price_kop": 10000,
                "covers": [{"section": section["name"]} for section in PLAN],
            }
        ],
    }
    answer = await stranger.post("/v1/organiser/events", body)
    assert (answer.status_code, answer.json()["code"]) == (404, "not_found")


@pytest.mark.parametrize("route", FOR_BUYERS, ids=named)
async def test_an_order_opens_only_with_its_own_token(
    theirs: Theirs, api: httpx.AsyncClient, shop: Shop, route: Route
) -> None:
    another = await shop.hold(theirs.purchase.show, [SEATS[10 + FOR_BUYERS.index(route)]])
    body = BODIES.get(route.name)
    for token in (another.token, "", "nonsense"):
        answer = await api.request(
            route.method,
            route.path(**theirs.ids),
            json=body,
            headers={"x-order-token": token} if token else {},
        )
        assert (answer.status_code, answer.json()["code"]) == (404, "not_found")
