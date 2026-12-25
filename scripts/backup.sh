#!/bin/sh
# Copies the database while it is in use, and sends the copy away from this machine:
#
#   scripts/backup.sh           everything, every night. Reads the copy back; keeps the last seven.
#   scripts/backup.sh --send    only sends what the log has gained, every minute
#
# deploy/systemd has the timers for both, and scripts/restore.sh is the way back.
set -eu
cd "$(dirname "$0")/.."
. scripts/settings.sh

case "${1:-}" in
    "") docker compose exec --no-TTY postgres sh -s 7 < deploy/postgres/base-backup.sh ;;
    --send) ;;
    *) echo "usage: scripts/backup.sh [--send]" >&2; exit 2 ;;
esac

if [ -z "$(setting RESTIC_REPOSITORY)" ]; then
    echo "NOT SENT AWAY: without RESTIC_REPOSITORY the only copy is on the database's own disk" >&2
    exit 0
fi
# A new place is empty and has to be prepared once. That fails if there is something already.
docker compose run --rm --no-TTY offsite cat config > /dev/null 2>&1 \
    || docker compose run --rm --no-TTY offsite init
docker compose run --rm --no-TTY offsite backup --quiet --tag ticketing /backups
# There is an alert about the age of this.
docker compose exec --no-TTY postgres \
    psql --username=postgres --dbname=ticketing --quiet --set=ON_ERROR_STOP=1 <<'SQL'
INSERT INTO offsite_copy (sent_at) VALUES (now())
ON CONFLICT (only_row) DO UPDATE SET sent_at = excluded.sent_at;
SQL
echo "sent away"
