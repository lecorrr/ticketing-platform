#!/bin/sh
# Puts the passwords where PgBouncer reads them, a file in memory, and becomes PgBouncer.
set -eu
umask 077
printf '"ticketing_api" "%s"\n"ticketing_worker" "%s"\n' "$API_PASSWORD" "$WORKER_PASSWORD" \
    > /run/pgbouncer/users.txt
unset API_PASSWORD WORKER_PASSWORD
exec pgbouncer /etc/pgbouncer/pgbouncer.ini
