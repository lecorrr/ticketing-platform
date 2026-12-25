# Drills

`make drill` breaks the running system during a sale, one part after another, and measures what buyers notice.
Five buyers a second hold two seats each, pay, and wait for their tickets. A part is killed the hard way
(`SIGKILL`, as when a machine dies), and afterwards every buyer who paid is asked for their tickets and
`ticketing verify` for the books. The pipeline runs it on every push.

Measured on 24 December 2026, on one machine with 4 processors, twice; these are the worse numbers of the two.
**Nobody who paid was left without tickets, and no rule was broken, in any of them.**

| Drill | Requests that failed | Longest wait | Tickets, at the latest, after paying |
|---|---|---|---|
| Another version, and back again | 0, with 364 and 376 buyers | 0.1 s | 3.1 s |
| One of two web processes dies | 0 | 1.1 s | 2.4 s |
| The worker that settles payments dies | 0 | 0.1 s | 3.1 s |
| The relay between database and RabbitMQ dies | 0 | 0.3 s | 2.1 s |
| RabbitMQ dies | 0 | 0.1 s | 6.2 s |
| Redis dies | 7: "try again", for 0.4 s | 3.1 s | 1.4 s |
| PgBouncer dies | 8: "try again", for 0.2 s | 3.2 s | 4.4 s |
| PostgreSQL dies | 0 | 1.3 s | 2.5 s |
| No callback comes for 15 seconds | 0 | 0.1 s | 3.1 s |

A deploy took 31 to 34 seconds, and so did the way back. When the pages or the proxy change too, their port is
closed for a moment: 6 requests within 0.3 seconds had to be sent again, which the page does by itself, and nobody
waited longer than a second.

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
| Repair: the state before is brought back beside the running database, and the wrecked rows are copied over | 16 s | 0.1 s | 0 of 169 buyers | 0 |
| Go back: the shop closes, and the whole database goes back to the last good second | 49 s | 28.2 s | 5 of 345 | 42, all 42 named by `reconcile` for sending back |

Repairing is better in every column. Going back is for a disaster that leaves nothing to repair.

## The machine is gone

From the encrypted copy alone, on an empty machine: 28 seconds until the shop answered again, with 19,141 orders
and no rule broken. What was sold in the last one to two minutes before the fire is missing; the providers' lists
name who paid for it.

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
