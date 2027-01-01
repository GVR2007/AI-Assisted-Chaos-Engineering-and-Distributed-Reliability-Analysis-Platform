#!/bin/sh
# Create the least-privilege role the demo services log in as.
#
# Without this every service connected as POSTGRES_USER -- the image's
# bootstrap superuser, whose password is committed in this repository.
# Superuser access to a container permits command execution inside it, on the
# same network as every other demo service (issue #7).
#
# Runs before 02-schema.sql so the grants in 03-grants.sh have a role to name.
# Identifiers and literals are passed as psql variables, never interpolated
# into the SQL text.
set -eu

: "${DEMO_APP_DB_USER:?the application role name is required}"
: "${DEMO_APP_DB_PASSWORD:?the application role password is required}"

psql --no-password --set ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set app_user="$DEMO_APP_DB_USER" \
    --set app_password="$DEMO_APP_DB_PASSWORD" <<'EOSQL'
-- NOLOGIN privileges are left at their defaults: this role may connect and
-- nothing more. Table privileges are granted in 03-grants.sh.
CREATE ROLE :"app_user" LOGIN PASSWORD :'app_password';

-- PUBLIC may create objects in `public` by default on older servers, and may
-- always use it. Take both away, then give the role only what it needs.
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"app_user";
EOSQL
