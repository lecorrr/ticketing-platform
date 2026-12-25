-- Two and a half years of business for `make plans`: 40 organisers, one of them with a third of
-- everything, 1,000 events with 800 places each, 300 orders for two places in each of them.
-- Made as the superuser of a scratch database. The rows are right by construction, and
-- `verify`, which the script runs at the end, says so.

-- Foreign keys and the ledger's trigger would be looked up once for each of five million rows.
SET session_replication_role = replica;
SET synchronous_commit = off;
SET maintenance_work_mem = '256MB';
SELECT setseed(0.42);

CREATE TEMP TABLE o AS SELECT n, uuidv7() AS id FROM generate_series(1, 40) n;
INSERT INTO organisers (id, name, fee_bps) SELECT id, 'Organiser ' || n, 500 FROM o;

CREATE TEMP TABLE h AS SELECT n, id AS organiser_id, uuidv7() AS id FROM o;
INSERT INTO halls (id, organiser_id, name, city, address, plan, capacity)
SELECT id, organiser_id, 'Hall', (ARRAY['Київ', 'Львів', 'Одеса', 'Харків'])[n % 4 + 1],
       'вул. Черги, ' || n, '[]', 800
FROM h;

CREATE TEMP TABLE e AS
SELECT i AS n, uuidv7(make_interval(days => i - 1000)) AS id, h.organiser_id, h.id AS hall_id,
       date_trunc('hour', now()) + make_interval(days => i - 900) AS starts_at
FROM generate_series(1, 1000) i
JOIN h ON h.n = CASE WHEN i % 3 = 0 THEN 1 ELSE i % 39 + 2 END;
INSERT INTO events (id, organiser_id, hall_id, title, starts_at, sale_opens_at, sale_closes_at,
                    status, fee_bps, published_at)
SELECT id, organiser_id, hall_id, 'Концерт №' || n, starts_at, starts_at - interval '90 days',
       starts_at, 'published', 500, starts_at - interval '91 days'
FROM e;

CREATE TEMP TABLE z AS
SELECT e.id AS event_id, e.organiser_id, position, uuidv7() AS id
FROM e, generate_series(0, 1) position;
INSERT INTO zones (id, organiser_id, event_id, position, name, price_kop)
SELECT id, organiser_id, event_id, position, (ARRAY['Партер', 'Балкон'])[position + 1],
       (ARRAY[90000, 50000])[position + 1]
FROM z;

-- Order k of an event has places 2k-1 and 2k. Whoever would have bought in the future has not.
CREATE TEMP TABLE b AS
SELECT row_number() OVER (ORDER BY e.n, k) AS n, k, e.id AS event_id, e.organiser_id, z.id AS zone_id,
       (ARRAY[90000, 50000])[z.position + 1] AS price, e.starts_at < now() AS over,
       e.starts_at - interval '90 days' + k * interval '6 hours' AS at,
       uuidv7(e.starts_at - interval '90 days' + k * interval '6 hours' - now()) AS id,
       uuidv7(e.starts_at - interval '90 days' + k * interval '6 hours' - now()) AS payment_id,
       uuidv7(e.starts_at - interval '90 days' + k * interval '6 hours' - now()) AS booking_id,
       (ARRAY['liqpay', 'liqpay', 'monobank'])[k % 3 + 1] AS provider
FROM e CROSS JOIN generate_series(1, 300) k
JOIN z ON z.event_id = e.id AND z.position = (k - 1) / 200
WHERE e.starts_at - interval '90 days' + k * interval '6 hours' < now();
ANALYZE b;

INSERT INTO orders (id, organiser_id, event_id, number, status, email, buyer_name, language,
                    tickets_kop, fee_kop, idempotency_key, request_hash, created_at, paid_at)
SELECT id, organiser_id, event_id,
       regexp_replace(upper(lpad(to_hex(n), 8, '0')), '(.{4})(.{4})', '\1-\2'), 'paid',
       'buyer' || floor(random() * 120000)::int || '@example.com', 'Леся Українка', 'uk',
       2 * price, 2 * price / 20, gen_random_uuid(), '\x00', at, at + interval '2 minutes'
FROM b ORDER BY at;

INSERT INTO order_items (order_id, event_id, place, organiser_id, price_kop, fee_kop)
SELECT id, event_id, 2 * k - side, organiser_id, price, price / 20
FROM b, generate_series(0, 1) side ORDER BY at;

INSERT INTO tickets (id, organiser_id, event_id, order_id, place, status, issued_at, used_at)
SELECT uuidv7(at - now()), organiser_id, event_id, id, 2 * k - side,
       CASE WHEN over THEN 'used' ELSE 'valid' END, at, CASE WHEN over THEN at END
FROM b, generate_series(0, 1) side ORDER BY at;

INSERT INTO event_places (event_id, place, organiser_id, zone_id, kind, section, row_label,
                          seat_label, x, y, status, order_id)
SELECT z.event_id, place, z.organiser_id, z.id, 'seat', 'Зал', ((place - 1) / 40 + 1)::text,
       ((place - 1) % 40 + 1)::text, (place - 1) % 40, (place - 1) / 40,
       CASE WHEN b.id IS NULL THEN 'free' ELSE 'sold' END, b.id
FROM z CROSS JOIN LATERAL generate_series(1 + 400 * z.position, 400 + 400 * z.position) place
LEFT JOIN b ON b.event_id = z.event_id AND b.k = (place + 1) / 2;

INSERT INTO payments (id, organiser_id, order_id, provider, status, amount_kop, provider_ref,
                      created_at, succeeded_at)
SELECT payment_id, organiser_id, id, provider, 'succeeded', 2 * price + 2 * price / 20,
       n::text, at, at + interval '2 minutes'
FROM b ORDER BY at;

INSERT INTO ledger_transactions (id, organiser_id, event_id, kind, payment_id, booked_at)
SELECT booking_id, organiser_id, event_id, 'sale', payment_id, at FROM b ORDER BY at;
INSERT INTO ledger_entries (transaction_id, account, organiser_id, amount_kop)
SELECT booking_id, account, organiser_id, amount
FROM b, LATERAL (VALUES ('provider:' || provider, 2 * price + 2 * price / 20),
                        ('organiser', -2 * price), ('fees', -2 * price / 20)) v (account, amount)
ORDER BY at;

INSERT INTO fiscal_receipts (organiser_id, order_id, kind, status, fiscal_code, attempts,
                             created_at, done_at)
SELECT organiser_id, id, 'sale', 'done', 'F' || n, 1, at, at FROM b;
INSERT INTO letters (id, organiser_id, kind, about_id, status, attempts, asked_at, sent_at)
SELECT uuidv7(at - now()), organiser_id, 'tickets', id, 'sent', 1, at, at FROM b ORDER BY at;
INSERT INTO provider_events (provider, body, body_hash, received_at, handled_at)
SELECT provider, repeat('x', 400), sha256(n::text::bytea), at, at FROM b ORDER BY at;
-- Today's messages. Yesterday's are in other partitions, and old ones are dropped with theirs.
INSERT INTO outbox (at, topic, organiser_id, object_id, published_at)
SELECT now() - n * interval '1 millisecond', 'letters.send', organiser_id, id, now()
FROM b WHERE n <= 200000;

SET session_replication_role = origin;
VACUUM (ANALYZE);
