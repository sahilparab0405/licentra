\set ON_ERROR_STOP on

-- Idempotent role and schema bootstrap for Licentra (Blueprint v2.0 Sec. 11).
-- Run as a superuser/admin role against the target database.
-- Required psql variables: db_name, owner_password, app_password.

\if :{?db_name}
\else
  \echo 'ERROR: psql variable db_name is required'
  \quit 1
\endif
\if :{?owner_password}
\else
  \echo 'ERROR: psql variable owner_password is required'
  \quit 1
\endif
\if :{?app_password}
\else
  \echo 'ERROR: psql variable app_password is required'
  \quit 1
\endif

SELECT (:'db_name' = '' OR :'owner_password' = '' OR :'app_password' = '') AS has_empty_var \gset
\if :has_empty_var
  \echo 'ERROR: db_name, owner_password, and app_password must be non-empty'
  \quit 1
\endif

SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'licentra_owner') AS need_owner \gset
\if :need_owner
  CREATE ROLE licentra_owner LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
\endif
ALTER ROLE licentra_owner LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD :'owner_password';

SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'licentra_app') AS need_app \gset
\if :need_app
  CREATE ROLE licentra_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION;
\endif
ALTER ROLE licentra_app LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION PASSWORD :'app_password';

SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'licentra_dispatch') AS need_dispatch \gset
\if :need_dispatch
  CREATE ROLE licentra_dispatch NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
\endif
ALTER ROLE licentra_dispatch NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;

SELECT NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'licentra_purge') AS need_purge \gset
\if :need_purge
  CREATE ROLE licentra_purge NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;
\endif
ALTER ROLE licentra_purge NOLOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO licentra_owner;

SELECT format('GRANT CONNECT ON DATABASE %I TO licentra_owner, licentra_app', :'db_name') \gexec
CREATE EXTENSION IF NOT EXISTS citext WITH SCHEMA public;
GRANT USAGE ON SCHEMA public TO licentra_app;
