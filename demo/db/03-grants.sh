#!/bin/sh
# Grant the application role row-level access to the demo tables, and nothing
# else. It does not own them, so it cannot drop or alter them (issue #7).
#
# Runs after 02-schema.sql, when the tables exist.
set -eu

: "${DEMO_APP_DB_USER:?the application role name is required}"

psql --no-password --set ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set app_user="$DEMO_APP_DB_USER" <<'EOSQL'
GRANT SELECT ON stock TO :"app_user";
GRANT SELECT, INSERT, UPDATE ON orders TO :"app_user";
GRANT SELECT, INSERT, UPDATE ON payments TO :"app_user";
EOSQL
