# Load test

`make load BUYERS=600 WITHIN=30 SEATS=3000 WAITING_ROOM=75`

Tickets for a hall go on sale and a crowd arrives, evenly over half a minute. Every buyer opens the page,
picks two seats next to each other, mostly near the stage like everybody else, pays at the simulated bank
and waits until the order is paid. One in twenty closes the page, one in twenty has a card that is declined.
Whoever is told "come back in a few seconds" does, as the page does it. Afterwards `ticketing verify` checks
the books: in every run below no rule was broken, no seat was sold twice, and all money was accounted for.

Measured on 24 December 2026 on **one machine with 4 processors and 16 GB**, which ran everything: the
program, PostgreSQL, Redis, RabbitMQ, the simulated providers, the dashboards, and the crowd itself (k6). So
these are numbers of a small server that is also busy with being its own crowd. As on a server, one request in
ten was traced. The demo traces every one when `make observe` is on, and then takes twice as long.

## Results

| 30 seconds, 3,000 seats | Seats held after the press of the button | Paid order after the bank | Tickets in the mail after paying | Errors |
|---|---|---|---|---|
| **600 buyers**, five times | 44 to 73 / 259 to 386 ms | 1.0 to 1.1 / 1.2 to 1.4 s | 15 to 20 / 16 to 21 s | 0 |
| **3,000 buyers, waiting room for 75**, twice | 65 to 72 / 596 to 794 ms | 1.1 / 1.5 to 1.7 s | 39 to 49 / 47 to 55 s | 0 |
| 900 buyers | 0.3 / 7.3 s | 2.4 / 4.7 s | 31 / 34 s | 0; 464 requests told to come back |
| 2,000 buyers, no waiting room | 1.0 / 21.2 s | 2.9 / 7.9 s | 72 / 77 s | 0; 15,906 requests told to come back |

The first number is the median, the second what 99 of 100 stayed under. The page of the order asks every second,
so one second is as good as "after the bank" can get here.

- 20 buyers a second are what this machine can do. Its processors are busy then, and only the letters fall
  behind: they come last on purpose, because everybody sees the tickets on the page at once. 30 are too many.
- We promise the letter within a minute, for 99 of 100. Only the last crowd breaks that promise.
- With the waiting room, every seat was taken. A visitor was in line for 36 seconds (median), the last ones for
  82, and 1,425 were told that everything is gone while they were still waiting, not after paying.
- Without it, everybody gets an answer as well, only later. That is what the waiting room is for.
- A buyer costs 0.24 s of processor time over all containers, a third of it for the letter with the tickets as a
  PDF.

## What it found

The first version answered 2,000 buyers with 3,814 errors and sold seats to 79 of them. What was in the way,
in the order in which it showed:

| Found | Changed | Effect |
|---|---|---|
| The seat map was put together again for every visitor | Drawn once per process, kept for an hour | 598 of 2,000 bought instead of 79 |
| Four workers took the same callbacks from the table and waited for each other | `FOR UPDATE SKIP LOCKED`, one at a time | with the row above |
| Plain functions as FastAPI dependencies run in a thread each; every 503 was logged with its traceback | `async def`; one line | errors at 1,200 buyers from 1,076 to 767 |
| Everybody waited for everybody | A web process works on 40 requests and sends the rest away at once, those who only look first | errors at 2,000 buyers from 1,833 to 0 |
| Letters shared their processes with fiscal receipts, and Checkbox takes 15 requests in 10 seconds | A process of its own for receipts | last letter after 22 to 55 s instead of 158 s |
| People in line were not told when everything was sold | The answer in line says how many places are left | nobody waits for nothing |
| A buyer whose callback got lost waited 90 seconds | The page says that the buyer is back, and the bank is asked | tickets after 3 s |
| A health check loaded the whole program, twice a minute in every container | It loads next to nothing | 0.65 s of processor time each became 0.12 s |
| 7 requests in 47,000 waited 5 seconds for a connection to the database, and were told that it is down | They are told "busy, in a few seconds", like everybody else in a crowd | errors at 2,000 buyers from 6 to 0 |
| Tracing a request takes as long as answering it | One in ten on a server | 99 of 100 within 0.2 to 0.4 s instead of 0.5 s, with 600 buyers |
| "The last letter left 22 seconds after the last buyer" stood here and sounded good. Counted from each payment, half of the tickets of 3,000 people had missed the minute | The test counts what is promised. Drawing a ticket costs a third less: one pattern for the QR code instead of trying all eight, and fonts without the tables that nobody reads | 99 of 100 within 47 to 55 s instead of 67 s |

A profiler (`py-spy`), the traces and the processor time per container showed the first four, the drills the next
four. The last three came up when the finished version was measured once more, from an unpacked archive. The
dashboard knew better than this page.

## Query plans

`make plans` fills a scratch database with 2.5 years of business (40 organisers, 1,000 events, 285,600 orders,
570,600 tickets), asks the program what visitors, organisers and the sweeps ask all day, and has PostgreSQL say
how it found each answer. Two questions read far too much, and migration 0007 is the answer:

| Question | Before | After |
|---|---|---|
| Which tickets do not open the door any more? | 63 ms, 9,643 pages: every ticket ever sold | 13 ms, 614 pages |
| All orders of this e-mail address | 12.7 ms, 3,397 pages: every event of the organiser | 5.9 ms, 5 pages |

The others: front page 126 pages, an event 8, its map 35, what is free 45, an order 40, each sweep's "what is
due?" 1 to 5. A page is 8 kB from memory. The report about an event reads 3,372 pages in 20 ms, and nobody asks
for that every second. The nightly check of everything reads everything, in 41 seconds.

The migration builds its indexes with `CONCURRENTLY` and was tried during a sale: nobody waited.

## What this does not show

Real providers, buyers on slow phones, a network between the parts, a machine of another size. Numbers for your
server come from the same command on your server, with the demo's settings and before it has real customers.
