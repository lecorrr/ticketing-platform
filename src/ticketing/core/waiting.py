"""What a visitor in the waiting room is told."""

import math

_POLL_FASTEST_S = 2
_POLL_SLOWEST_S = 20


def estimate_wait_s(ahead: int, *, shoppers: int, shopping_s: int) -> int:
    """How long until it is this visitor's turn, if everybody takes `shopping_s` to buy."""
    if shoppers < 1:
        raise ValueError("somebody has to be let in")
    return math.ceil(ahead / shoppers * shopping_s)


def poll_after_s(ahead: int, *, shoppers: int) -> int:
    """Those near the front ask often, those far back rarely; ten thousand people asking every
    second would be the very rush the room is there to stop."""
    rounds_ahead = ahead / max(shoppers, 1)
    return min(_POLL_SLOWEST_S, _POLL_FASTEST_S + int(rounds_ahead * 4))
