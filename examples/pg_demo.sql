-- Demo-only fixture for the Compose PostgreSQL instance.
CREATE TABLE IF NOT EXISTS sre_demo_lock (
  id integer PRIMARY KEY,
  value integer NOT NULL DEFAULT 0
);
INSERT INTO sre_demo_lock (id, value) VALUES (1, 0) ON CONFLICT (id) DO NOTHING;
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'sre_demo_app') THEN
    CREATE ROLE sre_demo_app LOGIN;
  END IF;
END
$$;
GRANT CONNECT ON DATABASE sre_demo TO sre_demo_app;
GRANT USAGE ON SCHEMA public TO sre_demo_app;
GRANT SELECT, UPDATE ON sre_demo_lock TO sre_demo_app;
