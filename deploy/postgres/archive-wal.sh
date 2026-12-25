#!/bin/sh
# PostgreSQL's archive_command: archive-wal.sh <path of a finished piece of the log> <its name>
# Without these pieces a backup only brings back the moment it was made.
set -eu

# Another database that is set up on this machine later has pieces with the same names.
cluster=$(pg_controldata "$PGDATA" | sed -n 's/^Database system identifier: *//p')
wal=/backups/$cluster/wal
kept=$wal/$2.gz
mkdir -p "$wal"

# After a crash PostgreSQL may hand over again what is here already.
if [ -f "$kept" ]; then
    gunzip -c "$kept" | cmp -s - "$1" && exit 0
    echo "$kept exists and is something else" >&2
    exit 1
fi

# Under its real name only when all of it is on the disk: a power cut must not leave half a file
# that looks whole. Most pieces are nearly empty and shrink from 16 MB to a few kilobytes.
gzip -c "$1" > "$kept.part"
fsync "$kept.part"
mv "$kept.part" "$kept"
fsync "$wal"
