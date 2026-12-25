"""Halls, events and the places in them

A place has one row per event, a standing one too. Whoever wants places locks their rows, so two
buyers never wait for each other unless they want the same place, and there is no counter that
every sale of an event would have to change.
"""

from ticketing.db.migrations import run_script
from ticketing.db.migrations.access import as_lookup, grant, look_across, protect

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

TABLES = """
CREATE TABLE halls (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL REFERENCES organisers (id),
    name text NOT NULL CONSTRAINT halls_name_length CHECK (char_length(name) BETWEEN 1 AND 200),
    city text NOT NULL CONSTRAINT halls_city_length CHECK (char_length(city) BETWEEN 1 AND 100),
    address text NOT NULL
        CONSTRAINT halls_address_length CHECK (char_length(address) BETWEEN 1 AND 300),
    -- The sections as they were entered. core/plan.py turns them into numbered places.
    plan jsonb NOT NULL,
    capacity integer NOT NULL CONSTRAINT halls_capacity_positive CHECK (capacity > 0),
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT halls_one_per_name UNIQUE (organiser_id, name),
    CONSTRAINT halls_id_organiser UNIQUE (id, organiser_id)
);

CREATE TABLE events (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL REFERENCES organisers (id),
    hall_id uuid NOT NULL,
    title text NOT NULL CONSTRAINT events_title_length CHECK (char_length(title) BETWEEN 1 AND 200),
    description text NOT NULL DEFAULT ''
        CONSTRAINT events_description_length CHECK (char_length(description) <= 5000),
    starts_at timestamptz NOT NULL,
    sale_opens_at timestamptz NOT NULL,
    sale_closes_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'draft'
        CONSTRAINT events_status_known CHECK (status IN ('draft', 'published', 'cancelled')),
    waiting_room boolean NOT NULL DEFAULT false,
    -- How many people may choose places at the same time when there is a waiting room.
    shoppers integer NOT NULL DEFAULT 200
        CONSTRAINT events_shoppers_range CHECK (shoppers BETWEEN 1 AND 10000),
    max_places integer NOT NULL DEFAULT 6
        CONSTRAINT events_max_places_range CHECK (max_places BETWEEN 1 AND 20),
    -- The organiser's fee when the event was made. A later change does not reach old orders.
    fee_bps integer NOT NULL CONSTRAINT events_fee_range CHECK (fee_bps BETWEEN 0 AND 3000),
    created_at timestamptz NOT NULL DEFAULT now(),
    published_at timestamptz,
    cancelled_at timestamptz,
    CONSTRAINT events_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT events_sale_opens_closes_starts
        CHECK (sale_opens_at < sale_closes_at AND sale_closes_at <= starts_at),
    CONSTRAINT events_published_when CHECK (status = 'draft' OR published_at IS NOT NULL),
    CONSTRAINT events_cancelled_when CHECK ((status = 'cancelled') = (cancelled_at IS NOT NULL)),
    FOREIGN KEY (hall_id, organiser_id) REFERENCES halls (id, organiser_id)
);
CREATE INDEX events_of_organiser ON events (organiser_id, starts_at DESC, id DESC);
CREATE INDEX events_of_hall ON events (hall_id);
CREATE INDEX events_upcoming ON events (starts_at, id) WHERE status = 'published';

CREATE TABLE zones (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    event_id uuid NOT NULL,
    position smallint NOT NULL,
    name text NOT NULL CONSTRAINT zones_name_length CHECK (char_length(name) BETWEEN 1 AND 100),
    price_kop bigint NOT NULL
        CONSTRAINT zones_price_range CHECK (price_kop BETWEEN 100 AND 10000000),
    CONSTRAINT zones_one_per_name UNIQUE (event_id, name),
    CONSTRAINT zones_id_event UNIQUE (id, event_id),
    FOREIGN KEY (event_id, organiser_id) REFERENCES events (id, organiser_id) ON DELETE CASCADE
);

CREATE TABLE event_places (
    event_id uuid NOT NULL,
    place integer NOT NULL,
    organiser_id uuid NOT NULL,
    zone_id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT event_places_kind_known CHECK (kind IN ('seat', 'standing')),
    section text NOT NULL,
    -- Both null for standing room.
    row_label text,
    seat_label text,
    x integer NOT NULL,
    y integer NOT NULL,
    status text NOT NULL DEFAULT 'free' CONSTRAINT event_places_status_known
        CHECK (status IN ('free', 'held', 'sold', 'blocked')),
    -- The order that holds or bought it.
    order_id uuid,
    PRIMARY KEY (event_id, place),
    CONSTRAINT event_places_taken_by_an_order
        CHECK ((status IN ('held', 'sold')) = (order_id IS NOT NULL)),
    CONSTRAINT event_places_seat_has_a_label
        CHECK ((kind = 'seat') = (row_label IS NOT NULL AND seat_label IS NOT NULL)),
    FOREIGN KEY (event_id, organiser_id) REFERENCES events (id, organiser_id) ON DELETE CASCADE,
    FOREIGN KEY (zone_id, event_id) REFERENCES zones (id, event_id)
);
-- Read in order of place, best first, by whoever asks for "the best two in this zone".
CREATE INDEX event_places_free ON event_places (event_id, zone_id, place) WHERE status = 'free';
CREATE INDEX event_places_of_zone ON event_places (zone_id);
CREATE INDEX event_places_of_order ON event_places (order_id) WHERE order_id IS NOT NULL;
"""

ACROSS = """
-- A buyer names an event and no organiser. Drafts are not there for them.
CREATE FUNCTION lookup.organiser_of_event(event uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$ SELECT organiser_id FROM events WHERE id = event AND status <> 'draft' $$;

CREATE FUNCTION lookup.upcoming_events(
    in_city text, after_start timestamptz, after_id uuid, how_many integer
)
RETURNS TABLE (
    id uuid, title text, starts_at timestamptz, sale_opens_at timestamptz,
    sale_closes_at timestamptz, hall text, city text, address text, from_kop bigint
)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT e.id, e.title, e.starts_at, e.sale_opens_at, e.sale_closes_at, h.name, h.city, h.address,
           (SELECT min(z.price_kop) FROM zones z WHERE z.event_id = e.id)
    FROM events e JOIN halls h ON h.id = e.hall_id
    WHERE e.status = 'published' AND e.starts_at > now()
      AND (after_start IS NULL OR (e.starts_at, e.id) > (after_start, after_id))
      AND (in_city IS NULL OR h.city = in_city)
    ORDER BY e.starts_at, e.id
    LIMIT least(how_many, 100)
$$;
"""


def upgrade() -> None:
    run_script(TABLES)
    for table in ("halls", "events", "zones", "event_places"):
        run_script(protect(table))
    run_script(
        grant(
            api={
                "halls": "SELECT, INSERT, DELETE",
                "events": "SELECT, INSERT, UPDATE",
                "zones": "SELECT, INSERT, DELETE",
                "event_places": "SELECT, INSERT, UPDATE, DELETE",
            },
            worker={
                "halls": "SELECT",
                "events": "SELECT, UPDATE",
                "zones": "SELECT",
                "event_places": "SELECT, UPDATE",
            },
        )
    )
    run_script(
        look_across(
            ACROSS,
            reads={
                "events": "id, organiser_id, hall_id, title, status, starts_at, sale_opens_at,"
                " sale_closes_at",
                "halls": "id, name, city, address",
                "zones": "event_id, price_kop",
            },
            api=[
                "organiser_of_event(uuid)",
                "upcoming_events(text, timestamptz, uuid, integer)",
            ],
        )
    )


def downgrade() -> None:
    run_script(
        as_lookup(
            """
            DROP FUNCTION lookup.upcoming_events(text, timestamptz, uuid, integer);
            DROP FUNCTION lookup.organiser_of_event(uuid);
            """
        )
    )
    run_script(
        """
        DROP TABLE event_places, zones, events, halls;
        """
    )
