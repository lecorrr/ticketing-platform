"""Plans, zones and which seats are offered together."""

from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ticketing.core.errors import InvalidRequestError
from ticketing.core.plan import (
    Place,
    PlaceKind,
    Row,
    Section,
    choose_together,
    number_places,
    parse_seats,
    sections_from,
)
from ticketing.core.zones import Cover, ZoneSpec, assign_zones

blocks = st.lists(st.integers(1, 12), min_size=1, max_size=4)
seated = st.lists(blocks, min_size=1, max_size=6)


def seated_section(name: str, rows: list[list[int]]) -> Section:
    made = []
    for index, sizes in enumerate(rows, start=1):
        first, parts = 1, []
        for size in sizes:
            parts.append(tuple(str(seat) for seat in range(first, first + size)))
            first += size
        made.append(Row(str(index), tuple(parts)))
    return Section(name, tuple(made))


plans = st.lists(st.one_of(seated, st.integers(1, 40)), min_size=1, max_size=5).map(
    lambda parts: [
        Section(f"S{index}", standing=part)
        if isinstance(part, int)
        else seated_section(f"S{index}", part)
        for index, part in enumerate(parts)
    ]
)


@given(plans)
def test_two_numbers_follow_each_other_only_for_neighbours(plan: list[Section]) -> None:
    places = number_places(plan)
    together = {
        (section.name, row.label, left, right)
        for section in plan
        for row in section.rows
        for block in row.blocks
        for left, right in pairwise(block)
    }
    numbered = {
        (one.section, one.row, one.seat, other.seat)
        for one, other in pairwise(places)
        if one.kind is PlaceKind.SEAT and other.number == one.number + 1
    }
    assert numbered == together


@given(plans)
def test_no_two_places_share_a_number_and_no_two_seats_a_spot(plan: list[Section]) -> None:
    places = number_places(plan)
    assert len({place.number for place in places}) == len(places)
    seats = [place for place in places if place.kind is PlaceKind.SEAT]
    assert len({(seat.x, seat.y) for seat in seats}) == len(seats)


@given(blocks)
def test_a_row_is_drawn_around_its_middle(sizes: list[int]) -> None:
    places = number_places([seated_section("S", [sizes])])
    assert places[0].x == -places[-1].x


def test_a_small_hall_is_numbered_and_drawn_like_this() -> None:
    """Numbers and spots are in the database and on people's tickets, so they stay what they are."""
    plan = [
        Section("Партер", (Row("1", (("1", "2"), ("3",))), Row("2", (("1", "2"),)))),
        Section("Фан-зона", standing=2),
        Section("Балкон", (Row("1", (("1",),)),)),
    ]
    seat, standing = PlaceKind.SEAT, PlaceKind.STANDING
    assert number_places(plan) == [
        Place(1, "Партер", seat, "1", "1", x=-3, y=0),
        Place(2, "Партер", seat, "1", "2", x=-1, y=0),
        Place(4, "Партер", seat, "1", "3", x=3, y=0),
        Place(6, "Партер", seat, "2", "1", x=-1, y=1),
        Place(7, "Партер", seat, "2", "2", x=1, y=1),
        Place(9, "Фан-зона", standing, y=3),
        Place(10, "Фан-зона", standing, y=3),
        Place(12, "Балкон", seat, "1", "1", x=0, y=5),
    ]


def test_a_plan_is_read_from_its_document() -> None:
    document: list[dict[str, object]] = [
        {"name": "Партер", "rows": [{"label": "1", "seats": ["1-2", "5"]}], "standing": None},
        {"name": "Фан-зона", "rows": None, "standing": 300},
        {
            "name": "Балкон",
            "rows": [{"label": "А", "seats": ["7"]}, {"label": "Б", "seats": ["8"]}],
        },
    ]
    assert sections_from(document) == [
        Section("Партер", (Row("1", (("1", "2"), ("5",))),)),
        Section("Фан-зона", standing=300),
        Section("Балкон", (Row("А", (("7",),)), Row("Б", (("8",),)))),
    ]


def test_a_hall_has_an_upper_limit() -> None:
    full: dict[str, object] = {"name": "A", "standing": 20_000}
    assert len(number_places(sections_from([full]))) == 20_000
    one_seat: dict[str, object] = {"name": "B", "rows": [{"label": "1", "seats": ["1"]}]}
    for plan in ([full, one_seat], [one_seat, full]):
        with pytest.raises(InvalidRequestError, match="at most 20000 places"):
            sections_from(plan)


def test_a_plan_is_not_read_beyond_the_limit() -> None:
    """Five letters are five hundred seats: read to the end, a short request fills the memory."""
    large = [{"label": str(row), "seats": ["1-500"] * 10} for row in range(5)]
    with pytest.raises(InvalidRequestError, match="at most 20000 places"):
        sections_from([{"name": "A", "rows": [*large, {"label": "6", "seats": ["not read"]}]}])


@pytest.mark.parametrize(
    ("sections", "problem"),
    [
        ([], "at least one section"),
        ([Section("A", standing=1), Section("A", standing=2)], "the same name"),
        ([Section("A")], "rows or standing room"),
        ([Section("A", (Row("1", (("1",),)),), standing=5)], "rows or standing room"),
        ([Section("A", (Row("1", (("1",),)), Row("1", (("2",),))))], "rows have the same label"),
        ([Section("A", (Row("1", (("1", "2"), ("2",))),))], "seats are missing or repeated"),
        ([Section("A", (Row("1", ((),)),))], "seats are missing or repeated"),
    ],
)
def test_a_plan_that_makes_no_sense_is_refused(sections: list[Section], problem: str) -> None:
    with pytest.raises(InvalidRequestError, match=problem):
        number_places(sections)


def test_seats_are_written_as_ranges_or_one_by_one() -> None:
    assert parse_seats("8-11") == ("8", "9", "10", "11")
    assert parse_seats("7") == ("7",)
    assert parse_seats("7-7") == ("7",)
    assert parse_seats("12А") == ("12А",)
    assert len(parse_seats("1-500")) == 500


@pytest.mark.parametrize("text", ["20-1", "2-1", "1-501", "", "1 2", "1-2-3", "a" * 9])
def test_seats_written_any_other_way_are_refused(text: str) -> None:
    with pytest.raises(InvalidRequestError, match="seats"):
        parse_seats(text)


free_places = st.lists(st.booleans(), max_size=60).map(
    lambda free: [number for number, is_free in enumerate(free, start=1) if is_free]
)


@given(free_places, st.integers(1, 8), st.integers(1, 5))
def test_whoever_comes_together_sits_together(
    free: list[int], quantity: int, candidates: int
) -> None:
    choices = choose_together(free, quantity, candidates=candidates)
    assert len(choices) <= candidates
    for choice in choices:
        assert choice == tuple(range(choice[0], choice[0] + quantity))
        assert set(choice) <= set(free)
    taken = [place for choice in choices for place in choice]
    assert len(set(taken)) == len(taken), "two candidates share a place"


@given(free_places, st.integers(1, 8))
def test_places_are_found_if_there_are_any(free: list[int], quantity: int) -> None:
    exist = any(set(range(start, start + quantity)) <= set(free) for start in free)
    assert bool(choose_together(free, quantity)) == exist


def test_a_stretch_that_is_too_short_is_passed_over() -> None:
    assert choose_together([1, 3, 4], 2) == [(3, 4)]


def test_nobody_is_left_with_a_single_seat_if_it_can_be_helped() -> None:
    # Taking 1 and 2 would strand 3. The four in the second stretch come first.
    assert choose_together([1, 2, 3, 10, 11, 12, 13], 2) == [(10, 11)]
    assert choose_together([1, 2, 3], 2) == [(1, 2)]
    # Taking 3 and 4 would strand 5.
    assert choose_together([1, 2, 3, 4, 5, 10, 11], 2, candidates=2) == [(1, 2), (10, 11)]


def test_at_least_one_place_has_to_be_wanted() -> None:
    with pytest.raises(ValueError, match="at least one place"):
        choose_together([1, 2], 0)


HALL = [
    seated_section("Партер", [[4], [4]]),
    Section("Балкон", (Row("1", (("1", "2"),)),)),
    Section("Фан-зона", standing=3),
]


def places() -> list[Place]:
    return number_places(HALL)


def test_a_zone_covers_a_section_or_some_of_its_rows() -> None:
    zones = [
        ZoneSpec("Перший ряд", 90000, (Cover("Партер", frozenset({"1"})),)),
        ZoneSpec("Решта", 50000, (Cover("Партер", frozenset({"2"})), Cover("Балкон"))),
        ZoneSpec("Стоячі", 20000, (Cover("Фан-зона"),)),
    ]
    assert assign_zones(places(), zones) == [0] * 4 + [1] * 6 + [2] * 3


def test_all_rows_of_a_section_can_be_named_one_by_one() -> None:
    zones = [
        ZoneSpec("Партер", 50000, (Cover("Партер", frozenset({"1", "2"})),)),
        ZoneSpec("Балкон", 30000, (Cover("Балкон"),)),
        ZoneSpec("Стоячі", 20000, (Cover("Фан-зона"),)),
    ]
    assert assign_zones(places(), zones) == [0] * 8 + [1] * 2 + [2] * 3


@pytest.mark.parametrize(
    ("covers", "problem"),
    [
        ([("Партер", None), ("Фан-зона", None)], "section 'Балкон', row '1' is in no zone"),
        ([("Партер", None), ("Балкон", None)], "section 'Фан-зона' is in no zone"),
        ([("Партер", None), ("Партер", {"1"})], "section 'Партер', row '1' is in two zones"),
        ([("Галерея", None)], "no section 'Галерея'"),
        ([("Партер", {"1", "9"})], "does not have all of these rows"),
        ([("Галерея", {"1"})], "does not have all of these rows"),
    ],
)
def test_every_place_has_exactly_one_price(
    covers: list[tuple[str, set[str] | None]], problem: str
) -> None:
    zones = [
        ZoneSpec(f"Z{index}", 10000, (Cover(section, None if rows is None else frozenset(rows)),))
        for index, (section, rows) in enumerate(covers)
    ]
    with pytest.raises(InvalidRequestError, match=problem):
        assign_zones(places(), zones)


def test_seats_and_standing_room_do_not_share_a_zone() -> None:
    everything = tuple(Cover(section.name) for section in HALL)
    with pytest.raises(InvalidRequestError, match="either seats or standing room"):
        assign_zones(places(), [ZoneSpec("Усе", 10000, everything)])
