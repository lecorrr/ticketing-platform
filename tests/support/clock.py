from datetime import UTC, datetime, timedelta


class Clock:
    """The program's clock, which moves only when a test says so."""

    def __init__(self) -> None:
        self.now = datetime.now(tz=UTC)

    def __call__(self) -> datetime:
        return self.now

    def forward(self, **amount: float) -> None:
        self.now += timedelta(**amount)

    def reset(self) -> None:
        self.now = datetime.now(tz=UTC)
