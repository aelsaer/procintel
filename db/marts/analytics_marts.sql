-- analytics_marts.sql
-- Market/buyer/supplier analytics implementing the formulas in spec §27, plus
-- the risk/anomaly indicator log (§28) and the opportunity feed (§27.12,
-- §5.1). Built on the canonical tables in db/migrations/*, refreshed via the
-- dependency chain in §37 (contract changed -> supplier profile -> buyer
-- profile -> CPV market -> NUTS market -> funding project), not recomputed
-- wholesale on every write.
--
-- A "market" is CPV (or CPV group) + geography + buyer type + period + procedure
-- type (§5.5). This mart groups by 4-digit CPV prefix and top-level NUTS
-- region per year as the first cut; finer market definitions (buyer type,
-- procedure type slices) are additional dimensions the same pattern extends to.

-- Migration 22 creates the corrected date/CPV-dependent views for upgrades of
-- existing databases. Fresh installs load migrations before this canonical
-- mart file, so replace those views here before defining the complete set.
DROP MATERIALIZED VIEW IF EXISTS process_rollups;
DROP MATERIALIZED VIEW IF EXISTS renewal_signals;
DROP MATERIALIZED VIEW IF EXISTS cycle_time_metrics;
DROP MATERIALIZED VIEW IF EXISTS payment_execution;
DROP MATERIALIZED VIEW IF EXISTS contract_modification_stats;
DROP MATERIALIZED VIEW IF EXISTS incumbent_signals;
DROP MATERIALIZED VIEW IF EXISTS supplier_dependency;
DROP MATERIALIZED VIEW IF EXISTS buyer_concentration;
DROP MATERIALIZED VIEW IF EXISTS market_hhi;
DROP MATERIALIZED VIEW IF EXISTS supplier_market_share;
DROP MATERIALIZED VIEW IF EXISTS market_value_metrics;

-- ---------------------------------------------------------------------------
-- market_value_metrics: §27.1 (market size) + supporting counts for §27.3
-- (HHI needs supplier_count) and §27.9 (median contract size, §31.6).
-- Default value basis is current_contract_value_net per §27.1's stated
-- default; alternate bases are additional columns, not a config flag, so the
-- UI can show all of them side by side per the §27.3 disclosure requirement.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW market_value_metrics AS
WITH contract_dimensions AS (
    SELECT DISTINCT
        a.id AS contract_act_id,
        a.process_id,
        LEFT(acpv.cpv_code, 4) AS cpv_prefix_4,
        location.nuts_code,
        EXTRACT(YEAR FROM COALESCE(a.decision_date, a.publication_date, a.submission_date, a.start_date))::INT AS period_year,
        a.procedure_type,
        a.amount_net
    FROM procurement_acts a
    JOIN LATERAL (
        SELECT value.cpv_code
        FROM act_cpv_codes value
        WHERE value.act_id = a.id
        ORDER BY value.is_primary DESC, value.cpv_code
        LIMIT 1
    ) acpv ON TRUE
    LEFT JOIN (
        SELECT DISTINCT act_id, nuts_code FROM act_locations WHERE nuts_code IS NOT NULL
    ) location ON location.act_id = a.id
    WHERE a.act_type = 'CONTRACT' AND a.is_current = TRUE
      AND procintel_act_is_analytics_eligible(a.id)
      AND COALESCE(a.decision_date, a.publication_date, a.submission_date, a.start_date) IS NOT NULL
),
market_totals AS (
    SELECT cpv_prefix_4, nuts_code, period_year, procedure_type,
           COUNT(DISTINCT process_id) AS contract_count,
           SUM(amount_net) AS total_value_net,
           AVG(amount_net) AS avg_value_net,
           PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY amount_net) AS median_value_net
    FROM contract_dimensions
    GROUP BY cpv_prefix_4, nuts_code, period_year, procedure_type
),
supplier_counts AS (
    SELECT d.cpv_prefix_4, d.nuts_code, d.period_year, d.procedure_type,
           COUNT(DISTINCT p.entity_id) AS supplier_count
    FROM contract_dimensions d
    JOIN act_parties p ON p.act_id = d.contract_act_id AND p.party_role IN ('SUPPLIER','CONTRACTOR')
    GROUP BY d.cpv_prefix_4, d.nuts_code, d.period_year, d.procedure_type
),
buyer_counts AS (
    SELECT d.cpv_prefix_4, d.nuts_code, d.period_year, d.procedure_type,
           COUNT(DISTINCT p.entity_id) AS buyer_count
    FROM contract_dimensions d
    JOIN act_parties p ON p.act_id = d.contract_act_id AND p.party_role IN ('BUYER','CONTRACTING_AUTHORITY')
    GROUP BY d.cpv_prefix_4, d.nuts_code, d.period_year, d.procedure_type
)
SELECT m.*, COALESCE(s.supplier_count, 0) AS supplier_count, COALESCE(b.buyer_count, 0) AS buyer_count
FROM market_totals m
LEFT JOIN supplier_counts s ON s.cpv_prefix_4 = m.cpv_prefix_4
    AND COALESCE(s.nuts_code, '') = COALESCE(m.nuts_code, '')
    AND s.period_year = m.period_year
    AND COALESCE(s.procedure_type, '') = COALESCE(m.procedure_type, '')
LEFT JOIN buyer_counts b ON b.cpv_prefix_4 = m.cpv_prefix_4
    AND COALESCE(b.nuts_code, '') = COALESCE(m.nuts_code, '')
    AND b.period_year = m.period_year
    AND COALESCE(b.procedure_type, '') = COALESCE(m.procedure_type, '');

CREATE UNIQUE INDEX uq_market_value_metrics
    ON market_value_metrics (cpv_prefix_4, COALESCE(nuts_code, ''), period_year, COALESCE(procedure_type, ''));

-- ---------------------------------------------------------------------------
-- supplier_market_share: §27.2. SupplierShare = SupplierContractValue /
-- TotalMarketContractValue, within the same (cpv_prefix_4, nuts_code, year)
-- market key used above.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW supplier_market_share AS
WITH contract_dimensions AS (
    SELECT DISTINCT
        a.id AS contract_act_id, a.process_id, LEFT(acpv.cpv_code, 4) AS cpv_prefix_4,
        location.nuts_code,
        EXTRACT(YEAR FROM COALESCE(a.decision_date, a.publication_date, a.submission_date, a.start_date))::INT AS period_year,
        a.amount_net
    FROM procurement_acts a
    JOIN LATERAL (
        SELECT value.cpv_code
        FROM act_cpv_codes value
        WHERE value.act_id = a.id
        ORDER BY value.is_primary DESC, value.cpv_code
        LIMIT 1
    ) acpv ON TRUE
    LEFT JOIN (
        SELECT DISTINCT act_id, nuts_code FROM act_locations WHERE nuts_code IS NOT NULL
    ) location ON location.act_id = a.id
    WHERE a.act_type = 'CONTRACT' AND a.is_current = TRUE
      AND procintel_act_is_analytics_eligible(a.id)
      AND COALESCE(a.decision_date, a.publication_date, a.submission_date, a.start_date) IS NOT NULL
),
supplier_allocations AS (
    SELECT d.*, p.entity_id AS supplier_entity_id,
           CASE
               WHEN d.amount_net IS NULL THEN p.amount
               WHEN SUM(COALESCE(p.amount, 0)) OVER market_contract > 0
                   THEN d.amount_net * COALESCE(p.amount, 0) / SUM(COALESCE(p.amount, 0)) OVER market_contract
               ELSE d.amount_net / NULLIF(COUNT(*) OVER market_contract, 0)
           END AS allocated_value
    FROM contract_dimensions d
    JOIN act_parties p ON p.act_id = d.contract_act_id AND p.party_role IN ('SUPPLIER','CONTRACTOR')
    WINDOW market_contract AS (
        PARTITION BY d.contract_act_id, d.cpv_prefix_4, COALESCE(d.nuts_code, ''), d.period_year
    )
)
SELECT a.cpv_prefix_4, a.nuts_code, a.period_year, a.supplier_entity_id,
       SUM(a.allocated_value) AS supplier_value,
       COUNT(DISTINCT a.process_id) AS supplier_contract_count,
       COUNT(DISTINCT buyer.entity_id) AS supplier_buyer_count
FROM supplier_allocations a
LEFT JOIN act_parties buyer ON buyer.act_id = a.contract_act_id
    AND buyer.party_role IN ('BUYER','CONTRACTING_AUTHORITY')
GROUP BY a.cpv_prefix_4, a.nuts_code, a.period_year, a.supplier_entity_id;

CREATE INDEX ix_supplier_market_share_key
    ON supplier_market_share (cpv_prefix_4, COALESCE(nuts_code, ''), period_year);

-- ---------------------------------------------------------------------------
-- market_hhi: §27.3. HHI = Σ share_i^2, shares in percentage points (0-10000).
-- UI must disclose period, market, supplier_count and value-vs-count basis
-- (enforced at the API layer; supplier_count is carried here for that).
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW market_hhi AS
SELECT
    sms.cpv_prefix_4,
    sms.nuts_code,
    sms.period_year,
    COUNT(*) AS supplier_count,
    SUM(POWER(100.0 * sms.supplier_value / NULLIF(mkt.total_value_net, 0), 2)) AS hhi
FROM supplier_market_share sms
JOIN market_value_metrics mkt
    ON mkt.cpv_prefix_4 = sms.cpv_prefix_4
   AND COALESCE(mkt.nuts_code,'') = COALESCE(sms.nuts_code,'')
   AND mkt.period_year = sms.period_year
GROUP BY sms.cpv_prefix_4, sms.nuts_code, sms.period_year;

-- ---------------------------------------------------------------------------
-- buyer_concentration: §27.4. TopSupplierShare = value awarded by buyer to
-- top supplier / total buyer awarded value. Framed as a commercial
-- concentration indicator, not evidence of favoritism (§27.4, §41.3).
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW buyer_concentration AS
WITH buyer_supplier_value AS (
    SELECT buyer_ap.entity_id AS buyer_entity_id, ap.entity_id AS supplier_entity_id,
           -- Before VAT, as every market answer counts (services/analytics/market_scope.own_amount_sql):
           -- ΚΗΜΔΗΣ puts the act's total with VAT on the supplier.
           SUM(CASE WHEN ap.amount IS NULL OR ap.amount > 2000000000
                    THEN CASE WHEN a.amount_net <= 2000000000 THEN a.amount_net END
                    WHEN ap.amount = a.amount_gross AND a.amount_net <= 2000000000 THEN a.amount_net
                    ELSE ap.amount END) AS value
    FROM procurement_acts a
    JOIN act_parties ap ON ap.act_id = a.id AND ap.party_role IN ('SUPPLIER','CONTRACTOR')
    JOIN act_parties buyer_ap ON buyer_ap.act_id = a.id AND buyer_ap.party_role IN ('BUYER','CONTRACTING_AUTHORITY')
    WHERE a.act_type = 'CONTRACT' AND a.is_current = TRUE
      AND procintel_act_is_analytics_eligible(a.id)
    GROUP BY buyer_ap.entity_id, ap.entity_id
),
buyer_totals AS (
    SELECT buyer_entity_id, SUM(value) AS total_value
    FROM buyer_supplier_value GROUP BY buyer_entity_id
),
top_supplier AS (
    SELECT DISTINCT ON (buyer_entity_id) buyer_entity_id, supplier_entity_id, value AS top_value
    FROM buyer_supplier_value
    ORDER BY buyer_entity_id, value DESC
)
SELECT
    bt.buyer_entity_id,
    ts.supplier_entity_id AS top_supplier_entity_id,
    ts.top_value,
    bt.total_value,
    ts.top_value / NULLIF(bt.total_value, 0) AS top_supplier_share
FROM buyer_totals bt
JOIN top_supplier ts ON ts.buyer_entity_id = bt.buyer_entity_id;

-- ---------------------------------------------------------------------------
-- supplier_dependency: §27.5. SupplierBuyerDependency = supplier value from
-- buyer X / supplier total *recorded* public-sector value. UI copy must use
-- "recorded" (καταγεγραμμένης) — the platform does not know private revenue.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW supplier_dependency AS
WITH supplier_buyer_value AS (
    SELECT ap.entity_id AS supplier_entity_id, buyer_ap.entity_id AS buyer_entity_id,
           -- Before VAT, as every market answer counts (services/analytics/market_scope.own_amount_sql):
           -- ΚΗΜΔΗΣ puts the act's total with VAT on the supplier.
           SUM(CASE WHEN ap.amount IS NULL OR ap.amount > 2000000000
                    THEN CASE WHEN a.amount_net <= 2000000000 THEN a.amount_net END
                    WHEN ap.amount = a.amount_gross AND a.amount_net <= 2000000000 THEN a.amount_net
                    ELSE ap.amount END) AS value
    FROM procurement_acts a
    JOIN act_parties ap ON ap.act_id = a.id AND ap.party_role IN ('SUPPLIER','CONTRACTOR')
    JOIN act_parties buyer_ap ON buyer_ap.act_id = a.id AND buyer_ap.party_role IN ('BUYER','CONTRACTING_AUTHORITY')
    WHERE a.act_type = 'CONTRACT' AND a.is_current = TRUE
      AND procintel_act_is_analytics_eligible(a.id)
    GROUP BY ap.entity_id, buyer_ap.entity_id
),
supplier_totals AS (
    SELECT supplier_entity_id, SUM(value) AS total_recorded_value
    FROM supplier_buyer_value GROUP BY supplier_entity_id
)
SELECT
    sbv.supplier_entity_id,
    sbv.buyer_entity_id,
    sbv.value AS value_from_buyer,
    st.total_recorded_value,
    sbv.value / NULLIF(st.total_recorded_value, 0) AS dependency_ratio
FROM supplier_buyer_value sbv
JOIN supplier_totals st ON st.supplier_entity_id = sbv.supplier_entity_id;

-- ---------------------------------------------------------------------------
-- incumbent_signals: §27.6. Heuristic, not a prediction — "likely incumbent"
-- with explicit evidence, never "the certain winner".
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW incumbent_signals AS
SELECT DISTINCT ON (buyer_ap.entity_id, cpv.prefix_4)
    buyer_ap.entity_id AS buyer_entity_id,
    cpv.prefix_4 AS cpv_prefix_4,
    ap.entity_id AS incumbent_supplier_entity_id,
    a.id AS most_recent_active_contract_act_id,
    a.end_date,
    0.91::NUMERIC(5,4) AS confidence   -- baseline per §27.6 worked example; recalibrate once labeled outcomes exist
FROM procurement_acts a
JOIN act_parties ap ON ap.act_id = a.id AND ap.party_role IN ('SUPPLIER','CONTRACTOR')
JOIN act_parties buyer_ap ON buyer_ap.act_id = a.id AND buyer_ap.party_role IN ('BUYER','CONTRACTING_AUTHORITY')
JOIN act_cpv_codes acpv ON acpv.act_id = a.id AND acpv.is_primary = TRUE
JOIN cpv_codes cpv ON cpv.code = acpv.cpv_code
WHERE a.act_type = 'CONTRACT' AND a.is_current = TRUE
  AND procintel_act_is_analytics_eligible(a.id)
  AND (a.end_date IS NULL OR a.end_date >= CURRENT_DATE)
  AND NOT EXISTS (
      SELECT 1 FROM act_links al
      JOIN procurement_acts cancel_act ON cancel_act.id = al.from_act_id AND cancel_act.act_type = 'CANCELLATION'
      WHERE al.to_act_id = a.id AND al.link_type = 'CANCELS'
  )
ORDER BY buyer_ap.entity_id, cpv.prefix_4,
         COALESCE(a.decision_date, a.publication_date, a.submission_date, a.start_date) DESC NULLS LAST;

-- ---------------------------------------------------------------------------
-- contract_modification_stats: §27.7-27.8. ModificationRate and ValueUplift,
-- computed only over AMENDS links (i.e. confirmed amendments of the same
-- contract, not independent contracts).
--
-- An amendment states the contract's new total, not the increase, and an
-- amendment may amend an earlier amendment. The current value is therefore
-- the total of the latest amendment along the chain, never a sum. Amounts
-- more than ten times off the original are typing slips (a decimal point
-- lost), so they are left out.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW contract_modification_stats AS
WITH RECURSIVE amendment_counts AS (
    SELECT to_act_id AS contract_act_id, COUNT(*) AS amendment_count
    FROM act_links WHERE link_type = 'AMENDS'
    GROUP BY to_act_id
),
amendment_chain AS (
    SELECT to_act_id AS contract_act_id, from_act_id AS amendment_act_id, 1 AS depth
    FROM act_links WHERE link_type = 'AMENDS'
    UNION
    SELECT chain.contract_act_id, link.from_act_id, chain.depth + 1
    FROM amendment_chain chain
    JOIN act_links link ON link.to_act_id = chain.amendment_act_id AND link.link_type = 'AMENDS'
    WHERE chain.depth < 20
),
latest_amendment AS (
    SELECT DISTINCT ON (c.id) c.id AS contract_act_id, amend.amount_net
    FROM procurement_acts c
    JOIN amendment_chain chain ON chain.contract_act_id = c.id
    JOIN procurement_acts amend ON amend.id = chain.amendment_act_id
    WHERE c.act_type = 'CONTRACT'
      AND c.is_current = TRUE
      AND c.amount_net > 0
      AND amend.amount_net BETWEEN c.amount_net / 10 AND c.amount_net * 10
      AND procintel_act_is_analytics_eligible(amend.id)
    ORDER BY c.id,
             COALESCE(amend.submission_date, amend.decision_date, amend.publication_date) DESC NULLS LAST,
             chain.depth DESC, amend.id
),
value_uplift AS (
    SELECT
        c.id AS contract_act_id,
        c.amount_net AS original_value,
        COALESCE(latest.amount_net, c.amount_net) AS current_value
    FROM procurement_acts c
    LEFT JOIN latest_amendment latest ON latest.contract_act_id = c.id
    WHERE c.act_type = 'CONTRACT'
      AND c.is_current = TRUE
      AND procintel_act_is_analytics_eligible(c.id)
)
SELECT
    vu.contract_act_id,
    vu.original_value,
    vu.current_value,
    COALESCE(ac.amendment_count, 0) AS amendment_count,
    (vu.current_value - vu.original_value) / NULLIF(vu.original_value, 0) AS value_uplift_ratio
FROM value_uplift vu
LEFT JOIN amendment_counts ac ON ac.contract_act_id = vu.contract_act_id;

-- ---------------------------------------------------------------------------
-- cycle_time_metrics: §27.9. One row per purchase (process) that has a
-- current request: the days between the first date of each stage, following
-- request -ANNOUNCES-> notice <-AWARDS- award -EXECUTES-> contract <-PAYS-
-- payment. Only act_links with confidence >= 0.95 (the auto-link threshold,
-- §8.3) count, so weak/fuzzy links don't pollute timing statistics.
--
-- Each stage is reduced to its distinct acts and then to its first date.
-- Joining the stages row by row multiplied requests x notices x awards x
-- contracts x payments: 1.44M rows for 548k purchases on 30 Dec 2026, one
-- framework alone 95,853, which weighted the averages by that product and
-- needed a 907 MB shared-memory segment the nightly refresh could not get.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW cycle_time_metrics AS
WITH request AS (
    SELECT act.id, act.process_id,
           COALESCE(act.submission_date, act.publication_date, act.decision_date, act.start_date) AS on_date
    FROM procurement_acts act
    WHERE act.act_type = 'REQUEST'
      AND act.is_current = TRUE
      AND act.process_id IS NOT NULL
      AND procintel_act_is_analytics_eligible(act.id)
),
notice AS (
    SELECT DISTINCT request.process_id, act.id,
           COALESCE(act.publication_date, act.submission_date, act.decision_date, act.start_date) AS on_date
    FROM request
    JOIN act_links link ON link.from_act_id = request.id AND link.link_type = 'ANNOUNCES' AND link.confidence >= 0.95
    JOIN procurement_acts act ON act.id = link.to_act_id AND procintel_act_is_analytics_eligible(act.id)
),
award AS (
    SELECT DISTINCT notice.process_id, act.id,
           COALESCE(act.decision_date, act.publication_date, act.submission_date, act.start_date) AS on_date
    FROM notice
    JOIN act_links link ON link.to_act_id = notice.id AND link.link_type = 'AWARDS' AND link.confidence >= 0.95
    JOIN procurement_acts act ON act.id = link.from_act_id AND procintel_act_is_analytics_eligible(act.id)
),
contract AS (
    SELECT DISTINCT award.process_id, act.id,
           COALESCE(act.decision_date, act.publication_date, act.submission_date, act.start_date) AS on_date
    FROM award
    JOIN act_links link ON link.from_act_id = award.id AND link.link_type = 'EXECUTES' AND link.confidence >= 0.95
    JOIN procurement_acts act ON act.id = link.to_act_id AND procintel_act_is_analytics_eligible(act.id)
),
first_payment AS (
    SELECT contract.process_id,
           MIN(COALESCE(act.decision_date, act.publication_date, act.submission_date, act.start_date)) AS on_date
    FROM contract
    JOIN act_links link ON link.to_act_id = contract.id AND link.link_type = 'PAYS' AND link.confidence >= 0.95
    JOIN procurement_acts act ON act.id = link.from_act_id AND procintel_act_is_analytics_eligible(act.id)
    GROUP BY contract.process_id
),
first_request AS (SELECT process_id, MIN(on_date) AS on_date FROM request GROUP BY process_id),
first_notice AS (SELECT process_id, MIN(on_date) AS on_date FROM notice GROUP BY process_id),
first_award AS (SELECT process_id, MIN(on_date) AS on_date FROM award GROUP BY process_id),
first_contract AS (SELECT process_id, MIN(on_date) AS on_date FROM contract GROUP BY process_id)
SELECT
    first_request.process_id,
    first_notice.on_date - first_request.on_date AS request_to_notice_days,
    first_award.on_date - first_notice.on_date AS notice_to_award_days,
    first_contract.on_date - first_award.on_date AS award_to_contract_days,
    first_payment.on_date - first_contract.on_date AS contract_to_first_payment_days
FROM first_request
LEFT JOIN first_notice ON first_notice.process_id = first_request.process_id
LEFT JOIN first_award ON first_award.process_id = first_request.process_id
LEFT JOIN first_contract ON first_contract.process_id = first_request.process_id
LEFT JOIN first_payment ON first_payment.process_id = first_request.process_id;
CREATE UNIQUE INDEX ux_cycle_time_metrics_process ON cycle_time_metrics (process_id);

-- ---------------------------------------------------------------------------
-- payment_execution: §27.10. Coverage badge distinguishes payment order vs
-- declared expense vs confirmed cash payment, and must always be shown.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW payment_execution AS
SELECT
    c.id AS contract_act_id,
    c.amount_net AS current_contract_value,
    COALESCE(SUM(pay.amount_net), 0) AS linked_payment_amount,
    COALESCE(SUM(pay.amount_net), 0) / NULLIF(c.amount_net, 0) AS payment_execution_ratio,
    CASE
        WHEN COUNT(pay.id) = 0 THEN 'UNKNOWN'
        WHEN COALESCE(SUM(pay.amount_net),0) / NULLIF(c.amount_net,0) >= 0.9 THEN 'HIGH_COVERAGE'
        WHEN COALESCE(SUM(pay.amount_net),0) / NULLIF(c.amount_net,0) >= 0.3 THEN 'PARTIAL_COVERAGE'
        ELSE 'SPECIALIZED_SOURCE_ONLY'
    END AS coverage_badge
FROM procurement_acts c
LEFT JOIN act_links al ON al.to_act_id = c.id AND al.link_type = 'PAYS'
LEFT JOIN procurement_acts pay
    ON pay.id = al.from_act_id
   AND pay.act_type = 'PAYMENT'
   AND procintel_act_is_analytics_eligible(pay.id)
WHERE c.act_type = 'CONTRACT'
  AND c.is_current = TRUE
  AND procintel_act_is_analytics_eligible(c.id)
GROUP BY c.id, c.amount_net;

-- ---------------------------------------------------------------------------
-- renewal_signals: §27.11. Rule-based first version combining remaining days
-- with the buyer's average lead time.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW renewal_signals AS
WITH buyer_lead_time AS (
    SELECT process_id_buyer.buyer_entity_id, AVG(ctm.notice_to_award_days + ctm.award_to_contract_days) AS avg_lead_time_days
    FROM cycle_time_metrics ctm
    JOIN procurement_processes process_id_buyer ON process_id_buyer.id = ctm.process_id
    WHERE ctm.notice_to_award_days IS NOT NULL
    GROUP BY process_id_buyer.buyer_entity_id
)
SELECT
    c.id AS contract_act_id,
    c.process_id,
    c.end_date,
    (c.end_date - CURRENT_DATE) AS days_to_end,
    blt.avg_lead_time_days,
    (c.end_date - CURRENT_DATE) <= COALESCE(blt.avg_lead_time_days, 90) AS renewal_watch_active
FROM procurement_acts c
JOIN procurement_processes pp ON pp.id = c.process_id
LEFT JOIN buyer_lead_time blt ON blt.buyer_entity_id = pp.buyer_entity_id
WHERE c.act_type = 'CONTRACT'
  AND c.is_current = TRUE
  AND procintel_act_is_analytics_eligible(c.id)
  AND c.end_date IS NOT NULL;

-- ---------------------------------------------------------------------------
-- opportunity_scores: §5.1, §27.12. Computed and upserted by
-- services/analytics (weights below), not a pure SQL view — "competitive
-- attractiveness" and "timing" draw on heuristics/future ML that belong in
-- application code. Table shape carries the required explainability: every
-- sub-score plus its evidence bullet points.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS opportunity_scores (
    id                      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    process_id                UUID NOT NULL REFERENCES procurement_processes(id),
    tenant_id                    UUID NOT NULL REFERENCES tenants(id),   -- score is company-fit-relative, so tenant-scoped
    profile_version                 INTEGER NOT NULL DEFAULT 1,
    total_score                    NUMERIC(5,2) NOT NULL,                  -- 0-100
    cpv_company_fit_score              NUMERIC(5,2) NOT NULL,                -- 25% weight
    buyer_affinity_score                  NUMERIC(5,2) NOT NULL,               -- 20% weight
    timing_score                            NUMERIC(5,2) NOT NULL,              -- 15% weight
    competitive_attractiveness_score          NUMERIC(5,2) NOT NULL,             -- 15% weight
    contract_value_fit_score                    NUMERIC(5,2) NOT NULL,            -- 15% weight
    data_confidence_score                         NUMERIC(5,2) NOT NULL,           -- 10% weight
    evidence                                        JSONB NOT NULL,                  -- list of + / - bullet explanations
    computed_at                                       TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (process_id, tenant_id)
);

CREATE INDEX IF NOT EXISTS ix_opportunity_scores_tenant
    ON opportunity_scores (tenant_id, total_score DESC);
CREATE INDEX IF NOT EXISTS ix_opportunity_scores_tenant_profile
    ON opportunity_scores (tenant_id, profile_version, total_score DESC);

COMMENT ON TABLE opportunity_scores IS
    'Never rename/expose as "win probability" until reliable participation/outcome labels exist (§27.12).';

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'procintel_app') THEN
        ALTER TABLE opportunity_scores ENABLE ROW LEVEL SECURITY;
        ALTER TABLE opportunity_scores FORCE ROW LEVEL SECURITY;
        IF NOT EXISTS (
            SELECT 1
            FROM pg_policies
            WHERE schemaname = 'public'
              AND tablename = 'opportunity_scores'
              AND policyname = 'tenant_isolation'
        ) THEN
            CREATE POLICY tenant_isolation ON opportunity_scores
                USING (tenant_id = current_setting('app.tenant_id', true)::uuid);
        END IF;
    END IF;
END
$$;

-- ---------------------------------------------------------------------------
-- process_rollups: one row per procurement process with the facts every
-- bid-intelligence signal needs (backlog DATA-04). Values are net of VAT.
-- Dates are ΚΗΜΔΗΣ registration dates (submissionDate) unless named
-- otherwise. Merged processes and placeholder acts are excluded.
-- ---------------------------------------------------------------------------
CREATE MATERIALIZED VIEW process_rollups AS
WITH eligible AS (
    SELECT a.id, a.process_id, a.act_type, a.publication_date, a.submission_date,
           a.submission_deadline, a.amount_net, a.procedure_type, a.source_details
    FROM procurement_acts a
    WHERE a.is_current = TRUE
      AND a.process_id IS NOT NULL
      AND procintel_act_is_analytics_eligible(a.id)
),
type_rank AS (
    SELECT e.*,
           CASE e.act_type WHEN 'NOTICE' THEN 1 WHEN 'REQUEST' THEN 2 WHEN 'AWARD' THEN 3
                           WHEN 'CONTRACT' THEN 4 ELSE 5 END AS priority
    FROM eligible e
),
primary_cpv AS (
    SELECT DISTINCT ON (t.process_id) t.process_id, acpv.cpv_code
    FROM type_rank t
    JOIN act_cpv_codes acpv ON acpv.act_id = t.id
    ORDER BY t.process_id, t.priority, acpv.is_primary DESC, acpv.cpv_code
),
cpv_sets AS (
    SELECT t.process_id, array_agg(DISTINCT acpv.cpv_code ORDER BY acpv.cpv_code) AS cpv_codes
    FROM type_rank t
    JOIN act_cpv_codes acpv ON acpv.act_id = t.id
    GROUP BY t.process_id
),
winners AS (
    SELECT t.process_id, array_agg(DISTINCT ap.entity_id) AS supplier_entity_ids
    FROM type_rank t
    JOIN act_parties ap ON ap.act_id = t.id AND ap.party_role IN ('SUPPLIER', 'CONTRACTOR')
    WHERE t.act_type IN ('AWARD', 'CONTRACT')
    GROUP BY t.process_id
),
-- Money per winner: each valued award (or contract, when a process has no
-- valued award) is credited to its supplier only when it names exactly one.
-- Consortium and multi-member value stays unallocated.
valued_acts AS (
    SELECT t.process_id, t.id, t.act_type, t.amount_net,
           count(DISTINCT ap.entity_id) AS supplier_rows,
           (array_agg(DISTINCT ap.entity_id))[1] AS only_supplier
    FROM type_rank t
    JOIN act_parties ap ON ap.act_id = t.id AND ap.party_role IN ('SUPPLIER', 'CONTRACTOR')
    WHERE t.act_type IN ('AWARD', 'CONTRACT') AND t.amount_net > 0
    GROUP BY t.process_id, t.id, t.act_type, t.amount_net
),
value_basis AS (
    SELECT v.* FROM valued_acts v
    WHERE v.act_type = 'AWARD'
       OR NOT EXISTS (SELECT 1 FROM valued_acts w WHERE w.process_id = v.process_id AND w.act_type = 'AWARD')
),
allocations AS (
    SELECT process_id,
           sum(amount_net) AS valued_total_net,
           array_agg(only_supplier ORDER BY id) FILTER (WHERE supplier_rows = 1) AS allocated_supplier_ids,
           array_agg(amount_net ORDER BY id) FILTER (WHERE supplier_rows = 1) AS allocated_values_net
    FROM value_basis
    GROUP BY process_id
),
place AS (
    SELECT DISTINCT ON (t.process_id) t.process_id, l.nuts_code
    FROM type_rank t
    JOIN act_locations l ON l.act_id = t.id
    WHERE l.nuts_code IS NOT NULL
    ORDER BY t.process_id, t.priority, length(l.nuts_code) DESC, l.nuts_code
),
facts AS (
    SELECT
        t.process_id,
        count(*) FILTER (WHERE t.act_type = 'REQUEST') AS request_count,
        count(*) FILTER (WHERE t.act_type = 'NOTICE') AS notice_count,
        count(*) FILTER (WHERE t.act_type = 'AWARD') AS award_count,
        count(*) FILTER (WHERE t.act_type = 'CONTRACT') AS contract_count,
        count(*) FILTER (WHERE t.act_type = 'PAYMENT') AS payment_count,
        min(t.publication_date) FILTER (WHERE t.act_type = 'NOTICE') AS notice_published_on,
        -- The current deadline after any postponement notices.
        max(t.submission_deadline) FILTER (WHERE t.act_type = 'NOTICE') AS submission_deadline,
        -- The original window, from the first notice that has both dates.
        (array_agg(
            (t.submission_deadline AT TIME ZONE 'Europe/Athens')::DATE - t.publication_date
            ORDER BY t.publication_date, t.id
        ) FILTER (
            WHERE t.act_type = 'NOTICE' AND t.publication_date IS NOT NULL AND t.submission_deadline IS NOT NULL
        ))[1] AS first_notice_window_days,
        (array_agg(t.amount_net ORDER BY t.priority, t.submission_date NULLS LAST)
            FILTER (WHERE t.act_type IN ('NOTICE', 'REQUEST') AND t.amount_net IS NOT NULL))[1] AS estimated_value_net,
        sum(t.amount_net) FILTER (WHERE t.act_type = 'AWARD') AS awarded_value_net,
        (array_agg(t.amount_net ORDER BY t.submission_date NULLS LAST)
            FILTER (WHERE t.act_type = 'CONTRACT' AND t.amount_net IS NOT NULL))[1] AS first_contract_value_net,
        sum(t.amount_net) FILTER (WHERE t.act_type = 'PAYMENT') AS paid_value_net,
        -- A bid count of five digits or more is a typo in the source (amounts typed there).
        max(CASE WHEN (t.source_details->>'max_bids_submitted') ~ '^[0-9]{1,4}$'
                 THEN (t.source_details->>'max_bids_submitted')::INTEGER END)
            FILTER (WHERE t.act_type = 'CONTRACT') AS max_bids_submitted,
        -- Cancellation is known only for records processed with the field.
        bool_or(t.source_details ? 'cancelled')
            FILTER (WHERE t.act_type IN ('NOTICE', 'REQUEST')) AS cancellation_known,
        bool_or(t.source_details->>'cancelled' = 'true')
            FILTER (WHERE t.act_type IN ('NOTICE', 'REQUEST')) AS cancelled,
        min(t.submission_date) FILTER (WHERE t.act_type = 'AWARD') AS first_award_on,
        min(t.submission_date) FILTER (WHERE t.act_type = 'CONTRACT') AS first_contract_on,
        min(t.submission_date) FILTER (WHERE t.act_type = 'PAYMENT') AS first_payment_on,
        max(t.submission_date) FILTER (WHERE t.act_type = 'PAYMENT') AS last_payment_on,
        (array_agg(t.procedure_type ORDER BY t.priority)
            FILTER (WHERE t.procedure_type IS NOT NULL))[1] AS procedure_type
    FROM type_rank t
    GROUP BY t.process_id
)
SELECT
    p.id AS process_id,
    p.buyer_entity_id,
    pc.cpv_code AS primary_cpv_code,
    LEFT(pc.cpv_code, 4) AS cpv_prefix_4,
    cs.cpv_codes,
    pl.nuts_code,
    f.procedure_type,
    COALESCE(f.cancellation_known, FALSE) AS cancellation_known,
    COALESCE(f.cancelled, FALSE) AS cancelled,
    f.notice_published_on,
    f.submission_deadline,
    CASE WHEN f.first_notice_window_days >= 0 THEN f.first_notice_window_days END AS submission_window_days,
    f.estimated_value_net,
    f.awarded_value_net,
    f.first_contract_value_net,
    f.paid_value_net,
    CASE WHEN f.estimated_value_net > 0 AND f.awarded_value_net > 0
         THEN ROUND((f.estimated_value_net - f.awarded_value_net) / f.estimated_value_net, 4) END
        AS award_discount_ratio,
    w.supplier_entity_ids,
    COALESCE(cardinality(w.supplier_entity_ids), 0) AS supplier_count,
    al.valued_total_net,
    al.allocated_supplier_ids,
    al.allocated_values_net,
    f.max_bids_submitted,
    f.first_award_on,
    f.first_contract_on,
    f.first_payment_on,
    f.last_payment_on,
    CASE WHEN f.first_contract_on IS NOT NULL AND f.first_payment_on >= f.first_contract_on
         THEN f.first_payment_on - f.first_contract_on END AS days_contract_to_first_payment,
    f.request_count, f.notice_count, f.award_count, f.contract_count, f.payment_count,
    now() AS refreshed_at
FROM procurement_processes p
JOIN facts f ON f.process_id = p.id
LEFT JOIN primary_cpv pc ON pc.process_id = p.id
LEFT JOIN cpv_sets cs ON cs.process_id = p.id
LEFT JOIN winners w ON w.process_id = p.id
LEFT JOIN place pl ON pl.process_id = p.id
LEFT JOIN allocations al ON al.process_id = p.id
WHERE p.record_status IS DISTINCT FROM 'MERGED';

CREATE UNIQUE INDEX ux_process_rollups_process ON process_rollups (process_id);
CREATE INDEX ix_process_rollups_market ON process_rollups (cpv_prefix_4, nuts_code);
CREATE INDEX ix_process_rollups_buyer ON process_rollups (buyer_entity_id, cpv_prefix_4);
-- Lookups of a few companies' awards (bid_signals.py); see migration 86.
CREATE INDEX ix_process_rollups_suppliers ON process_rollups USING gin (supplier_entity_ids);
GRANT SELECT ON process_rollups TO procintel_app;
