"""Staff: signing in, the second factor, colleagues and the audit log."""

from typing import Annotated

from fastapi import APIRouter, status
from pydantic import Field, SecretStr

from ticketing.api.deps import Address, Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Body
from ticketing.store import limits

router = APIRouter(prefix="/v1/staff", tags=["staff"], route_class=Gated)

Password = Annotated[SecretStr, Field(max_length=256)]


class AcceptInvitation(Body):
    invitation: str = Field(max_length=300)
    password: Password


@router.post("/invitations/accept", status_code=status.HTTP_204_NO_CONTENT)
async def accept_invitation(body: AcceptInvitation, container: Wired, address: Address) -> None:
    await container.limiter.take(limits.INVITATION, address)
    await container.accounts.accept_invitation(body.invitation, body.password.get_secret_value())
