# Architecture

Two promises shape everything here: no seat is sold twice, and nobody pays for a seat they do not
get. Both have to hold while thousands of people want the same rows at once, while payment providers
repeat, lose and reorder their messages, and while any single part of the system is down.

## Processes

One image, started in different ways. All state is in PostgreSQL. RabbitMQ carries hints about what to
do and Redis holds what may be lost: limits, the waiting room, the news for seat maps.

```mermaid
flowchart LR
    B([Browser, door phone]) --> W[web<br>Caddy: HTTPS and pages]
    W --> A[api ×2]
    PP([LiqPay, monobank]) -- signed callbacks --> W
    A --> P[(PostgreSQL<br>through PgBouncer)]
    A --> R[(Redis)]
    P -- outbox --> L[relay]
    L --> Q[[RabbitMQ]]
    S[scheduler] --> Q
    Q --> K[worker<br>payments, sweeps]
    Q --> C[courier<br>letters]
    Q --> F[cashier<br>fiscal receipts]
    K --> P
    K -- status, refunds --> PP
    C --> M([mail server])
    F --> X([Checkbox])
```

| Process | Does | How many |
|---|---|---|
| `web` | HTTPS, the pages, spreads requests over the web processes | one |
| `api` | Answers requests. Never waits for a payment provider longer than one request takes, never sends mail | two or more |
| `worker` | Callbacks, payment checks, refunds, expired holds, housekeeping | one or more |
| `courier` | Letters. Apart, so a slow mail server holds up nobody's payment | one or more |
| `cashier` | Fiscal receipts | exactly one: it counts its requests, because Checkbox takes only so many |
| `relay` | Hands messages from the outbox to RabbitMQ | one; a second one would do no harm |
| `scheduler` | Says when it is time for recurring work | one; a second one would only make work |

## Modules

| Package | Owns | May use |
|---|---|---|
| `core` | The rules: what an order, a payment, a hall's plan, a ticket's code and the books add up to. No files, network, database or clock | nothing here |
| `db` | Tables, migrations, every SQL statement, transactions bound to one organiser | `core` |
| `store` | Redis: limits, the waiting room, news for seat maps | `core` |
| `providers` | LiqPay, monobank, Checkbox, the mail server: their formats, signatures and moods | `core` |
| `security` | Passwords, tokens, one-time codes, encryption of single fields, signatures of tickets | `core` |
| `documents` | Tickets as PDF, the texts of letters | `core` |
| `telemetry`, `config` | Logs, metrics, traces; settings | `core` |
| `services` | The use cases, each in one place: holding places, settling a payment, a refund, a scan | all above |
| `container` | Builds the services from the settings, each part on first use | all above |
| `api` | HTTP: routes, permissions, error format | `services`, `container` |
| `jobs` | The relay, the workers and what they do when | `services`, `container` |
| `commands`, `cli` | The `ticketing` command | all above |

`db` to `documents` do not import each other. `make check` enforces both with import-linter.

Beside the package: `web` (the shop's pages, plain JavaScript without a build step), `simulators` (LiqPay,
monobank and Checkbox with their bad habits, and the demo's data), `deploy` (configuration of everything
that is not ours), `scripts` (operation, load, drills), `perf` (a database with 285,600 orders).

## How a seat is sold

1. **Hold.** `POST /v1/events/{id}/orders` names places from the map, or a zone and how many side by side.
   A transaction locks the rows of those places with `FOR UPDATE SKIP LOCKED`. A row that somebody else has
   locked counts as taken, so nobody waits for anybody and the answer comes at once: all of the places, or
   which of them are gone. The hold lasts ten minutes.
2. **Pay.** The order moves to `awaiting_payment`, the hold is extended by what paying takes, and the
   transaction ends. Only then is the provider asked for a page. No transaction is ever open while
   somebody else's server thinks.
3. **Callback.** The API checks the signature, stores the signed message, writes a line into the outbox and
   answers 200. It does nothing else, so it cannot be slow or half done.
4. **Settle.** A worker locks the order, then the payment, then the places, always in this order, and so
   does whatever gives money back. In one transaction the places become sold, the tickets exist, the money
   is booked, and a letter and a receipt are due.
5. **After that** the relay tells RabbitMQ, the courier mails the tickets, the cashier registers the
   receipt.

Every request to buy carries an idempotency key. A repeated one gets the same order, also when both
arrive at the same moment.

### When the money and the order do not fit

`core.payments.on_money` decides, and whatever it decides, the buyer has tickets or gets the money back.

| The money comes | Then |
|---|---|
| while the places are held | tickets |
| after the hold ran out, places still free | tickets |
| after the hold ran out, places taken | back |
| twice, because two tabs were open | tickets, and the second payment back |
| in another amount than asked for | back |
| after the event was cancelled | back |

### When a callback does not come

The order's page says that the buyer has returned from the bank, and the provider is asked at once.
Otherwise it is asked after two minutes, then less and less often, until the places are long gone. Every
night the providers' own lists of payments are compared with the books, which finds what is left: a payment
nobody heard of, a refund somebody made by hand.

Reports about a payment are ranked and not timed: created, pending, failed, expired, succeeded. A report
counts if it settles more than what is known, so callbacks may come twice or in the wrong order. A failed
payment can still succeed, because buyers try a second card on the same page.

A refund whose answer got lost is never simply sent again: neither provider promises to notice. The
provider is asked how much has gone back, and that is compared with the books first.

## When a crowd comes

- **The waiting room**, for events that have one. Whoever comes before the sale opens gets a random number,
  later ones stand behind them. A number of visitors is inside at a time, each for at most ten minutes. The
  pass is signed, belongs to one event and buys one order. Lua scripts in Redis do each step as a whole.
- **Answers for everybody come from the web process's own memory**: the event for 5 seconds, what is free
  for 1 second, the plan of the hall for an hour. However many look, PostgreSQL gets one query a second.
- **The seat map is a stream.** One Redis subscription per web process, 3,000 browsers behind it at most,
  and one message to each of them for everything that changed within half a second. The proxy must not
  compress it, or it keeps more than a megabyte for each. It is a hint; the browser looks at the whole
  again whenever it may have missed something.
- **Refusing early.** A web process works on 40 requests at a time. Whoever comes on top of that is told
  at once to come back in a few seconds, first those who only look, last those who already hold places. The
  page does that by itself. Without this, everybody waited and a third of them got errors
  ([load test](docs/load-test.md)).

## Where data lives

| Store | What | Why there | If it is lost |
|---|---|---|---|
| PostgreSQL | Everything that matters, the outbox and the audit log included | Transactions, constraints, separation of organisers by the database itself | [Restore](docs/runbook.md#restore): at most about a minute is missing |
| Redis | Limits, waiting room, news for seat maps | Fast, and forgets by itself | Visitors join the line again. Without Redis people can look, but not buy or sign in |
| RabbitMQ | "Look at payment X" | Hands work to whoever is free, notices when somebody dies over it | Sweeps find all work again in the database, within 5 seconds to a minute |

The schema carries the rules. A place that is held or sold has an order; a place has at most one valid
ticket; an organiser is the same in an order and everything below it; the entries of a booking add up
to zero. These are constraints and a trigger, each with a test that breaks it. `ticketing verify` checks
every night what spans many rows: places against tickets, orders against payments, the books against both.

What is kept: callbacks 60 days (they hold masked card numbers), sessions 90 days, the outbox 7 days,
the audit log 24 months. The last two are partitioned, so forgetting is dropping a table.

## When something fails

| Failure | What buyers notice | What happens |
|---|---|---|
| A web process dies | nothing | Caddy asks the other one |
| A worker dies in the middle of a job | tickets come 2–3 seconds later | The message is not confirmed, so another worker gets it; everything it had done is rolled back or found done |
| A job kills every worker that takes it | nothing | After five times the message is put aside, and an alert rings |
| RabbitMQ is down | tickets come later | The outbox keeps everything; the relay goes on when it is back |
| Redis is down | they can look, and buying answers "try again" | Nothing to do |
| PostgreSQL restarts | a second or two of waiting | Everything reconnects |
| A payment provider is down | the page says so and offers the other one | After repeated failures it is not asked at all for a while |
| Callbacks do not come | their tickets come after 3 seconds instead of 1 | The provider is asked, also about a card that was declined: the next one on the same page may have worked |
| Checkbox is down, or thousands of receipts wait | nothing | They stay due, for days if need be |
| A new version does not start | nothing | The old one goes on; the deploy stops and says why |
| Somebody destroys data with a wrong statement | depends on the statement | The state before is brought back beside the running database, and the wrecked rows are copied over |

[docs/drills.md](docs/drills.md) shows most of these happening during a sale.

## Threat model

Who sends what: anybody on the internet calls the API; payment providers send callbacks; organisers' staff
type texts that buyers read; phones at the door send scans; providers answer our requests.

| Threat | Decision |
|---|---|
| Staff of one organiser reach another's data through an id | A transaction is bound to the organiser in the caller's token, and PostgreSQL shows only that organiser's rows, `FORCE` included. The program's roles own no tables and it refuses to start with one that could get around this. A test asks for every kind of object across organisers on every route; the answer is 404 |
| A new route without a permission check | A test walks all routes and expects 401 without a token and 403 with the wrong role |
| Somebody reads another buyer's order | There are no buyer accounts. An order has a password of its own, an HMAC of its id. The link in the letter carries it behind the `#`, which browsers do not send to servers |
| A forged callback "paid" | LiqPay: signature over the private key. monobank: ECDSA with the bank's key. Then amount and currency are compared with what was asked for |
| A forged ticket | The QR code is signed with Ed25519. A phone checks it without a connection |
| A copied ticket | With a connection, only the first gets in. Without one, a copy at another door shows up when the phones report |
| Guessing passwords | Argon2id, 15 characters or more, no common ones, a limit per address and a tighter one for each account from there, the same answer and time for an unknown account |
| A stolen password | With a second factor set up, every sign-in wants a one-time code, and a code works once. Until one is set up, refunds, cancelling an event and managing staff stay closed |
| A stolen refresh token | It works once. Using an old one ends the whole session |
| A stolen session | Refunds, cancelling an event and managing staff want a code given within ten minutes, and ask the database whether the session still goes on |
| A stolen backup | It leaves the machine encrypted. Secrets of second factors are encrypted in the database as well, passwords and tokens are hashes |
| One person buys everything | A limit of places per buyer and event, by e-mail address. It stops the greedy and not the professional: whoever has a hundred addresses has a hundred limits |
| One person with many browsers in the waiting room | Many draws in the lottery. The limit of 30 joins a minute per address slows it down; more would lock out offices and mobile networks |
| An organiser's request that is small and makes much work: a hall of millions of seats | Counted while it is read, 20,000 places at most, 512 KB a request |
| Somebody floods the API | Limits per address on everything that costs something, the gate above. Against a real attack: a provider in front, `PROXIES_IN_FRONT` |
| Personal data in logs | Logs, metrics and traces carry ids. SQL errors are logged without their parameters. An e-mail address is never part of a URL |
| Script in an organiser's text | The pages write text and never HTML, and the Content-Security-Policy allows no inline script |
| A poisoned package or action | Installed from the lock with hashes, new releases wait seven days, CI actions pinned to a commit, an audit on every push |

Accepted:

- Somebody whose access is taken away still has it for up to ten minutes, until the token runs out: a
  manager can put another event on sale, and staff at the door can let people in. Everything in the row
  "a stolen session" is refused at once.
- LiqPay signs with SHA-1, and its scheme is not ours to choose. Nothing rests on it alone.
- An owner who invites somebody learns whether this address has an account with any organiser: an address has
  one account.
- A visitor who gets past the waiting room and leaves keeps the slot for up to ten minutes.
- The three simulators stand in for the real providers in every test. Where they are wrong about them,
  the program may be too. `make contract` asks the real ones, given test accounts.

## Decisions

- **One program, not services.** One team, one database, one release. The import rules keep the parts apart,
  so `jobs` or `providers` could move out if there were a reason.
- **A row for every place, standing places too.** A counter "120 left" would be one row that every buyer has
  to change, one after the other. With rows, two buyers meet only if they want the same place. A hall of
  20,000 is 20,000 rows an event, which is nothing for PostgreSQL.
- **`SKIP LOCKED` for places, not `NOWAIT` and not waiting.** Nobody waits for somebody who may not even
  pay, and overlapping wishes cannot deadlock.
- **Tasks are hints.** What is due stands in the database with its time. A message carries ids, and the
  worker looks under a lock whether there is still something to do. So messages may be lost, doubled or
  late, and Celery's retries, countdowns and result store are not used. It costs a sweep every few seconds.
- **An outbox and a relay that polls.** Sending to RabbitMQ inside a transaction announces what may be rolled
  back; sending afterwards forgets it when the process dies. The relay asks five times a second.
  `LISTEN`/`NOTIFY` would save those queries and needs a connection past PgBouncer, for a difference nobody
  notices.
- **RabbitMQ and not Redis as the broker.** Quorum queues keep messages through a crash, count deliveries and
  put aside what kills workers. Redis may lose its last second, and here it may.
- **Orders have passwords and buyers have no accounts.** Nobody wants an account to buy two tickets, and what
  does not exist cannot leak. The price: a lost letter is sent again by the organiser.
- **Access tokens are not looked up.** Ten minutes of trust for a database query less on every request, except
  where it matters (see the threat model).
- **Double-entry books.** "How much do we owe this organiser" is a sum over entries that cannot disagree with
  what the providers hold. A plain total would drift, and nobody could say when.
- **Merchant accounts belong to the platform**, which pays the organisers. Accounts per organiser would make
  the ledger unnecessary and every organiser a customer of LiqPay, monobank and Checkbox before the first sale.
- **Two providers, chosen by the buyer.** When one is down, the shop is not.
- **PgBouncer in transaction mode.** Processes come and go with every deploy; PostgreSQL sees 20 connections
  per role. Therefore nothing is ever set on a session, only in a transaction.
- **SQLAlchemy without magic.** No relationships, no lazy loading, no autoflush. Every statement stands in `db`,
  and the plans of those that visitors, organisers and sweeps wait for have been read on a database with
  285,600 orders ([load test](docs/load-test.md#query-plans)).
- **Every migration leaves the version before it working.** That is what makes a deploy without a pause and a
  way back possible. [The runbook](docs/runbook.md#a-new-version) has the steps.
- **Docker Compose on one machine.** Four processors take 20 orders a second there without anybody noticing,
  which sells out a hall of 3,000 in under two minutes; 12 cores take 100. The next steps, in this order: more
  web processes and workers, PostgreSQL on a machine of its own, a replica. Kubernetes when there are several
  machines to fill.

## Left out on purpose

Webhooks and API keys for partners, promo codes, delivery of printed tickets, a page for staff (they have
an API and its description), resetting a password without the operator, taxes per kind of goods on receipts.
None of them would show anything that is not here already.

## Adding to it

- **A payment provider**: a class with the methods of `providers/contract.py`, its settings in `config.py`, its
  name in `core.payments.Provider` and in a migration for the check on `payments.provider`, one line in
  `container.py`, a simulator. The contract tests then ask it what they ask the others.
- **A rule about money**: `core.payments` or `core.ledger`, its tests, and what `ticketing verify` should
  find if it is broken.
- **A recurring job**: a method in a service that asks the database what is due, and a line in
  `jobs/tasks.py`.
- **A kind of letter**: a template in both languages and its name in the migration for `letters.kind`.
- **A route**: it is closed until it names a permission; the tests that walk the routes do the rest.
- **A column**: nullable or with a default first, used in the next release, required in the one after.
