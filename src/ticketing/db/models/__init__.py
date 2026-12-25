"""The tables as the program sees them. The migrations own the schema, with every check, policy and
grant; tests/integration/test_schema.py compares the two."""

from ticketing.db.models.base import Base

__all__ = [
    "Base",
]
