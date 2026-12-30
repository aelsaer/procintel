-- The commit each long-running service started with (plan item 0.4).
-- The worker and the scheduler answer no HTTP, so every Python service
-- writes its own row when it starts (packages/observability/versions.py);
-- the maintenance service compares them and alerts when they disagree.
-- Not tenant data: no tenant column, no row security.
CREATE TABLE service_versions (
    service text PRIMARY KEY CHECK (service ~ '^[a-z][a-z-]{1,39}$'),
    commit text NOT NULL CHECK (commit = 'unknown' OR commit ~ '^[0-9a-f]{7,40}$'),
    started_at timestamptz NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);
-- Each service writes its own row. New tables give the app every right by
-- default (migration 16): a row is removed only by hand, by the owner.
REVOKE DELETE, TRUNCATE ON service_versions FROM procintel_app;
GRANT SELECT, INSERT, UPDATE ON service_versions TO procintel_app;
