"""Short codes people read out over the phone."""

import re
import secrets

# Crockford's base 32: no I, L, O or U, which are misread or misheard.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_ORDER_NUMBER = re.compile(rf"^[{_ALPHABET}]{{4}}-[{_ALPHABET}]{{4}}$")
_MISREAD = str.maketrans({"I": "1", "L": "1", "O": "0", "U": "V"})


def new_order_number() -> str:
    """Forty random bits as XXXX-XXXX. The database refuses the rare repeat."""
    letters = "".join(secrets.choice(_ALPHABET) for _ in range(8))
    return f"{letters[:4]}-{letters[4:]}"


def parse_order_number(text: str) -> str | None:
    """The number as we store it, from however a person typed it; None if it is not one."""
    letters = re.sub(r"[\s-]", "", text).upper().translate(_MISREAD)
    number = f"{letters[:4]}-{letters[4:]}"
    return number if _ORDER_NUMBER.match(number) else None
