#!/bin/sh
set -eu
set +x

: "${POSTGRES_DB:?POSTGRES_DB must be set}"
: "${POSTGRES_USER:?POSTGRES_USER must be set}"
: "${LICENTRA_OWNER_PASSWORD:?LICENTRA_OWNER_PASSWORD must be set}"
: "${LICENTRA_APP_PASSWORD:?LICENTRA_APP_PASSWORD must be set}"

SQL_PATH="${BOOTSTRAP_SQL_PATH:-/opt/licentra/bootstrap_roles.sql}"

psql \
  -v ON_ERROR_STOP=1 \
  -v "db_name=${POSTGRES_DB}" \
  -v "owner_password=${LICENTRA_OWNER_PASSWORD}" \
  -v "app_password=${LICENTRA_APP_PASSWORD}" \
  --username "${POSTGRES_USER}" \
  --dbname "${POSTGRES_DB}" \
  -f "${SQL_PATH}"
