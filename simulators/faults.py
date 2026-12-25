"""What can go wrong at a provider, as shares from 0 to 1."""

import asyncio
import random
from typing import Annotated

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

Share = Annotated[float, Field(ge=0, le=1)]


class Faults(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Names of providers that answer 503 to everything.
    down: list[str] = []
    # The card is declined.
    declined: Share = 0
    lost_callbacks: Share = 0
    repeated_callbacks: Share = 0
    # Up to this long, at random, so callbacks also overtake each other.
    late_callbacks_s: Annotated[float, Field(ge=0, le=60)] = 0
    # The request is carried out and the answer never arrives. The nastiest one.
    lost_answers: Share = 0
    # A refund that is not done at once.
    slow_refunds: Share = 0
    # The tax service refuses a receipt.
    tax_errors: Share = 0


class Trouble:
    """Decides, call by call, whether something goes wrong."""

    def __init__(self, seed: int | None = None) -> None:
        self.faults = Faults()
        self._random = random.Random(seed)

    def happens(self, share: float) -> bool:
        return self._random.random() < share

    def refuse_if_down(self, provider: str) -> None:
        if provider in self.faults.down:
            raise HTTPException(503, "the simulator plays dead")

    def lose_answer(self) -> None:
        if self.happens(self.faults.lost_answers):
            raise HTTPException(504, "it was done, and you will not hear about it")

    async def wait_before_callback(self) -> None:
        if self.faults.late_callbacks_s:
            await asyncio.sleep(self._random.uniform(0, self.faults.late_callbacks_s))
