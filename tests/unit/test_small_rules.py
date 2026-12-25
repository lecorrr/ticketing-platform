"""Numbers people read out, passwords, ticket codes, waiting, trying again, receipts."""

import base64
import re
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from simulators.organiser import one_time_code
from ticketing.core.access import Principal, Role
from ticketing.core.fiscal import Goods, NewReceipt, goods_of
from ticketing.core.ids import new_order_number, parse_order_number
from ticketing.core.passwords import problem_with
from ticketing.core.retry import backoff
from ticketing.core.tickets import TicketClaim, read_code, write_code
from ticketing.core.waiting import estimate_wait_s, poll_after_s
from ticketing.security import totp


def test_an_order_number_can_be_read_out_and_written_down() -> None:
    for _ in range(200):
        number = new_order_number()
        assert parse_order_number(number) == number
        assert parse_order_number(number.replace("-", " ").lower()) == number


def test_letters_that_look_or_sound_alike_are_understood() -> None:
    assert parse_order_number("o1il-uuab") == "0111-VVAB"


@pytest.mark.parametrize("text", ["", "ABCD", "ABCD-EFGHJ", "ABCD-EF!H", "АБВГ-1234"])
def test_what_is_not_an_order_number_is_nothing(text: str) -> None:
    assert parse_order_number(text) is None


@pytest.mark.parametrize(
    ("password", "problem"),
    [
        ("fourteen chars", "at least 15 characters"),
        ("a b c d e " * 12 + "123456789", "at most 128 characters"),
        ("Password 1234 5678", "too easy to guess"),
        ("abcabcabcabcabcabc", "too easy to guess"),
        ("olena.koval 12345", "little more than the email address"),
        ("olena.koval+12345678", "little more than the email address"),
    ],
)
def test_a_weak_password_is_refused_with_a_reason(password: str, problem: str) -> None:
    found = problem_with(password, email="Olena.Koval@example.com")
    assert found is not None
    assert problem in found


@pytest.mark.parametrize(
    ("password", "email"),
    [
        ("six purple bicycles", "olena@example.com"),
        ("п'ять синіх парасольок", "olena@example.com"),
        ("fifteen letters", "olena@example.com"),
        ("a b c d e " * 12 + "12345678", "olena@example.com"),
        ("five five letters", "olena@example.com"),
        ("abcdeabcdeabcde", "olena@example.com"),
        ("olena+ten letters", "olena@example.com"),
        # A name so short is part of many words.
        ("a green boat xy", "boa@example.com"),
        # And so is a host.
        ("example.com 123", "olena@example.com"),
    ],
)
def test_length_is_enough_and_nothing_else_is_asked_for(password: str, email: str) -> None:
    assert problem_with(password, email=email) is None


def test_a_name_of_four_letters_counts_as_a_name() -> None:
    assert problem_with("olha 0123456789", email="olha@example.com") is None
    assert problem_with("o l h a 012345678", email="olha@example.com") is not None


claims = st.builds(TicketClaim, st.uuids(), st.uuids(), st.integers(0, 2**32 - 1))


@given(claims, st.binary(min_size=64, max_size=64))
def test_a_ticket_code_says_what_was_written_into_it(claim: TicketClaim, signature: bytes) -> None:
    code = write_code(claim, signature)
    assert read_code(code) == (claim, signature)
    assert re.fullmatch(r"T1\.[A-Za-z0-9_-]+", code)


@given(st.text())
def test_any_other_text_is_not_a_ticket_and_does_no_harm(text: str) -> None:
    assert read_code(text) is None
    assert read_code(f"T1.{text}") is None


def test_a_code_with_anything_added_is_no_ticket() -> None:
    code = write_code(TicketClaim(uuid4(), uuid4(), 1), bytes(64))
    assert read_code(f" {code}\n".strip()) is not None
    assert read_code(f"{code}\n") is not None, "a scanner may add the end of the line"
    for extra in ("!!!!", "    ", "\n", "A"):
        assert read_code(f"{code[:20]}{extra}{code[20:]}") is None


def test_a_signature_has_its_length() -> None:
    with pytest.raises(ValueError, match="64 bytes"):
        write_code(TicketClaim(uuid4(), uuid4(), 1), b"short")


def test_a_code_counts_until_its_time_is_over_and_not_a_moment_longer() -> None:
    until = datetime(2026, 12, 24, 12, 10, tzinfo=UTC)

    def owner(fresh_until: datetime | None) -> Principal:
        return Principal(uuid4(), uuid4(), uuid4(), Role.OWNER, fresh_until)

    assert owner(until).second_factor_fresh(until - timedelta(microseconds=1))
    assert not owner(until).second_factor_fresh(until)
    assert not owner(None).second_factor_fresh(until)


def test_one_time_codes_are_those_of_the_standard() -> None:
    """The example from RFC 6238, appendix B, for SHA-1."""
    secret = b"12345678901234567890"
    assert totp.code_at(secret, 59 // 30) == "287082"
    assert totp.code_at(secret, 1111111109 // 30) == "081804"


@given(st.binary(min_size=20, max_size=20), st.integers(0, 2**33))
def test_the_phone_and_the_program_agree(secret: bytes, at: int) -> None:
    written = base64.b32encode(secret).decode().rstrip("=")
    assert one_time_code(written, at) == totp.code_at(secret, at // 30)


@given(st.integers(0, 10**6), st.integers(1, 10**4))
def test_nobody_asks_too_often_or_too_rarely(ahead: int, shoppers: int) -> None:
    assert 2 <= poll_after_s(ahead, shoppers=shoppers) <= 20
    assert poll_after_s(ahead + 1, shoppers=shoppers) >= poll_after_s(ahead, shoppers=shoppers)


def test_who_is_nearer_asks_more_often() -> None:
    asked = [poll_after_s(ahead, shoppers=100) for ahead in (0, 24, 25, 100, 449, 450, 10_000)]
    assert asked == [2, 2, 3, 6, 19, 20, 20]
    assert poll_after_s(1, shoppers=1) == 6
    assert poll_after_s(1, shoppers=0) == 6, "nobody is let in at the moment"


def test_the_wait_is_as_long_as_the_line() -> None:
    assert estimate_wait_s(0, shoppers=100, shopping_s=180) == 0
    assert estimate_wait_s(250, shoppers=100, shopping_s=180) == 450
    assert estimate_wait_s(3, shoppers=1, shopping_s=180) == 540
    with pytest.raises(ValueError, match="somebody has to be let in"):
        estimate_wait_s(1, shoppers=0, shopping_s=180)


def test_pauses_grow_to_a_limit() -> None:
    pauses = [
        backoff(attempt, first_s=2, longest_s=60, jitter=lambda: 0).total_seconds()
        for attempt in range(1, 9)
    ]
    assert pauses == [2, 4, 8, 16, 32, 60, 60, 60]
    assert backoff(10**6, first_s=2, longest_s=60, jitter=lambda: 1).total_seconds() == 30
    with pytest.raises(ValueError, match="counted from 1"):
        backoff(0, first_s=1, longest_s=1, jitter=lambda: 0)


tickets = st.lists(
    st.tuples(
        st.sampled_from(["Партер", "Балкон"]), st.integers(100, 10**6), st.integers(0, 10**5)
    ),
    min_size=1,
    max_size=20,
)


@given(tickets)
def test_a_receipt_is_for_exactly_what_was_paid(sold: list[tuple[str, int, int]]) -> None:
    receipt = NewReceipt(UUID(int=1), goods_of("Концерт", sold), "buyer@example.com")
    assert receipt.total_kop == sum(price + fee for _, price, fee in sold)
    lines = [(item.code, item.name) for item in receipt.goods]
    assert len(set(lines)) == len(lines), "the same line twice"


def test_equal_tickets_share_a_line_and_the_fee_is_a_service_of_its_own() -> None:
    assert goods_of("Концерт", [("Партер", 50000, 2500)] * 2) == (
        Goods("ticket-50000", "Квиток, Партер, Концерт", 50000, 2),
        Goods("fee-2500", "Сервісний збір", 2500, 2),
    )
