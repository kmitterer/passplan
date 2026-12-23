#!/bin/sh
# One database and one login role per owning application (ADR 0006): passplan_executive and
# passplan_administrator. Passwords come from the environment (.env); nobody else may connect.
# Runs once, when the data volume is empty (docker-entrypoint-initdb.d).
set -eu

create() {
  name="$1"
  password="$2"
  psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v name="$name" -v password="$password" <<'SQL'
CREATE ROLE :"name" LOGIN PASSWORD :'password';
CREATE DATABASE :"name" OWNER :"name";
REVOKE CONNECT, TEMPORARY ON DATABASE :"name" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"name" TO :"name";
SQL
  echo "init-databases: created database and role $name"
}

create passplan_executive "${PASSPLAN_EXECUTIVE_DB_PASSWORD:?set in .env}"
create passplan_administrator "${PASSPLAN_ADMINISTRATOR_DB_PASSWORD:?set in .env}"
