"""A hall's plan: sections with rows of seats, or with standing room.

A place is a seat or one person's worth of standing room. Every place of a hall has a number, and
the numbers do the work that a list of neighbours would do otherwise: two seats are next to each
other exactly when their numbers are. An aisle in a row skips one number.
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ticketing.core.errors import InvalidRequestError

MAX_PLACES = 20_000
MAX_ROW = 500
_RANGE = re.compile(r"^(\d{1,4})-(\d{1,4})$")


class PlaceKind(StrEnum):
    SEAT = "seat"
    STANDING = "standing"


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    # Each block is a stretch of seats without an aisle.
    blocks: tuple[tuple[str, ...], ...]


@dataclass(frozen=True, slots=True)
class Section:
    name: str
    rows: tuple[Row, ...] = ()
    standing: int = 0


@dataclass(frozen=True, slots=True)
class Place:
    number: int
    section: str
    kind: PlaceKind
    row: str | None = None
    seat: str | None = None
    # Where to draw it: columns from the middle of the row, rows from the stage.
    x: int = 0
    y: int = 0


def parse_seats(text: str) -> tuple[str, ...]:
    """'1-20' is twenty seats, '5' is one."""
    if match := _RANGE.match(text):
        first, last = int(match[1]), int(match[2])
        if not 0 < last - first + 1 <= MAX_ROW:
            raise InvalidRequestError(f"seats {text!r}: from 1 to {MAX_ROW} seats, lowest first")
        return tuple(str(number) for number in range(first, last + 1))
    if not re.fullmatch(r"\w{1,8}", text):
        raise InvalidRequestError(f"seats {text!r}: expected a number or a range such as 1-20")
    return (text,)


def number_places(sections: Sequence[Section]) -> list[Place]:
    """The hall's places in the plan's order, best first."""
    _refuse_nonsense(sections)
    places: list[Place] = []
    number, y = 1, 0
    for section in sections:
        if section.standing:
            places += [
                Place(number + index, section.name, PlaceKind.STANDING, y=y)
                for index in range(section.standing)
            ]
            number += section.standing + 1
            y += 2
            continue
        for row in section.rows:
            width = sum(map(len, row.blocks)) + len(row.blocks) - 1
            for offset, seat in _positions(row):
                places.append(
                    Place(
                        number + offset,
                        section.name,
                        PlaceKind.SEAT,
                        row=row.label,
                        seat=seat,
                        x=2 * offset - width + 1,
                        y=y,
                    )
                )
            number += width + 1
            y += 1
        y += 1
    return places


def _positions(row: Row) -> Iterator[tuple[int, str]]:
    offset = 0
    for block in row.blocks:
        for seat in block:
            yield offset, seat
            offset += 1
        offset += 1  # the aisle


def _refuse_nonsense(sections: Sequence[Section]) -> None:
    if not sections:
        raise InvalidRequestError("a hall needs at least one section")
    names = [section.name for section in sections]
    if len(set(names)) != len(names):
        raise InvalidRequestError("two sections have the same name")
    for section in sections:
        if bool(section.rows) == bool(section.standing):
            raise InvalidRequestError(
                f"section {section.name!r}: give it rows or standing room, one of the two"
            )
        labels = [row.label for row in section.rows]
        if len(set(labels)) != len(labels):
            raise InvalidRequestError(f"section {section.name!r}: two rows have the same label")
        for row in section.rows:
            seats = [seat for block in row.blocks for seat in block]
            if not seats or len(set(seats)) != len(seats):
                raise InvalidRequestError(
                    f"section {section.name!r}, row {row.label!r}: seats are missing or repeated"
                )


def choose_together(
    free: Sequence[int], quantity: int, *, candidates: int = 1
) -> list[tuple[int, ...]]:
    """Up to `candidates` ways to seat `quantity` people side by side, best first.

    `free` holds the numbers of free places in order. A choice that leaves a single seat stranded
    between taken ones is offered only after those that do not: nobody buys that seat later.
    """
    if quantity < 1:
        raise ValueError("at least one place has to be chosen")
    tidy: list[tuple[int, ...]] = []
    stranding: list[tuple[int, ...]] = []
    for run in _runs(free):
        if len(run) < quantity:
            continue
        for start in range(0, len(run) - quantity + 1, quantity):
            left, right = start, len(run) - quantity - start
            choice = tuple(run[start : start + quantity])
            (stranding if 1 in (left, right) else tidy).append(choice)
            if len(tidy) == candidates:
                return tidy
    return (tidy + stranding)[:candidates]


def _runs(numbers: Sequence[int]) -> Iterator[Sequence[int]]:
    start = 0
    for index in range(1, len(numbers) + 1):
        if index == len(numbers) or numbers[index] != numbers[index - 1] + 1:
            yield numbers[start:index]
            start = index


def sections_from(document: Sequence[Mapping[str, object]]) -> list[Section]:
    """Sections from the already validated JSON of a plan. Counts while it reads: "1-500" is five
    letters and five hundred seats, so a short request could fill the memory."""
    sections: list[Section] = []
    places = 0
    for item in document:
        listed = item.get("rows") or ()
        assert isinstance(listed, list | tuple)  # noqa: S101 - the API's schema has checked it
        rows = []
        for row in listed:
            blocks = tuple(parse_seats(block) for block in row["seats"])
            rows.append(Row(str(row["label"]), blocks))
            places += sum(map(len, blocks))
            _refuse_too_large(places)
        standing = int(str(item.get("standing") or 0))
        places += standing
        _refuse_too_large(places)
        sections.append(Section(str(item["name"]), tuple(rows), standing))
    return sections


def _refuse_too_large(places: int) -> None:
    if places > MAX_PLACES:
        raise InvalidRequestError(f"a hall has at most {MAX_PLACES} places")
