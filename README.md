# ticketing-platform

At ten o'clock the tickets go on sale, and three thousand people want the same seats. This program sells
them, and two things hold whatever happens: **no seat is sold twice, and nobody pays for a seat they do not
get.**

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
make drill     # breaks one part after another during a sale, 4 min
make accident  # destroys every ticket and brings them back, 1 min
make observe   # dashboards, traces and alerts beside it
make check     # format, lint, types, tests; needs "make services" first
```

`make` lists the rest. An hour after `make observe`, two alerts say that there is no fresh backup and no copy of
it elsewhere. On a laptop that is true and does no harm.

When you have seen enough, this gives back all the memory and disk:

```bash
make destroy
```
