"""When to try again."""

from collections.abc import Callable
from datetime import timedelta


def backoff(
    attempt: int, *, first_s: float, longest_s: float, jitter: Callable[[], float]
) -> timedelta:
    """Doubles with every attempt up to `longest_s`, and takes off up to half at random, so that a
    thousand failed requests do not all come back in the same second. `jitter` returns 0 to 1."""
    if attempt < 1:
        raise ValueError("attempts are counted from 1")
    full = min(longest_s, first_s * 2 ** min(attempt - 1, 30))
    return timedelta(seconds=full * (1 - jitter() / 2))
