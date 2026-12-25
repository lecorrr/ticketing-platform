# ticketing-platform

[Українською](README.uk.md)

At ten o'clock the tickets go on sale, and three thousand people want the same seats. This program sells
them, and two things hold whatever happens: **no seat is sold twice, and nobody pays for a seat they do not
get.**

![Choosing seats while others are buying](docs/pictures/seats.png)

- **Buyers** choose seats on a map that changes while others buy, or ask for "three side by side in the
  stalls". They pay with LiqPay or monobank, and the tickets with QR codes come by e-mail. No account needed.
- **Organisers** put halls and events on sale, block seats, give money back, cancel an event for everybody at
  once, and see what they are owed. Each sees only their own.
- **At the door** a phone checks tickets, also without a connection, and every ticket lets one person in.
- **The state** gets a fiscal receipt for every sale and every return, through Checkbox.

FastAPI, PostgreSQL, Redis, Celery on RabbitMQ. One command runs all of it on a laptop, with simulated banks that
misbehave the way real ones do: they lose callbacks, send them twice, and send them in the wrong order.

```mermaid
flowchart LR
    B([Buyers, door]) --> W[Caddy] --> A[API ×2]
    PP([LiqPay, monobank]) -- callbacks --> W
    A --> P[(PostgreSQL)]
    A --> R[(Redis)]
    P -- outbox --> L[Relay] --> Q[[RabbitMQ]]
    Q --> K[Payments, refunds] --> PP
    Q --> C[Letters] --> M([Buyers' mail])
    Q --> F[Receipts] --> X([Checkbox])
```

## What it can take

One machine with 4 processors, which ran the crowd as well:

| | |
|---|---|
| 3,000 people within 30 seconds for 3,000 seats, with a waiting room | every seat taken, no error, seats held in 0.07 s (99 of 100 within 0.8 s), tickets in the mail within a minute of paying |
| 600 people within 30 seconds, without one | no error, seats held in 0.05 s (99 of 100 within 0.4 s), tickets in the mail within 22 s |
| 3,000 more who only look at the seat map meanwhile | a seat that goes is gone from every screen after 0.9 s (99 of 100 within 2.2 s) |
| An event with 200 orders is cancelled | everybody has the money back after 10 s and a letter after 14 s |
| Any single part killed in the middle of a sale: PostgreSQL, RabbitMQ, Redis, a worker … | everybody who paid got their tickets, 7 s after paying at the latest |
| All parts killed in the same moment, or one that hangs for 10 s | the same, 12 s after paying at the latest |
| A new version put into service during a sale | nobody noticed, 34 s |
| Every ticket destroyed by one wrong statement | repaired in 16 s while the sale went on |

[docs/load-test.md](docs/load-test.md) and [docs/drills.md](docs/drills.md) say how this was measured, and what
went wrong before it looked like this. The 600 people on the dashboard that comes with it:

![600 buyers in half a minute, on the dashboard "Sale"](docs/pictures/rush.png)

## Run it

Needs Linux, Docker 25 with Compose 2.24.4 or newer, `make`, [uv](https://docs.astral.sh/uv/) 0.11 and 3 GB of
free memory. macOS with Docker Desktop should do as well; it has not been tried.

```bash
make env install
```

```bash
make up
```

`make up` prints where the shop is (http://localhost:8080), where the letters arrive (http://localhost:8025), and
how to sign in as an organiser. Buy a ticket. The bank's page is a simulated one and lets you choose whether the
card is declined. Then:

```bash
make smoke     # one evening from the organiser's invitation to the door, 25 s
make pages     # the shop's pages in a real browser, 20 s
make load      # a crowd: BUYERS=600 WITHIN=30 SEATS=3000 WAITING_ROOM=0
make evening   # the doors open, and an event is cancelled: ORDERS=200, 1 min
make drill     # breaks one part after another during a sale, 7 min
make accident  # destroys every ticket and brings them back, 1 min
make observe   # dashboards, traces and alerts beside it
make stress    # crowds until this machine is full, and then more, 20 min
make check     # format, lint, types, 837 tests; needs "make services" first
```

`make` lists the rest. An hour after `make observe`, two alerts say that there is no fresh backup and no copy of
it elsewhere. On a laptop that is true and does no harm.

When you have seen enough, this gives back all the memory and disk:

```bash
make destroy
```

## What is inside

| | |
|---|---|
| Seats | A row for each, locked with `FOR UPDATE SKIP LOCKED`: buyers who want different seats never wait for each other, and those who want the same one get an answer at once |
| Money | Signed callbacks, late and doubled ones included. Money that no longer finds its seats goes back by itself. Refunds that cannot happen twice. Double-entry books, compared with the banks' own lists every night |
| Crowds | A waiting room with a draw for those who come early, seat maps as a stream, and a web process that turns people away politely instead of making everybody wait |
| Organisers | Separated by PostgreSQL's row-level security. Four roles, second factor, rotating refresh tokens, an audit log |
| Background work | A transactional outbox, quorum queues, and jobs that can be lost, doubled or killed without harm |
| Database | 8 migrations, constraints for every rule, query plans read on 285,600 orders, two tables partitioned by time, PgBouncer |
| Operation | Deploy and way back in one command each, without a pause. Backups to the minute, encrypted, away from the machine, and restored for practice. 19 alerts that say what to do first. Traces from the bank's callback to the letter with the tickets |
| Tests | 837 against real PostgreSQL, Redis and RabbitMQ, 95 % coverage with branches, and 14 in a real browser. Of 621 mistakes put into the rules on purpose, the unit tests notice 590; 24 more change a wording or nothing at all, and 7 sit in code that only the integration tests run |
| Pipeline | Every push runs the checks, builds the images, plays through the product, breaks it and repairs it |

## What it has not seen yet

- **Real money.** The simulators were written after the source of the providers' SDKs and excerpts of their
  documentation, and some things are guesses, such as how often LiqPay repeats a callback. `make contract` puts
  the same questions to the real test environments; it needs test accounts and has not been run against them yet.
- **A real server.** The [server set-up](docs/runbook.md#first-start-of-a-server) with HTTPS, alerts by mail and
  backups elsewhere was tried on one machine with a certificate authority of its own.
- **A page for staff.** Organisers have an API, described at `/v1/openapi.json`, and no pages.

## Memory and disk

| | Memory | Disk |
|---|---|---|
| `make up` | 1.8 GB | 1.7 GB, and 2 GB of Docker's build cache |
| `make observe`, on top of that | 0.3 GB, after a few crowds 0.8 GB | 2.2 GB |
| `make install` and `make pages` | | 0.7 GB |
| `make services`, for the tests | 0.4 GB | the images are the same |
| after `make destroy` | 0 | 3 MB, and Docker's build cache until `docker builder prune` |

## More

- [ARCHITECTURE.md](ARCHITECTURE.md): modules, how a seat is sold, what happens when something fails, threat model,
  decisions
- [docs/runbook.md](docs/runbook.md): a server, a new version, alerts, restoring, keys
- [docs/load-test.md](docs/load-test.md): the crowd, and what it changed
- [docs/drills.md](docs/drills.md): what was broken on purpose, and what went wrong on the way
- [CHANGELOG.md](CHANGELOG.md)

MIT licence.
