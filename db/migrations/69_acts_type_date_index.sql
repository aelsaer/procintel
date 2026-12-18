-- Acts of one type within a date range (contracts signed a year ago for the
-- "coming up" list, awards for bid signals) without reading every act of that
-- type. Contracts carry submission_date on all but 60 of 455,000 rows.
CREATE INDEX IF NOT EXISTS ix_acts_type_submission_date ON procurement_acts (act_type, submission_date);
