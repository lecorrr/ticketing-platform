"""Dates and places in words."""

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo

Language = Literal["uk", "en"]
KYIV = ZoneInfo("Europe/Kyiv")

_MONTHS: dict[Language, tuple[str, ...]] = {
    "uk": (
        "січня", "лютого", "березня", "квітня", "травня", "червня",
        "липня", "серпня", "вересня", "жовтня", "листопада", "грудня",
    ),
    "en": (
        "January", "February", "March", "April", "May", "June",
        "July", "August", "September", "October", "November", "December",
    ),
}  # fmt: skip


def say_moment(moment: datetime, language: Language) -> str:
    """'25 січня 2027, 19:00', by the clock in Kyiv, where the halls are."""
    local = moment.astimezone(KYIV)
    return f"{local.day} {_MONTHS[language][local.month - 1]} {local.year}, {local:%H:%M}"


def say_seat(section: str, row: str | None, seat: str | None, language: Language) -> str:
    if row is None or seat is None:
        return section
    words = ("ряд", "місце") if language == "uk" else ("row", "seat")
    return f"{section}, {words[0]} {row}, {words[1]} {seat}"
