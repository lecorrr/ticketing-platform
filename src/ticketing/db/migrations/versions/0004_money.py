"""Payments, refunds and the ledger"""

from ticketing.db.migrations import run_script
from ticketing.db.migrations.access import as_lookup, grant, look_across, protect

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLES = """
CREATE TABLE payments (
    -- Also the order number the provider gets from us.
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    order_id uuid NOT NULL,
    provider text NOT NULL
        CONSTRAINT payments_provider_known CHECK (provider IN ('liqpay', 'monobank')),
    status text NOT NULL DEFAULT 'created' CONSTRAINT payments_status_known
        CHECK (status IN ('created', 'pending', 'succeeded', 'failed', 'expired')),
    amount_kop bigint NOT NULL CONSTRAINT payments_amount_positive CHECK (amount_kop > 0),
    -- The provider's own number for it. Null until the provider has told us.
    provider_ref text,
    -- Where the buyer pays, for a provider that makes a page per payment.
    page_url text,
    failure text,
    -- What has been promised back so far. The check below is what stops two refunds at the same
    -- moment from adding up to more than was paid.
    refund_kop bigint NOT NULL DEFAULT 0,
    -- When to ask the provider about it if no callback comes. Null once there is an answer.
    next_check_at timestamptz,
    checks integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    succeeded_at timestamptz,
    CONSTRAINT payments_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT payments_refund_within_amount CHECK (refund_kop BETWEEN 0 AND amount_kop),
    CONSTRAINT payments_checked_until_answered
        CHECK ((status IN ('created', 'pending')) = (next_check_at IS NOT NULL)),
    CONSTRAINT payments_succeeded_when CHECK ((status = 'succeeded') = (succeeded_at IS NOT NULL)),
    FOREIGN KEY (order_id, organiser_id) REFERENCES orders (id, organiser_id)
);
CREATE UNIQUE INDEX payments_one_per_provider_ref ON payments (provider, provider_ref)
    WHERE provider_ref IS NOT NULL;
-- Pressing "pay" twice opens the same payment again.
CREATE UNIQUE INDEX payments_one_open_per_provider ON payments (order_id, provider)
    WHERE status IN ('created', 'pending');
CREATE INDEX payments_of_order ON payments (order_id);
CREATE INDEX payments_due_for_check ON payments (next_check_at) WHERE next_check_at IS NOT NULL;
-- For the nightly comparison with the providers' own lists.
CREATE INDEX payments_by_success ON payments (succeeded_at) WHERE succeeded_at IS NOT NULL;

CREATE TABLE refunds (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    payment_id uuid NOT NULL,
    order_id uuid NOT NULL,
    status text NOT NULL DEFAULT 'requested' CONSTRAINT refunds_status_known
        CHECK (status IN ('requested', 'sent', 'succeeded', 'failed')),
    reason text NOT NULL CONSTRAINT refunds_reason_known CHECK (
        reason IN ('buyer_request', 'event_cancelled', 'late_payment', 'paid_twice', 'wrong_amount')
    ),
    -- The places whose tickets it gives back. Empty for money that never bought a ticket.
    places integer[] NOT NULL DEFAULT '{}',
    tickets_kop bigint NOT NULL
        CONSTRAINT refunds_tickets_positive CHECK (tickets_kop > 0),
    fee_kop bigint NOT NULL CONSTRAINT refunds_fee_not_negative CHECK (fee_kop >= 0),
    amount_kop bigint GENERATED ALWAYS AS (tickets_kop + fee_kop) STORED,
    -- Null when the program decided it.
    requested_by uuid,
    idempotency_key uuid,
    attempts integer NOT NULL DEFAULT 0,
    next_attempt_at timestamptz,
    failure text,
    created_at timestamptz NOT NULL DEFAULT now(),
    succeeded_at timestamptz,
    CONSTRAINT refunds_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT refunds_one_per_idempotency_key UNIQUE (order_id, idempotency_key),
    CONSTRAINT refunds_tried_until_answered
        CHECK ((status IN ('requested', 'sent')) = (next_attempt_at IS NOT NULL)),
    CONSTRAINT refunds_succeeded_when CHECK ((status = 'succeeded') = (succeeded_at IS NOT NULL)),
    FOREIGN KEY (payment_id, organiser_id) REFERENCES payments (id, organiser_id),
    FOREIGN KEY (order_id, organiser_id) REFERENCES orders (id, organiser_id)
);
CREATE INDEX refunds_of_payment ON refunds (payment_id);
CREATE INDEX refunds_due ON refunds (next_attempt_at) WHERE next_attempt_at IS NOT NULL;
-- Neither provider takes an idempotency key for a refund. With one at a time in flight, the total
-- the provider reports tells whether a refund whose answer was lost went through.
CREATE UNIQUE INDEX refunds_one_in_flight_per_payment ON refunds (payment_id)
    WHERE status = 'sent';

-- What the providers called back with, as it arrived and after its signature was checked.
CREATE TABLE provider_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    provider text NOT NULL,
    body text NOT NULL,
    -- A provider repeats a callback until it hears "200".
    body_hash bytea NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    handled_at timestamptz,
    CONSTRAINT provider_events_once UNIQUE (provider, body_hash)
);
CREATE INDEX provider_events_waiting ON provider_events (id) WHERE handled_at IS NULL;

CREATE TABLE ledger_transactions (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    event_id uuid NOT NULL,
    kind text NOT NULL CONSTRAINT ledger_transactions_kind_known
        CHECK (kind IN ('sale', 'refund', 'unmatched', 'unmatched_refund')),
    payment_id uuid NOT NULL,
    refund_id uuid,
    booked_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT ledger_transactions_id_organiser UNIQUE (id, organiser_id),
    -- Whatever is retried, each thing is booked once.
    CONSTRAINT ledger_transactions_once UNIQUE NULLS NOT DISTINCT (kind, payment_id, refund_id),
    CONSTRAINT ledger_transactions_refund_named
        CHECK ((kind IN ('refund', 'unmatched_refund')) = (refund_id IS NOT NULL)),
    FOREIGN KEY (event_id, organiser_id) REFERENCES events (id, organiser_id),
    FOREIGN KEY (payment_id, organiser_id) REFERENCES payments (id, organiser_id),
    FOREIGN KEY (refund_id, organiser_id) REFERENCES refunds (id, organiser_id)
);
CREATE INDEX ledger_transactions_of_event ON ledger_transactions (organiser_id, event_id);
CREATE INDEX ledger_transactions_of_payment ON ledger_transactions (payment_id);
CREATE INDEX ledger_transactions_of_refund ON ledger_transactions (refund_id)
    WHERE refund_id IS NOT NULL;

CREATE TABLE ledger_entries (
    transaction_id uuid NOT NULL,
    account text NOT NULL CONSTRAINT ledger_entries_account_known CHECK (
        account IN ('provider:liqpay', 'provider:monobank', 'organiser', 'fees', 'buyers')
    ),
    organiser_id uuid NOT NULL,
    amount_kop bigint NOT NULL CONSTRAINT ledger_entries_not_zero CHECK (amount_kop <> 0),
    PRIMARY KEY (transaction_id, account),
    FOREIGN KEY (transaction_id, organiser_id) REFERENCES ledger_transactions (id, organiser_id)
);

CREATE FUNCTION refuse_unbalanced_transaction() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, public
AS $$
DECLARE
    wanted uuid := to_jsonb(NEW) ->> TG_ARGV[0];
    total bigint;
BEGIN
    SELECT sum(amount_kop) INTO total FROM ledger_entries WHERE transaction_id = wanted;
    IF total IS DISTINCT FROM 0 THEN
        RAISE EXCEPTION 'ledger transaction % does not add up to zero', wanted
            USING ERRCODE = 'check_violation', CONSTRAINT = 'ledger_balanced';
    END IF;
    RETURN NULL;
END
$$;
-- Both are checked at commit, when all the entries are there. The first catches a transaction
-- without entries, the second an entry added to it later.
CREATE CONSTRAINT TRIGGER ledger_transactions_balanced
    AFTER INSERT ON ledger_transactions DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION refuse_unbalanced_transaction('id');
CREATE CONSTRAINT TRIGGER ledger_entries_balanced
    AFTER INSERT ON ledger_entries DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION refuse_unbalanced_transaction('transaction_id');
"""

ACROSS = """
CREATE FUNCTION lookup.organiser_of_payment(wanted uuid) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$ SELECT organiser_id FROM payments WHERE id = wanted $$;

CREATE FUNCTION lookup.payments_due_for_check(how_many integer)
RETURNS TABLE (organiser_id uuid, id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT p.organiser_id, p.id FROM payments p
    WHERE p.next_check_at <= now()
    ORDER BY p.next_check_at LIMIT how_many
$$;

CREATE FUNCTION lookup.refunds_due(how_many integer)
RETURNS TABLE (organiser_id uuid, id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT r.organiser_id, r.id FROM refunds r
    WHERE r.next_attempt_at <= now()
    ORDER BY r.next_attempt_at LIMIT how_many
$$;

-- Cancelled events with orders that have not been dealt with yet.
CREATE FUNCTION lookup.events_to_refund()
RETURNS TABLE (organiser_id uuid, id uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
    SELECT e.organiser_id, e.id FROM events e
    WHERE e.status = 'cancelled' AND EXISTS (
        SELECT FROM orders o
        WHERE o.event_id = e.id AND o.status IN ('reserved', 'awaiting_payment', 'paid')
    )
$$;
"""


def upgrade() -> None:
    run_script(TABLES)
    for table in ("payments", "refunds", "ledger_transactions", "ledger_entries"):
        run_script(protect(table))
    run_script(
        grant(
            api={
                "payments": "SELECT, INSERT, UPDATE",
                "refunds": "SELECT, INSERT",
                # It can hand a callback in. It cannot read what others handed in.
                "provider_events": "INSERT",
                "ledger_transactions": "SELECT",
                "ledger_entries": "SELECT",
            },
            # Nobody may change or delete what is in the ledger. A mistake is corrected by
            # booking the opposite.
            worker={
                "payments": "SELECT, UPDATE",
                "refunds": "SELECT, INSERT, UPDATE",
                "provider_events": "SELECT, UPDATE, DELETE",
                "ledger_transactions": "SELECT, INSERT",
                "ledger_entries": "SELECT, INSERT",
            },
        )
    )
    # For "try again" after a refund failed. What was refunded and to whom stays as it is.
    run_script("GRANT UPDATE (status, next_attempt_at) ON refunds TO ticketing_api")
    run_script("GRANT SELECT (event_id, status) ON orders TO ticketing_lookup")
    run_script(
        look_across(
            ACROSS,
            reads={
                "payments": "id, organiser_id, next_check_at",
                "refunds": "id, organiser_id, next_attempt_at",
            },
            worker=[
                "events_to_refund()",
                "organiser_of_payment(uuid)",
                "payments_due_for_check(integer)",
                "refunds_due(integer)",
            ],
        )
    )


def downgrade() -> None:
    run_script(
        as_lookup(
            """
            DROP FUNCTION lookup.events_to_refund();
            DROP FUNCTION lookup.refunds_due(integer);
            DROP FUNCTION lookup.payments_due_for_check(integer);
            DROP FUNCTION lookup.organiser_of_payment(uuid);
            """
        )
    )
    run_script(
        """
        DROP TABLE ledger_entries, ledger_transactions, provider_events, refunds, payments;
        DROP FUNCTION refuse_unbalanced_transaction();
        """
    )
