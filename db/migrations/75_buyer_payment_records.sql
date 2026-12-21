-- A buyer's payment and contract record (services/analytics/payment_record.py),
-- computed at most once a day. Measuring the largest buyers reads tens of
-- thousands of contracts and payments (5–10 s), so the answer is kept here
-- and shared by the API and the workers.
CREATE TABLE IF NOT EXISTS buyer_payment_records (
    buyer_entity_id UUID PRIMARY KEY REFERENCES entities(id) ON DELETE CASCADE,
    computed_on DATE NOT NULL,
    record JSONB NOT NULL,
    computed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

GRANT SELECT, INSERT, UPDATE, DELETE ON buyer_payment_records TO procintel_app;
