-- Framework watches use the existing inbox and retryable daily digest pipeline.
ALTER TABLE framework_watches ADD COLUMN alert_rule_id UUID REFERENCES alert_rules(id);
ALTER TABLE framework_watches ADD COLUMN email_notifications BOOLEAN NOT NULL DEFAULT FALSE;

-- Keep a small receipt, not payment/customer payloads. The receipt and subscription
-- update commit together, so a failed provider request remains retryable.
CREATE TABLE billing_webhook_events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    processed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
GRANT SELECT, INSERT ON billing_webhook_events TO procintel_app;
ALTER TABLE tenant_subscriptions DROP CONSTRAINT tenant_subscriptions_status_check;
ALTER TABLE tenant_subscriptions ADD CONSTRAINT tenant_subscriptions_status_check
    CHECK (status IN ('TRIALING', 'ACTIVE', 'PAST_DUE', 'CANCELED', 'PAUSED',
                      'INCOMPLETE', 'INCOMPLETE_EXPIRED', 'UNPAID'));
CREATE UNIQUE INDEX uq_subscription_provider_id ON tenant_subscriptions(provider_subscription_id)
    WHERE provider_subscription_id IS NOT NULL;
ALTER TABLE tenant_subscriptions ADD COLUMN provider_created_at TIMESTAMPTZ;
ALTER TABLE tenant_subscriptions ADD COLUMN checkout_session JSONB;
