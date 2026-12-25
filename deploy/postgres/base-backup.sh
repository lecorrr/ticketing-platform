#!/bin/sh
# Inside the container `postgres`, started by scripts/backup.sh: base-backup.sh <how many to keep>
#
#   /backups/<database system identifier>/base/<when it was complete, UTC>/   a copy of everything
#   /backups/<database system identifier>/wal/                                the log since then
set -eu

keep=$1
cluster=$(pg_controldata "$PGDATA" | sed -n 's/^Database system identifier: *//p')
home=/backups/$cluster
new=$home/base/unfinished
mkdir -p "$home/base"
# What is left of one that was cut off.
rm -rf "$new"

pg_basebackup --username=postgres --pgdata="$new" --format=tar --gzip --wal-method=stream \
    --checkpoint=fast
# Reads all of it again and compares it with the checksums PostgreSQL wrote down.
pg_verifybackup --quiet --format=tar --no-parse-wal "$new"
size=$(du -sk "$new" | cut -f 1)
# It brings back any moment after the one in its name.
label=$(date -u +%Y%m%dT%H%M%SZ)
mv "$new" "$home/base/$label"
fsync "$home/base"

for old in $(find "$home/base" -mindepth 1 -maxdepth 1 -name '*Z' | sort -r | tail -n +"$((keep + 1))"); do
    rm -rf "$old"
done
# The log from before the oldest copy that is left is of no use any more.
oldest=$(find "$home/base" -mindepth 1 -maxdepth 1 -name '*Z' | sort | head -n 1)
first=$(tar -xzOf "$oldest/base.tar.gz" backup_label \
    | sed -n 's/^START WAL LOCATION: .*(file \([0-9A-F]*\))$/\1/p')
if [ -n "$first" ] && [ -d "$home/wal" ]; then
    pg_archivecleanup --clean-backup-history --strip-extension=.gz "$home/wal" "$first"
fi

# The age of the newest one is on the dashboard, and there is an alert about it.
psql --username=postgres --dbname=ticketing --quiet --set=ON_ERROR_STOP=1 \
    --set=label="$label" --set=size="$((size * 1024))" <<'SQL'
INSERT INTO base_backups (label, size_bytes) VALUES (:'label', :size);
SQL
echo "backup $label: $((size / 1024)) MB, read back and correct"
