"""Reading the letters that went out, in Mailpit."""

import os
from typing import Any

import httpx

ADDRESS = f"http://{os.environ.get('TEST_MAILPIT', '127.0.0.1:55080')}/api/v1"


class PostBox:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def letters_to(self, address: str) -> list[dict[str, Any]]:
        """The newest first, each with its text, HTML and attachments."""
        found = await self._client.get(f"{ADDRESS}/search", params={"query": f'to:"{address}"'})
        found.raise_for_status()
        return [
            (await self._client.get(f"{ADDRESS}/message/{message['ID']}")).json()
            for message in found.json()["messages"]
        ]

    async def attachment(self, letter: dict[str, Any]) -> bytes:
        part = letter["Attachments"][0]["PartID"]
        answer = await self._client.get(f"{ADDRESS}/message/{letter['ID']}/part/{part}")
        answer.raise_for_status()
        return answer.content
