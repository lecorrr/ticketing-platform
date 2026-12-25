"""Numbers people read out, passwords, ticket codes, waiting, trying again, receipts."""

import pytest

from ticketing.core.passwords import problem_with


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
