"""Money is a whole number of kopiykas. Fractions exist only in what providers send and get."""

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CURRENCY = "UAH"
CURRENCY_NUMBER = 980  # ISO 4217, the way monobank names it
BASIS_POINTS = 10_000


def service_fee(price_kop: int, fee_bps: int) -> int:
    """The fee on one ticket, rounded half up.

    It is charged per ticket and not on the order's total, so that the fees of the tickets of an
    order always add up, whichever of them are refunded and in whatever order.
    """
    if price_kop < 0 or not 0 <= fee_bps <= BASIS_POINTS:
        raise ValueError(f"no fee can be taken: price {price_kop}, basis points {fee_bps}")
    return (price_kop * fee_bps * 2 + BASIS_POINTS) // (BASIS_POINTS * 2)


def to_hryvnias(amount_kop: int) -> Decimal:
    return Decimal(amount_kop).scaleb(-2)


def from_hryvnias(amount: Decimal | str | float) -> int:
    """Kopiykas from an amount that a provider wrote in hryvnias, as a number or as text."""
    try:
        value = Decimal(str(amount))
    except InvalidOperation as error:
        raise ValueError(f"not an amount of money: {amount!r}") from error
    if not value.is_finite():
        raise ValueError(f"not an amount of money: {amount!r}")
    kopiykas = value.scaleb(2)
    whole = kopiykas.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    if whole != kopiykas:
        raise ValueError(f"an amount with a part of a kopiyka: {amount!r}")
    return int(whole)


def format_uah(amount_kop: int) -> str:
    """1234567 becomes '12 345,67 грн', the way amounts are printed in Ukraine."""
    sign = "-" if amount_kop < 0 else ""
    hryvnias, kopiykas = divmod(abs(amount_kop), 100)
    return f"{sign}{hryvnias:,}".replace(",", "\N{NO-BREAK SPACE}") + (
        f",{kopiykas:02d}\N{NO-BREAK SPACE}грн"
    )
