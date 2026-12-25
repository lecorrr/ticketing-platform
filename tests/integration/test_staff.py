from uuid import uuid4

import httpx
import pytest

from tests.support.people import PASSWORD
from ticketing.container import Container


@pytest.mark.parametrize("invitation", ["", "x", "%%%.x", "AAAA.AAAA", "a" * 43 + "." + "b" * 43])
async def test_an_invitation_that_is_none(api: httpx.AsyncClient, invitation: str) -> None:
    answer = await api.post(
        "/v1/staff/invitations/accept", json={"invitation": invitation, "password": PASSWORD}
    )
    assert answer.status_code in {401, 422}


@pytest.mark.parametrize(
    ("password", "why"),
    [
        ("short", "at least 15"),
        ("passwordpassword", "too easy"),
        ("aaaaaaaaaaaaaaaaaaaa", "too easy"),
        ("x" * 129, "at most 128"),
    ],
)
async def test_weak_passwords_are_refused(
    worker: Container, api: httpx.AsyncClient, password: str, why: str
) -> None:
    invitation = await worker.accounts.create_organiser(
        organiser_id=uuid4(),
        name="Fresh",
        fee_bps=0,
        email=f"{uuid4().hex}@example.com",
        owner="Olena",
    )
    refused = await api.post(
        "/v1/staff/invitations/accept", json={"invitation": invitation, "password": password}
    )
    assert refused.status_code == 422
    assert why in refused.json()["detail"]
