import asyncio

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

# OWASP's floor is 19 MiB and 2 passes. This takes about a tenth of a second on a server.
_HASHER = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=1)
# Checked when the account does not exist, so that the answer takes as long as when it does.
_NOBODY = _HASHER.hash("nobody has this password")


class Passwords:
    def __init__(self, *, at_once: int = 4) -> None:
        # 64 MiB each. Without a limit a burst of sign-ins would be a way to run out of memory.
        self._slots = asyncio.Semaphore(at_once)

    async def hash(self, password: str) -> str:
        async with self._slots:
            return await asyncio.to_thread(_HASHER.hash, password)

    async def matches(self, password: str, stored: str | None) -> bool:
        async with self._slots:
            right = await asyncio.to_thread(_verify, stored or _NOBODY, password)
        return right and stored is not None

    def is_outdated(self, stored: str) -> bool:
        """Whether it was made with weaker settings than today's."""
        return _HASHER.check_needs_rehash(stored)


def _verify(stored: str, password: str) -> bool:
    try:
        return _HASHER.verify(stored, password)
    except VerifyMismatchError:
        return False
    except (VerificationError, InvalidHashError) as error:
        raise RuntimeError("a stored password hash is damaged") from error
