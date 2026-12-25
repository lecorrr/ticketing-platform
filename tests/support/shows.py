"""Events to sell tickets for."""

from typing import Any

PLAN: list[dict[str, Any]] = [
    {
        "name": "Партер",
        "rows": [
            {"label": "1", "seats": ["1-5", "6-10"]},
            {"label": "2", "seats": ["1-10"]},
            {"label": "3", "seats": ["1-10"]},
        ],
    },
    {"name": "Фан-зона", "standing": 50},
]
