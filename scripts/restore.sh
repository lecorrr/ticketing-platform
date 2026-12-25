#!/bin/sh
# Brings the database back from its backups, in a new volume beside the one that is in use:
#
#   scripts/restore.sh                            everything there is
#   scripts/restore.sh --to 2026-12-24T12:02:00Z  as it was at that moment
#   scripts/restore.sh --rehearse                 everything, checked, timed and thrown away again
#   scripts/restore.sh --use VOLUME               the program works with this one from now on
#
# The first three change nothing that is in use. The last one keeps the old volume, so it can be
# taken back the same way.
set -eu
cd "$(dirname "$0")/.."
. scripts/settings.sh

usage() {
    sed -n '4,7s/^# *//p' "$0" >&2
    exit 2
}

fail() {
    echo "FAILED. $*" >&2
    exit 1
}

in_restored() {
    docker compose exec --no-TTY restored \
        psql --username=postgres --dbname=ticketing --tuples-only --no-align --command "$1"
}

use() {
    docker volume inspect "$1" > /dev/null
    before=$(setting DATABASE_VOLUME)
    # The log branched off where the restore ended, and this file says where. Without it a later
    # restore that starts from an older copy would follow the old branch.
    DATABASE_VOLUME=$1 docker compose run --rm --no-deps --no-TTY --entrypoint sh postgres -c '
        for file in "$PGDATA"/pg_wal/*.history; do
            sh /etc/postgresql/archive-wal.sh "$file" "$(basename "$file")"
        done' || fail "Another restored database took over after this one was made. Restore again."
    keep_setting DATABASE_VOLUME "$1"
    docker compose up --detach --no-build --wait --wait-timeout 180 \
        || fail "To go back: scripts/restore.sh --use ${before:-${project}_database}"
    echo "the program works with $1"
    scripts/backup.sh
}

project=$(docker compose config | sed -n 's/^name: //p')
RESTORE_TO=
rehearse=
case "${1:-}" in
    "") [ $# -eq 0 ] || usage ;;
    --rehearse) [ $# -eq 1 ] || usage; rehearse=yes ;;
    --use) [ $# -eq 2 ] || usage; use "$2"; exit 0 ;;
    --to)
        [ $# -eq 2 ] || usage
        # UTC, as in the logs. A time without a zone would be somebody's guess.
        echo "$2" | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z$' || usage
        RESTORE_TO=$2
        ;;
    *) usage ;;
esac

started=$(date +%s)
RESTORED_VOLUME=${project}_database_$(date -u +%Y%m%dT%H%M%SZ)
export RESTORE_TO RESTORED_VOLUME

# If the database still runs, its last minute is not in the archive yet. A transaction of its own
# marks "now", because PostgreSQL stops only at one that is later than the moment asked for.
if docker compose exec --no-TTY postgres pg_isready --quiet 2> /dev/null; then
    docker compose exec --no-TTY postgres \
        psql --username=postgres --quiet --tuples-only --no-align --set=ON_ERROR_STOP=1 <<'SQL'
SELECT pg_current_xact_id() \g /dev/null
SELECT pg_walfile_name(pg_switch_wal()) AS last \gset
SET ticketing.last = :'last';
DO $$ BEGIN
    FOR i IN 1..300 LOOP
        PERFORM pg_stat_clear_snapshot();
        EXIT WHEN (SELECT last_archived_wal >= current_setting('ticketing.last')
                   FROM pg_stat_archiver);
        PERFORM pg_sleep(0.1);
    END LOOP;
END $$;
SQL
fi

docker compose rm --stop --force restored > /dev/null 2>&1 || true
docker compose up --detach --no-deps --wait --wait-timeout 3600 restored || {
    docker compose logs --no-log-prefix --tail 30 restored >&2
    docker compose rm --stop --force restored > /dev/null 2>&1
    docker volume rm "$RESTORED_VOLUME" > /dev/null
    fail "Nothing that is in use has changed."
}
ready=$(($(date +%s) - started))
echo "restored after $ready s: $(in_restored "
    SELECT count(*) || ' orders, the last one of ' || coalesce(max(created_at)::text, 'never')
    FROM orders")"
docker compose run --rm --no-deps --no-TTY \
    --env TICKETING_DATABASE_URL="postgresql://ticketing_worker:$(setting WORKER_PASSWORD)@restored:5432/ticketing" \
    tool verify
docker compose rm --stop --force restored > /dev/null 2>&1

if [ "$rehearse" ]; then
    docker volume rm "$RESTORED_VOLUME" > /dev/null
    echo "the rehearsal took $(($(date +%s) - started)) s with the check, and has left nothing behind"
else
    echo "It is in $RESTORED_VOLUME and not in use. To use it:"
    echo "scripts/restore.sh --use $RESTORED_VOLUME"
fi
