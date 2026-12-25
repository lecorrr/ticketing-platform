from decimal import ROUND_HALF_UP, Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from ticketing.core.money import format_uah, from_hryvnias, service_fee, to_hryvnias

amounts = st.integers(min_value=0, max_value=10**12)


@given(amounts)
def test_an_amount_survives_the_way_to_a_provider_and_back(kop: int) -> None:
    assert from_hryvnias(to_hryvnias(kop)) == kop
    assert from_hryvnias(f"{to_hryvnias(kop)}") == kop


@given(st.integers(0, 10**7), st.integers(0, 3000))
def test_a_fee_is_the_exact_share_rounded_half_up(price_kop: int, fee_bps: int) -> None:
    exact = Decimal(price_kop) * fee_bps / 10_000
    assert service_fee(price_kop, fee_bps) == exact.quantize(Decimal(1), ROUND_HALF_UP)


def test_a_fee_is_between_nothing_and_everything() -> None:
    assert service_fee(12345, 0) == 0
    assert service_fee(12345, 10_000) == 12345


@pytest.mark.parametrize(("price_kop", "fee_bps"), [(-1, 500), (100, -1), (100, 10_001)])
def test_no_fee_can_be_taken_from_nonsense(price_kop: int, fee_bps: int) -> None:
    with pytest.raises(ValueError, match="no fee can be taken"):
        service_fee(price_kop, fee_bps)


@pytest.mark.parametrize("written", ["525.5", "525.50", Decimal("525.5"), 525.5])
def test_amounts_come_as_text_and_as_numbers(written: str | Decimal | float) -> None:
    assert from_hryvnias(written) == 52550


@pytest.mark.parametrize("written", ["", "a lot", "NaN", "Infinity", "-Infinity", "1,50"])
def test_what_is_not_money_is_refused(written: str) -> None:
    with pytest.raises(ValueError, match="not an amount of money"):
        from_hryvnias(written)


def test_a_part_of_a_kopiyka_is_refused_and_not_rounded() -> None:
    with pytest.raises(ValueError, match="part of a kopiyka"):
        from_hryvnias("1.005")


@pytest.mark.parametrize(
    ("kop", "shown"),
    [(0, "0,00 грн"), (5, "0,05 грн"), (1234567, "12 345,67 грн"), (-52550, "-525,50 грн")],
)
def test_amounts_are_shown_the_ukrainian_way(kop: int, shown: str) -> None:
    assert format_uah(kop) == shown.replace(" ", "\N{NO-BREAK SPACE}")
