"""What happens when more people come than the server can serve.

Kept waiting, all of them would wait until they give up, those who are just paying included. So
a web process works on a limited number of requests at a time, and whoever comes on top of that is
told at once to come back in a few seconds. Those who only look are turned away first: somebody
who has places already is let through while the same number again is in progress."""


class Gate:
    def __init__(self, most: int) -> None:
        self._most = most
        self.in_progress = 0

    def enter(self, *, only_looking: bool) -> bool:
        if self.in_progress >= (self._most if only_looking else 2 * self._most):
            return False
        self.in_progress += 1
        return True

    def leave(self) -> None:
        self.in_progress -= 1
