import base64
from datetime import timedelta

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.support.clock import Clock
from tests.support.papers import codes_in
from tests.support.people import Organiser
from tests.support.sales import Purchase, Shop
from tests.support.shows import Show, put_on
from ticketing.core.access import Role
from ticketing.core.tickets import read_code


async def tonight(organiser: Organiser, clock: Clock) -> Show:
    return await put_on(
        organiser,
        starts_at=(clock() + timedelta(hours=3)).isoformat(),
        sale_closes_at=(clock() + timedelta(hours=3)).isoformat(),
    )


async def codes_of(shop: Shop, purchase: Purchase) -> list[str]:
    paper = await shop.api.get(f"/v1/orders/{purchase.id}/tickets.pdf", headers=purchase.headers)
    assert paper.status_code == 200, paper.text
    return codes_in(paper.content)


async def test_a_phone_can_check_codes_by_itself(
    organiser: Organiser, shop: Shop, clock: Clock
) -> None:
    show = await tonight(organiser, clock)
    door = await organiser.member(Role.DOOR)
    [code] = await codes_of(shop, await shop.buy(show, [1]))
    listed = (await door.get(f"/v1/door/events/{show.id}")).json()
    key = Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(listed["public_key"] + "="))
    read = read_code(code)
    assert read is not None
    claim, signature = read
    assert claim.event_id == show.id
    key.verify(signature, claim.to_bytes())
