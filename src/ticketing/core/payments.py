"""What a payment provider says, in one vocabulary, and what follows from it."""

from enum import StrEnum


class Provider(StrEnum):
    LIQPAY = "liqpay"
    MONOBANK = "monobank"
