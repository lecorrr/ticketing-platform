"""Statements that count: sales, what is owed, and what must never be true."""

from collections.abc import Mapping

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Each finds rows that must not exist. The column "what" names one, so somebody can look at it.
BROKEN: Mapping[str, str] = {
    "a sold place has no ticket of the order that bought it": """
        SELECT p.event_id || '/' || p.place AS what FROM event_places p
        WHERE p.status = 'sold' AND NOT EXISTS (
            SELECT FROM tickets t WHERE t.event_id = p.event_id AND t.place = p.place
              AND t.order_id = p.order_id AND t.status <> 'void')
    """,
    "a ticket is good for a place that is not sold to its order": """
        SELECT t.id::text AS what FROM tickets t
        LEFT JOIN event_places p ON p.event_id = t.event_id AND p.place = t.place
        WHERE t.status <> 'void'
          AND (p.status, p.order_id) IS DISTINCT FROM ('sold', t.order_id)
    """,
    "a place is held for an order that does not hold": """
        SELECT p.event_id || '/' || p.place AS what FROM event_places p
        JOIN orders o ON o.id = p.order_id
        WHERE p.status = 'held' AND o.status NOT IN ('reserved', 'awaiting_payment')
    """,
    "an order that holds lacks some of its places": """
        SELECT o.id::text AS what FROM orders o
        WHERE o.status IN ('reserved', 'awaiting_payment') AND EXISTS (
            SELECT FROM order_items i LEFT JOIN event_places p
              ON p.event_id = i.event_id AND p.place = i.place
            WHERE i.order_id = o.id AND p.order_id IS DISTINCT FROM o.id)
    """,
    "places are held an hour after the time ran out": """
        SELECT o.id::text AS what FROM orders o
        WHERE o.hold_expires_at < now() - interval '1 hour'
    """,
    "an order's sum is not the sum of its places": """
        SELECT o.id::text AS what FROM orders o JOIN order_items i ON i.order_id = o.id
        GROUP BY o.id
        HAVING (sum(i.price_kop), sum(i.fee_kop)) IS DISTINCT FROM (o.tickets_kop, o.fee_kop)
    """,
    "an order is paid and there is no sale in the ledger": """
        SELECT o.id::text AS what FROM orders o
        WHERE o.status IN ('paid', 'refunded') AND 1 <> (
            SELECT count(*) FROM payments p JOIN ledger_transactions t ON t.payment_id = p.id
            WHERE p.order_id = o.id AND t.kind = 'sale')
    """,
    "money arrived and the ledger does not say what for": """
        SELECT p.id::text AS what FROM payments p
        WHERE p.status = 'succeeded' AND 1 <> (
            SELECT count(*) FROM ledger_transactions t
            WHERE t.payment_id = p.id AND t.kind IN ('sale', 'unmatched'))
    """,
    "the ledger has another amount at the provider than the payment less its refunds": """
        SELECT p.id::text AS what FROM payments p
        LEFT JOIN ledger_transactions t ON t.payment_id = p.id
        LEFT JOIN ledger_entries e
          ON e.transaction_id = t.id AND e.account = 'provider:' || p.provider
        WHERE p.status = 'succeeded'
        GROUP BY p.id
        HAVING coalesce(sum(e.amount_kop), 0) <> p.amount_kop - (
            SELECT coalesce(sum(r.tickets_kop + r.fee_kop), 0) FROM refunds r
            WHERE r.payment_id = p.id AND r.status = 'succeeded')
    """,
    "a refund went through and is not in the ledger": """
        SELECT r.id::text AS what FROM refunds r
        WHERE r.status = 'succeeded' AND NOT EXISTS (
            SELECT FROM ledger_transactions t WHERE t.refund_id = r.id)
    """,
    "money for no order is neither back nor on its way back": """
        SELECT p.id::text AS what FROM payments p
        JOIN ledger_transactions t ON t.payment_id = p.id AND t.kind = 'unmatched'
        WHERE NOT EXISTS (SELECT FROM refunds r WHERE r.payment_id = p.id AND r.places = '{}')
    """,
    "what a payment promises back is not the sum of its refunds": """
        SELECT p.id::text AS what FROM payments p
        WHERE p.refund_kop <> (
            SELECT coalesce(sum(r.tickets_kop + r.fee_kop), 0) FROM refunds r
            WHERE r.payment_id = p.id)
    """,
    "a ledger transaction does not add up to zero": """
        SELECT transaction_id::text AS what FROM ledger_entries
        GROUP BY transaction_id HAVING sum(amount_kop) <> 0
    """,
    "a paid order has no fiscal receipt, not even a requested one": """
        SELECT o.id::text AS what FROM orders o
        WHERE o.status IN ('paid', 'refunded') AND NOT EXISTS (
            SELECT FROM fiscal_receipts f WHERE f.order_id = o.id AND f.kind = 'sale')
    """,
}


async def broken(session: AsyncSession, query: str, *, how_many: int) -> list[str]:
    rows = await session.execute(text(f"{query} LIMIT :n"), {"n": how_many})
    return [row.what for row in rows]
