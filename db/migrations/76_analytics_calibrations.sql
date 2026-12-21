-- The measured figures the answers rely on (services/analytics/calibrations.py):
-- each row is one measurement, kept with its period and date. The nightly cycle
-- adds one when a measurement is due (services/analytics/recalibrate.py); every
-- process reads the latest row per name. Older rows stay, so a change in a
-- figure can be traced to the measurement that made it.
CREATE TABLE IF NOT EXISTS analytics_calibrations (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    period_from DATE,
    period_to DATE,
    data JSONB NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS ix_analytics_calibrations_latest
    ON analytics_calibrations (name, computed_at DESC, id DESC);

GRANT SELECT, INSERT ON analytics_calibrations TO procintel_app;
GRANT USAGE ON SEQUENCE analytics_calibrations_id_seq TO procintel_app;
