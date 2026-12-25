"""Indexes for two questions that read far too much

Found with `make plans` on 285,000 orders. For the list of tickets that no longer open the door,
PostgreSQL read every ticket ever sold. For a buyer's orders at any event of an organiser, it went
through the orders of every event there is, one after the other.
"""

from ticketing.db.migrations import build_index, drop_index

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    build_index(
        "tickets_not_welcome", "tickets (event_id, id) INCLUDE (status) WHERE status <> 'valid'"
    )
    build_index("orders_of_buyer_everywhere", "orders (organiser_id, email, id DESC)")


def downgrade() -> None:
    drop_index("orders_of_buyer_everywhere")
    drop_index("tickets_not_welcome")
