"""Which passwords are refused. NIST SP 800-63B-4: length and a blocklist, no composition rules."""

import re

MIN_LENGTH = 15
MAX_LENGTH = 128

# Long passwords that turn up in breaches. Short ones are refused for their length already.
_COMMON = frozenset(
    {
        "passwordpassword",
        "password12345678",
        "password123456789",
        "123456789012345",
        "1234567890123456",
        "12345678901234567890",
        "111111111111111",
        "qwertyuiopasdfgh",
        "qwertyuiopasdfghjklzxcvbnm",
        "qwertyuiop123456",
        "1q2w3e4r5t6y7u8i",
        "1qaz2wsx3edc4rfv",
        "correcthorsebatterystaple",
        "iloveyouiloveyou",
        "administrator123",
        "adminadminadmin",
        "letmeinletmeinletmein",
        "йцукенгшщзхїфівапролджє",
        "парольпарольпароль",
        "славаукраїні12345",
    }
)


def problem_with(password: str, *, email: str) -> str | None:
    """Why this password cannot be used, or None."""
    if len(password) < MIN_LENGTH:
        return f"use at least {MIN_LENGTH} characters; a few unrelated words work well"
    if len(password) > MAX_LENGTH:
        return f"use at most {MAX_LENGTH} characters"
    plain = re.sub(r"\s", "", password).lower()
    if plain in _COMMON or len(set(plain)) < 5:
        return "this password is too easy to guess"
    name = email.split("@", maxsplit=1)[0].lower()
    if len(name) >= 4 and name in plain and len(plain) - len(name) < 10:
        return "this password is little more than the email address"
    return None
