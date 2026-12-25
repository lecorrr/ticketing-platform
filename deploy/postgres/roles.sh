#!/bin/sh
# Runs once, when the database is created. The program never connects as the superuser.
#
#   ticketing_owner   owns the tables and runs migrations
#   ticketing_api     the web processes
#   ticketing_worker  the jobs, the relay and the command line
#   ticketing_lookup  owns the few functions that may look across organisers; cannot log in
set -eu

psql --username "$POSTGRES_USER" --dbname postgres --set ON_ERROR_STOP=1 \
    --set owner_password="$OWNER_PASSWORD" --set api_password="$API_PASSWORD" \
    --set worker_password="$WORKER_PASSWORD" <<'SQL'
CREATE ROLE ticketing_owner LOGIN PASSWORD :'owner_password' NOSUPERUSER NOBYPASSRLS;
CREATE ROLE ticketing_api LOGIN PASSWORD :'api_password' NOSUPERUSER NOBYPASSRLS;
CREATE ROLE ticketing_worker LOGIN PASSWORD :'worker_password' NOSUPERUSER NOBYPASSRLS;
CREATE ROLE ticketing_lookup NOLOGIN NOSUPERUSER NOBYPASSRLS;
-- The owner may switch to it to create functions, and has none of its rights otherwise.
GRANT ticketing_lookup TO ticketing_owner WITH INHERIT FALSE, SET TRUE;

-- A request that waits longer than this has lost its user already.
ALTER ROLE ticketing_api SET statement_timeout = '10s';
ALTER ROLE ticketing_api SET lock_timeout = '3s';
ALTER ROLE ticketing_api SET idle_in_transaction_session_timeout = '15s';
ALTER ROLE ticketing_worker SET statement_timeout = '60s';
ALTER ROLE ticketing_worker SET lock_timeout = '10s';
ALTER ROLE ticketing_worker SET idle_in_transaction_session_timeout = '60s';

CREATE DATABASE ticketing OWNER ticketing_owner;
REVOKE ALL ON DATABASE ticketing FROM PUBLIC;
GRANT CONNECT ON DATABASE ticketing TO ticketing_api, ticketing_worker;
SQL
