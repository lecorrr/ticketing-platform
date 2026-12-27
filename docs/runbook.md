# Runbook

For whoever keeps the shop open. Commands are typed in the project's folder on the server.
`make help` lists the short ones, and `docker compose run --rm tool --help` those of the program.

- [First start of a server](#first-start-of-a-server)
- [A new version](#a-new-version)
- [Before a big sale](#before-a-big-sale)
- [Alerts](#alerts)
- [Restore](#restore)
- [People and their access](#people-and-their-access)
- [Passwords and keys](#passwords-and-keys)
- [What takes up space](#what-takes-up-space)

## First start of a server

What it takes: Linux with Docker 25 and Compose 2.24.4 or newer, `make`, 4 processors, 8 GB of memory, 40 GB
of disk, ports 80 and 443 open to the world, and a domain name that points there. The server lets nobody
in with a password (SSH keys only, no root), has a firewall that allows SSH, 80 and 443, and installs
security updates by itself. Whoever is in the group `docker` is root there.

Redis wants this, or saving its data can fail when memory is short:

```bash
echo vm.overcommit_memory=1 | sudo tee /etc/sysctl.d/60-redis.conf && sudo sysctl --system
```

1. Put the project into `/srv/ticketing`. The timers below expect it there.
2. Write `.env`. It prints the lines that are yours to fill in; `.env.server.example` explains them.

   ```bash
   make env FOR=server
   ```

3. Keep a copy of `.env` in a password manager. Without `RESTIC_PASSWORD` the backups are noise, and
   without `TICKETING_TICKET_KEY` the tickets that are sold are worth nothing at the door.
4. Start. A line that still says `CHANGE-ME` stops the program, and it names the line.

   ```bash
   make up
   ```

5. Ask whether everything it needs answers: the database, the mail server, LiqPay, monobank and Checkbox
   with your keys, and the certificate as a browser sees it.

   ```bash
   make doctor
   ```

6. Let the first organiser in. This prints a link to choose a password with, and mails it too.

   ```bash
   docker compose run --rm tool create-organiser --name "Theatre" --fee-percent 5 --owner-email olena@example.com --owner-name "Olena"
   ```

7. Backups every night, and every minute what has been added since.

   ```bash
   sudo cp deploy/systemd/ticketing-* /etc/systemd/system/ && sudo systemctl daemon-reload
   ```

   ```bash
   sudo systemctl enable --now ticketing-backup.timer ticketing-offsite.timer
   ```

   ```bash
   make backup
   ```

8. Rehearse the way back once, before it is needed. It changes nothing that is in use.

   ```bash
   scripts/restore.sh --rehearse
   ```

9. Let somebody outside look at `https://your-domain/health/ready` every minute, such as an uptime
   service. A machine that is dead cannot say so itself.

The place for the backups should let this server add and not delete: an S3 bucket with object lock, or
restic's rest-server with `--append-only`. Otherwise whoever breaks into the server takes the backups
along. Old copies are then removed from another machine with `restic forget --prune`.

Grafana, Prometheus and Jaeger listen on the server itself only. From your own computer:

```bash
ssh -L 3000:localhost:3000 -L 9090:localhost:9090 -L 16686:localhost:16686 your-server
```

## A new version

```bash
make deploy TO=1.1.0
```

It takes about a minute and buyers notice nothing: new processes start beside the old ones, and the old
ones finish what they are doing. A version that does not start is left out, the reason is printed, and
the old one goes on. The way back takes half a minute:

```bash
make rollback
```

The images come from `REGISTRY`, where the release workflow puts them for every tag `v1.1.0`. Without a
registry, build them on the server first:

```bash
TAG=1.1.0 docker compose build
```

**What a migration may do.** While a deploy runs, both versions work with the same tables, and after a
rollback the old one works with the new tables for good. So every migration leaves the version before it
working:

| Wanted | This release | Next release | The one after |
|---|---|---|---|
| A new column that is always there | add it, nullable or with a default; write it | fill the old rows in batches; read it | `NOT NULL`, as `NOT VALID` and then `VALIDATE` |
| Another name or type | add the new one, write both | fill, read the new one | drop the old one |
| Something goes away | stop reading it | stop writing it | drop it |
| A new index | `CREATE INDEX CONCURRENTLY`, as migration 0007 does | | |

Every migration sets a `lock_timeout`: one that cannot get its lock fails and is tried again at a quieter
time, instead of standing in everybody's way. An applied one is never edited.

**A queue** cannot change its settings, RabbitMQ refuses. Give a changed one a new name.

**A changed file in `deploy/`** reaches PostgreSQL, PgBouncer, RabbitMQ, Prometheus, Grafana and
Alertmanager only when they start again. The first three make buyers wait a second or two.

```bash
docker compose restart pgbouncer
```

**The images of others** (PostgreSQL, Redis, Caddy …) are named in `compose.yaml` with their versions.
After a change there, `docker compose up --detach --wait` replaces those that differ. A new major version
of PostgreSQL does not read the old files; that is a project of its own.

## Before a big sale

Expect more people than seats in the first minute? Give the event a waiting room before it is published:
`"waiting_room": true` and `"shoppers"`, how many may choose seats at the same time. With 4 processors, 75
sold 3,000 seats in a minute and a half and nobody saw an error ([load test](load-test.md)). Twice the
processors, twice the shoppers.

More web processes help when the machine has processors to spare. With 12 cores, two of them served 2,000 people in
30 seconds without a waiting room, four served 3,000:

```bash
docker compose up --detach --no-recreate --scale api=4
```

Each of them lets 3,000 people have a seat map open, and each open map takes 0.12 MB in `web`. Its limit of 1 GB
is enough for two. For four, set `mem_limit: 2g` there first.

Tell Checkbox about it if you expect more than 2,500 orders an hour. Receipts would come late, tickets not.

Watch the dashboard "Sale". Its first row is what buyers feel.

## Alerts

They come by mail to `ALERT_TO`, and each says what to do first. `page` means now, also at night;
`ticket` means today.

| Alert | What it means | What to do |
|---|---|---|
| `BuyingFails` | More than 1.4 % of requests for places and payments fail or take over a second | [below](#buyingfails) |
| `TicketsComeLate` | Tickets are mailed later than a minute after they are asked for | `docker compose logs courier`: does the mail server refuse, or is it slow? After a crowd the letters stand in line and go out by themselves. Buyers can open their tickets from the page of the order meanwhile |
| `ProcessDown` | A process does not answer | `docker compose ps --all`, then its logs. A wrong setting stops a process with a message that names it |
| `HoldsDoNotEnd` | Nobody looks for expired holds, so unpaid places stay taken | One of `scheduler`, `rabbitmq`, `worker` is stuck: `docker compose logs`, then `docker compose restart` that one |
| `MessagesWait` | Work waits for RabbitMQ | `docker compose ps rabbitmq relay`. Nothing is lost |
| `WorkOverdue` | Payments, refunds or letters are more than five minutes late | `docker compose logs worker courier`. Usually a provider that does not answer |
| `ReceiptsWait` | Fiscal receipts wait for more than an hour | After a big sale that is arithmetic: 45 a minute. Otherwise `docker compose logs cashier`. Receipts that Checkbox has refused: put right why, then `docker compose run --rm tool retry-receipts --organiser …` |
| `TasksFail` | A job ended in an error nobody foresaw: a bug | The log has it with the ids. The job is tried again by itself |
| `DeadLetters` | A message killed five workers one after another | [below](#deadletters) |
| `ProviderHeldBack` | LiqPay, monobank or Checkbox keeps failing | Their status page. Buyers are offered the other bank. If it lasts, take it out of `TICKETING_PAYMENT_PROVIDERS` and `docker compose up --detach --wait` |
| `RefundRefused` | A buyer waits for money | The order's page has the reason, often too little on the merchant account. Then `POST /v1/organiser/refunds/{id}/retry` |
| `BooksDiffer` | Our books and a provider's list disagree | [below](#booksdiffer) |
| `RulesBroken` | A seat sold twice, money without a trace: what must never be | [below](#rulesbroken) |
| `LogNotKept` | PostgreSQL cannot copy its log away; a restore would miss everything from now on | `docker compose logs postgres`. Usually the disk is full |
| `NoFreshBackup` | No backup for 26 hours | `make backup`, then `systemctl status ticketing-backup` |
| `CopyNotSentAway` | The backups are on this machine only | `scripts/backup.sh --send` says what is wrong |
| `CertificateRunsOut` | Browsers refuse the certificate, or will within ten days | `make doctor`, then `docker compose logs web`. The name points elsewhere, or port 80 cannot be reached |
| `PartitionsRunOut` | In five days there is no table for new rows, and sales stop | `docker compose run --rm tool partitions` says what is in the way |
| `DiskFillsUp` | Less than 5 GB are left | [What takes up space](#what-takes-up-space) |

### BuyingFails

1. Did it begin with a deploy? `make rollback` first, and look for the cause afterwards.
2. The dashboard "Sale", row "Buying": which route, and are they errors or slow answers?
3. Many 503 with the code `busy`: more people than this machine can serve. More web processes, if the
   processors are not all busy; and a waiting room for the next sale.
4. Errors: `docker compose logs api | grep '"level": "error"'`. Every line has a `request_id`; the same
   one is in the answer the buyer got, and in the trace.
5. Slow: Jaeger, service `api`, the slowest traces. PostgreSQL writes statements that take longer than
   half a second into its log.

### DeadLetters

```bash
docker compose run --rm tool dead-letters
```

It shows the job and the ids it was given. The work itself is not lost, because the database says that
it is still due, and a sweep asks for it again. If that kills the next worker too, the ids tell which
row does it. Afterwards, `--drop` deletes the messages that were shown.

### BooksDiffer

```bash
docker compose run --rm tool reconcile --since 2026-12-24
```

| `kind` | What happened | What to do |
|---|---|---|
| `missed` | Somebody paid, and every message about it was lost | Nothing: finding it settles it, with tickets or a refund |
| `unknown_here` | The provider has a payment whose order does not exist | After a restore to an earlier moment that is expected: send the money back in the provider's cabinet. Otherwise somebody uses the same merchant account |
| `unknown_there` | We think it was paid, and the provider has never heard of it | Look at the event's sales and at who had access. This should be impossible |
| `other_amount` | The sums differ | The provider's cabinet has the history |
| `other_refund` | Money went back past the program | Somebody did it by hand in the cabinet. Refund the order here as well, so that the places are free again |

### RulesBroken

```bash
docker compose run --rm tool verify
```

Prints the rule and five examples of rows that break it. Do not correct them by hand before the cause is
known: `audit_log` says who did what, and `provider_events` what the providers said. If a statement typed
by hand did it, see [Repair](#a-wrong-statement-repair).

## Restore

What a backup protects from: at most a minute of sales is lost if the database goes, two if the whole
machine goes. Bringing 20,000 orders back took 4 to 15 seconds, depending on how much log there was to go
through since the last full copy, and 28 seconds on a new machine from the encrypted one. Measure it with
your own data: `scripts/restore.sh --rehearse`.

### A wrong statement: repair

An `UPDATE` without its `WHERE`, rows deleted by mistake. The sale goes on; the state before is brought
back beside it, and the wrecked rows are copied over. `make accident` does all of this on a demo.

1. The last good second, in UTC. PostgreSQL's log, the audit log or your terminal's history has it.

   ```bash
   make restore AT=2026-12-24T12:02:00Z
   ```

   It says how many orders are in there and whether all rules held, and prints the name of a volume. If
   the check complains about what you are trying to undo, the moment was not early enough.

2. Start that copy again to read from it:

   ```bash
   RESTORED_VOLUME=ticketing_database_20261224T121500Z docker compose up --detach --no-deps --wait restored
   ```

3. Take the good rows over into a table of their own. This is the example of the drill, where every
   ticket was voided:

   ```bash
   docker compose exec -T restored psql -U postgres -d ticketing -c "COPY (SELECT id, status, voided_at FROM tickets) TO STDOUT" | docker compose exec -T postgres psql -U postgres -d ticketing -c "CREATE TABLE good (id uuid, status text, voided_at timestamptz)" -c "COPY good FROM STDIN"
   ```

4. Repair in one transaction, and touch only what the accident touched: tickets that were used or
   refunded since then stay as they are, and those sold after the last good second are not in the copy.

   ```bash
   docker compose exec postgres psql -U postgres -d ticketing
   ```

   ```sql
   BEGIN;
   UPDATE tickets SET status = coalesce(good.status, 'valid'), voided_at = good.voided_at
   FROM tickets AS wrecked LEFT JOIN good USING (id)
   WHERE tickets.id = wrecked.id AND wrecked.voided_at = '2026-12-24 12:02:07.123456+00';
   -- As many rows as were wrecked? Then:
   COMMIT;
   DROP TABLE good;
   ```

5. `docker compose run --rm tool verify`, then remove the copy:
   `docker compose rm --stop --force restored`, and `docker volume rm` with the name from step 1.

### A disaster: go back

Only if there is nothing left to repair. Everything after the chosen moment is gone, sales included, so
the shop closes first.

```bash
docker compose stop api
```

```bash
make restore AT=2026-12-24T12:02:00Z
```

```bash
scripts/restore.sh --use ticketing_database_20261224T121500Z
```

```bash
docker compose start api
```

Then somebody has paid for orders that no longer exist. This names the payments, and each has to be sent
back in the provider's cabinet:

```bash
docker compose run --rm tool reconcile --since 2026-12-24
```

The old volume is kept, and `--use` with its name undoes the step. Buyers whose tickets were sold after
that moment have tickets that the door calls forged: write to them.

### A new machine

You need the project, the `.env` from the password manager, and Docker.

```bash
docker compose up backups-folder
```

```bash
docker compose run --rm --volume ticketing_backups:/restore offsite restore latest:/backups --target /restore
```

```bash
scripts/restore.sh
```

It prints the command that puts the database to use. After that everything starts, and the domain name
has to point to the new machine.

## People and their access

- **Somebody lost the phone or the password**: another owner sends them a new invitation. If there is no
  other owner: `docker compose run --rm tool reset-access --email …` prints a link. Be sure who is
  asking; this is the way in for everybody who can convince you.
- **Somebody leaves**: an owner disables them. Refunds, cancelling an event and managing staff end at once,
  everything else, such as putting an event on sale, within ten minutes. What they did stays in the audit
  log.
- **A buyer lost the letter**: staff find the order by e-mail address and send the letter again.
- **A buyer wants their data deleted**: there is no command. Orders are bookkeeping and have to be kept
  for as long as the tax law says; ask a lawyer before deleting.

## Passwords and keys

All of them are in `.env`, readable for its owner only.

| Name | Who uses it | To change it |
|---|---|---|
| `POSTGRES_`, `OWNER_`, `API_`, `WORKER_PASSWORD` | PostgreSQL, PgBouncer and the program | First in the database (below), then in `.env`, then `docker compose up --detach --wait` |
| `RABBITMQ_PASSWORD` | the program | `docker compose exec rabbitmq rabbitmqctl change_password ticketing …`, then as above |
| `REDIS_PASSWORD` | the program | `.env`, then as above |
| `LIQPAY_`, `MONOBANK_`, `CHECKBOX_…` | the program | In the provider's cabinet, then as above. LiqPay signs with the key itself: callbacks that are on their way at that moment are refused, and the payments are asked about instead |
| `TICKETING_SECRET_KEY` | the program | `.env`, then as above. Everybody is signed out, links in letters stop working, and staff with a second factor need `reset-access` |
| `TICKETING_TICKET_KEY` | the program | Only when every event with sold tickets is over: the door refuses what the old key has signed |
| `RESTIC_PASSWORD` | backups | `restic key add`, then `restic key remove` for the old one |
| `GRAFANA_PASSWORD` | people | In Grafana |

```bash
docker compose exec postgres psql -U postgres -c "ALTER ROLE ticketing_api PASSWORD '…'"
```

Changing all the internal ones together took 29 seconds. For about 15 of them visitors were told to try
again, so do it at night.

## What takes up space

```bash
docker system df --verbose
```

- **Backups**: seven full copies and the log between them, in the volume `ticketing_backups`.
- **Old databases** after a restore: `docker volume ls --filter name=ticketing_database`. The one in use is
  `DATABASE_VOLUME` in `.env`, or `ticketing_database` if there is no such line. Another one can go when
  nobody misses anything in the new one: `docker volume rm …`.
- **Old versions**: `docker image ls "ticketing-*"`. Keep `TAG` and `PREVIOUS_TAG` of `.env`.
- **Metrics** stop at 5 GB or 35 days, logs at 30 MB per container, by themselves.
- **The build cache**, if images are built here: `docker builder prune`.
