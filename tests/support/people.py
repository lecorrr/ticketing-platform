"""Organisers and signed-in staff for the tests."""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx

from ticketing.container import Container
from ticketing.core.access import Principal, Role

PASSWORD = "seven yellow bicycles"


@dataclass
class Person:
    """A member of staff with tokens made directly, without going through a sign-in."""

    principal: Principal
    api: httpx.AsyncClient
    container: Container

    @property
    def headers(self) -> dict[str, str]:
        """Made anew for every call, so a test that moves the clock stays signed in."""
        now = self.container.clock()
        return {
            "authorization": f"Bearer {self.container.access_tokens.issue(self.principal, now=now)}"
        }

    async def call(self, method: str, path: str, **options: Any) -> httpx.Response:
        headers = self.headers | options.pop("headers", {})
        return await self.api.request(method, path, headers=headers, **options)

    async def get(self, path: str, **options: Any) -> httpx.Response:
        return await self.call("GET", path, **options)

    async def post(self, path: str, json: Any = None, **options: Any) -> httpx.Response:
        return await self.call("POST", path, json=json, **options)


@dataclass
class Organiser:
    id: UUID
    container: Container
    api: httpx.AsyncClient
    owner: Person

    async def member(self, role: Role, *, fresh: bool = True) -> Person:
        return await add_member(self.container, self.api, self.id, role, fresh=fresh)


async def add_member(
    container: Container, api: httpx.AsyncClient, organiser_id: UUID, role: Role, *, fresh: bool
) -> Person:
    from ticketing.db.models import Staff, StaffSession
    from ticketing.services.sessions import SESSION_LIFETIME

    now = container.clock()
    async with container.database.as_organiser(organiser_id) as session:
        staff = Staff(
            organiser_id=organiser_id,
            email=f"{role}-{uuid4().hex[:12]}@example.com",
            name=f"Test {role}",
            role=role,
            password_hash="unused",
            invitation_expires_at=None,
        )
        session.add(staff)
        await session.flush()
        row = StaffSession(
            organiser_id=organiser_id, staff_id=staff.id, expires_at=now + SESSION_LIFETIME
        )
        session.add(row)
        await session.flush()
        # As if every call came with a code, in tests that move the clock too.
        fresh_until = now + timedelta(days=3650) if fresh else None
        principal = Principal(staff.id, organiser_id, row.id, role, fresh_until)
    return Person(principal, api, container)
