"""Staff: signing in, the second factor, colleagues and the audit log."""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field, SecretStr

from ticketing.api.deps import Address, Allowed, SignedInStaff, Wired
from ticketing.api.gate import Gated
from ticketing.api.schemas import Answer, Body, Email, Name, read_cursor, write_cursor
from ticketing.core.access import ROLE_PERMISSIONS, Permission, Principal, Role
from ticketing.core.errors import InvalidRequestError
from ticketing.services.sessions import SignedIn
from ticketing.store import limits

router = APIRouter(prefix="/v1/staff", tags=["staff"], route_class=Gated)

Password = Annotated[SecretStr, Field(max_length=256)]
Code = Annotated[str, Field(min_length=6, max_length=20)]
StaffManager = Annotated[Principal, Depends(Allowed(Permission.STAFF_MANAGE))]
AuditReader = Annotated[Principal, Depends(Allowed(Permission.AUDIT_READ))]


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


class Invite(Body):
    email: Email
    name: Name
    role: Role


class RoleOnly(Body):
    role: Role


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


class StaffAnswer(Answer):
    id: UUID
    email: str
    name: str
    role: Role
    invited: bool
    second_factor: bool
    disabled: bool


class AuditLine(Answer):
    id: int
    at: datetime
    staff_id: UUID | None
    action: str
    object_id: str | None
    details: dict[str, Any]


class AuditPage(Answer):
    items: list[AuditLine]
    next_cursor: str | None


class Created(Answer):
    id: UUID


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


@router.get("/members")
async def members(principal: StaffManager, container: Wired) -> list[StaffAnswer]:
    return [
        StaffAnswer(
            id=staff.id,
            email=staff.email,
            name=staff.name,
            role=Role(staff.role),
            invited=staff.password_hash is None,
            second_factor=staff.totp_confirmed_at is not None,
            disabled=staff.disabled_at is not None,
        )
        for staff in await container.accounts.everybody(principal)
    ]


@router.post("/members", status_code=status.HTTP_201_CREATED)
async def invite(body: Invite, principal: StaffManager, container: Wired) -> Created:
    staff_id = await container.accounts.invite(
        principal, email=body.email, name=body.name, role=body.role
    )
    return Created(id=staff_id)


@router.post("/members/{staff_id}/invitation", status_code=status.HTTP_204_NO_CONTENT)
async def invite_again(staff_id: UUID, principal: StaffManager, container: Wired) -> None:
    await container.accounts.invite_again(principal, staff_id)


@router.put("/members/{staff_id}/role", status_code=status.HTTP_204_NO_CONTENT)
async def change_role(
    staff_id: UUID, body: RoleOnly, principal: StaffManager, container: Wired
) -> None:
    await container.accounts.change_role(principal, staff_id, body.role)


@router.delete("/members/{staff_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disable(staff_id: UUID, principal: StaffManager, container: Wired) -> None:
    await container.accounts.disable(principal, staff_id)


@router.get("/audit")
async def audit(
    principal: AuditReader,
    container: Wired,
    cursor: Annotated[str | None, Query(max_length=200)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> AuditPage:
    before = read_cursor(cursor)
    if before is not None and not before[1].isdigit():
        raise InvalidRequestError("this cursor did not come from here")
    entries = await container.accounts.audit(
        principal, before=(before[0], int(before[1])) if before else None, how_many=limit
    )
    last = entries[-1] if len(entries) == limit else None
    return AuditPage(
        items=[AuditLine.model_validate(entry) for entry in entries],
        next_cursor=write_cursor(last.at, last.id) if last else None,
    )
