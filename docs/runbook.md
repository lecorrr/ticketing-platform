# Runbook

For whoever keeps the shop open. Commands are typed in the project's folder on the server.
`make help` lists the short ones, and `docker compose run --rm tool --help` those of the program.

- [A new version](#a-new-version)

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
