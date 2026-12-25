#!/bin/sh
# Inside the container `restored`, started by scripts/restore.sh. Unpacks the newest base backup
# that was complete before RESTORE_TO (2026-12-24T12:02:00Z), lets PostgreSQL repeat what the log
# says happened after it, up to that moment, and stays up to be looked at.
set -eu

until=$(echo "${RESTORE_TO:-9999-12-31T23:59:59Z}" | tr -d ':-')
backup=
for found in /backups/*/base/*Z; do
    label=${found##*/}
    if [ -d "$found" ] && ! expr "$label" \> "$until" > /dev/null \
        && expr "$label" \> "${backup##*/}" > /dev/null; then
        backup=$found
    fi
done
if [ -z "$backup" ]; then
    echo "there is no base backup from before ${RESTORE_TO:-now}" >&2
    exit 1
fi

if [ ! -s "$PGDATA/PG_VERSION" ]; then
    echo "from the backup of ${backup##*/}"
    mkdir -p "$PGDATA"
    chmod 700 "$PGDATA"
    tar -xzf "$backup/base.tar.gz" -C "$PGDATA"
    tar -xzf "$backup/pg_wal.tar.gz" -C "$PGDATA/pg_wal"
    touch "$PGDATA/recovery.signal"
fi

# On the command line and not in the data, where the next restore would find them again.
wal=${backup%/base/*}/wal
set -- -c "restore_command=test -f $wal/%f.gz && gunzip -c $wal/%f.gz > %p" \
    -c recovery_target_action=promote
if [ -n "${RESTORE_TO:-}" ]; then
    # PostgreSQL takes no abbreviation of a zone here, and Z is one to it.
    set -- "$@" -c "recovery_target_time=${RESTORE_TO%Z}+00"
fi
# It leaves the archive to the database that is in use.
exec postgres -c config_file=/etc/postgresql/postgresql.conf -c archive_mode=off "$@"
