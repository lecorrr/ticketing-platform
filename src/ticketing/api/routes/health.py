import asyncio

from fastapi import APIRouter
from redis.exceptions import RedisError
from sqlalchemy import text

from ticketing import __version__
from ticketing.api.deps import Wired
from ticketing.core.errors import UnavailableError

router = APIRouter(prefix="/health", tags=["health"])


@router.get("/live")
async def live() -> dict[str, str]:
    """The process runs. A restart helps only when this one fails."""
    return {"status": "ok", "version": __version__}


@router.get("/ready")
async def ready(container: Wired) -> dict[str, str]:
    """It can serve requests, so its database answers. Without Redis browsing still works, so a
    Redis that is down is reported and does not take this instance out."""
    try:
        async with asyncio.timeout(3), container.database.as_nobody() as session:
            await session.execute(text("SELECT 1"))
    except TimeoutError as error:
        raise UnavailableError("the database does not answer in time") from error
    try:
        await container.redis.ping()
        redis = "ok"
    except (RedisError, UnavailableError):
        redis = "down"
    return {"status": "ok", "redis": redis}
