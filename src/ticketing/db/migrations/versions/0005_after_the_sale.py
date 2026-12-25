"""What follows a sale: fiscal receipts, letters and the door"""

from ticketing.db.migrations import run_script
from ticketing.db.migrations.access import as_lookup, grant, look_across, protect

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

TABLES = """
-- Receipts registered with the tax service through Checkbox. The id is also the receipt's id
-- there, and Checkbox refuses a second receipt with the same id, so a retry cannot make two.
-- Checkbox asks for a version 4 UUID, so this one key is random and not in order of time.
CREATE TABLE fiscal_receipts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    organiser_id uuid NOT NULL,
    order_id uuid NOT NULL,
    kind text NOT NULL
        CONSTRAINT fiscal_receipts_kind_known CHECK (kind IN ('sale', 'return')),
    -- The refund a return belongs to.
    refund_id uuid,
    status text NOT NULL DEFAULT 'requested' CONSTRAINT fiscal_receipts_status_known
        CHECK (status IN ('requested', 'sent', 'done', 'failed')),
    fiscal_code text,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz,
    failure text,
    created_at timestamptz NOT NULL DEFAULT now(),
    done_at timestamptz,
    CONSTRAINT fiscal_receipts_once UNIQUE NULLS NOT DISTINCT (order_id, kind, refund_id),
    CONSTRAINT fiscal_receipts_return_names_refund
        CHECK ((kind = 'return') = (refund_id IS NOT NULL)),
    CONSTRAINT fiscal_receipts_tried_until_answered
        CHECK ((status IN ('requested', 'sent')) = (next_attempt_at IS NOT NULL)),
    CONSTRAINT fiscal_receipts_done_when CHECK ((status = 'done') = (done_at IS NOT NULL)),
    FOREIGN KEY (order_id, organiser_id) REFERENCES orders (id, organiser_id),
    FOREIGN KEY (refund_id, organiser_id) REFERENCES refunds (id, organiser_id)
);
CREATE INDEX fiscal_receipts_of_refund ON fiscal_receipts (refund_id) WHERE refund_id IS NOT NULL;
CREATE INDEX fiscal_receipts_due ON fiscal_receipts (next_attempt_at)
    WHERE next_attempt_at IS NOT NULL;

CREATE TABLE letters (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT letters_kind_known
        CHECK (kind IN ('tickets', 'refunded', 'event_cancelled', 'invitation')),
    -- The order, refund or staff member it is about. One letter of a kind for each.
    about_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'waiting'
        CONSTRAINT letters_status_known CHECK (status IN ('waiting', 'sent', 'failed')),
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz,
    failure text,
    -- Moved on when it is asked for again. From here to sent_at is how long somebody waited.
    asked_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    CONSTRAINT letters_once UNIQUE (kind, about_id),
    CONSTRAINT letters_tried_while_waiting
        CHECK ((status = 'waiting') = (next_attempt_at IS NOT NULL)),
    CONSTRAINT letters_sent_when CHECK ((status = 'sent') = (sent_at IS NOT NULL)),
    FOREIGN KEY (organiser_id) REFERENCES organisers (id)
);
CREATE INDEX letters_of_organiser ON letters (organiser_id);
CREATE INDEX letters_due ON letters (next_attempt_at) WHERE next_attempt_at IS NOT NULL;

-- Every attempt to enter, the refused ones too.
CREATE TABLE scans (
    -- Made on the phone, so that a batch sent twice after a bad connection counts once.
    id uuid PRIMARY KEY,
    organiser_id uuid NOT NULL,
    event_id uuid NOT NULL,
    -- Null for a code that is not one of ours.
    ticket_id uuid,
    staff_id uuid NOT NULL,
    outcome text NOT NULL CONSTRAINT scans_outcome_known
        CHECK (outcome IN ('admitted', 'already_used', 'void', 'wrong_event', 'forged')),
    -- By the phone's clock for a scan made offline.
    scanned_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    offline boolean NOT NULL DEFAULT false,
    FOREIGN KEY (event_id, organiser_id) REFERENCES events (id, organiser_id),
    FOREIGN KEY (ticket_id, organiser_id) REFERENCES tickets (id, organiser_id),
    FOREIGN KEY (staff_id, organiser_id) REFERENCES staff (id, organiser_id)
);
CREATE INDEX scans_of_event ON scans (event_id, scanned_at DESC);
CREATE INDEX scans_of_ticket ON scans (ticket_id) WHERE ticket_id IS NOT NULL;
CREATE INDEX scans_of_staff ON scans (staff_id);
"""

ACROSS = """
CREATE FUNCTION lookup.fiscal_receipts_due(how_many integer)
RETURNS TABLE (organiser_id uuid, id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT f.organiser_id, f.id FROM fiscal_receipts f
    WHERE f.next_attempt_at <= now()
    ORDER BY f.next_attempt_at LIMIT how_many
$$;

CREATE FUNCTION lookup.letters_due(how_many integer)
RETURNS TABLE (organiser_id uuid, id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT l.organiser_id, l.id FROM letters l
    WHERE l.next_attempt_at <= now()
    ORDER BY l.next_attempt_at LIMIT how_many
$$;

-- How much of each kind of work should have been done five minutes ago.
CREATE FUNCTION lookup.overdue() RETURNS TABLE (kind text, how_many bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    WITH late AS (SELECT now() - interval '5 minutes' AS since)
    SELECT 'holds', count(*) FROM orders, late WHERE hold_expires_at < since
    UNION ALL SELECT 'payments', count(*) FROM payments, late WHERE next_check_at < since
    UNION ALL SELECT 'refunds', count(*) FROM refunds, late WHERE next_attempt_at < since
    UNION ALL
        SELECT 'fiscal_receipts', count(*) FROM fiscal_receipts, late WHERE next_attempt_at < since
    UNION ALL SELECT 'letters', count(*) FROM letters, late WHERE next_attempt_at < since
    UNION ALL
        SELECT 'callbacks', count(*) FROM provider_events, late
        WHERE handled_at IS NULL AND received_at < since
$$;
"""


def upgrade() -> None:
    run_script(TABLES)
    for table in ("fiscal_receipts", "letters", "scans"):
        run_script(protect(table))
    run_script(
        grant(
            api={
                "fiscal_receipts": "SELECT",
                "letters": "SELECT, INSERT, UPDATE",
                "scans": "SELECT, INSERT",
            },
            worker={
                "fiscal_receipts": "SELECT, INSERT, UPDATE",
                "letters": "SELECT, INSERT, UPDATE",
                "scans": "SELECT",
            },
        )
    )
    run_script("GRANT SELECT (handled_at, received_at) ON provider_events TO ticketing_lookup")
    run_script(
        look_across(
            ACROSS,
            reads={
                "fiscal_receipts": "id, organiser_id, next_attempt_at",
                "letters": "id, organiser_id, next_attempt_at",
            },
            worker=["fiscal_receipts_due(integer)", "letters_due(integer)", "overdue()"],
        )
    )


def downgrade() -> None:
    run_script(
        as_lookup(
            """
            DROP FUNCTION lookup.overdue();
            DROP FUNCTION lookup.letters_due(integer);
            DROP FUNCTION lookup.fiscal_receipts_due(integer);
            """
        )
    )
    run_script(
        """
        DROP TABLE scans, letters, fiscal_receipts;
        """
    )
