#!/bin/sh
# Run the backend tests against a disposable PostgreSQL container.
# Set CONSULY_TEST_DATABASE_URL to use an existing server instead. That server
# must be disposable: the tests recreate its consuly_* roles and database.
set -eu
cd "$(dirname "$0")/.."

if [ -z "${CONSULY_TEST_DATABASE_URL:-}" ]; then
  engine=${CONTAINER_ENGINE:-$(command -v docker || command -v podman)}
  image=$(sed -n 's/^ *image: \(.*postgres:.*\)$/\1/p' compose.yaml)
  id=$("$engine" run -d --rm -e POSTGRES_PASSWORD=test -p 127.0.0.1::5432 "$image")
  trap '"$engine" stop "$id" >/dev/null' EXIT INT TERM
  port=$("$engine" port "$id" 5432/tcp | head -n 1 | sed 's/.*://')
  tries=0
  # Checking over TCP skips the image's temporary socket-only setup server.
  until "$engine" exec "$id" pg_isready -q -h 127.0.0.1 -U postgres; do
    tries=$((tries + 1))
    [ "$tries" -lt 60 ] || { echo "PostgreSQL did not start" >&2; exit 1; }
    sleep 1
  done
  export CONSULY_TEST_DATABASE_URL="postgresql+psycopg://postgres:test@127.0.0.1:$port/postgres"
fi

cd backend
uv run --frozen pytest "$@"
