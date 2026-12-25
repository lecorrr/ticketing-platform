# Drills

`make drill` breaks the running system during a sale, one part after another, and measures what buyers notice.
Five buyers a second hold two seats each, pay, and wait for their tickets. A part is killed the hard way
(`SIGKILL`, as when a machine dies) or stands still for ten seconds, which is worse, because nobody is told.
Afterwards every buyer who paid is asked for their tickets and `ticketing verify` for the books. The pipeline runs
it on every push.

Measured on 25 December 2026 on a desktop with 12 cores (Ryzen 9 7900X3D), after a stress test and with 54,000 tickets
in the database. The last column has the worst of at least three runs on a machine with 4 processors.
**Nobody who paid was left without tickets, and no rule was broken, in any of them.**

| Drill | Requests that failed | Longest wait | Tickets, at the latest, after paying | With 4 processors |
|---|---|---|---|---|
| Another version, and back again | 0, with 306 buyers | 0.1 s | 2.0 s | 4.1 s |
| One of two web processes dies | 0 | 1.1 s | 1.2 s | 2.4 s |
| The worker that settles payments dies | 0 | under 0.1 s | 2.0 s | 4.2 s |
| The relay between database and RabbitMQ dies | 0 | under 0.1 s | 2.0 s | 3.1 s |
| RabbitMQ dies | 0 | under 0.1 s | 7.1 s | 7.2 s |
| Redis dies | 5: "try again", for 0.2 s | 3.1 s | 1.1 s | 1.4 s |
| PgBouncer dies | 5: "try again", for 0.1 s | 3.1 s | 4.1 s | 6.1 s |
| PostgreSQL dies | 17: "try again", for 3.0 s | 6.0 s | 5.1 s | 4.4 s |
| No callback comes for 15 seconds | 0 | under 0.1 s | 3.0 s | 3.1 s |
| The proxy dies | 8: no answer, for 0.3 s | 1.0 s | 2.1 s | 4.1 s |
| Everything dies in the same moment | 14: no answer or "try again", for 0.6 s | 4.2 s | 5.4 s | 9.9 s |
| Redis stands still for 10 seconds | 65: "try again", for 7.8 s | 10.0 s | 1.0 s | 2.3 s |
| RabbitMQ stands still for 10 seconds | 0 | under 0.1 s | 11.1 s | 10.3 s |
| PostgreSQL stands still for 10 seconds | 16: "try again", for 4.6 s | 11.5 s | 11.0 s | 12.1 s |

A deploy and the way back took 54 seconds together, with 4 processors 31 to 34 seconds each. When the pages or the proxy
change too, their port is closed for a moment: 6 requests within 0.3 seconds had to be sent again, which the page does
by itself, and nobody waited longer than a second.

## The evening after the sale

`make evening` sells 200 orders for each of two events. For one the doors open, and every ticket is shown at two of
them in the same moment: of 800 scans, 400 let somebody in and 400 said "already used", at 547 scans a second with
14 ms for one (99 of 100 within 23 ms). The other event is cancelled: all 200 buyers had their money and the letter
after 6 seconds. With 4 processors it was 170 to 270 scans a second, and 10 to 14 seconds until the letter. Nobody got
more back than they had paid, and the books are the same as the banks'.

## A release that cannot start

Not staged: a new version wanted other settings for a queue, and RabbitMQ refuses to change a queue that exists.
The deploy stopped after 9 seconds:

```
amqp.exceptions.PreconditionFailed: Queue.declare: (406) PRECONDITION_FAILED - inequivalent arg
'x-delivery-limit' for queue 'dead' in vhost '/': received the value '-1' of type 'signedint' but current is none
FAILED: worker 1.0.13 does not start; worker 1.0.12 goes on running
```

The version before went on selling, `.env` still named it, and the new container was gone.

## Somebody destroys data

`make accident` runs one wrong statement in the middle of a sale: every ticket is void, for thousands of people.
Then it does what [the runbook](runbook.md#restore) says, in one of two ways.

| Way | Took | Nobody could buy for | Had to choose seats again | Had paid for nothing |
|---|---|---|---|---|
| Repair: the state before is brought back beside the running database, and the wrecked rows are copied over | 11 s | 0.1 s | 0 of 138 buyers | 0 |
| Go back: the shop closes, and the whole database goes back to the last good second | 28 s | 22.6 s | 5 of 227 | 42, all 42 named by `reconcile` for sending back |

Repairing is better in every column. Going back is for a disaster that leaves nothing to repair. With 4 processors
they took 16 and 49 seconds.

## The machine is gone

From the encrypted copy alone, on an empty machine with 4 processors: 28 seconds until the shop answered again, with
19,141 orders and no rule broken. What was sold in the last one to two minutes before the fire is missing; the
providers' lists name who paid for it.

## By hand

- **An alert that arrives**: the worker stopped at 0:00; the letter was there after 102 seconds, and the one that
  it is over 117 seconds after the start.
- **All internal passwords changed** on a running server: 29 seconds, 15 of them with "try again".
- **The machine switched off and on**: every container came back by itself, PostgreSQL after 3 seconds.

## What went wrong on the way

The drills are worth it for this list. Each of these is fixed and has a test, or is part of a drill.

- **74 of 114 buyers waited 90 seconds** when callbacks were lost. The program knew that it should ask the bank,
  and began after two minutes. Now the order's page says that the buyer is back from the bank.
- **An alert after every rush**: Celery tells RabbitMQ when a reminder expires, and RabbitMQ then puts it among the
  dead letters. Now the worker drops late ones, and `dead` holds only what killed workers.
- **The drill was wrong**: it counted 8 victims after going back in time, where 44 had paid. It asked only buyers
  who were waiting at that moment. Now it asks every single one again.
- **"The last good second" was not good**: `verify` on the restored copy found the damage in there. It was the
  second in which the statement ran. The runbook now says what that looks like.
- **A restore that failed left the shop closed**, because the script opened it again only after success.
- **PgBouncer remembered "no such host" for 15 seconds** after a restore had replaced the database. Now for one.
- **After a restore, the next one would have followed the old branch** of PostgreSQL's log: the file that says where
  it branched was never archived.
- **The log's archive stood still for good** after a new database had met the old folder: PostgreSQL refuses to
  overwrite. Now every database has a folder of its own.
- **A deploy closed the shop for a moment without need.** It leaves the proxy alone when nothing in it has changed,
  and compares the images for that. But every local build made a new image and took the old one away, so there was
  nothing to compare with. Now an image that has not changed stays the same one.
- **Commands typed into a running container got it killed**: they shared its memory limit. Now they have a
  container of their own, `tool`.
- **The cash register's shift** lasts 24 hours by law. A shop that sells at midnight never closed it, and Checkbox
  refused from then on.
- **RabbitMQ deletes a message after twenty looks at it**, by default, also a dead letter that people look at.
