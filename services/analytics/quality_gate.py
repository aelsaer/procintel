"""The analytics quality gate as inline SQL.

`procintel_act_is_analytics_eligible(id)` (migration 43 and later) is the
definition. PostgreSQL cannot inline it, so calling it runs two subqueries per
act and adds seconds once a query looks at tens of thousands of acts. This
module states the same rule as a condition the planner can join on.

Keep the two in step: tests/integration/test_quality_gate_db.py compares them
act by act.
"""

from __future__ import annotations

import re

_EMPTY_WHEN_NULL = (
    "title", "amount_net", "amount_gross", "publication_date",
    "submission_date", "decision_date", "start_date", "end_date",
)


def eligible_act_sql(alias: str) -> str:
    """Condition that is true when the act behind `alias` may be used."""
    if not re.fullmatch(r"[a-z_][a-z0-9_]*", alias):
        raise ValueError(f"not a table alias: {alias!r}")
    empty = " AND ".join(f"{alias}.{column} IS NULL" for column in _EMPTY_WHEN_NULL)
    return f"""(
        {alias}.is_current = TRUE
        AND NOT EXISTS (
            SELECT 1 FROM data_quality_issues gate_issue
            WHERE gate_issue.object_id = {alias}.id
              AND LOWER(COALESCE(gate_issue.object_type, '')) IN ('procurement_act', 'procurement_acts')
              AND gate_issue.severity IN ('ERROR', 'BLOCKING')
              AND gate_issue.status <> 'RESOLVED'
        )
        -- A bare adamChain stub: an identifier with nothing known about it yet.
        AND NOT (
            {empty}
            AND EXISTS (
                SELECT 1 FROM source_records gate_source
                WHERE gate_source.id = {alias}.source_record_id
                  AND gate_source.source_system = 'KHMDHS'
                  AND gate_source.resource_type = 'adamChain'
            )
        )
    )"""
