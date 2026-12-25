# Load test

`make load BUYERS=600 WITHIN=30 SEATS=3000 WAITING_ROOM=75 WATCHING=3000` lets one crowd in, `make stress` one
after another until the machine is full.

Tickets for a hall go on sale and a crowd arrives, evenly over half a minute. Every buyer opens the page,
picks two seats next to each other, mostly near the stage like everybody else, pays at the simulated bank
and waits until the order is paid. One in twenty closes the page, one in twenty has a card that is declined.
Whoever is told "come back in a few seconds" does, as the page does it. Afterwards `ticketing verify` checks
the books: in every run below no rule was broken, no seat was sold twice, and all money was accounted for.

Measured on two machines, each of which ran everything: the program, PostgreSQL, Redis, RabbitMQ, the simulated
providers, the dashboards, and the crowd itself (k6). So these are numbers of a server that is also busy with being
its own crowd. As on a server, one request in ten was traced. The demo traces every one when `make observe` is on,
and then takes twice as long.

- **The desktop**, on 25 December 2026: Ryzen 9 7900X3D with 12 cores, 30 GB of memory, Ubuntu 26.04, Docker 29.0.4.
- **The small machine**, on 24 December 2026: 4 virtual processors, 16 GB of memory.

## Results on the desktop

`make stress` goes up in steps until a crowd has to wait longer than we promise, and then lets in half as many again.
Unless the row says otherwise there are seats for everybody:

| Crowd | Seats held after the press of the button | Tickets in the mail after paying | Told to come back | Errors |
|---|---|---|---|---|
| 600 in 30 s, three times | 0.01 / 0.02 s | within a second | 0 | 0 |
| 900 in 30 s | 0.01 / 0.03 s | within a second | 0 | 0 |
| 1,350 in 30 s | 0.01 / 0.04 s | 1 / 1 s | 0 | 0 |
| 2,025 in 30 s | 0.01 / 0.13 s | 9 / 15 s | 0 | 0 |
| 3,037 in 30 s | 0.13 / 14 s | 15 / 25 s | 4,047 | 0 |
| 4,709 in 30 s | 1.0 / 34 s | 22 / 40 s | 24,640 | 0 |
| 3,000 in 30 s, 75 of them at a time | 0.01 / 0.04 s | 0 / 1 s | 0 | 0 |
| 600 in 30 s, and 3,000 look on | 0.01 / 0.04 s | 0 / 1 s | 0 | 0 |
| 600 a minute, for five minutes | 0.01 / 0.02 s | within a second | 0 | 0 |
| 2,000 in 10 s for 200 seats | 0.01 / 0.13 s | 0 / 1 s | 676 | 0 |
| **four web processes**, 3,037 in 30 s | 0.01 / 0.08 s | 23 / 42 s | 0 | 0 |
| four web processes, 4,555 in 30 s | 0.17 / 12 s | 55 / 93 s | 4,574 | 0 |

The first number is the median, the second what 99 of 100 stayed under. "Told to come back" counts requests: the page
sends each again by itself.

- Two web processes take 67 buyers a second, four take 100. After that the letters are next: with four, tickets are
  sold faster than the workers can draw and send them.
- We promise the letter within a minute, for 99 of 100. Only 4,555 people at four web processes break that promise.
- With 3,000 onlookers, a seat that went was gone from every screen after 0.6 s, for 99 of 100 after 1.0 s.
- All of it took 11.9 GB of memory. The crowd is as large as half of the free memory allows, at 1.6 MB for a buyer.

## Results on the small machine

| 30 seconds, 3,000 seats | Seats held | Paid order after the bank | Tickets in the mail | Errors |
|---|---|---|---|---|
| **600 buyers**, five times | 44 to 73 / 259 to 386 ms | 1.0 to 1.1 / 1.2 to 1.4 s | 15 to 20 / 16 to 21 s | 0 |
| **3,000 buyers, waiting room for 75**, twice | 65 to 72 / 596 to 794 ms | 1.1 / 1.5 to 1.7 s | 39 to 49 / 47 to 55 s | 0 |
| 900 buyers | 0.3 / 7.3 s | 2.4 / 4.7 s | 31 / 34 s | 0; 464 requests told to come back |
| 2,000 buyers, no waiting room | 1.0 / 21.2 s | 2.9 / 7.9 s | 72 / 77 s | 0; 15,906 requests told to come back |

The page of the order asks every second, so one second is as good as "after the bank" can get here.

- 20 buyers a second are what this machine can do. Its processors are busy then, and only the letters fall
  behind: they come last on purpose, because everybody sees the tickets on the page at once. 30 are too many.
- Only the last crowd breaks the promise of a letter within a minute.
- With the waiting room, every seat was taken. A visitor was in line for 36 seconds (median), the last ones for
  82, and 1,425 were told that everything is gone while they were still waiting, not after paying.
- Without it, everybody gets an answer as well, only later. That is what the waiting room is for.
- A buyer costs 0.24 s of processor time over all containers, a third of it for the letter with the tickets as a
  PDF.

## People who only look

For everybody who buys there are several who only have the seat map open, and each seat that goes has to disappear
from all their screens. 600 buyers in 30 seconds on the small machine, without and with 3,000 onlookers:

| | Seats held | Tickets in the mail | A seat gone from every screen |
|---|---|---|---|
| Nobody looks on | 30 / 163 ms | 11 / 12 s | |
| 3,000 look on | 58 / 293 ms | 15 / 17 s | 0.7 / 1.5 s, of 93,000 times |

With the dashboards on the same machine as well, it was up to 0.9 / 2.2 s.

A web process admits 3,000 maps, and an open map takes 0.12 MB of the proxy's memory. The next visitor sees the
seats as well, and the page asks for its stream again after a few seconds.

## Until the small machine is full, and beyond

`make stress`, four times:

| Crowd | Seats held | Tickets in the mail | Told to come back | Errors |
|---|---|---|---|---|
| 600 in 30 s, twelve times | 0.03 to 0.05 / 0.1 to 0.3 s | 6 to 16 / 9 to 17 s | 0 | 0 |
| 900 in 30 s, four times | 0.14 to 0.23 / 0.6 to 5.2 s | 27 to 29 / 30 to 34 s | 0 to 77 | 0 |
| 1,350 in 30 s, twice | 0.5 to 1.0 / 16 to 18 s | 42 to 48 / 47 to 52 s | 1,938 and 2,883 | 0 |
| 1,800 in 30 s, twice | 1.9 to 2.0 / 27 to 32 s | 64 to 70 / 66 to 74 s | 4,516 and 5,128 | 0 |
| 2,700 in 30 s, three times | 2.7 to 4.6 / 41 to 53 s | 70 to 126 / 77 to 131 s | 7,388 to 20,011 | 0 |
| 3,000 in 30 s, 75 of them at a time | 0.05 to 0.07 / 0.4 to 0.7 s | 29 to 43 / 39 to 49 s | 0 to 152 | 0 |
| 600 in 30 s, and 3,000 look on | 0.11 to 0.15 / 0.4 to 0.7 s | 21 to 22 / 22 to 23 s | 0 | 0 |
| 600 a minute, for as long as you like | 0.02 to 0.03 / 0.1 s | within a second, 99 of 100 | 0 | 0 |
| 2,000 in 10 s for 200 seats | 0.06 to 0.19 / 0.7 to 1.2 s | 5 to 6 / 6 to 8 s | 2,654 to 4,509 | 0 |

Afterwards the usual 600 are served as fast as at the beginning, no rule is broken, and no container had to be
started again. With 600 a minute for 16 minutes, the memory of every container stayed level from the sixth on.

A crowd of 2,700 is three times what this machine can serve, and it runs on the same four processors. Two to four of
its 45,000 requests ended badly each time: no answer within 20 seconds, or "come back" for the twentieth time. The
page sends a request again that had no answer, and nobody had paid for nothing.

## What it found

All of this showed on the small machine. The first version answered 2,000 buyers with 3,814 errors and sold seats to
79 of them. What was in the way, in the order in which it showed:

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

Version 1.0.0 looked finished, and yet this crowd only bought and went home. Three questions were left: what about
those who only look, what comes after the sale, and what does a part do that hangs? They found this:

| Found in 1.0.0 | Changed | Effect |
|---|---|---|
| The proxy compressed every live map and kept 1 to 1.7 MB for each. At 300 open maps the kernel ended it, and with it the shop | `Cache-Control: no-transform` on the stream, 1 GB for the proxy, 3,000 maps to a web process | 0.12 MB each; 8,000 visitors at once get a map or a polite refusal |
| Each seat went to each map as a message of its own, and all followers were served in one go | What changed in half a second is one message; 50 followers at a time | with 3,000 looking on, seats held in 58 / 293 ms. Before, 123 / 693 ms in one run and 335 / 2,400 ms in another |
| A cancelled event with 200 orders: the refund locked the payment and then the order, the bank's callback the order and then the payment. 11 deadlocks | Always the order first | everybody had the money after 7 s, not after 100 s |
| Since Docker 29, a container gets 1,024 open files, and so many maps are open soon | A web process asks for 10,000 itself | |
| A page that was refused its live map never asked again | It asks after 2 to 6 seconds | |
| The page gave up after being asked to come back eight times, about half a minute. The crowd of this test did so twenty times, so it never showed | Twenty times for both, and a test compares them | |

The crowd had its own mistakes. On a machine that is full, k6 notices late that the half minute is over: 2,969 came
instead of 2,700. And a buyer whose bank did not answer went on waiting for tickets instead of pressing the button
again. Now exactly as many come as were asked for, and each of them is accounted for at the end.

On the desktop, 35 minutes of `make stress` and all drills found one thing more, in the demo and not in the shop. The
mail catcher keeps the letters in memory, and it was at 92 % of its 128 MB. That is what 4,800 letters at once need;
with 12,000 the kernel ends it. Now it may use 512 MB, and 10,000 letters fill 44 % of that.

## Query plans

`make plans` fills a scratch database with 2.5 years of business (40 organisers, 1,000 events, 285,600 orders, 570,600
tickets) on the small machine, asks the program what visitors, organisers and the sweeps ask all day, and has
PostgreSQL say how it found each answer. Two questions read far too much, and migration 0007 is the answer:

| Question | Before | After |
|---|---|---|
| Which tickets do not open the door any more? | 63 ms, 9,643 pages: every ticket ever sold | 13 ms, 614 pages |
| All orders of this e-mail address | 12.7 ms, 3,397 pages: every event of the organiser | 5.9 ms, 5 pages |

The others: front page 126 pages, an event 8, its map 35, what is free 45, an order 40, each sweep's "what is
due?" 1 to 5. A page is 8 kB from memory. The report about an event reads 3,372 pages in 20 ms, and nobody asks
for that every second. The nightly check of everything reads everything, in 41 seconds.

The migration builds its indexes with `CONCURRENTLY` and was tried during a sale: nobody waited.

## What this does not show

Real providers, buyers on slow phones, a network between the parts. Numbers for your server come from the same command
on your server, with the demo's settings and before it has real customers.
