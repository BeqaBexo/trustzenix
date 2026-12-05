#!/bin/sh
# Bundled database only (fresh volume): the app role that serves requests under Row-Level Security.
# It owns nothing, cannot bypass RLS and gets its table rights from migration 0013 (ADR-0020 §1).
set -eu
: "${APP_DB_PASSWORD:?set APP_DB_PASSWORD}"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v app_password="$APP_DB_PASSWORD" <<'SQL'
CREATE ROLE trustzenix_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE PASSWORD :'app_password';
GRANT CONNECT ON DATABASE trustzenix TO trustzenix_app;
SQL
