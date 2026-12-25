"""The outbox, the partitions of it and of the audit log, and when the last backup was made

What has to happen after a change is written in the same transaction as the change. A separate
process hands it to RabbitMQ. So nothing is announced that did not happen, and nothing that
happened is forgotten when RabbitMQ is down.
"""

from ticketing.db.migrations import run_script

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

TABLES = """
-- Internal: it holds ids and no personal data, so it has grants and no row-level security.
CREATE TABLE outbox (
    id bigint GENERATED ALWAYS AS IDENTITY,
    at timestamptz NOT NULL DEFAULT now(),
    topic text NOT NULL,
    organiser_id uuid,
    object_id uuid,
    -- The trace the change was made in, so that what follows shows up in the same trace.
    trace_parent text,
    -- Whoever is handing it over has until then. If that process dies, another one takes it.
    claimed_until timestamptz,
    published_at timestamptz,
    PRIMARY KEY (at, id)
) PARTITION BY RANGE (at);
CREATE INDEX outbox_waiting ON outbox (at, id) WHERE published_at IS NULL;

GRANT INSERT ON outbox TO ticketing_api;
GRANT SELECT, INSERT, UPDATE ON outbox TO ticketing_worker;

-- scripts/backup.sh adds a line when a base backup is complete. A backup that quietly stopped
-- being made is noticed because this gets old.
CREATE TABLE base_backups (
    finished_at timestamptz PRIMARY KEY DEFAULT now(),
    label text NOT NULL,
    size_bytes bigint NOT NULL CONSTRAINT base_backups_not_empty CHECK (size_bytes > 0)
);
GRANT SELECT ON base_backups TO ticketing_worker;
"""

# A definer function of the owner's, the only one: creating and dropping tables is what no role
# the program runs as may do. The names of the tables are fixed here and cannot be passed in.
UPKEEP = """
CREATE FUNCTION keep_partitions(
    today date, outbox_days_ahead integer, outbox_days_kept integer,
    audit_months_ahead integer, audit_months_kept integer
) RETURNS TABLE (change text, partition text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public
AS $$
DECLARE
    first_day date;
    old record;
    waiting boolean;
BEGIN
    SET LOCAL lock_timeout = '2s';
    FOR i IN 0 .. outbox_days_ahead LOOP
        first_day := today + i;
        partition := 'outbox_' || to_char(first_day, 'YYYYMMDD');
        IF to_regclass('public.' || partition) IS NULL THEN
            EXECUTE format(
                'CREATE TABLE public.%I PARTITION OF public.outbox FOR VALUES FROM (%L) TO (%L)',
                partition, first_day::timestamp AT TIME ZONE 'UTC',
                (first_day + 1)::timestamp AT TIME ZONE 'UTC'
            );
            change := 'created'; RETURN NEXT;
        END IF;
    END LOOP;
    FOR i IN 0 .. audit_months_ahead LOOP
        first_day := (date_trunc('month', today::timestamp) + make_interval(months => i))::date;
        partition := 'audit_log_' || to_char(first_day, 'YYYYMM');
        IF to_regclass('public.' || partition) IS NULL THEN
            EXECUTE format(
                'CREATE TABLE public.%I PARTITION OF public.audit_log FOR VALUES FROM (%L) TO (%L)',
                partition, first_day::timestamp AT TIME ZONE 'UTC',
                (first_day + interval '1 month')::timestamp AT TIME ZONE 'UTC'
            );
            change := 'created'; RETURN NEXT;
        END IF;
    END LOOP;
    FOR old IN
        SELECT c.relname AS name, p.relname AS parent FROM pg_inherits i
        JOIN pg_class c ON c.oid = i.inhrelid JOIN pg_class p ON p.oid = i.inhparent
        WHERE i.inhparent IN ('public.outbox'::regclass, 'public.audit_log'::regclass)
          AND right(c.relname, -length(p.relname) - 1) < CASE p.relname
              WHEN 'outbox' THEN to_char(today - outbox_days_kept, 'YYYYMMDD')
              ELSE to_char(today - make_interval(months => audit_months_kept), 'YYYYMM') END
        ORDER BY c.relname
    LOOP
        partition := old.name;
        waiting := false;
        IF old.parent = 'outbox' THEN
            EXECUTE format(
                'SELECT EXISTS (SELECT FROM public.%I WHERE published_at IS NULL)', old.name
            ) INTO waiting;
        END IF;
        -- What was never handed over is not thrown away, however old it is.
        IF waiting THEN
            change := 'kept, not handed over'; RETURN NEXT;
        ELSE
            EXECUTE format('DROP TABLE public.%I', old.name);
            change := 'dropped'; RETURN NEXT;
        END IF;
    END LOOP;
END
$$;
REVOKE ALL ON FUNCTION keep_partitions(date, integer, integer, integer, integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION keep_partitions(date, integer, integer, integer, integer)
    TO ticketing_worker;

-- The last day each partitioned table has room for.
CREATE FUNCTION partitions_until() RETURNS TABLE (parent text, until date)
LANGUAGE sql STABLE SET search_path = pg_catalog, public
AS $$
    SELECT p.relname, max(CASE p.relname
        WHEN 'outbox' THEN to_date(right(c.relname, 8), 'YYYYMMDD')
        ELSE (to_date(right(c.relname, 6), 'YYYYMM') + interval '1 month - 1 day')::date END)
    FROM pg_inherits i
    JOIN pg_class c ON c.oid = i.inhrelid JOIN pg_class p ON p.oid = i.inhparent
    WHERE i.inhparent IN ('public.outbox'::regclass, 'public.audit_log'::regclass)
    GROUP BY p.relname
$$;
"""


def upgrade() -> None:
    run_script(TABLES)
    run_script(UPKEEP)
    run_script("SELECT keep_partitions(current_date, 14, 7, 2, 24)")


def downgrade() -> None:
    run_script(
        """
        DROP TABLE base_backups;
        DROP FUNCTION partitions_until();
        DROP FUNCTION keep_partitions(date, integer, integer, integer, integer);
        DROP TABLE outbox;
        DO $$ DECLARE old record; BEGIN
            FOR old IN SELECT inhrelid::regclass AS name FROM pg_inherits
                WHERE inhparent = 'audit_log'::regclass
            LOOP EXECUTE 'DROP TABLE ' || old.name; END LOOP;
        END $$;
        """
    )
