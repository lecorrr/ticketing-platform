"""Which place costs what."""

from collections import defaultdict
from collections.abc import Sequence, Set
from dataclasses import dataclass

from ticketing.core.errors import InvalidRequestError
from ticketing.core.plan import Place


@dataclass(frozen=True, slots=True)
class Cover:
    """A whole section, or some of its rows."""

    section: str
    rows: frozenset[str] | None = None


@dataclass(frozen=True, slots=True)
class ZoneSpec:
    name: str
    price_kop: int
    covers: tuple[Cover, ...]


def assign_zones(places: Sequence[Place], zones: Sequence[ZoneSpec]) -> list[int]:
    """For every place, the index of its zone. Each place has to be in exactly one."""
    # By section: one request can name five thousand covers, and to go through the whole hall for
    # each of them would take seconds.
    rows_of: defaultdict[str, set[str | None]] = defaultdict(set)
    for place in places:
        rows_of[place.section].add(place.row)
    by_row: dict[tuple[str, str | None], int] = {}
    for index, zone in enumerate(zones):
        for cover in zone.covers:
            for label in _covered(zone, cover, rows_of.get(cover.section, frozenset())):
                row = cover.section, label
                if by_row.setdefault(row, index) != index:
                    raise InvalidRequestError(f"{_name(row)} is in two zones")
    missing = {(place.section, place.row) for place in places} - by_row.keys()
    if missing:
        raise InvalidRequestError(f"{_name(min(missing, key=str))} is in no zone")
    indexes = [by_row[place.section, place.row] for place in places]
    kinds = {(index, place.kind) for index, place in zip(indexes, places, strict=True)}
    if len(kinds) != len(set(indexes)):
        raise InvalidRequestError("a zone has either seats or standing room, not both")
    return indexes


def _covered(zone: ZoneSpec, cover: Cover, rows: Set[str | None]) -> Set[str | None]:
    if cover.rows is not None:
        if not cover.rows <= rows:
            raise InvalidRequestError(
                f"zone {zone.name!r}: section {cover.section!r} does not have all of these rows"
            )
        rows = cover.rows
    if not rows:
        raise InvalidRequestError(f"zone {zone.name!r}: no section {cover.section!r}")
    return rows


def _name(row: tuple[str, str | None]) -> str:
    section, label = row
    return f"section {section!r}" + (f", row {label!r}" if label is not None else "")
