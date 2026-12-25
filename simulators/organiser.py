"""An organiser who uses the API from the outside, the way a program of theirs would. The demo,
the load test and the end-to-end tests put events on with it."""

import base64
import hashlib
import hmac
import struct
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx


class RefusedError(Exception):
    """The API said no, and what it said."""


def one_time_code(secret: str, at: float) -> str:
    """RFC 6238, as the app on a phone does it. Written out here and not taken from the program,
    so the two check each other."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    digest = hmac.new(key, struct.pack(">Q", int(at) // 30), hashlib.sha1).digest()
    start = digest[-1] & 15
    number = int.from_bytes(digest[start : start + 4]) & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


@dataclass
class Organiser:
    api: httpx.AsyncClient
    email: str
    password: str
    secret: str = ""
    token: str = ""
    refresh_token: str = ""

    @classmethod
    async def enrol(
        cls, api: httpx.AsyncClient, *, invitation: str, email: str, password: str
    ) -> "Organiser":
        """From the link in the invitation to a signed-in owner with a second factor."""
        self = cls(api, email, password)
        await self.call(
            "POST",
            "/v1/staff/invitations/accept",
            {"invitation": invitation.rpartition("#")[2], "password": password},
        )
        self._keep(
            await self.call("POST", "/v1/staff/sign-in", {"email": email, "password": password})
        )
        link = await self.call("POST", "/v1/staff/second-factor", {"password": password})
        self.secret = parse_qs(urlsplit(link["otpauth_url"]).query)["secret"][0]
        code = one_time_code(self.secret, time.time())
        await self.call("POST", "/v1/staff/second-factor/confirm", {"code": code})
        # The code counts for a while, and a new token says so: refunds are allowed now.
        await self.refresh()
        return self

    async def refresh(self) -> None:
        """A token is good for ten minutes."""
        self.token, body = "", {"refresh_token": self.refresh_token}
        self._keep(await self.call("POST", "/v1/staff/refresh", body))

    def _keep(self, tokens: dict[str, Any]) -> None:
        self.token, self.refresh_token = tokens["access_token"], tokens["refresh_token"]

    async def call(self, method: str, path: str, body: Any = None) -> Any:
        headers = {"authorization": f"Bearer {self.token}"} if self.token else {}
        answer = await self.api.request(method, path, json=body, headers=headers)
        if answer.is_error:
            raise RefusedError(f"{method} {path}: {answer.status_code} {answer.text}")
        return answer.json() if answer.content else None

    async def add_hall(self, name: str, city: str, address: str, plan: list[dict[str, Any]]) -> str:
        hall = await self.call(
            "POST",
            "/v1/organiser/halls",
            {"name": name, "city": city, "address": address, "plan": plan},
        )
        return str(hall["id"])

    async def put_on(
        self,
        title: str,
        hall_id: str,
        zones: list[dict[str, Any]],
        *,
        starts_in: timedelta,
        opens_in: timedelta = timedelta(0),
        **more: Any,
    ) -> str:
        """Published, and on sale from `opens_in` until it starts."""
        now = datetime.now(tz=UTC)
        event = await self.call(
            "POST",
            "/v1/organiser/events",
            {
                "hall_id": hall_id,
                "title": title,
                "starts_at": (now + starts_in).isoformat(),
                "sale_opens_at": (now + opens_in).isoformat(),
                "sale_closes_at": (now + starts_in).isoformat(),
                "zones": zones,
                **more,
            },
        )
        await self.call("POST", f"/v1/organiser/events/{event['id']}/publish")
        return str(event["id"])
