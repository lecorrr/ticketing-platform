from uuid import UUID, uuid4

import httpx
import pytest

from tests.support.clock import Clock
from tests.support.people import PASSWORD, Organiser
from ticketing.container import Container


async def _join(worker: Container, api: httpx.AsyncClient, email: str) -> UUID:
    """A new organiser whose owner has accepted the invitation."""
    organiser_id = uuid4()
    invitation = await worker.accounts.create_organiser(
        organiser_id=organiser_id, name="Fresh", fee_bps=500, email=email, owner="Olena"
    )
    accepted = await api.post(
        "/v1/staff/invitations/accept", json={"invitation": invitation, "password": PASSWORD}
    )
    assert accepted.status_code == 204, accepted.text
    again = await api.post(
        "/v1/staff/invitations/accept", json={"invitation": invitation, "password": PASSWORD}
    )
    assert again.status_code == 401
    return organiser_id


async def _sign_in(api: httpx.AsyncClient, email: str, **more: str) -> httpx.Response:
    return await api.post("/v1/staff/sign-in", json={"email": email, "password": PASSWORD} | more)


def _bearer(tokens: httpx.Response) -> dict[str, str]:
    return {"authorization": f"Bearer {tokens.json()['access_token']}"}


async def test_signing_out_ends_the_session(worker: Container, api: httpx.AsyncClient) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    tokens = await _sign_in(api, email)
    assert (await api.post("/v1/staff/sign-out", headers=_bearer(tokens))).status_code == 204
    refresh = {"refresh_token": tokens.json()["refresh_token"]}
    assert (await api.post("/v1/staff/refresh", json=refresh)).status_code == 401


@pytest.mark.parametrize("invitation", ["", "x", "%%%.x", "AAAA.AAAA", "a" * 43 + "." + "b" * 43])
async def test_an_invitation_that_is_none(api: httpx.AsyncClient, invitation: str) -> None:
    answer = await api.post(
        "/v1/staff/invitations/accept", json={"invitation": invitation, "password": PASSWORD}
    )
    assert answer.status_code in {401, 422}


async def test_the_answer_does_not_tell_whether_an_address_has_an_account(
    worker: Container, api: httpx.AsyncClient
) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    wrong = await api.post(
        "/v1/staff/sign-in", json={"email": email, "password": "not the password at all"}
    )
    unknown = await _sign_in(api, f"{uuid4().hex}@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]


async def test_a_refresh_token_works_once_and_a_copy_ends_the_session(
    worker: Container, api: httpx.AsyncClient
) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    first = (await _sign_in(api, email)).json()["refresh_token"]
    second = (await api.post("/v1/staff/refresh", json={"refresh_token": first})).json()
    copied = await api.post("/v1/staff/refresh", json={"refresh_token": first})
    assert copied.status_code == 401
    after = await api.post("/v1/staff/refresh", json={"refresh_token": second["refresh_token"]})
    assert after.status_code == 401, "the session went on after its token was seen twice"


async def test_too_many_sign_ins_are_refused_for_a_while(api: httpx.AsyncClient) -> None:
    email = f"{uuid4().hex}@example.com"
    answers = [await _sign_in(api, email) for _ in range(11)]
    assert [answer.status_code for answer in answers] == [401] * 10 + [429]
    assert int(answers[-1].headers["retry-after"]) > 0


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


async def test_an_access_token_runs_out(organiser: Organiser, clock: Clock) -> None:
    headers = organiser.owner.headers
    assert (await organiser.api.get("/v1/staff/me", headers=headers)).status_code == 200
    clock.forward(minutes=11)
    assert (await organiser.api.get("/v1/staff/me", headers=headers)).status_code == 401
