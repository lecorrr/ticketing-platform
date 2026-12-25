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

FastAPI, PostgreSQL, Redis, Celery on RabbitMQ.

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
