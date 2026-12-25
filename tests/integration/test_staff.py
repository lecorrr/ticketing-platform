import asyncio
from uuid import UUID, uuid4

import asyncpg
import httpx
import pytest

from tests.integration.conftest import NewOrganiser
from tests.support.clock import Clock
from tests.support.people import PASSWORD, Organiser
from ticketing.container import Container
from ticketing.core.access import Role
from ticketing.core.errors import ConflictError, NotFoundError
from ticketing.security import totp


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


async def test_an_invited_owner_signs_in_and_sets_up_a_second_factor(
    worker: Container, api: httpx.AsyncClient, clock: Clock
) -> None:
    email = f"{uuid4().hex}@example.com"
    organiser_id = await _join(worker, api, email)
    signed_in = await _sign_in(api, email.upper())
    me = await api.get("/v1/staff/me", headers=_bearer(signed_in))
    assert me.json()["organiser_id"] == str(organiser_id)
    assert me.json()["role"] == "owner"
    assert me.json()["second_factor_fresh"] is False

    link = await api.post(
        "/v1/staff/second-factor", json={"password": PASSWORD}, headers=_bearer(signed_in)
    )
    secret = _secret_from(link.json()["otpauth_url"])
    step = int(clock().timestamp()) // totp.STEP_S
    codes = await api.post(
        "/v1/staff/second-factor/confirm",
        json={"code": totp.code_at(secret, step)},
        headers=_bearer(signed_in),
    )
    assert len(codes.json()["recovery_codes"]) == 10

    without = await _sign_in(api, email)
    assert (without.status_code, without.json()["code"]) == (401, "code_needed")
    repeated = await _sign_in(api, email, code=totp.code_at(secret, step))
    assert repeated.status_code == 401, "a code that was used once worked again"
    clock.forward(seconds=totp.STEP_S)
    with_code = await _sign_in(api, email, code=totp.code_at(secret, step + 1))
    assert with_code.json()["second_factor_fresh"] is True
    recovery = codes.json()["recovery_codes"][0]
    assert (await _sign_in(api, email, code=recovery)).status_code == 200
    assert (await _sign_in(api, email, code=recovery)).status_code == 401


def _secret_from(link: str) -> bytes:
    import base64
    from urllib.parse import parse_qs, urlsplit

    key = parse_qs(urlsplit(link).query)["secret"][0]
    return base64.b32decode(key + "=" * (-len(key) % 8))


async def test_a_second_factor_is_set_up_once_and_only_by_who_knows_the_password(
    worker: Container, api: httpx.AsyncClient, clock: Clock
) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    other, headers = _bearer(await _sign_in(api, email)), _bearer(await _sign_in(api, email))

    async def post(path: str, body: dict[str, str]) -> tuple[int, str]:
        await worker.redis.flushdb()  # so many tries are too many; that has a test of its own
        answer = await api.post(f"/v1/staff/second-factor{path}", json=body, headers=headers)
        return answer.status_code, answer.json().get("detail", "")

    assert await post("/confirm", {"code": "123456"}) == (
        409,
        "there is no second factor waiting to be confirmed",
    )
    assert await post("/code", {"code": "123456"}) == (409, "set up a second factor first")
    assert await post("", {"password": "not the password"}) == (403, "wrong password")
    link = await api.post("/v1/staff/second-factor", json={"password": PASSWORD}, headers=headers)
    secret = _secret_from(link.json()["otpauth_url"])
    step = int(clock().timestamp()) // totp.STEP_S
    assert await post("/confirm", {"code": totp.code_at(secret, step + 50)}) == (
        422,
        "this code is wrong; check the phone's clock",
    )
    assert (await post("/confirm", {"code": totp.code_at(secret, step)}))[0] == 200
    assert await post("", {"password": PASSWORD}) == (409, "there is a second factor already")

    managing = await api.get("/v1/staff/members", headers=headers)
    assert managing.json()["code"] == "second_factor_needed", "this token is from before the code"
    clock.forward(seconds=totp.STEP_S)
    again = await api.post(
        "/v1/staff/second-factor/code",
        json={"code": totp.code_at(secret, step + 1)},
        headers=headers,
    )
    assert again.json()["second_factor_fresh"] is True
    assert (await api.get("/v1/staff/members", headers=_bearer(again))).status_code == 200
    # Somebody else who had signed in with the password alone is out.
    refused = await api.post(
        "/v1/staff/second-factor/code",
        json={"code": totp.code_at(secret, step + 2)},
        headers=other,
    )
    assert refused.status_code == 401


async def test_a_code_counts_for_ten_minutes_also_with_a_token_that_was_renewed_since(
    worker: Container, api: httpx.AsyncClient, clock: Clock
) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    headers = _bearer(await _sign_in(api, email))
    link = await api.post("/v1/staff/second-factor", json={"password": PASSWORD}, headers=headers)
    code = totp.code_at(
        _secret_from(link.json()["otpauth_url"]), int(clock().timestamp()) // totp.STEP_S
    )
    given = await api.post("/v1/staff/second-factor/confirm", json={"code": code}, headers=headers)
    clock.forward(seconds=totp.STEP_S)
    recovery = given.json()["recovery_codes"][0]
    tokens = await _sign_in(api, email, code=recovery)

    clock.forward(minutes=6)
    renewed = await api.post(
        "/v1/staff/refresh", json={"refresh_token": tokens.json()["refresh_token"]}
    )
    assert renewed.json()["second_factor_fresh"] is True
    assert (await api.get("/v1/staff/members", headers=_bearer(renewed))).status_code == 200
    clock.forward(minutes=5)
    me = await api.get("/v1/staff/me", headers=_bearer(renewed))
    assert (me.status_code, me.json()["second_factor_fresh"]) == (200, False)
    refused = await api.get("/v1/staff/members", headers=_bearer(renewed))
    assert (refused.status_code, refused.json()["code"]) == (403, "second_factor_needed")


async def test_signing_out_ends_the_session(worker: Container, api: httpx.AsyncClient) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    tokens = await _sign_in(api, email)
    assert (await api.post("/v1/staff/sign-out", headers=_bearer(tokens))).status_code == 204
    refresh = {"refresh_token": tokens.json()["refresh_token"]}
    assert (await api.post("/v1/staff/refresh", json=refresh)).status_code == 401


async def test_a_disabled_colleague_does_not_get_back_in(
    worker: Container, api: httpx.AsyncClient, superuser: asyncpg.Connection
) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    tokens = await _sign_in(api, email)
    await superuser.execute("UPDATE staff SET disabled_at = now() WHERE email = $1", email)
    refresh = {"refresh_token": tokens.json()["refresh_token"]}
    assert (await api.post("/v1/staff/refresh", json=refresh)).status_code == 401
    assert (await _sign_in(api, email)).status_code == 401
    with pytest.raises(NotFoundError, match="nobody has an account"):
        await worker.accounts.reset_access(email)


async def test_an_owner_without_colleagues_is_let_in_again_by_the_platform(
    worker: Container, api: httpx.AsyncClient
) -> None:
    email = f"{uuid4().hex}@example.com"
    await _join(worker, api, email)
    tokens = await _sign_in(api, email)
    invitation = await worker.accounts.reset_access(f" {email.upper()} ")
    refresh = {"refresh_token": tokens.json()["refresh_token"]}
    assert (await api.post("/v1/staff/refresh", json=refresh)).status_code == 401
    assert (await _sign_in(api, email)).status_code == 401, "the old password still works"
    accept = {"invitation": invitation, "password": PASSWORD}
    assert (await api.post("/v1/staff/invitations/accept", json=accept)).status_code == 204
    assert (await _sign_in(api, email)).status_code == 200
    with pytest.raises(NotFoundError, match="nobody has an account"):
        await worker.accounts.reset_access("nobody@example.com")


async def test_an_address_has_one_account(organiser: Organiser, worker: Container) -> None:
    person = {"email": f"{uuid4().hex}@example.com", "name": "Taras", "role": "door"}
    assert (await organiser.owner.post("/v1/staff/members", person)).status_code == 201
    again = await organiser.owner.post("/v1/staff/members", person)
    assert (again.status_code, again.json()["code"]) == (409, "conflict")
    with pytest.raises(ConflictError, match="has an account already"):
        await worker.accounts.create_organiser(
            organiser_id=uuid4(), name="X", fee_bps=0, email=person["email"], owner="Taras"
        )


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


async def test_an_owner_manages_colleagues_and_every_step_is_logged(organiser: Organiser) -> None:
    owner = organiser.owner
    invited = await owner.post(
        "/v1/staff/members",
        {"email": f"{uuid4().hex}@example.com", "name": "Taras", "role": "door"},
    )
    assert invited.status_code == 201, invited.text
    staff_id = invited.json()["id"]
    changed = await owner.call(
        "PUT", f"/v1/staff/members/{staff_id}/role", json={"role": "finance"}
    )
    assert changed.status_code == 204
    assert (await owner.call("DELETE", f"/v1/staff/members/{staff_id}")).status_code == 204
    members = {row["id"]: row for row in (await owner.get("/v1/staff/members")).json()}
    assert members[staff_id]["role"] == "finance"
    assert members[staff_id]["disabled"] is True

    page = (await owner.get("/v1/staff/audit", params={"limit": 2})).json()
    assert [line["action"] for line in page["items"]] == ["staff_disabled", "role_changed"]
    rest = (await owner.get("/v1/staff/audit", params={"cursor": page["next_cursor"]})).json()
    assert [line["action"] for line in rest["items"]] == ["staff_invited"]


async def test_nobody_changes_their_own_access(organiser: Organiser) -> None:
    own = f"/v1/staff/members/{organiser.owner.principal.staff_id}"
    refused = await organiser.owner.call("PUT", f"{own}/role", json={"role": "door"})
    assert refused.status_code == 409
    assert (await organiser.owner.call("DELETE", own)).status_code == 409


async def test_two_owners_who_disable_each_other_do_not_leave_nobody(
    new_organiser: NewOrganiser,
) -> None:
    async def both() -> list[int]:
        organiser = await new_organiser()
        first, second = organiser.owner, await organiser.member(Role.OWNER)
        answers = await asyncio.gather(
            first.call("DELETE", f"/v1/staff/members/{second.principal.staff_id}"),
            second.call("DELETE", f"/v1/staff/members/{first.principal.staff_id}"),
        )
        return sorted(answer.status_code for answer in answers)

    assert [await both() for _ in range(10)] == [[204, 401]] * 10


async def test_a_token_that_outlives_the_access_moves_no_money_and_lets_nobody_in(
    organiser: Organiser,
) -> None:
    colleague = await organiser.member(Role.OWNER)
    path = f"/v1/staff/members/{colleague.principal.staff_id}"
    assert (await organiser.owner.call("DELETE", path)).status_code == 204
    accomplice = {"email": f"{uuid4().hex}@example.com", "name": "Friend", "role": "owner"}
    refund = f"/v1/organiser/orders/{uuid4()}/refunds"
    for attempt in (
        colleague.post("/v1/staff/members", accomplice),
        colleague.post(refund, {"places": None}, headers={"idempotency-key": str(uuid4())}),
        colleague.post(f"/v1/organiser/events/{uuid4()}/cancel"),
    ):
        answer = await attempt
        assert (answer.status_code, answer.json()["code"]) == (401, "unauthenticated")


async def test_managing_staff_needs_a_fresh_second_factor(organiser: Organiser) -> None:
    stale = await organiser.member(Role.OWNER, fresh=False)
    refused = await stale.get("/v1/staff/members")
    assert (refused.status_code, refused.json()["code"]) == (403, "second_factor_needed")


async def test_an_access_token_runs_out(organiser: Organiser, clock: Clock) -> None:
    headers = organiser.owner.headers
    assert (await organiser.api.get("/v1/staff/me", headers=headers)).status_code == 200
    clock.forward(minutes=11)
    assert (await organiser.api.get("/v1/staff/me", headers=headers)).status_code == 401
