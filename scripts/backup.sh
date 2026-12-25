#!/bin/sh
# Copies the database while it is in use:
#
#   scripts/backup.sh  everything, every night. Reads the copy back; keeps the last seven.
#
# What the log gains in between, PostgreSQL copies by itself (deploy/postgres/archive-wal.sh).
set -eu
cd "$(dirname "$0")/.."

docker compose exec --no-TTY postgres sh -s 7 < deploy/postgres/base-backup.sh
