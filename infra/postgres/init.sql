-- Runs automatically once when the Postgres volume is first initialized.
CREATE EXTENSION IF NOT EXISTS pgcrypto;
CREATE EXTENSION IF NOT EXISTS vector;

-- Non-superuser runtime role so PostgreSQL RLS policies are strictly enforced.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'opsbridge_app') THEN
        CREATE ROLE opsbridge_app WITH LOGIN PASSWORD 'opsbridge_app_dev' NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

GRANT CONNECT ON DATABASE opsbridge TO opsbridge_app;
GRANT USAGE ON SCHEMA public TO opsbridge_app;
