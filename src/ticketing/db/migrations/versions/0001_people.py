"""Organisers and their staff

An organiser is a tenant. Every table with an organiser_id has row-level security, so a query that
forgets its WHERE returns nothing instead of another organiser's rows. The policies bind the two
roles the program runs as, ticketing_api and ticketing_worker, and the owner, which only runs
migrations. What has to look across organisers is a function in the schema "lookup".
"""

from ticketing.db.migrations import run_script
from ticketing.db.migrations.access import as_lookup, grant, look_across, protect

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

TABLES = """
CREATE FUNCTION current_organiser() RETURNS uuid
LANGUAGE sql STABLE SET search_path = pg_catalog
AS $$ SELECT nullif(current_setting('app.organiser', true), '')::uuid $$;

CREATE TABLE organisers (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    name text NOT NULL
        CONSTRAINT organisers_name_length CHECK (char_length(name) BETWEEN 1 AND 200),
    -- The platform's fee on a ticket, in hundredths of a percent.
    fee_bps integer NOT NULL
        CONSTRAINT organisers_fee_at_most_30_percent CHECK (fee_bps BETWEEN 0 AND 3000),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE staff (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL REFERENCES organisers (id),
    email text NOT NULL
        CONSTRAINT staff_email_lower_case CHECK (email = lower(email))
        CONSTRAINT staff_email_length CHECK (char_length(email) BETWEEN 3 AND 254),
    name text NOT NULL CONSTRAINT staff_name_length CHECK (char_length(name) BETWEEN 1 AND 200),
    role text NOT NULL
        CONSTRAINT staff_role_known CHECK (role IN ('owner', 'manager', 'finance', 'door')),
    -- Null until the invitation is accepted.
    password_hash text,
    -- The invitation's token is derived from this number, so a new invitation ends the old one.
    invitation integer NOT NULL DEFAULT 1,
    -- Null once the invitation has been accepted.
    invitation_expires_at timestamptz,
    -- The second factor's secret, encrypted. Null if there is none.
    totp_secret bytea,
    -- Null until a first code has shown that the phone has the secret.
    totp_confirmed_at timestamptz,
    -- The time step of the last code used, so that no code works twice.
    totp_last_step bigint,
    disabled_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT staff_one_per_email UNIQUE (email),
    CONSTRAINT staff_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT staff_confirmed_factor_has_secret
        CHECK (totp_confirmed_at IS NULL OR totp_secret IS NOT NULL)
);
CREATE INDEX staff_of_organiser ON staff (organiser_id);

CREATE TABLE recovery_codes (
    staff_id uuid NOT NULL,
    organiser_id uuid NOT NULL,
    code_hash bytea NOT NULL,
    used_at timestamptz,
    PRIMARY KEY (staff_id, code_hash),
    FOREIGN KEY (staff_id, organiser_id) REFERENCES staff (id, organiser_id) ON DELETE CASCADE
);

CREATE TABLE sessions (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    organiser_id uuid NOT NULL,
    staff_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    last_used_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    -- When the second factor was last given. Null if the person has none.
    second_factor_at timestamptz,
    ended_at timestamptz,
    ended_because text CONSTRAINT sessions_ending_known CHECK (
        ended_because IN ('signed_out', 'token_reused', 'password_changed', 'access_changed')
    ),
    CONSTRAINT sessions_id_organiser UNIQUE (id, organiser_id),
    CONSTRAINT sessions_ended_for_a_reason CHECK ((ended_at IS NULL) = (ended_because IS NULL)),
    FOREIGN KEY (staff_id, organiser_id) REFERENCES staff (id, organiser_id) ON DELETE CASCADE
);
CREATE INDEX sessions_of_staff ON sessions (staff_id);

-- A refresh token works once and is replaced by the next. One that comes back after it was used
-- has been copied, and the session ends for whoever holds it.
CREATE TABLE refresh_tokens (
    token_hash bytea PRIMARY KEY,
    organiser_id uuid NOT NULL,
    session_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    used_at timestamptz,
    FOREIGN KEY (session_id, organiser_id) REFERENCES sessions (id, organiser_id) ON DELETE CASCADE
);
CREATE INDEX refresh_tokens_of_session ON refresh_tokens (session_id);

-- By month: old months are dropped whole, which costs nothing and leaves nothing to vacuum.
CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY,
    at timestamptz NOT NULL DEFAULT now(),
    organiser_id uuid NOT NULL,
    -- Null when the program did it by itself.
    staff_id uuid,
    action text NOT NULL,
    object_id text,
    details jsonb NOT NULL DEFAULT '{}',
    PRIMARY KEY (at, id)
) PARTITION BY RANGE (at);
CREATE INDEX audit_log_of_organiser ON audit_log (organiser_id, at DESC, id DESC);
"""

ACROSS = """
-- Whose staff member this is. Sign-in knows an email address and no organiser yet.
CREATE FUNCTION lookup.organiser_of_staff(address text) RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$ SELECT organiser_id FROM staff WHERE email = lower(address) $$;

-- For the jobs and the checks that go through everybody, one organiser at a time.
CREATE FUNCTION lookup.organisers() RETURNS SETOF uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public
AS $$ SELECT id FROM organisers ORDER BY id $$;
"""


def upgrade() -> None:
    run_script("CREATE SCHEMA lookup AUTHORIZATION ticketing_lookup")
    run_script(as_lookup("GRANT USAGE ON SCHEMA lookup TO ticketing_api, ticketing_worker;"))
    run_script(TABLES)
    run_script(protect("organisers", column="id"))
    for table in ("staff", "recovery_codes", "sessions", "refresh_tokens", "audit_log"):
        run_script(protect(table))
    run_script(
        grant(
            api={
                "organisers": "SELECT",
                "staff": "SELECT, INSERT, UPDATE",
                "recovery_codes": "SELECT, INSERT, UPDATE, DELETE",
                "sessions": "SELECT, INSERT, UPDATE",
                "refresh_tokens": "SELECT, INSERT, UPDATE",
                "audit_log": "SELECT, INSERT",
            },
            # The command line runs as the worker. It creates organisers with their owners, and
            # it lets an owner back in who has nobody else to ask.
            worker={
                "organisers": "SELECT, INSERT",
                "staff": "SELECT, INSERT, UPDATE",
                "sessions": "SELECT, UPDATE, DELETE",
                "audit_log": "SELECT, INSERT",
            },
        )
    )
    run_script(
        look_across(
            ACROSS,
            reads={"staff": "email, organiser_id", "organisers": "id"},
            api=["organiser_of_staff(text)"],
            worker=["organiser_of_staff(text)", "organisers()"],
        )
    )


def downgrade() -> None:
    run_script(as_lookup("DROP SCHEMA lookup CASCADE;"))
    run_script(
        """
        DROP TABLE audit_log, refresh_tokens, sessions, recovery_codes, staff, organisers;
        DROP FUNCTION current_organiser();
        """
    )
