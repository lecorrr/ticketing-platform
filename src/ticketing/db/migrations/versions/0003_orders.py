"""Orders and the tickets they turn into"""

from ticketing.db.migrations import run_script
from ticketing.db.migrations.access import as_lookup, grant, look_across, protect

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

TABLES = """
CREATE TABLE orders (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    event_id uuid NOT NULL,
    -- What a buyer reads out over the phone.
    number text NOT NULL CONSTRAINT orders_number_shape
        CHECK (number ~ '^[0-9A-HJKMNP-TV-Z]{4}-[0-9A-HJKMNP-TV-Z]{4}$'),
    status text NOT NULL DEFAULT 'reserved' CONSTRAINT orders_status_known CHECK (
        status IN ('reserved', 'awaiting_payment', 'paid', 'expired', 'cancelled', 'refunded')
    ),
    email text NOT NULL
        CONSTRAINT orders_email_lower_case CHECK (email = lower(email))
        CONSTRAINT orders_email_length CHECK (char_length(email) BETWEEN 3 AND 254),
    buyer_name text NOT NULL
        CONSTRAINT orders_buyer_name_length CHECK (char_length(buyer_name) BETWEEN 1 AND 200),
    language text NOT NULL CONSTRAINT orders_language_known CHECK (language IN ('uk', 'en')),
    tickets_kop bigint NOT NULL CONSTRAINT orders_tickets_positive CHECK (tickets_kop > 0),
    fee_kop bigint NOT NULL CONSTRAINT orders_fee_not_negative CHECK (fee_kop >= 0),
    -- Until when its places are held. Null once they are sold or let go.
    hold_expires_at timestamptz,
    -- Repeating a request with the same key returns this order and makes no second one.
    idempotency_key uuid NOT NULL,
    request_hash bytea NOT NULL,
    -- The waiting room's pass it was made with. Null where the event has no waiting room.
    pass_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    paid_at timestamptz,
    CONSTRAINT orders_one_per_number UNIQUE (number),
    CONSTRAINT orders_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT orders_one_per_idempotency_key UNIQUE (event_id, idempotency_key),
    CONSTRAINT orders_hold_while_unpaid
        CHECK ((status IN ('reserved', 'awaiting_payment')) = (hold_expires_at IS NOT NULL)),
    CONSTRAINT orders_paid_when CHECK ((status IN ('paid', 'refunded')) = (paid_at IS NOT NULL)),
    FOREIGN KEY (event_id, organiser_id) REFERENCES events (id, organiser_id)
);
CREATE INDEX orders_due_to_expire ON orders (hold_expires_at) WHERE hold_expires_at IS NOT NULL;
CREATE INDEX orders_of_event ON orders (event_id, id DESC);
CREATE INDEX orders_of_buyer ON orders (event_id, email);
-- One pass, one order that holds or has bought something. After a cancelled one it may try again.
CREATE UNIQUE INDEX orders_one_live_per_pass ON orders (pass_id)
    WHERE pass_id IS NOT NULL AND status IN ('reserved', 'awaiting_payment', 'paid');

-- What was asked for and at which price. It outlives the hold: if the money arrives late, these
-- are the places to try again.
CREATE TABLE order_items (
    order_id uuid NOT NULL,
    event_id uuid NOT NULL,
    place integer NOT NULL,
    organiser_id uuid NOT NULL,
    price_kop bigint NOT NULL CONSTRAINT order_items_price_positive CHECK (price_kop > 0),
    fee_kop bigint NOT NULL CONSTRAINT order_items_fee_not_negative CHECK (fee_kop >= 0),
    PRIMARY KEY (order_id, place),
    FOREIGN KEY (order_id, organiser_id) REFERENCES orders (id, organiser_id) ON DELETE CASCADE,
    FOREIGN KEY (event_id, place) REFERENCES event_places (event_id, place)
);
CREATE INDEX order_items_of_place ON order_items (event_id, place);

ALTER TABLE event_places ADD CONSTRAINT event_places_order_id_fkey
    FOREIGN KEY (order_id) REFERENCES orders (id);

CREATE TABLE tickets (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    event_id uuid NOT NULL,
    order_id uuid NOT NULL,
    place integer NOT NULL,
    status text NOT NULL DEFAULT 'valid'
        CONSTRAINT tickets_status_known CHECK (status IN ('valid', 'used', 'void')),
    issued_at timestamptz NOT NULL DEFAULT now(),
    used_at timestamptz,
    voided_at timestamptz,
    CONSTRAINT tickets_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT tickets_used_when CHECK (status <> 'used' OR used_at IS NOT NULL),
    CONSTRAINT tickets_voided_when CHECK ((status = 'void') = (voided_at IS NOT NULL)),
    FOREIGN KEY (order_id, organiser_id) REFERENCES orders (id, organiser_id),
    FOREIGN KEY (order_id, place) REFERENCES order_items (order_id, place)
);
-- The rule everything else serves: one place, one ticket. Whatever the code gets wrong, the
-- second ticket for a seat cannot be written.
CREATE UNIQUE INDEX tickets_one_per_place ON tickets (event_id, place) WHERE status <> 'void';
CREATE INDEX tickets_of_order ON tickets (order_id, place);
"""

ACROSS = """
CREATE FUNCTION lookup.organiser_of_order(wanted uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$ SELECT organiser_id FROM orders WHERE id = wanted $$;

CREATE FUNCTION lookup.orders_due_to_expire(how_many integer)
RETURNS TABLE (organiser_id uuid, id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT o.organiser_id, o.id FROM orders o
    WHERE o.hold_expires_at <= now()
    ORDER BY o.hold_expires_at LIMIT how_many
$$;
"""


def upgrade() -> None:
    run_script(TABLES)
    for table in ("orders", "order_items", "tickets"):
        run_script(protect(table))
    run_script(
        grant(
            api={
                "orders": "SELECT, INSERT, UPDATE",
                "order_items": "SELECT, INSERT",
                "tickets": "SELECT, UPDATE",
            },
            worker={
                "orders": "SELECT, UPDATE",
                "order_items": "SELECT",
                "tickets": "SELECT, INSERT, UPDATE",
            },
        )
    )
    run_script(
        look_across(
            ACROSS,
            reads={"orders": "id, organiser_id, hold_expires_at"},
            api=["organiser_of_order(uuid)"],
            worker=["organiser_of_order(uuid)", "orders_due_to_expire(integer)"],
        )
    )


def downgrade() -> None:
    run_script(
        as_lookup(
            """
            DROP FUNCTION lookup.orders_due_to_expire(integer);
            DROP FUNCTION lookup.organiser_of_order(uuid);
            """
        )
    )
    run_script(
        """
        ALTER TABLE event_places DROP CONSTRAINT event_places_order_id_fkey;
        DROP TABLE tickets, order_items, orders;
        """
    )
