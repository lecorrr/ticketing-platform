"""What the database refuses by itself, whatever the program gets wrong."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID, uuid4

import asyncpg
import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import Connection

from simulators.organiser import Organiser as ApiOrganiser
from tests.integration.conftest import SERVICES, NewOrganiser
from tests.support.people import PASSWORD
from tests.support.sales import Shop
from tests.support.settings import DATABASE
from tests.support.shows import put_on
from tests.support.simulators import Providers
from ticketing.container import Container
from ticketing.db import reports
from ticketing.db.engine import open_engine
from ticketing.db.migrations import config_for, upgrade
from ticketing.db.models import Base

# For every CHECK: a change to some row that breaks this rule and no other.
BROKEN = {
    "base_backups_not_empty": "base_backups SET size_bytes = 0",
    "event_places_kind_known": "event_places SET kind = 'lap' WHERE kind = 'standing'",
    "event_places_seat_has_a_label": "event_places SET seat_label = NULL WHERE kind = 'seat'",
    "event_places_status_known": "event_places SET status = 'lost' WHERE status = 'free'",
    "event_places_taken_by_an_order": "event_places SET status = 'sold' WHERE status = 'free'",
    "events_cancelled_when": "events SET cancelled_at = now()",
    "events_description_length": "events SET description = repeat('x', 5001)",
    "events_fee_range": "events SET fee_bps = 3001",
    "events_max_places_range": "events SET max_places = 21",
    "events_published_when": "events SET published_at = NULL WHERE status = 'published'",
    "events_sale_opens_closes_starts": "events SET sale_closes_at = starts_at + interval '1 s'",
    "events_shoppers_range": "events SET shoppers = 0",
    "events_status_known": "events SET status = 'postponed'",
    "events_title_length": "events SET title = ''",
    "fiscal_receipts_done_when": "fiscal_receipts SET done_at = NULL WHERE status = 'done'",
    "fiscal_receipts_kind_known": "fiscal_receipts SET kind = 'gift' WHERE kind = 'sale'",
    "fiscal_receipts_return_names_refund": "fiscal_receipts SET kind = 'return'"
    " WHERE kind = 'sale'",
    "fiscal_receipts_status_known": "fiscal_receipts SET status = 'lost', done_at = NULL",
    "fiscal_receipts_tried_until_answered": "fiscal_receipts SET next_attempt_at = now()"
    " WHERE status = 'done'",
    "halls_address_length": "halls SET address = ''",
    "halls_capacity_positive": "halls SET capacity = 0",
    "halls_city_length": "halls SET city = ''",
    "halls_name_length": "halls SET name = repeat('x', 201)",
    "ledger_entries_account_known": "ledger_entries SET account = 'pocket'",
    "ledger_entries_not_zero": "ledger_entries SET amount_kop = 0",
    "ledger_transactions_kind_known": "ledger_transactions SET kind = 'gift' WHERE kind = 'sale'",
    "ledger_transactions_refund_named": "ledger_transactions SET refund_id = NULL"
    " WHERE kind = 'refund'",
    "offsite_copy_only_row": "offsite_copy SET only_row = false",
    "letters_kind_known": "letters SET kind = 'advert'",
    "letters_sent_when": "letters SET sent_at = now() WHERE status = 'waiting'",
    "letters_status_known": "letters SET status = 'lost', next_attempt_at = NULL"
    " WHERE status = 'waiting'",
    "letters_tried_while_waiting": "letters SET next_attempt_at = NULL WHERE status = 'waiting'",
    "order_items_fee_not_negative": "order_items SET fee_kop = -1",
    "order_items_price_positive": "order_items SET price_kop = 0",
    "orders_buyer_name_length": "orders SET buyer_name = ''",
    "orders_email_length": "orders SET email = 'a'",
    "orders_email_lower_case": "orders SET email = 'Buyer@example.com'",
    "orders_fee_not_negative": "orders SET fee_kop = -1",
    "orders_hold_while_unpaid": "orders SET hold_expires_at = now() WHERE status = 'paid'",
    "orders_language_known": "orders SET language = 'fr'",
    "orders_number_shape": "orders SET number = 'ILOU-0000'",
    "orders_paid_when": "orders SET paid_at = NULL WHERE status = 'paid'",
    "orders_status_known": "orders SET status = 'lost', paid_at = NULL WHERE status = 'paid'",
    "orders_tickets_positive": "orders SET tickets_kop = 0",
    "organisers_fee_at_most_30_percent": "organisers SET fee_bps = 3001",
    "organisers_name_length": "organisers SET name = ''",
    "payments_amount_positive": "payments SET amount_kop = 0, refund_kop = 0",
    "payments_checked_until_answered": "payments SET next_check_at = now()"
    " WHERE status = 'succeeded'",
    "payments_provider_known": "payments SET provider = 'cash'",
    "payments_refund_within_amount": "payments SET refund_kop = amount_kop + 1",
    "payments_status_known": "payments SET status = 'lost', succeeded_at = NULL",
    "payments_succeeded_when": "payments SET succeeded_at = NULL WHERE status = 'succeeded'",
    "refunds_fee_not_negative": "refunds SET fee_kop = -1",
    "refunds_reason_known": "refunds SET reason = 'mood'",
    "refunds_status_known": "refunds SET status = 'lost', succeeded_at = NULL",
    "refunds_succeeded_when": "refunds SET succeeded_at = NULL WHERE status = 'succeeded'",
    "refunds_tickets_positive": "refunds SET tickets_kop = 0",
    "refunds_tried_until_answered": "refunds SET next_attempt_at = now()"
    " WHERE status = 'succeeded'",
    "scans_outcome_known": "scans SET outcome = 'waved_through'",
    "sessions_ended_for_a_reason": "sessions SET ended_at = now() WHERE ended_at IS NULL",
    "sessions_ending_known": "sessions SET ended_at = now(), ended_because = 'boredom'",
    "staff_confirmed_factor_has_secret": "staff SET totp_confirmed_at = now(), totp_secret = NULL",
    "staff_email_length": "staff SET email = 'a'",
    "staff_email_lower_case": "staff SET email = 'Staff@example.com'",
    "staff_name_length": "staff SET name = ''",
    "staff_role_known": "staff SET role = 'king'",
    "tickets_status_known": "tickets SET status = 'lost' WHERE status = 'valid'",
    "tickets_used_when": "tickets SET status = 'used', used_at = NULL WHERE status = 'valid'",
    "tickets_voided_when": "tickets SET voided_at = NULL WHERE status = 'void'",
    "zones_name_length": "zones SET name = ''",
    "zones_price_range": "zones SET price_kop = 99",
}

# For every UNIQUE: the table, and what of a copy is different. The rest stays the same.
TWICE: dict[str, tuple[str, dict[str, str]]] = {
    "fiscal_receipts_once": ("fiscal_receipts", {"id": "gen_random_uuid()"}),
    "halls_one_per_name": ("halls", {"id": "uuidv7()"}),
    "ledger_transactions_once": ("ledger_transactions", {"id": "uuidv7()"}),
    "letters_once": ("letters", {"id": "uuidv7()"}),
    "orders_one_live_per_pass": (
        "orders WHERE pass_id IS NOT NULL",
        {"id": "uuidv7()", "number": "'2222-2222'", "idempotency_key": "gen_random_uuid()"},
    ),
    "orders_one_per_idempotency_key": (
        "orders WHERE pass_id IS NULL",
        {"id": "uuidv7()", "number": "'3333-3333'"},
    ),
    "orders_one_per_number": (
        "orders WHERE pass_id IS NULL",
        {"id": "uuidv7()", "idempotency_key": "gen_random_uuid()"},
    ),
    "payments_one_open_per_provider": (
        "payments",
        {
            "id": "uuidv7()",
            "provider_ref": "NULL",
            "status": "unnest(ARRAY['created', 'pending'])",
            "succeeded_at": "NULL",
            "next_check_at": "now()",
        },
    ),
    "payments_one_per_provider_ref": (
        "payments WHERE provider_ref IS NOT NULL",
        {"id": "uuidv7()"},
    ),
    "provider_events_once": ("provider_events", {}),
    "refunds_one_in_flight_per_payment": (
        "refunds",
        {
            "id": "unnest(ARRAY[gen_random_uuid(), gen_random_uuid()])",
            "idempotency_key": "gen_random_uuid()",
            "status": "'sent'",
            "succeeded_at": "NULL",
            "next_attempt_at": "now()",
        },
    ),
    "refunds_one_per_idempotency_key": (
        "refunds WHERE idempotency_key IS NOT NULL",
        {"id": "uuidv7()"},
    ),
    "staff_one_per_email": ("staff", {"id": "uuidv7()"}),
    "tickets_one_per_place": ("tickets WHERE status = 'valid'", {"id": "uuidv7()"}),
    "zones_one_per_name": ("zones", {"id": "uuidv7()"}),
}

# For every rule of `ticketing verify`: how the books could come to break it.
CORRUPTED = {
    "a sold place has no ticket of the order that bought it": "DELETE FROM tickets",
    "a ticket is good for a place that is not sold to its order": "UPDATE event_places"
    " SET status = 'free', order_id = NULL WHERE status = 'sold'",
    "a place is held for an order that does not hold": "UPDATE event_places"
    " SET status = 'held' WHERE status = 'sold'",
    "an order that holds lacks some of its places": "UPDATE event_places"
    " SET status = 'free', order_id = NULL WHERE status = 'held'",
    "places are held an hour after the time ran out": "UPDATE orders"
    " SET hold_expires_at = now() - interval '61 minutes' WHERE hold_expires_at IS NOT NULL",
    "an order's sum is not the sum of its places": "UPDATE orders SET fee_kop = fee_kop + 1",
    "an order is paid and there is no sale in the ledger": "DELETE FROM ledger_transactions"
    " WHERE kind = 'sale'",
    "money arrived and the ledger does not say what for": "DELETE FROM ledger_transactions"
    " WHERE kind = 'sale'",
    "the ledger has another amount at the provider than the payment less its refunds": "UPDATE"
    " ledger_entries SET amount_kop = amount_kop - 1 WHERE account LIKE 'provider:%'",
    "a refund went through and is not in the ledger": "DELETE FROM ledger_transactions"
    " WHERE kind = 'refund'",
    "money for no order is neither back nor on its way back": "UPDATE ledger_transactions"
    " SET kind = 'unmatched' WHERE kind = 'sale'",
    "what a payment promises back is not the sum of its refunds": "UPDATE payments"
    " SET refund_kop = refund_kop - 1 WHERE refund_kop > 0",
    "a ledger transaction does not add up to zero": "UPDATE ledger_entries"
    " SET amount_kop = amount_kop + 1 WHERE account = 'fees'",
    "a paid order has no fiscal receipt, not even a requested one": "DELETE FROM fiscal_receipts",
}


@pytest.fixture(scope="module")
async def full(
    superuser: asyncpg.Connection,
    new_organiser: NewOrganiser,
    api: Any,
    worker: Container,
    all_providers: Providers,
) -> AsyncIterator[asyncpg.Connection]:
    """A database with something in every table, nearly all of it written by the program."""
    organiser = await new_organiser()
    shop = Shop(api, worker, all_providers)
    show = await put_on(organiser)
    purchase = await shop.buy(show, [1, 2], email="full@example.com")
    assert (await purchase.refund([2])).status_code == 202
    await worker.refunds.send_due()
    [receipt, *_] = (await purchase.own())["receipts"]
    for _ in range(2):  # hands it in, then asks what the tax service said
        await worker.fiscal.register(organiser.id, UUID(receipt["id"]))
    popular = await put_on(organiser, waiting_room=True)
    visitor = (await api.post(f"/v1/events/{popular.id}/queue")).json()["visitor"]
    turn = (await api.get(f"/v1/events/{popular.id}/queue/{visitor}")).json()
    await shop.hold(popular, [3], visitor_pass=turn["visitor_pass"])
    now = worker.clock().isoformat()
    scans = [{"id": str(uuid4()), "scanned_at": now, "code": "T1.nonsense"}]
    scanned = await organiser.owner.post(f"/v1/door/events/{show.id}/scans", {"scans": scans})
    assert scanned.status_code == 200, scanned.text
    email = f"{uuid4().hex}@example.com"
    invitation = await worker.accounts.create_organiser(
        organiser_id=uuid4(), name="Enrolled", fee_bps=0, email=email, owner="Ivan"
    )
    await ApiOrganiser.enrol(api, invitation=invitation, email=email, password=PASSWORD)
    # As scripts/backup.sh does it.
    await superuser.execute("INSERT INTO base_backups (label, size_bytes) VALUES ('full', 1)")
    await superuser.execute("INSERT INTO offsite_copy (sent_at) VALUES (now())")
    yield superuser
    # They belong to no organiser, so other tests would find them.
    await superuser.execute("DELETE FROM base_backups; DELETE FROM offsite_copy")


async def refused(connection: asyncpg.Connection, statement: str) -> str:
    """Which rule stops this statement. Nothing of it stays."""
    transaction = connection.transaction()
    await transaction.start()
    try:
        done = await connection.execute(statement)
    except asyncpg.IntegrityConstraintViolationError as error:
        return str(error.constraint_name)
    finally:
        await transaction.rollback()
    raise AssertionError(f"not refused: {done}")


async def rules(connection: asyncpg.Connection, kinds: str) -> set[str]:
    rows = await connection.fetch(
        """
        SELECT c.conname FROM pg_constraint c
        JOIN pg_class t ON t.oid = c.conrelid
        WHERE t.relnamespace = 'public'::regnamespace AND NOT t.relispartition
          AND c.contype = ANY (string_to_array($1, NULL)::"char"[])
        """,
        kinds,
    )
    return {row["conname"] for row in rows}


async def test_every_check_has_a_test(superuser: asyncpg.Connection) -> None:
    assert await rules(superuser, "c") == BROKEN.keys()


@pytest.mark.parametrize("rule", BROKEN)
async def test_a_row_that_breaks_a_rule_is_refused(full: asyncpg.Connection, rule: str) -> None:
    assert await refused(full, f"UPDATE {BROKEN[rule]}") == rule


def test_everything_that_verify_looks_for_has_a_test() -> None:
    assert reports.BROKEN.keys() == CORRUPTED.keys()


@pytest.mark.parametrize("rule", CORRUPTED)
async def test_verify_finds_corrupted_books(full: asyncpg.Connection, rule: str) -> None:
    assert not await full.fetch(reports.BROKEN[rule])
    transaction = full.transaction()
    await transaction.start()
    try:
        # Foreign keys and triggers would not let this happen.
        await full.execute("SET LOCAL session_replication_role = replica")
        await full.execute(CORRUPTED[rule])
        assert await full.fetch(reports.BROKEN[rule])
    finally:
        await transaction.rollback()


async def test_every_unique_rule_has_a_test(superuser: asyncpg.Connection) -> None:
    rows = await superuser.fetch(
        """
        SELECT i.relname FROM pg_index x JOIN pg_class i ON i.oid = x.indexrelid
        WHERE i.relnamespace = 'public'::regnamespace AND NOT i.relispartition
          AND x.indisunique AND NOT x.indisprimary
        """
    )
    # Those with the organiser or event in them only serve foreign keys. An id is unique anyway.
    pointed_at = {name for (name,) in rows if name.endswith(("_id_organiser", "_id_event"))}
    assert {name for (name,) in rows} - pointed_at == TWICE.keys()


@pytest.mark.parametrize("rule", TWICE)
async def test_what_may_exist_once_cannot_be_written_twice(
    full: asyncpg.Connection, rule: str
) -> None:
    source, changes = TWICE[rule]
    table, _, _ = source.partition(" ")
    columns = await full.fetch(
        """
        SELECT attname FROM pg_attribute
        WHERE attrelid = $1::regclass AND attnum > 0 AND NOT attisdropped
          AND attgenerated = '' AND attidentity = ''
        """,
        table,
    )
    names = [row["attname"] for row in columns]
    values = ", ".join(changes.get(name, name) for name in names)
    # All of it is from the table above and the catalogue.
    copy = f"INSERT INTO {table} ({', '.join(names)}) SELECT {values} FROM {source}"  # noqa: S608
    assert await refused(full, copy) == rule


async def test_nothing_is_attached_to_somebody_elses(full: asyncpg.Connection) -> None:
    """Foreign keys carry the organiser along, so not even a bug can sell one organiser's seat in
    another one's order."""
    keys = await full.fetch(
        """
        SELECT t.relname, c.conname FROM pg_constraint c JOIN pg_class t ON t.oid = c.conrelid
        WHERE c.contype = 'f' AND t.relnamespace = 'public'::regnamespace
          AND pg_get_constraintdef(c.oid) LIKE 'FOREIGN KEY (%organiser_id) REFERENCES%'
          AND c.confrelid <> 'organisers'::regclass
        """
    )
    assert len(keys) >= 15
    for table in {row["relname"] for row in keys}:
        stopped = await refused(
            full,
            f"""
            WITH other AS (
                INSERT INTO organisers (name, fee_bps) VALUES ('Other', 0) RETURNING id
            )
            UPDATE {table} SET organiser_id = other.id FROM other
            """,  # noqa: S608 - a name from the catalogue
        )
        assert stopped.endswith("organiser_id_fkey"), stopped


@pytest.mark.parametrize("amounts", [{}, {"fees": 1}, {"fees": 5, "buyers": -4}])
async def test_the_books_balance_or_are_not_written(
    full: asyncpg.Connection, amounts: dict[str, int]
) -> None:
    async def book() -> None:
        async with full.transaction():
            made = await full.fetchrow(
                """
                INSERT INTO ledger_transactions (organiser_id, event_id, payment_id, kind)
                SELECT organiser_id, event_id, payment_id, 'unmatched' FROM ledger_transactions
                WHERE kind = 'sale' LIMIT 1 RETURNING id, organiser_id
                """
            )
            assert made is not None
            for account, amount_kop in amounts.items():
                await full.execute(
                    """
                    INSERT INTO ledger_entries (transaction_id, organiser_id, account, amount_kop)
                    VALUES ($1, $2, $3, $4)
                    """,
                    *made,
                    account,
                    amount_kop,
                )

    with pytest.raises(asyncpg.CheckViolationError, match="does not add up to zero"):
        await book()


async def test_every_table_with_an_organiser_shows_only_that_organisers_rows(
    full: asyncpg.Connection,
) -> None:
    rows = await full.fetch(
        """
        SELECT t.relname, t.relrowsecurity AND t.relforcerowsecurity AS protected,
               EXISTS (
                   SELECT FROM pg_attribute a
                   WHERE a.attrelid = t.oid AND a.attname = 'organiser_id' AND NOT a.attisdropped
               ) AS has_organiser
        FROM pg_class t
        WHERE t.relnamespace = 'public'::regnamespace AND t.relkind IN ('r', 'p')
          AND NOT t.relispartition AND t.relname <> 'alembic_version'
        """
    )
    unprotected = {row["relname"] for row in rows if not row["protected"]}
    # Messages name an organiser and say nothing about them. A callback is not anybody's yet, and
    # a backup is everybody's.
    assert unprotected == {"base_backups", "offsite_copy", "outbox", "provider_events"}
    for row in rows:
        if not row["protected"]:
            continue
        for role in ("ticketing_api", "ticketing_worker"):
            allowed = await full.fetchval(
                "SELECT has_any_column_privilege($1, $2, 'SELECT')", role, row["relname"]
            )
            if not allowed:
                continue
            async with full.transaction():
                await full.execute(f"SET LOCAL ROLE {role}")
                seen = await full.fetchval(
                    f"SELECT count(*) FROM {row['relname']}"  # noqa: S608 - from the catalogue
                )
            assert seen == 0, f"{role} sees {row['relname']} without saying whose"


NEVER = [
    ("ticketing_api", "SELECT", "provider_events"),
    ("ticketing_api", "SELECT", "outbox"),
    ("ticketing_api", "INSERT", "tickets"),
    ("ticketing_api", "INSERT", "ledger_entries"),
    ("ticketing_api", "INSERT", "ledger_transactions"),
    *(
        (role, right, table)
        for role in ("ticketing_api", "ticketing_worker")
        for right in ("UPDATE", "DELETE", "TRUNCATE")
        for table in ("ledger_entries", "ledger_transactions", "audit_log", "scans")
    ),
]


@pytest.mark.parametrize(("role", "right", "table"), NEVER)
async def test_nobody_has_rights_that_nobody_needs(
    superuser: asyncpg.Connection, role: str, right: str, table: str
) -> None:
    assert not await superuser.fetchval(
        "SELECT has_table_privilege($1, $2, $3)", role, table, right
    )


async def test_the_program_does_not_run_as_somebody_powerful(
    superuser: asyncpg.Connection,
) -> None:
    roles = await superuser.fetch(
        """
        SELECT rolname, rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb AS powerful,
               has_schema_privilege(rolname, 'public', 'CREATE') AS creates,
               EXISTS (SELECT FROM pg_class c WHERE c.relowner = r.oid) AS owns
        FROM pg_roles r WHERE rolname IN ('ticketing_api', 'ticketing_worker')
        """
    )
    assert len(roles) == 2
    assert not any(row["powerful"] or row["creates"] or row["owns"] for row in roles)


async def test_migrations_and_models_agree_and_lead_there_and_back(
    superuser: asyncpg.Connection,
) -> None:
    database = f"{DATABASE}_schema"
    await superuser.execute(f"DROP DATABASE IF EXISTS {database} WITH (FORCE)")
    await superuser.execute(f"CREATE DATABASE {database} OWNER ticketing_owner")
    owner = f"postgresql://ticketing_owner:test@{SERVICES['PostgreSQL']}/{database}"
    await asyncio.to_thread(upgrade, owner)
    assert await _differences(owner) == []
    await asyncio.to_thread(command.downgrade, config_for(owner), "base")
    left = await asyncpg.connect(f"postgresql://postgres:test@{SERVICES['PostgreSQL']}/{database}")
    tables = await left.fetch(
        """
        SELECT relname FROM pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'p', 'v')
        """
    )
    await left.close()
    assert {row["relname"] for row in tables} == {"alembic_version"}
    await asyncio.to_thread(upgrade, owner)


async def _differences(owner: str) -> list[Any]:
    def compare(connection: Connection) -> list[Any]:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                # Partitions are made by a job and not by the models.
                "include_name": lambda name, kind, _: (
                    kind != "table"
                    or not str(name).startswith(("outbox_", "audit_log_", "alembic"))
                ),
            },
        )
        return list(compare_metadata(context, Base.metadata))

    engine = open_engine(owner)
    async with engine.connect() as connection:
        found = await connection.run_sync(compare)
    await engine.dispose()
    return found
