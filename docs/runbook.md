# Runbook

For whoever keeps the shop open. Commands are typed in the project's folder on the server.
`make help` lists the short ones, and `docker compose run --rm tool --help` those of the program.

- [A new version](#a-new-version)
- [Restore](#restore)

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
