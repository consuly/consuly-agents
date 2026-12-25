#!/bin/sh
# Create the two roles and the database. Runs once, on an empty volume.
# On a managed PostgreSQL, run the same SQL by hand.
set -eu
psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" \
  -v owner_password="$OWNER_PASSWORD" -v app_password="$APP_PASSWORD" <<'SQL'
CREATE ROLE consuly_owner LOGIN PASSWORD :'owner_password';
CREATE ROLE consuly_app LOGIN PASSWORD :'app_password';
CREATE DATABASE consuly OWNER consuly_owner;
SQL
