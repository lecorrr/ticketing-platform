"""Staff: signing in, the second factor, colleagues and the audit log."""

from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, status
from pydantic import Field, SecretStr

from ticketing.api.deps import Address, SignedInStaff, Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer, Body, Email
from ticketing.core.access import ROLE_PERMISSIONS, Permission, Role
from ticketing.services.sessions import SignedIn
from ticketing.store import limits

router = APIRouter(prefix="/v1/staff", tags=["staff"], route_class=Gated)

Password = Annotated[SecretStr, Field(max_length=256)]
Code = Annotated[str, Field(min_length=6, max_length=20)]


class SignIn(Body):
    email: Email
    password: Password
    code: Code | None = None


class RefreshRequest(Body):
    refresh_token: str = Field(max_length=200)


class AcceptInvitation(Body):
    invitation: str = Field(max_length=300)
    password: Password


class CodeOnly(Body):
    code: Code


class PasswordOnly(Body):
    password: Password


class Tokens(Answer):
    access_token: str
    refresh_token: str
    expires_in_s: int
    role: Role
    # Whether refunds and the like can be done right now, without another code.
    second_factor_fresh: bool


class Me(Answer):
    staff_id: UUID
    organiser_id: UUID
    role: Role
    permissions: list[Permission]
    second_factor_fresh: bool


class SetupLink(Answer):
    otpauth_url: str


class RecoveryCodes(Answer):
    recovery_codes: list[str]


def _tokens(done: SignedIn, now: datetime) -> Tokens:
    return Tokens(
        access_token=done.access_token,
        refresh_token=done.refresh_token,
        expires_in_s=done.expires_in_s,
        role=done.principal.role,
        second_factor_fresh=done.principal.second_factor_fresh(now),
    )


@router.post("/sign-in")
async def sign_in(body: SignIn, container: Wired, address: Address) -> Tokens:
    await container.limiter.take(limits.SIGN_IN_FROM_ADDRESS, address)
    # With the address in the key, a stranger who keeps failing cannot lock the owner out.
    await container.limiter.take(limits.SIGN_IN_TO_ACCOUNT, f"{body.email}/{address}")
    done = await container.sessions.sign_in(body.email, body.password.get_secret_value(), body.code)
    return _tokens(done, container.clock())


@router.post("/refresh")
async def refresh(body: RefreshRequest, container: Wired, address: Address) -> Tokens:
    await container.limiter.take(limits.SIGN_IN_FROM_ADDRESS, address)
    return _tokens(await container.sessions.refresh(body.refresh_token), container.clock())


@router.post("/sign-out", status_code=status.HTTP_204_NO_CONTENT)
async def sign_out(principal: SignedInStaff, container: Wired) -> None:
    await container.sessions.sign_out(principal)


@router.post("/invitations/accept", status_code=status.HTTP_204_NO_CONTENT)
async def accept_invitation(body: AcceptInvitation, container: Wired, address: Address) -> None:
    await container.limiter.take(limits.INVITATION, address)
    await container.accounts.accept_invitation(body.invitation, body.password.get_secret_value())


@router.get("/me")
async def me(principal: SignedInStaff, container: Wired) -> Me:
    return Me(
        staff_id=principal.staff_id,
        organiser_id=principal.organiser_id,
        role=principal.role,
        permissions=sorted(ROLE_PERMISSIONS[principal.role]),
        second_factor_fresh=principal.second_factor_fresh(container.clock()),
    )


@router.post("/second-factor")
async def begin_second_factor(
    body: PasswordOnly, principal: SignedInStaff, container: Wired
) -> SetupLink:
    await container.limiter.take(limits.SECOND_FACTOR, str(principal.staff_id))
    link = await container.sessions.begin_second_factor(principal, body.password.get_secret_value())
    return SetupLink(otpauth_url=link)


@router.post("/second-factor/confirm")
async def confirm_second_factor(
    body: CodeOnly, principal: SignedInStaff, container: Wired
) -> RecoveryCodes:
    await container.limiter.take(limits.SECOND_FACTOR, str(principal.staff_id))
    codes = await container.sessions.confirm_second_factor(principal, body.code)
    return RecoveryCodes(recovery_codes=codes)


@router.post("/second-factor/code")
async def give_code(body: CodeOnly, principal: SignedInStaff, container: Wired) -> Tokens:
    await container.limiter.take(limits.SECOND_FACTOR, str(principal.staff_id))
    return _tokens(await container.sessions.give_code(principal, body.code), container.clock())
