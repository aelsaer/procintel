"""The contracts a market question is about, as SQL shared by every market answer.

A scope is a subject (CPV codes and/or title words), a period, a place and
optionally one buyer. `award_ctes` turns it into CTEs that end in `awards`:
the contracts and awards in scope, where a tender that has both keeps only its
contracts, so a tender is counted once and a tender with lots keeps every lot's
contract; an award for a lot nobody has signed yet still counts
(OTHER_LOT_AWARD_SQL). `award_key` is the tender (its process, or the act itself when it
has none).

An amendment is published as another contract carrying the contract's new
total, linked AMENDS to the contract it changes. Market answers keep only the
latest version (LATEST), or else one contract would count its value once per
amendment (one 32M contract counted as 222M). The changes answer keeps the
first version (ORIGINAL), whose amendments contract_modification_stats follows.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from services.analytics.quality_gate import eligible_act_sql

# Amounts above this are typing slips (an ΑΔΑΜ or a bank account typed as the value:
# 702,410,103,004 € for printer toner). The tender still counts; its value is unknown.
PLAUSIBLE_AMOUNT = 2_000_000_000

# The date an act happened: decision_date is almost never filled (1 in 2 million
# supplier records); contracts carry publication and submission dates.
EVENT_DATE = "COALESCE({a}.decision_date, {a}.publication_date, {a}.submission_date)"


def own_amount_sql(party: str = "party", act: str = "a") -> str:
    """A company's amount on one act, before VAT, as every market answer counts.

    ΚΗΜΔΗΣ puts the act's total including VAT on the supplier (97% of supplier
    records since July 2025; the rest carry the total before VAT), so a supplier
    amount equal to the act's total with VAT becomes the act's total before VAT.
    Amounts over 2 bn € are typing slips and never count.
    """
    plausible_net = f"CASE WHEN {act}.amount_net <= {PLAUSIBLE_AMOUNT} THEN {act}.amount_net END"
    plausible_gross = f"CASE WHEN {act}.amount_gross <= {PLAUSIBLE_AMOUNT} THEN {act}.amount_gross END"
    return (
        f"(CASE WHEN {party}.amount IS NULL OR {party}.amount > {PLAUSIBLE_AMOUNT}"
        f" THEN COALESCE({plausible_net}, {plausible_gross})"
        f" WHEN {party}.amount = {act}.amount_gross AND {plausible_net} IS NOT NULL THEN {plausible_net}"
        f" ELSE {party}.amount END)"
    )


# An award in a tender that already has contracts still counts when it is another
# lot's: its company holds no contract in the tender, and no contract repeats its
# amount (then it is the same lot under another company record). Of the awards in
# tenders with contracts (Sep-Dec 2026), 1,883 (32.7 M €) are other lots; 116 repeat
# a contract's amount (1.1 bn €) and stay out.
OTHER_LOT_AWARD_SQL = """(
    {k}.process_id IS NOT NULL
    AND EXISTS (SELECT 1 FROM act_parties lot_winner
                WHERE lot_winner.act_id = {k}.id AND lot_winner.party_role IN ('SUPPLIER', 'CONTRACTOR'))
    AND NOT EXISTS (
        SELECT 1 FROM procurement_acts lot_contract
        WHERE lot_contract.process_id = {k}.process_id
          AND lot_contract.act_type = 'CONTRACT' AND lot_contract.is_current
          AND (lot_contract.amount_net = {k}.amount_net
               OR EXISTS (SELECT 1 FROM act_parties holder
                          JOIN act_parties lot_winner ON lot_winner.entity_id = holder.entity_id
                          WHERE holder.act_id = lot_contract.id
                            AND holder.party_role IN ('SUPPLIER', 'CONTRACTOR')
                            AND lot_winner.act_id = {k}.id
                            AND lot_winner.party_role IN ('SUPPLIER', 'CONTRACTOR')))
    )
)"""


@dataclass(frozen=True)
class Scope:
    cpv_likes: tuple[str, ...] = ()
    title_patterns: tuple[str, ...] = ()
    # LIKE patterns every matching title contains, so the trigram index narrows first.
    title_prefilters: tuple[str, ...] = ()
    match_all: bool = False
    date_from: dt.date | None = None
    date_to: dt.date | None = None
    nuts_code: str | None = None
    municipality_like: str | None = None
    buyer_id: str | None = None
    # Tenders this company won: every act of them stays, so a contract still wins over
    # an award as in the market counts; the caller keeps the company's own rows.
    supplier_id: str | None = None

    @property
    def has_taxonomy(self) -> bool:
        return bool(self.cpv_likes or self.title_patterns)


def taxonomy_ctes(scope: Scope) -> tuple[str, str, dict[str, Any]]:
    """`cpv_acts` and `title_acts` CTEs, the condition on alias `a`, and their parameters.

    One set of act ids, so Postgres starts from the matches; "IN (...) OR IN (...)"
    would read every act first."""
    params: dict[str, Any] = {
        "scope_cpv_likes": list(scope.cpv_likes),
        # The patterns' divisions first: one cheap test per row before up to a hundred
        # patterns (a subject such as "λογισμικό": 7.3 s → 1.2 s).
        "scope_cpv_divisions": sorted({like[:2] + "%" if len(like) > 2 and like[1] != "%" else like
                                       for like in scope.cpv_likes}),
        "scope_title_patterns": list(scope.title_patterns),
    }
    prefilters = ""
    for index, value in enumerate(scope.title_prefilters):
        params[f"scope_title_prefilter_{index}"] = value
        prefilters += f"AND procintel_normalize_lexical(titled.title) LIKE :scope_title_prefilter_{index}\n"
    supplier, own_codes, own_titles = "", "", ""
    if scope.supplier_id:
        # One company's tenders: its few thousand acts first, then the subject among
        # them, not the subject's tens of thousands of acts against the company's.
        params["scope_supplier_id"] = scope.supplier_id
        supplier = f"""
        supplier_acts AS MATERIALIZED ({SUPPLIER_ACTS_SQL}
        ),"""
        own_codes = "AND code.act_id IN (SELECT act_id FROM supplier_acts)"
        own_titles = "AND titled.id IN (SELECT act_id FROM supplier_acts)"
    ctes = f"""{supplier}
        cpv_acts AS MATERIALIZED (
            SELECT DISTINCT code.act_id
            FROM act_cpv_codes code
            WHERE code.cpv_code LIKE ANY(CAST(:scope_cpv_divisions AS TEXT[]))
              AND code.cpv_code LIKE ANY(CAST(:scope_cpv_likes AS TEXT[]))
              {own_codes}
        ), title_acts AS MATERIALIZED (
            SELECT titled.id AS act_id
            FROM procurement_acts titled
            WHERE CARDINALITY(CAST(:scope_title_patterns AS TEXT[])) > 0
              {own_titles}
              {prefilters}
              AND procintel_normalize_lexical(titled.title) ~* ANY(CAST(:scope_title_patterns AS TEXT[]))
        )"""
    parts = (["SELECT act_id FROM cpv_acts"] if scope.cpv_likes else []) + (
        ["SELECT act_id FROM title_acts"] if scope.title_patterns else []
    )
    joiner = " INTERSECT " if scope.match_all else " UNION "
    condition = f"AND a.id IN ({joiner.join(parts)})" if parts else ""
    return ctes, condition, params


# The company's own acts and every act of their tenders. By act id, through the
# company's acts and their processes: an IN on COALESCE(process_id, id) would read
# every act.
SUPPLIER_ACTS_SQL = """
              SELECT own.act_id FROM act_parties own
              WHERE own.entity_id = CAST(:scope_supplier_id AS UUID)
                AND own.party_role IN ('SUPPLIER', 'CONTRACTOR')
              UNION
              SELECT sibling.id FROM procurement_acts sibling
              WHERE sibling.process_id IN (
                  SELECT own_act.process_id FROM act_parties own
                  JOIN procurement_acts own_act ON own_act.id = own.act_id
                  WHERE own.entity_id = CAST(:scope_supplier_id AS UUID)
                    AND own.party_role IN ('SUPPLIER', 'CONTRACTOR')
                    AND own_act.process_id IS NOT NULL
              )"""


def place_sql(scope: Scope, alias: str = "a", *, supplier_cte: bool = False) -> tuple[str, dict[str, Any]]:
    """Conditions on the act's tender: its place and its buyer. `supplier_cte`: the
    query has taxonomy_ctes' `supplier_acts`."""
    sql = ""
    params: dict[str, Any] = {}
    if scope.nuts_code and scope.nuts_code.strip():
        params["scope_nuts_like"] = f"{scope.nuts_code.strip().upper()}%"
        sql += f"""
          AND EXISTS (
              SELECT 1 FROM procurement_acts placed
              JOIN act_locations place ON place.act_id = placed.id
              WHERE placed.process_id = {alias}.process_id
                AND UPPER(place.nuts_code) LIKE :scope_nuts_like
          )"""
    if scope.municipality_like:
        params["scope_municipality_like"] = scope.municipality_like
        sql += f"""
          AND EXISTS (
              SELECT 1 FROM procurement_acts placed
              JOIN act_locations place ON place.act_id = placed.id
              WHERE placed.process_id = {alias}.process_id
                AND (
                    place.municipality_name ILIKE :scope_municipality_like
                    OR place.place_text ILIKE :scope_municipality_like
                    OR place.regional_unit_name ILIKE :scope_municipality_like
                )
          )"""
    if scope.buyer_id:
        params["scope_buyer_id"] = scope.buyer_id
        sql += f"""
          AND {alias}.process_id IN (
              SELECT buyer_process.id FROM procurement_processes buyer_process
              WHERE buyer_process.buyer_entity_id = CAST(:scope_buyer_id AS UUID)
          )"""
    if scope.supplier_id:
        params["scope_supplier_id"] = scope.supplier_id
        acts = "SELECT act_id FROM supplier_acts" if supplier_cte else SUPPLIER_ACTS_SQL
        sql += f"""
          AND {alias}.id IN ({acts}
          )"""
    return sql, params


def date_sql(scope: Scope, alias: str = "a") -> tuple[str, dict[str, Any]]:
    event = EVENT_DATE.format(a=alias)
    sql, params = "", {}
    if scope.date_from:
        sql += f"\n          AND {event} >= CAST(:scope_date_from AS DATE)"
        params["scope_date_from"] = scope.date_from
    if scope.date_to:
        sql += f"\n          AND {event} <= CAST(:scope_date_to AS DATE)"
        params["scope_date_to"] = scope.date_to
    return sql, params


LATEST, ORIGINAL = "LATEST", "ORIGINAL"
# A contract replaced by a later version: some current contract amends it.
_AMENDED_LATER = """EXISTS (
                  SELECT 1 FROM act_links amendment
                  JOIN procurement_acts newer ON newer.id = amendment.from_act_id
                  WHERE amendment.to_act_id = a.id AND amendment.link_type = 'AMENDS'
                    AND newer.act_type = 'CONTRACT' AND newer.is_current
              )"""
# A contract that is itself an amendment of a current contract.
_AMENDS_EARLIER = """EXISTS (
                  SELECT 1 FROM act_links amendment
                  JOIN procurement_acts older ON older.id = amendment.to_act_id
                  WHERE amendment.from_act_id = a.id AND amendment.link_type = 'AMENDS'
                    AND older.act_type = 'CONTRACT' AND older.is_current
              )"""


def award_ctes(scope: Scope, *, versions: str = LATEST) -> tuple[str, dict[str, Any]]:
    """`WITH ... awards` (no trailing comma): append `, next AS (...)` and a SELECT.

    `versions` says which version of an amended contract stays: LATEST for
    counts and values, ORIGINAL for questions about the amendments."""
    taxonomy, condition, params = taxonomy_ctes(scope)
    dates, date_params = date_sql(scope)
    places, place_params = place_sql(scope, supplier_cte=True)
    skipped = _AMENDED_LATER if versions == LATEST else _AMENDS_EARLIER
    sql = f"""
        WITH {taxonomy}, scoped_acts AS MATERIALIZED (
            SELECT a.id, a.act_type, a.process_id, COALESCE(a.process_id, a.id) AS award_key,
                   CASE WHEN a.amount_net <= {PLAUSIBLE_AMOUNT} THEN a.amount_net END AS amount_net,
                   CASE WHEN a.amount_gross <= {PLAUSIBLE_AMOUNT} THEN a.amount_gross END AS amount_gross,
                   {EVENT_DATE.format(a="a")} AS event_date
            FROM procurement_acts a
            WHERE a.act_type IN ('CONTRACT', 'AWARD')
              {condition}{dates}{places}
              AND {eligible_act_sql("a")}
              AND NOT (a.act_type = 'CONTRACT' AND {skipped})
        ), awards AS (
            SELECT kept.* FROM (
                SELECT scoped.*, BOOL_OR(scoped.act_type = 'CONTRACT') OVER (PARTITION BY scoped.award_key) AS has_contract
                FROM scoped_acts scoped
            ) kept
            WHERE kept.act_type = 'CONTRACT' OR NOT kept.has_contract
               OR {OTHER_LOT_AWARD_SQL.format(k="kept")}
        )"""
    return sql, {**params, **date_params, **place_params}


AFM_SQL = """(SELECT i.value_normalized FROM entity_identifiers i
              WHERE i.entity_id = {entity} AND i.scheme = 'AFM' AND i.is_current
                -- Merged records can carry two numbers run together.
                AND i.value_normalized ~ '^[0-9]{{9}}$'
              ORDER BY i.confidence DESC NULLS LAST LIMIT 1)"""
LEGAL_FORM_SQL = """(SELECT s.legal_form FROM entity_company_snapshots s
                     WHERE s.entity_id = {entity} AND s.is_current
                     ORDER BY s.observed_at DESC NULLS LAST LIMIT 1)"""
