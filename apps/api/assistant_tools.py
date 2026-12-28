"""The assistant's tools: the app's own calculations, described for the model.

Each tool answers one kind of question with data the rest of ProcIntel already
computes and tests; the model chooses tools, never SQL. Tools hide sole
traders and people (spec §41.2) before the model sees anything.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

import sqlalchemy as sa

from apps.api.routers import bid_reports, buyers, companies, competitors
from services.analytics import figures
from services.analytics.coming_up import coming_up_for_tenant
from services.analytics.direct_award import direct_award_watch_for_tenant
from services.analytics.head_to_head import company_head_to_head
from services.analytics.market_scope import AFM_SQL, Scope
from services.analytics.price_check import price_check
from services.analytics.top_suppliers import COUNT, VALUE, public_row, top_suppliers
from services.assistant import queries
from services.assistant.agent import Tool, ToolOutput
from services.assistant.context import Context, Resolved, period_label, resolve_scope
from services.web_intel.names import looks_like_company

HIDDEN_NAME = "Δεν εμφανίζεται (πιθανώς ατομική επιχείρηση)"
# As the verdict badge says them (apps/web/src/components/tender-verdict.tsx).
VERDICT_LABELS = {"WATCH": "Παρακολούθηση", "CHECK_INVITATION": "Έλεγχος πρόσκλησης",
                  "GO": "Ναι, προχωρήστε", "GO_WITH_PARTNER": "Ναι, με συνεργάτη", "CONSIDER": "Θέλει σκέψη",
                  "SKIP": "Όχι, προσπεράστε"}
MAX_ROWS = 30


def _nullable(kind: str, description: str, **extra: Any) -> dict[str, Any]:
    return {"type": [kind, "null"], "description": description, **extra}


TOPIC = _nullable(
    "string",
    "The goods, services or works asked about, as a short Greek noun phrase, then ' | ' and one or two other "
    "wordings as the CPV catalogue would write them, e.g. «καθαριότητα σχολείων | καθαρισμός σχολείων», "
    "«φύλαξη κτιρίων | υπηρεσίες φύλαξης», «υποστήριξη λογισμικού | συντήρηση λογισμικού». The first wording "
    "is also searched in titles. null = the workspace's own field (its profile CPV codes).",
)
DATE_FROM = _nullable("string", "YYYY-MM-DD, only when the user states a period; null = the page's period.")
DATE_TO = _nullable("string", "YYYY-MM-DD, only when the user states a period; null = the page's period.")
WHOLE_HISTORY = {"type": "boolean", "description": "true when the user asks about all years or the whole history."}
REGION = _nullable("string", "A NUTS code from the region list (e.g. EL43 = Κρήτη), or null for the page's region.")
BUYER = _nullable("string", "One buyer's name, ΑΦΜ or id to look only at that buyer; null for all buyers.")
RANK_BY = {"type": "string", "enum": [COUNT, VALUE],
           "description": "COUNT = most tenders; VALUE = most money (use when the user asks about money or value)."}
LIMIT = _nullable("integer", "Rows to return, default 15, at most 30.")
TENDER = {"type": "string", "description": "ΑΔΑΜ, id or words of the tender's title."}


def _schema(**properties: Any) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(properties), "properties": properties}


def _limit(args: dict[str, Any], default: int = 15) -> int:
    value = args.get("limit")
    return max(1, min(int(value), MAX_ROWS)) if isinstance(value, int) else default


def _table(title: str, columns: list[tuple[str, str, str]], rows: list[dict[str, Any]],
           link: dict[str, str] | None = None) -> dict[str, Any]:
    return {"title": title, "columns": [{"key": key, "label": label, "kind": kind} for key, label, kind in columns],
            "rows": rows, **({"link": link} if link else {})}


def _money(value: Any) -> float | None:
    return None if value is None else round(float(value), 2)


async def _legal_forms(context: Context, ids: list[str]) -> dict[str, str | None]:
    ids = [value for value in ids if value]
    if not ids:
        return {}
    rows = (await context.conn.execute(sa.text("""
        SELECT DISTINCT ON (s.entity_id) s.entity_id, s.legal_form FROM entity_company_snapshots s
        WHERE s.entity_id = ANY(CAST(:ids AS UUID[])) AND s.is_current
        ORDER BY s.entity_id, s.observed_at DESC NULLS LAST
    """), {"ids": ids})).all()
    return {str(row[0]): row[1] for row in rows}


def _shown_name(name: str | None) -> str | None:
    """A name without an id or ΓΕΜΗ record: shown only when it reads as a company."""
    if not name:
        return None
    return name if looks_like_company(name) else HIDDEN_NAME


async def _one(context: Context, value: str, kind: str) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """The buyer or company meant, or None with the candidates to ask about.

    The name itself wins ("ΔΗΜΟΣ ΑΘΗΝΑΙΩΝ" over a company named after it). Among
    names that hold the words equally well, the one with five times the activity
    of each other wins: "Uni Systems" is the company with 2,151 records, not a
    duplicate with 7."""
    found = await queries.find_entities(context.conn, value, kind=kind)
    if not found:
        return None, []
    first = found[0]
    if len(found) == 1 or first["exactness"] >= 0.9:
        return first, found
    close = [item for item in found if item["closeness"] >= first["closeness"] - 0.05]
    busiest = max(close, key=lambda item: item["activity"])
    others = [item for item in close if item is not busiest]
    if busiest["activity"] >= 20 and all(busiest["activity"] >= 5 * max(item["activity"], 1) for item in others):
        return busiest, found
    if not others:
        return first, found
    return None, found


def _choose(kind: str, value: str, candidates: list[dict[str, Any]]) -> ToolOutput:
    label = "φορέας" if kind == "BUYER" else "εταιρεία"
    if not candidates:
        return ToolOutput({"not_found": f"Δεν βρέθηκε {label} με «{value}». Ζήτα από τον χρήστη άλλη γραφή ή ΑΦΜ."})
    return ToolOutput({
        "ambiguous": f"Πολλά πιθανά αποτελέσματα για «{value}»· ρώτα τον χρήστη ποιο εννοεί.",
        "candidates": [{"name": item["name"], "afm": item["afm"], "activity": item["activity"]}
                       for item in candidates],
    })


async def _scope(context: Context, args: dict[str, Any], *, buyer_id: str | None = None,
                 profile_default: bool = True) -> Resolved:
    return await resolve_scope(
        context, topic=args.get("topic"), date_from=args.get("date_from"), date_to=args.get("date_to"),
        region=args.get("region"), whole_history=bool(args.get("whole_history")), buyer_id=buyer_id,
        profile_default=profile_default,
    )


async def _buyer_filter(context: Context, args: dict[str, Any]) -> tuple[str | None, str | None, ToolOutput | None]:
    value = args.get("buyer")
    if not value:
        return None, None, None
    buyer, candidates = await _one(context, str(value), "BUYER")
    if buyer is None:
        return None, None, _choose("BUYER", str(value), candidates)
    return buyer["id"], buyer["name"], None


def _period_suggestions(resolved: Resolved) -> list[str]:
    """Offered only when the answer covered a part of the history."""
    limited = resolved.scope.date_from is not None or resolved.scope.date_to is not None
    return ["Και σε όλο το ιστορικό;"] if limited else []


# --- Who will I face? -----------------------------------------------------------------

async def _top_suppliers(context: Context, args: dict[str, Any]) -> ToolOutput:
    buyer_id, buyer_name, ask = await _buyer_filter(context, args)
    if ask:
        return ask
    resolved = await _scope(context, args, buyer_id=buyer_id)
    order = VALUE if args.get("rank_by") == VALUE else COUNT
    scope = resolved.scope
    rows = await top_suppliers(
        context.conn, cpv_likes=scope.cpv_likes, title_patterns=scope.title_patterns,
        title_prefilters=scope.title_prefilters, match_all=scope.match_all, date_from=scope.date_from,
        date_to=scope.date_to, nuts_code=scope.nuts_code, municipality_like=scope.municipality_like,
        amount_min=context.page.amount_min, buyer_id=buyer_id, order=order, limit=_limit(args),
    )
    shown = [{"rank": index, "name": row["canonical_name"], "afm": row["afm"], "tenders_won": row["contracts"],
              "recorded_value": _money(row["recorded_value"]), "entity_id": row["entity_id"]}
             for index, row in enumerate(rows, start=1)]
    return ToolOutput(
        data={"scope": {**resolved.describe(), **({"buyer": buyer_name} if buyer_name else {})},
              "ranked_by": "αξία" if order == VALUE else "πλήθος διαγωνισμών",
              "rows": [{key: value for key, value in row.items() if key != "entity_id"} for row in shown],
              "counting": "Κάθε διαγωνισμός μετρά μία φορά ανά ανάδοχο· αξία = τα ποσά του αναδόχου στις "
                          "συμβάσεις (ή στην κατακύρωση όταν δεν υπάρχει σύμβαση), με την τελευταία τροποποίηση "
                          "κάθε σύμβασης. Εντολές πληρωμής δεν μετρώνται. Οι ατομικές επιχειρήσεις μετρώνται αλλά "
                          "δεν κατονομάζονται."},
        table=_table(f"Ανάδοχοι · {resolved.subject} · {resolved.period}",
                     [("rank", "#", "int"), ("name", "Ανάδοχος", "text"), ("afm", "ΑΦΜ", "text"),
                      ("tenders_won", "Διαγωνισμοί", "int"), ("recorded_value", "Αξία", "money")],
                     shown, {"key": "name", "href": "/companies/{entity_id}"}),
        suggestions=["Σε αξία;" if order == COUNT else "Σε πλήθος διαγωνισμών;", *_period_suggestions(resolved),
                     "Ποιοι φορείς αγοράζουν περισσότερο;"],
    )


async def _my_competitors(context: Context, args: dict[str, Any]) -> ToolOutput:
    workspace = context.workspace
    resolved = await _scope(context, {**args, "topic": None, "region": None})
    page = context.page
    found = await competitors.discover_competitors(
        cpv_prefix=None, cpv_prefixes=",".join(page.cpv_prefixes or workspace.cpv_prefixes) or None,
        nuts_code=page.nuts_code, keyword=None, keywords=",".join(page.keywords or workspace.keywords) or None,
        taxonomy_match=page.taxonomy_match or "ANY", municipality=page.municipality,
        date_from=resolved.scope.date_from, date_to=resolved.scope.date_to, amount_min=page.amount_min,
        reference_afm=workspace.company_afm, limit=_limit(args, 20), conn=context.conn,
    )
    items = found.competitors
    forms = await _legal_forms(context, [item.company_id for item in items])
    rows = []
    for index, item in enumerate(items, start=1):
        shown = public_row({"entity_id": item.company_id, "canonical_name": item.name, "afm": item.afm,
                            "contracts": item.award_count, "legal_form": forms.get(item.company_id)})
        rows.append({
            "rank": index, "name": shown["canonical_name"], "afm": shown["afm"], "entity_id": shown["entity_id"],
            "awards": item.award_count, "buyers": item.buyer_count, "recorded_value": _money(item.recorded_value),
            "shared_buyers_with_us": item.shared_buyer_count, "met_us_in_tenders": item.head_to_head_count,
        })
    return ToolOutput(
        data={"scope": resolved.describe(), "our_company": workspace.company_name,
              "rows": [{key: value for key, value in row.items() if key != "entity_id"} for row in rows],
              "meaning": "Εταιρείες που κερδίζουν στο αντικείμενο της εταιρείας μας· shared_buyers_with_us = "
                         "φορείς όπου έχουμε δουλέψει και οι δύο, met_us_in_tenders = διαγωνισμοί όπου βρεθήκαμε "
                         "αντιμέτωποι."},
        table=_table(f"Ανταγωνιστές · {resolved.period}",
                     [("rank", "#", "int"), ("name", "Εταιρεία", "text"), ("afm", "ΑΦΜ", "text"),
                      ("awards", "Αναθέσεις", "int"), ("buyers", "Φορείς", "int"),
                      ("recorded_value", "Αξία", "money"), ("shared_buyers_with_us", "Κοινοί φορείς", "int"),
                      ("met_us_in_tenders", "Αντιμέτωποι", "int")],
                     rows, {"key": "name", "href": "/companies/{entity_id}"}),
        suggestions=["Πες μου για τον πρώτο", *_period_suggestions(resolved)],
    )


async def _company_profile(context: Context, args: dict[str, Any]) -> ToolOutput:
    value = args.get("company")
    if not value:
        if not context.workspace.company_id:
            return ToolOutput({"not_found": "Το προφίλ δεν έχει ΑΦΜ εταιρείας· ζήτα από τον χρήστη να το "
                                            "συμπληρώσει στις ρυθμίσεις."})
        chosen = {"id": context.workspace.company_id, "sole_trader": False}
    else:
        chosen, candidates = await _one(context, str(value), "COMPANY")
        if chosen is None:
            return _choose("COMPANY", str(value), candidates)
    if chosen.get("sole_trader") or not chosen.get("id"):
        return ToolOutput({"sole_trader": "Πρόκειται για ατομική επιχείρηση· δεν δίνουμε στοιχεία για φυσικά "
                                          "πρόσωπα."})
    company_id = chosen["id"]
    profile = await competitors.get_competitor_profile(
        company_id, reference_afm=context.workspace.company_afm if company_id != context.workspace.company_id
        else None, conn=context.conn,
    )
    record = await companies.get_company_head_to_head(company_id, cpv=None, limit=5, conn=context.conn, _=None)
    financials = (await context.conn.execute(sa.text("""
        SELECT fiscal_year, turnover, gross_profit, profit_before_tax, profit_after_tax
        FROM company_financials WHERE entity_id = CAST(:id AS UUID) ORDER BY fiscal_year DESC LIMIT 4
    """), {"id": company_id})).mappings().all()
    data = profile.model_dump(mode="json")
    own = company_id == context.workspace.company_id
    metrics = data["metrics"]
    # The profile counts as the rankings do (services.analytics.records).
    result = {
        "company": {"name": data["name"], "afm": data["afm"], "legal_form": data["legal_form"],
                    "status": data["company_status"], "is_our_company": own},
        "tenders_won": {"tenders": metrics["award_count"], "recorded_value": _money(metrics["recorded_value"]),
                        "buyers": metrics["buyer_count"]},
        "bids": {"tenders_bid_recorded": metrics.get("bid_count"),
                 "tenders_against_our_company": metrics.get("head_to_head_count")},
        "top_buyers": [{"name": item["label"], "tenders": item["count"],
                        "recorded_value": _money(item["recorded_value"])} for item in data["top_buyers"][:6]],
        "cpv_fields": [{"cpv": item["label"], "tenders": item["count"], "recorded_value": _money(item["recorded_value"])}
                       for item in data["cpv_distribution"][:6]],
        "regions": [{"nuts": item["label"], "tenders": item["count"], "recorded_value": _money(item["recorded_value"])}
                    for item in data["regions"][:5]],
        "recent": [{key: item.get(key) for key in ("title", "buyer_name", "event_date", "value", "role")}
                   for item in data["recent_activity"][:5]],
        "tender_record": {key: record.get(key) for key in ("tenders_with_bidders", "won", "lost", "win_rate_pct",
                                                           "min_tenders_for_rate")},
        # won/lost = tenders this company won or lost against the rival.
        "rivals_met": [{"name": _shown_name(rival.get("name")), **{key: rival.get(key) for key in ("met", "won", "lost")}}
                       for rival in (record.get("rivals") or [])[:5]],
        "financials": [{key: (_money(row[key]) if key != "fiscal_year" else row[key]) for key in row}
                       for row in financials]
        or "Δεν έχουν διαβαστεί οικονομικές καταστάσεις της εταιρείας (κύκλος εργασιών, κέρδη).",
        "notes": "tenders_won: κάθε διαγωνισμός μία φορά, με τα ποσά της εταιρείας και την τελευταία "
                 "τροποποίηση κάθε σύμβασης. tender_record μετρά μόνο διαγωνισμούς όπου η απόφαση κατακύρωσης "
                 "ονομάζει όλους τους συμμετέχοντες· είναι μερική κάλυψη.",
    }
    rows = [{"name": item["label"], "tenders": item["count"], "recorded_value": _money(item["recorded_value"]),
             "key": item["key"]} for item in data["top_buyers"]]
    return ToolOutput(
        data=result,
        table=_table(f"Κύριοι φορείς · {data['name']}",
                     [("name", "Φορέας", "text"), ("tenders", "Αναθέσεις", "int"),
                      ("recorded_value", "Αξία", "money")],
                     rows, {"key": "name", "href": "/buyers/{key}"}),
        suggestions=["Ποιους ανταγωνιστές έχουμε;" if own else "Πόσες φορές βρεθήκαμε αντιμέτωποι;",
                     "Σε ποια αντικείμενα κερδίζει;"],
    )


MAX_COMPARED = 4


async def _cpv_names(context: Context, codes: list[str]) -> dict[str, str]:
    codes = sorted({code[:8] for code in codes if code})
    if not codes:
        return {}
    rows = (await context.conn.execute(sa.text("SELECT code, description_el FROM cpv_codes WHERE code = ANY(:codes)"),
                                       {"codes": codes})).all()
    return {row[0]: row[1] for row in rows}


async def _compare_companies(context: Context, args: dict[str, Any]) -> ToolOutput:
    names = [str(value).strip() for value in (args.get("companies") or []) if str(value).strip()]
    if len(names) < 2:
        return ToolOutput({"not_found": "Για σύγκριση χρειάζονται τουλάχιστον δύο εταιρείες· ζήτα από τον χρήστη "
                                        "και τη δεύτερη."})
    chosen: list[dict[str, Any]] = []
    for value in names[:MAX_COMPARED]:
        if value.lower() in {"εμείς", "εμεις", "η εταιρεία μου", "η εταιρεια μου", "us", "we"}:
            if not context.workspace.company_id:
                return ToolOutput({"not_found": "Το προφίλ δεν έχει ΑΦΜ εταιρείας· ζήτα από τον χρήστη να το "
                                                "συμπληρώσει στις ρυθμίσεις."})
            company: dict[str, Any] | None = {"id": context.workspace.company_id, "sole_trader": False}
        else:
            company, candidates = await _one(context, value, "COMPANY")
            if company is None:
                return _choose("COMPANY", value, candidates)
        if company.get("sole_trader") or not company.get("id"):
            return ToolOutput({"sole_trader": "Μία από αυτές είναι ατομική επιχείρηση· δεν δίνουμε στοιχεία για "
                                              "φυσικά πρόσωπα."})
        if all(item["id"] != company["id"] for item in chosen):
            chosen.append(company)
    if len(chosen) < 2:
        return ToolOutput({"same_company": "Τα ονόματα δείχνουν την ίδια εταιρεία· ζήτα από τον χρήστη δύο "
                                           "διαφορετικές."})
    resolved = await _scope(context, args, profile_default=False)
    found = (await context.conn.execute(sa.text(f"""
        SELECT e.id::TEXT AS id, e.canonical_name AS name, {AFM_SQL.format(entity="e.id")} AS afm
        FROM entities e WHERE e.id = ANY(CAST(:ids AS UUID[]))
    """), {"ids": [item["id"] for item in chosen]})).mappings().all()
    identity = {row["id"]: row for row in found}
    records = {item["id"]: await queries.company_record(context.conn, item["id"], resolved.scope, limit=3,
                                                         buyer_limit=1000)
               for item in chosen}
    fields = await _cpv_names(context, [field["key"] for record in records.values() for field in record["by_cpv"]])

    rows = []
    for item in chosen:
        record = records[item["id"]]
        value = _money(record["value"])
        rows.append({
            "name": identity[item["id"]]["name"], "afm": identity[item["id"]]["afm"], "entity_id": item["id"],
            "is_our_company": item["id"] == context.workspace.company_id,
            "tenders_won": record["tenders"], "recorded_value": value, "buyers": record["buyers"],
            "value_per_tender": round(value / record["tenders"], 2) if value and record["tenders"] else None,
            "top_fields": [f"{field['key']} {fields.get(field['key'][:8], '')}".strip() for field in record["by_cpv"]],
        })

    # Buyers where at least two of them won, by their combined money there.
    seen: dict[str, dict[str, Any]] = {}
    for item in chosen:
        for buyer in records[item["id"]]["by_buyer"]:
            entry = seen.setdefault(buyer["key"], {"buyer": buyer["label"], "key": buyer["key"], "per_company": {}})
            entry["per_company"][identity[item["id"]]["name"]] = {"tenders": buyer["tenders"],
                                                                  "recorded_value": _money(buyer["value"])}
    shared = sorted((entry for entry in seen.values() if len(entry["per_company"]) >= 2),
                    key=lambda entry: (-sum(part["recorded_value"] or 0 for part in entry["per_company"].values()),
                                       entry["buyer"]))

    # Tenders where they met, from the award decisions that list every bidder.
    meetings = []
    for index, item in enumerate(chosen[:-1]):
        record = await company_head_to_head(context.conn, uuid.UUID(item["id"]), limit=1000, examples=0)
        rivals = {str(rival["company_id"]): rival for rival in record["rivals"]}
        for other in chosen[index + 1:]:
            rival = rivals.get(other["id"])
            meetings.append({
                "company": identity[item["id"]]["name"], "against": identity[other["id"]]["name"],
                "tenders_met": rival["met"] if rival else 0, "company_won": rival["won"] if rival else 0,
                "company_lost": rival["lost"] if rival else 0,
            })

    return ToolOutput(
        data={"scope": resolved.describe(),
              "companies": [{key: value for key, value in row.items() if key != "entity_id"} for row in rows],
              "shared_buyers": {"count": len(shared),
                                "top": [{"buyer": entry["buyer"], "per_company": entry["per_company"]}
                                        for entry in shared[:8]]},
              "met_in_tenders": meetings,
              "notes": "tenders_won/recorded_value: κάθε διαγωνισμός μία φορά, με τα ποσά της εταιρείας και την "
                       "τελευταία τροποποίηση κάθε σύμβασης· value_per_tender = αξία / διαγωνισμοί. shared_buyers: "
                       "φορείς όπου κέρδισαν τουλάχιστον δύο από αυτές στην ίδια περίοδο. met_in_tenders: όλα τα "
                       "χρόνια, μόνο διαγωνισμοί όπου η απόφαση κατακύρωσης ονομάζει όλους τους συμμετέχοντες "
                       "(μερική κάλυψη)· company_won/lost = πόσες φορές η πρώτη κέρδισε/έχασε από τη δεύτερη."},
        table=_table(f"Σύγκριση · {resolved.subject} · {resolved.period}",
                     [("name", "Εταιρεία", "text"), ("afm", "ΑΦΜ", "text"), ("tenders_won", "Διαγωνισμοί", "int"),
                      ("recorded_value", "Αξία", "money"), ("buyers", "Φορείς", "int"),
                      ("value_per_tender", "Αξία ανά διαγωνισμό", "money")],
                     rows, {"key": "name", "href": "/companies/{entity_id}"}),
        suggestions=[*_period_suggestions(resolved), *([] if args.get("topic") else ["Σε ποιο αντικείμενο;"]),
                     "Πες μου περισσότερα για τη δεύτερη"],
    )


# --- Is this buyer worth it? ------------------------------------------------------------

async def _top_buyers(context: Context, args: dict[str, Any]) -> ToolOutput:
    resolved = await _scope(context, args)
    order = VALUE if args.get("rank_by") == VALUE else COUNT
    rows = await queries.top_buyers(context.conn, resolved.scope, order=order, limit=_limit(args))
    shown = [{"rank": index, **row, "recorded_value": _money(row["recorded_value"])}
             for index, row in enumerate(rows, start=1)]
    return ToolOutput(
        data={"scope": resolved.describe(), "ranked_by": "αξία" if order == VALUE else "πλήθος διαγωνισμών",
              "rows": [{key: value for key, value in row.items() if key != "buyer_id"} for row in shown],
              "counting": "suppliers = πόσοι διαφορετικοί ανάδοχοι κέρδισαν τους διαγωνισμούς του φορέα."},
        table=_table(f"Φορείς · {resolved.subject} · {resolved.period}",
                     [("rank", "#", "int"), ("buyer_name", "Φορέας", "text"), ("tenders", "Διαγωνισμοί", "int"),
                      ("recorded_value", "Αξία", "money"), ("suppliers", "Ανάδοχοι", "int")],
                     shown, {"key": "buyer_name", "href": "/buyers/{buyer_id}"}),
        suggestions=["Σε αξία;" if order == COUNT else "Σε πλήθος διαγωνισμών;", "Πες μου για τον πρώτο φορέα",
                     *_period_suggestions(resolved)],
    )


async def _buyer_profile(context: Context, args: dict[str, Any]) -> ToolOutput:
    buyer, candidates = await _one(context, str(args.get("buyer") or ""), "BUYER")
    if buyer is None:
        return _choose("BUYER", str(args.get("buyer") or ""), candidates)
    # All fields, counted like the other market answers (the buyer page adds each amendment
    # and every typed amount).
    everything = await queries.market_summary(context.conn, Scope(buyer_id=buyer["id"]))
    payments = await buyers.get_buyer_payment_record(buyer["id"], conn=context.conn)
    # Counted like every other supplier answer: one per tender, contracts over awards, no payments.
    suppliers = await top_suppliers(context.conn, buyer_id=buyer["id"], order=COUNT, limit=10)
    top = [{"name": row["canonical_name"], "afm": row["afm"], "tenders_won": row["contracts"],
            "recorded_value": _money(row["recorded_value"]), "entity_id": row["entity_id"]}
           for row in suppliers]
    field_scope = await _scope(context, {"topic": None, "whole_history": True}, buyer_id=buyer["id"])
    in_field = await queries.market_summary(context.conn, field_scope.scope)
    return ToolOutput(
        data={
            "buyer": {"name": buyer["name"], "afm": buyer.get("afm")},
            "all_fields": {**{key: (everything["overall"] or {}).get(key)
                              for key in ("tenders", "winners", "median_value")},
                           "recorded_value": _money((everything["overall"] or {}).get("recorded_value")),
                           "by_year": [{"year": row["year"], "tenders": row["tenders"],
                                        "recorded_value": _money(row["recorded_value"])}
                                       for row in everything["by_year"][-4:]]},
            "in_our_field": {"subject": field_scope.subject, **(in_field["overall"] or {}),
                             "by_year": in_field["by_year"][-4:]},
            "payment_record": {"notes": payments.get("notes"), "tone": payments.get("tone")},
            "top_suppliers_all_fields": [{key: value for key, value in row.items() if key != "entity_id"}
                                         for row in top],
        },
        table=_table(f"Ανάδοχοι του φορέα · {buyer['name']}",
                     [("name", "Ανάδοχος", "text"), ("afm", "ΑΦΜ", "text"), ("tenders_won", "Διαγωνισμοί", "int"),
                      ("recorded_value", "Αξία", "money")],
                     top, {"key": "name", "href": "/companies/{entity_id}"}),
        suggestions=["Ποιοι διαγωνισμοί του είναι ανοιχτοί;", "Πόσο συχνά τροποποιεί συμβάσεις;"],
    )


# --- At what price? and the market ----------------------------------------------------------

async def _market_summary(context: Context, args: dict[str, Any]) -> ToolOutput:
    buyer_id, buyer_name, ask = await _buyer_filter(context, args)
    if ask:
        return ask
    resolved = await _scope(context, args, buyer_id=buyer_id)
    summary = await queries.market_summary(context.conn, resolved.scope)
    rows = [{**row, "recorded_value": _money(row["recorded_value"])} for row in summary["by_year"]]
    return ToolOutput(
        data={"scope": {**resolved.describe(), **({"buyer": buyer_name} if buyer_name else {})}, **summary,
              "meaning": "Τιμές = αξία ανά διαγωνισμό (καθαρή όπου υπάρχει)· p25/median/p75 = το 25%, το μέσο και "
                         "το 75% των διαγωνισμών. top_winner_share_pct = ποσοστό των διαγωνισμών με ανάδοχο που "
                         "πήρε ο πρώτος· top5_winners_share_pct = που πήρε τουλάχιστον ένας από τους 5 πρώτους."},
        table=_table(f"Αγορά ανά έτος · {resolved.subject} · {resolved.period}",
                     [("year", "Έτος", "text"), ("tenders", "Διαγωνισμοί", "int"),
                      ("recorded_value", "Αξία", "money"),
                      *([] if buyer_id else [("buyers", "Φορείς", "int")]),
                      ("winners", "Ανάδοχοι", "int"), ("median_value", "Μέση τιμή (διάμεση)", "money"),
                      ("p25_value", "25%", "money"), ("p75_value", "75%", "money")],
                     rows),
        suggestions=["Ποιοι ανάδοχοι κερδίζουν εδώ;", "Σε ποιες περιοχές;", *_period_suggestions(resolved)],
    )


async def _regions(context: Context, args: dict[str, Any]) -> ToolOutput:
    resolved = await _scope(context, {**args, "region": None})
    rows = await queries.regions_breakdown(context.conn, resolved.scope)
    shown = [{**row, "recorded_value": _money(row["recorded_value"])} for row in rows]
    return ToolOutput(
        data={"scope": resolved.describe(),
              "rows": [{key: row[key] for key in ("region", "nuts_code", "tenders", "recorded_value")}
                       for row in shown],
              "counting": "Ένας διαγωνισμός σε δύο περιφέρειες μετρά και στις δύο."},
        table=_table(f"Περιφέρειες · {resolved.subject} · {resolved.period}",
                     [("region", "Περιφέρεια", "text"), ("tenders", "Διαγωνισμοί", "int"),
                      ("recorded_value", "Αξία", "money")], shown),
        map=[{"label": row["region"], "latitude": row["latitude"], "longitude": row["longitude"],
              "act_count": row["tenders"], "value": row["recorded_value"]}
             for row in shown if row["latitude"] is not None],
        suggestions=["Ποιοι ανάδοχοι κερδίζουν στην πρώτη περιφέρεια;"],
    )


# --- What changed? -------------------------------------------------------------------------

async def _contract_changes(context: Context, args: dict[str, Any]) -> ToolOutput:
    buyer_id, buyer_name, ask = await _buyer_filter(context, args)
    if ask:
        return ask
    resolved = await _scope(context, args, buyer_id=buyer_id)
    changes = await queries.contract_changes(context.conn, resolved.scope)
    rows = [{**row, "original_value": _money(row["original_value"]), "current_value": _money(row["current_value"])}
            for row in changes["largest_increases"]]
    return ToolOutput(
        data={"scope": {**resolved.describe(), **({"buyer": buyer_name} if buyer_name else {})},
              **{key: value for key, value in changes.items() if key != "largest_increases"},
              "largest_increases": [{key: value for key, value in row.items() if key != "process_id"}
                                    for row in rows],
              "meaning": "Τροποποιήσεις από συνδεδεμένες πράξεις ΚΗΜΔΗΣ· αύξηση = (τρέχουσα − αρχική) / αρχική. "
                         "Είναι στοιχείο για εξέταση, όχι ένδειξη παρατυπίας."},
        table=_table(f"Μεγαλύτερες αυξήσεις · {resolved.subject} · {resolved.period}",
                     [("title", "Σύμβαση", "text"), ("buyer_name", "Φορέας", "text"),
                      ("original_value", "Αρχική", "money"), ("current_value", "Τρέχουσα", "money"),
                      ("increase_pct", "Αύξηση %", "pct")],
                     rows, {"key": "title", "href": "/processes/{process_id}"}),
        suggestions=["Ποιοι φορείς τροποποιούν πιο συχνά;"],
    )


# --- Can I bid? Can I win? What is coming? -------------------------------------------------

async def _open_tenders(context: Context, args: dict[str, Any]) -> ToolOutput:
    buyer_id, buyer_name, ask = await _buyer_filter(context, args)
    if ask:
        return ask
    topic = args.get("topic")
    scope = None
    resolved = None
    if topic or args.get("region") or buyer_id:
        resolved = await _scope(context, {**args, "whole_history": True}, buyer_id=buyer_id)
        scope = resolved.scope
    verdict = args.get("verdict") if args.get("verdict") in VERDICT_LABELS else None
    within = args.get("within_days") if isinstance(args.get("within_days"), int) else None
    found = await queries.open_tenders(context.conn, tenant_id=context.workspace.tenant_id, scope=scope,
                                       within_days=within, verdict=verdict, limit=_limit(args))
    rows, total = found["rows"], found["total"]
    shown = [{**row, "budget": _money(row["budget"])} for row in rows]
    return ToolOutput(
        data={"scope": {"subject": resolved.subject if resolved else "οι διαγωνισμοί που βαθμολογήθηκαν για το "
                                                                     "προφίλ", "region": resolved.region if resolved
                        else None, **({"buyer": buyer_name} if buyer_name else {})},
              "open_tenders_total": total, "shown": len(rows),
              "rows": [{**{key: value for key, value in row.items() if key not in {"process_id", "buyer_id",
                                                                                     "verdict"}},
                        "verdict": VERDICT_LABELS.get(row["verdict"]) if row["verdict"] else None}
                       for row in shown],
              "verdicts": "Η απόφαση της εφαρμογής για το προφίλ· null = δεν έχει βαθμολογηθεί. Πες την όπως είναι "
                          "γραμμένη, όχι GO/SKIP."},
        table=_table("Ανοιχτοί διαγωνισμοί",
                     [("title", "Διαγωνισμός", "text"), ("buyer_name", "Φορέας", "text"),
                      ("budget", "Προϋπολογισμός", "money"), ("deadline", "Λήξη", "date"),
                      ("verdict", "Απόφαση", "verdict")],
                     shown, {"key": "title", "href": "/processes/{process_id}"}),
        suggestions=["Αξίζει ο πρώτος;", "Μόνο όσα αξίζουν", "Ποιοι λήγουν αυτή την εβδομάδα;"],
    )


async def _find_tender(context: Context, args: dict[str, Any]) -> tuple[uuid.UUID | None, ToolOutput | None]:
    """The tender meant, or the question to ask: an open one wins among title matches."""
    value = str(args.get("tender") or "").strip()
    found = await queries.find_tenders(context.conn, value)
    if not found:
        return None, ToolOutput({"not_found": f"Δεν βρέθηκε διαγωνισμός για «{value}». Ζήτα ΑΔΑΜ ή λέξεις του "
                                              "τίτλου."})
    exact = queries.ADAM_RE.match(value) or queries._is_uuid(value)
    if len(found) > 1 and not exact:
        open_ones = [item for item in found if item["open"]]
        if len(open_ones) != 1:
            return None, ToolOutput({
                "ambiguous": "Περισσότεροι από ένας διαγωνισμοί ταιριάζουν· ρώτα τον χρήστη ποιον εννοεί.",
                "candidates": [{key: item[key] for key in ("title", "buyer_name", "deadline", "open")}
                               for item in found]})
        found = open_ones
    return uuid.UUID(found[0]["process_id"]), None


async def _tender_report(context: Context, args: dict[str, Any]) -> ToolOutput:
    process_id, ask = await _find_tender(context, args)
    if ask or process_id is None:
        return ask or ToolOutput({"not_found": "Δεν βρέθηκε ο διαγωνισμός."})
    report = await bid_reports._build_report(context.conn, process_id=process_id, lot=args.get("lot") or "ALL",
                                             tenant_id=context.workspace.tenant_id)
    data = report.model_dump(mode="json")
    signals = data.get("bid_signals") or {}
    result = {
        "tender": {key: data.get(key) for key in ("title", "buyer_name", "budget", "deadline", "geography")},
        "verdict": {"verdict": VERDICT_LABELS.get(data["verdict"].get("verdict"), data["verdict"].get("verdict")),
                    **{key: data["verdict"].get(key) for key in ("headline", "decided_by", "certainty")}},
        "answers": [{"question": item.get("question"), "answer": item.get("answer")}
                    for item in data["verdict"].get("answers", [])],
        "chance_for_newcomer_pct": signals.get("newcomer_chance_pct"),
        "first_purchase": signals.get("first_purchase"),
        "risks": [item.get("label") for item in data.get("risks", [])[:6]],
        "missing_certificates": [item.get("title") for item in data.get("missing_certificates", [])[:5]],
        "competitors": [{"name": _shown_name(item.get("name")), "role": item.get("role")}
                        for item in data.get("competitors", [])[:5]],
        "limitations": data.get("limitations", [])[:3],
    }
    row = {"title": data["title"], "process_id": str(process_id), "buyer_name": data.get("buyer_name"),
           "budget": _money(data.get("budget")), "deadline": (data.get("deadline") or "")[:10] or None,
           "verdict": data["verdict"]["verdict"]}
    return ToolOutput(
        data=result,
        table=_table("Διαγωνισμός",
                     [("title", "Διαγωνισμός", "text"), ("buyer_name", "Φορέας", "text"),
                      ("budget", "Προϋπολογισμός", "money"), ("deadline", "Λήξη", "date"),
                      ("verdict", "Απόφαση", "verdict")],
                     [row], {"key": "title", "href": "/processes/{process_id}"}),
        suggestions=["Ποιοι θα είναι οι ανταγωνιστές;", "Τι τιμή να δώσω;", "Αξίζει ο φορέας;"],
    )


def _discounts(summary: dict[str, Any]) -> dict[str, Any] | None:
    pct = summary["discount_pct"]
    return {"small_discount_pct": pct["p25"], "median_discount_pct": pct["median"],
            "large_discount_pct": pct["p75"]} if pct else None


def _this_budget(prices: dict[str, Any] | None) -> dict[str, Any] | None:
    return {"at_large_discount": prices["low"], "at_median_discount": prices["median"],
            "at_small_discount": prices["high"]} if prices else None


async def _price_check(context: Context, args: dict[str, Any]) -> ToolOutput:
    process_id, ask = await _find_tender(context, args)
    if ask or process_id is None:
        return ask or ToolOutput({"not_found": "Δεν βρέθηκε ο διαγωνισμός."})
    found = await price_check(context.conn, process_id)
    if found is None:
        return ToolOutput({"not_ready": "Ο διαγωνισμός δεν έχει περάσει ακόμη από τη νυχτερινή επεξεργασία· "
                                        "η σύγκριση τιμών θα είναι διαθέσιμη αύριο."})
    market, buyer = found["market"], found["buyer"]
    sizes = market["award_value"]
    result = {
        "tender": {"title": found["title"], "buyer": found["buyer_name"], "budget": _money(found["budget"])},
        "comparison_group": {"group": found["group"], "period": period_label(found["period_from"], found["as_of"]),
                             "tenders": market["tenders"], "with_price": market["priced"],
                             "typical_bidders": market["bids_median"]},
        "past_winners_discount": _discounts(market)
        or f"Λίγοι διαγωνισμοί με τιμή ({market['priced']})· δεν δίνουμε έκπτωση από τόσο λίγα.",
        "this_budget_at_those_discounts": _this_budget(found["market_prices"])
        or ("Ο διαγωνισμός δεν έχει προϋπολογισμό· η έκπτωση δεν γίνεται ποσό." if market["discount_pct"] else None),
        "group_award_values": {"p25": sizes["p25"], "median": sizes["median"], "p75": sizes["p75"]} if sizes else None,
        "buyer_record": {"tenders_same_cpv": buyer["tenders"], "with_price": buyer["priced"],
                         "discount": _discounts(buyer), "this_budget_at_buyer_discounts": _this_budget(
                             found["buyer_prices"])}
        if buyer["discount_pct"] else
        f"Ο φορέας έχει {buyer['priced']} τιμές σε {buyer['tenders']} διαγωνισμούς του ίδιου CPV: πολύ λίγες για "
        "συμπέρασμα για τον φορέα.",
        "meaning": "past_winners_discount = πόσο κάτω από τον προϋπολογισμό τους κατακυρώθηκαν οι παρόμοιοι "
                   "διαγωνισμοί (μικρή = 25%, διάμεσος, μεγάλη = 75%). this_budget_at_those_discounts = ο "
                   "προϋπολογισμός ΑΥΤΟΥ του διαγωνισμού μείον αυτές τις εκπτώσεις: τιμές που θα έδινες αν "
                   "έκανες ό,τι οι προηγούμενοι νικητές, όχι τιμές που δόθηκαν. group_award_values = το μέγεθος "
                   "των παρόμοιων συμβάσεων, για να φανεί αν αυτός είναι μεγάλος ή μικρός. Κατακυρώσεις ίσες "
                   "ακριβώς με τον προϋπολογισμό δεν μετρώνται ως τιμή (συνήθως τον αντιγράφουν). Δεν λέει αν ο "
                   "προϋπολογισμός καλύπτει το κόστος σου και δεν προβλέπει την τιμή του νικητή.",
    }
    rows = [{"title": item["title"], "process_id": item["process_id"], "buyer_name": item["buyer_name"],
             "budget": _money(item["budget"]), "winning_price": _money(item["winning_price"]),
             "discount_pct": item["discount_pct"], "awarded_on": item["awarded_on"].isoformat()}
            for item in found["examples"]]
    return ToolOutput(
        data=result,
        table=_table(f"Παρόμοιοι διαγωνισμοί, κοντά σε μέγεθος · {found['group']}",
                     [("title", "Διαγωνισμός", "text"), ("buyer_name", "Φορέας", "text"),
                      ("budget", "Προϋπολογισμός", "money"), ("winning_price", "Τιμή κατακύρωσης", "money"),
                      ("discount_pct", "Έκπτωση %", "pct"), ("awarded_on", "Κατακύρωση", "date")],
                     rows, {"key": "title", "href": "/processes/{process_id}"}),
        suggestions=["Ποιοι θα είναι οι ανταγωνιστές;", "Αξίζει να συμμετάσχω;"],
    )


async def _coming_up(context: Context, args: dict[str, Any]) -> ToolOutput:
    within = args.get("within_days") if isinstance(args.get("within_days"), int) else 90
    items = await coming_up_for_tenant(context.conn, tenant_id=context.workspace.tenant_id, today=context.today,
                                       horizon_days=max(14, min(within, 365)), limit=_limit(args, 20))
    rows = [{"title": item.title, "process_id": item.process_id, "buyer_name": item.buyer_name,
             "last_supplier": _shown_name(item.supplier_name), "amount": _money(item.amount),
             "last_signed": item.signed_on.isoformat(), "expected_from": item.expected_from.isoformat(),
             "expected_to": item.expected_to.isoformat(), "signed_again_pct": item.signed_again_pct,
             "same_supplier_pct": item.same_supplier_pct, "already_announced": bool(item.announced_process_id)}
            for item in items]
    return ToolOutput(
        data={"rows": [{key: value for key, value in row.items() if key != "process_id"} for row in rows],
              "meaning": "Υπηρεσίες που ο φορέας υπογράφει κάθε χρόνο· expected_from/to = πότε περιμένουμε τη νέα "
                         "σύμβαση με βάση τις προηγούμενες. signed_again_pct = πόσο συχνά τέτοιες υπογράφηκαν ξανά "
                         "μέσα στο παράθυρο. Δεν βασίζεται στην ημερομηνία λήξης.",
              "horizon_days": within},
        table=_table("Έρχονται (επαναλαμβανόμενες υπηρεσίες)",
                     [("title", "Σύμβαση", "text"), ("buyer_name", "Φορέας", "text"), ("amount", "Αξία", "money"),
                      ("expected_from", "Από", "date"), ("expected_to", "Έως", "date"),
                      ("signed_again_pct", "Ξαναϋπογράφεται %", "pct")],
                     rows, {"key": "title", "href": "/processes/{process_id}"}),
        suggestions=["Ποιοι διαγωνισμοί είναι ανοιχτοί τώρα;", "Τι έρχεται με απευθείας ανάθεση;"],
    )


async def _direct_awards(context: Context, args: dict[str, Any]) -> ToolOutput:
    items = await direct_award_watch_for_tenant(context.conn, tenant_id=context.workspace.tenant_id,
                                                today=context.today, limit=_limit(args, 20))
    rows = [{"title": item.title, "process_id": item.process_id, "buyer_name": item.buyer_name,
             "amount": _money(item.amount), "requested_on": item.requested_on.isoformat(),
             "expected_from": item.expected_from.isoformat(), "expected_to": item.expected_to.isoformat(),
             "direct_award_pct": item.direct_pct, "without_invitation_pct": item.uninvited_pct,
             "new_supplier_pct_without_invitation": item.new_supplier_pct_uninvited,
             "buyer_usual_supplier": _shown_name(item.top_supplier_name)}
            for item in items]
    return ToolOutput(
        data={"rows": [{key: value for key, value in row.items() if key != "process_id"} for row in rows],
              "meaning": "Αιτήματα φορέων που μάλλον θα γίνουν απευθείας ανάθεση· αξίζει επαφή με τον φορέα πριν "
                         "υπογραφεί. Τα ποσοστά είναι από παρόμοια αιτήματα του ίδιου μεγέθους."},
        table=_table("Πιθανές απευθείας αναθέσεις",
                     [("title", "Αίτημα", "text"), ("buyer_name", "Φορέας", "text"), ("amount", "Αξία", "money"),
                      ("expected_to", "Υπογραφή έως", "date"), ("direct_award_pct", "Απευθείας %", "pct")],
                     rows, {"key": "title", "href": "/processes/{process_id}"}),
        suggestions=["Ποιοι διαγωνισμοί είναι ανοιχτοί τώρα;"],
    )


async def _measured_accuracy(context: Context, args: dict[str, Any]) -> ToolOutput:
    items = figures.listing()
    return ToolOutput({"figures": [{key: item.get(key) for key in ("title", "used_for", "measured_on", "period_from",
                                                                    "period_to", "sample", "lines")}
                                   for item in items],
                       "meaning": "Πόσο ακριβή είναι τα ποσοστά της εφαρμογής, μετρημένα σε πραγματικά "
                                  "αποτελέσματα· ξαναμετρώνται αυτόματα."},
                      suggestions=["Ποιοι διαγωνισμοί αξίζουν τώρα;"])


def build_tools() -> list[Tool]:
    period = {"topic": TOPIC, "date_from": DATE_FROM, "date_to": DATE_TO, "whole_history": WHOLE_HISTORY,
              "region": REGION}
    return [
        Tool("top_suppliers", "Companies that won the most tenders (or money) in a subject, period, region or at "
             "one buyer: 'ποιοι ΑΦΜ/ανάδοχοι/εταιρείες πήραν τις περισσότερες συμβάσεις…'. Sole traders are "
             "counted but not named.", _schema(**period, buyer=BUYER, rank_by=RANK_BY, limit=LIMIT), _top_suppliers),
        Tool("top_buyers", "Public bodies that award the most tenders (or money) in a subject, period or region: "
             "'ποιοι φορείς αγοράζουν περισσότερο…'.", _schema(**period, rank_by=RANK_BY, limit=LIMIT), _top_buyers),
        Tool("market_summary", "Size of a market per year and overall: tenders, money, buyers, winners, typical "
             "tender values (25%, median, 75%) and how much the biggest winners hold. Use for prices "
             "('πόσο κοστίζει', 'μέση αξία'), market size and concentration.",
             _schema(**period, buyer=BUYER), _market_summary),
        Tool("regions", "Tenders and money per region (περιφέρεια) for a subject and period; also moves the map.",
             _schema(topic=TOPIC, date_from=DATE_FROM, date_to=DATE_TO, whole_history=WHOLE_HISTORY), _regions),
        Tool("contract_changes", "How often contracts were amended and by how much, with the largest increases, "
             "for a subject, period, region or buyer.", _schema(**period, buyer=BUYER), _contract_changes),
        Tool("open_tenders", "Tenders still open for offers. With topic/region/buyer: every open notice there. "
             "With all null: the tenders scored for our profile with their bid-or-skip verdict.",
             _schema(topic=TOPIC, region=REGION, buyer=BUYER,
                     within_days=_nullable("integer", "Only deadlines within this many days."),
                     verdict=_nullable("string", "Only this verdict: GO = worth bidding, GO_WITH_PARTNER, "
                                       "CONSIDER = needs thought, SKIP.",
                                       enum=["GO", "GO_WITH_PARTNER", "CONSIDER", "SKIP", "WATCH", "CHECK_INVITATION", None]),
                     limit=LIMIT), _open_tenders),
        Tool("tender_report", "Everything about one tender: can we bid, can we win (verdict, chance for a newcomer), "
             "buyer, risks, missing certificates, likely competitors. Find it by ΑΔΑΜ, id or title words.",
             _schema(tender=TENDER,lot=_nullable("string","Exact official lot ID, null for whole tender.")), _tender_report),
        Tool("price_check", "What price wins one tender: how far below their budget similar past tenders were "
             "awarded (same CPV, region and kind of procedure), what that means in euros for this tender's budget, "
             "the buyer's own record and the past tenders behind the figures: 'τι τιμή/έκπτωση να δώσω', "
             "'είναι καλός ο προϋπολογισμός'.", _schema(tender=TENDER), _price_check),
        Tool("buyer_profile", "One public body: what it buys, how much in our field per year, its usual suppliers "
             "and how it pays and amends contracts: 'αξίζει ο φορέας…'.",
             _schema(buyer={"type": "string", "description": "The buyer's name, ΑΦΜ or id."}), _buyer_profile),
        Tool("company_profile", "One company: contracts, buyers, fields, regions, recent wins, its tender record and "
             "rivals, and how often it met our company. company=null means our own company.",
             _schema(company=_nullable("string", "Name, ΑΦΜ or id; null = our company.")), _company_profile),
        Tool("compare_companies", "Two to four companies side by side: tenders won, money, buyers, money per tender, "
             "main fields, buyers they share and how often they met in tenders: 'σύγκρινε…', '… ή …;', 'ποιος είναι "
             "μεγαλύτερος'.",
             _schema(companies={"type": "array", "items": {"type": "string"},
                                "description": "Two to four names, ΑΦΜ or ids; «εμείς» for our company."},
                     **{**period, "topic": {**TOPIC, "description": TOPIC["description"].replace(
                         "null = the workspace's own field (its profile CPV codes).",
                         "null = all their work, in every field.")}}), _compare_companies),
        Tool("my_competitors", "The companies competing with our company in our profile's field, with shared buyers "
             "and tenders where we met. For one named rival use company_profile instead (it has head_to_head_count). "
             "Slow over the whole history: use it with the page's period unless the user asks for all years.", _schema(date_from=DATE_FROM, date_to=DATE_TO,
                                                  whole_history=WHOLE_HISTORY, limit=LIMIT), _my_competitors),
        Tool("coming_up", "Recurring services in our field expected to be signed again soon, with when and how "
             "likely (from the buyer's yearly pattern, not from end dates): 'τι έρχεται', 'ανανεώσεις'.",
             _schema(within_days=_nullable("integer", "Days ahead, default 90."), limit=LIMIT), _coming_up),
        Tool("direct_award_watch", "Purchase requests in our field likely to become direct awards (απευθείας "
             "ανάθεση) soon, with the usual supplier and the chance a newcomer gets it.",
             _schema(limit=LIMIT), _direct_awards),
        Tool("measured_accuracy", "How accurate ProcIntel's own percentages and verdicts are, as measured on real "
             "outcomes.", _schema(), _measured_accuracy),
    ]


def instructions(context: Context) -> str:
    workspace = context.workspace
    page = context.page
    fields = ", ".join(workspace.cpv_prefixes) or "—"
    words = ", ".join(workspace.keywords) or "—"
    regions = "; ".join(f"{item['code']} {item['name']}" for item in context.regions)
    period = (f"{page.date_from.isoformat() if page.date_from else '…'} έως "
              f"{page.date_to.isoformat() if page.date_to else '…'}") if (page.date_from or page.date_to) else "καμία"
    return f"""Είσαι ο αναλυτής δημοσίων συμβάσεων του ProcIntel. Βοηθάς μια εταιρεία να αποφασίσει σε ποιους
διαγωνισμούς αξίζει να συμμετάσχει: μπορώ να συμμετάσχω, μπορώ να κερδίσω, με τι τιμή, αξίζει ο φορέας, ποιους θα
αντιμετωπίσω, τι έρχεται, τι άλλαξε.

Η εταιρεία: {workspace.company_name or 'χωρίς όνομα'} (ΑΦΜ {workspace.company_afm or '—'}). Αντικείμενο προφίλ: CPV
{fields}· λέξεις: {words}. Σήμερα: {context.today.isoformat()}. Περίοδος σελίδας: {period}.
Περιφέρειες (NUTS): {regions}.

Κανόνες:
- Απαντάς μόνο με στοιχεία από τα εργαλεία. Κάλεσε όσα εργαλεία χρειάζεται η ερώτηση, και περισσότερα από ένα όταν
  η ερώτηση το ζητά (π.χ. «αξίζει αυτός ο διαγωνισμός και ποιοι θα είναι οι αντίπαλοι»).
- Κάθε αριθμός της απάντησης πρέπει να υπάρχει στα αποτελέσματα. Μην υπολογίζεις νέα σύνολα, μέσους όρους ή
  ποσοστά· αν χρειάζεσαι κάποιο, κάλεσε το εργαλείο που το δίνει.
- Θέμα (topic): σύντομη ελληνική φράση για το αντικείμενο που ρωτά ο χρήστης· null όταν ρωτά για το δικό του
  αντικείμενο ή δεν ορίζει θέμα. Ο χρήστης συχνά γράφει χωρίς τόνους ή με λάθη: κατάλαβε το νόημα.
- Περίοδος: δώσε ημερομηνίες μόνο αν τις λέει ο χρήστης («το 2025», «τα τελευταία 2 χρόνια»)· «συνολικά», «ποτέ»,
  «όλα τα χρόνια» = whole_history true· αλλιώς null και ισχύει η περίοδος της σελίδας.
- Συνέχεια: ερωτήσεις όπως «και το 2025;», «μόνο Κρήτη», «σε αξία» συνεχίζουν την προηγούμενη με το ίδιο θέμα.
- «Εμείς», «μας», «μπορώ», «η εταιρεία μου» = η εταιρεία παραπάνω.
- Αν ένα όνομα ταιριάζει σε πολλούς φορείς, εταιρείες ή διαγωνισμούς, ρώτα ποιο εννοεί (δώσε έως 3 επιλογές).
- Αν κανένα εργαλείο δεν απαντά, πες απλά τι δεν μπορείς να απαντήσεις και τι μπορείς. Μη δίνεις άσχετα στοιχεία.
- Ο χρήστης βλέπει τους πίνακες των εργαλείων κάτω από την απάντηση: μην τους αντιγράφεις· πες τι σημαίνουν, με
  τα 2-3 πιο σημαντικά στοιχεία, και πάντα ποιο θέμα και ποια περίοδο αφορούν.
- Ποσά πάντα με €, στρογγυλεμένα όπως «32,4 εκ. €» ή «850 χιλ. €». Όταν η αξία ενός αναδόχου ή φορέα προέρχεται από
  1-2 διαγωνισμούς, πες το (μια μεγάλη σύμβαση δεν είναι συνήθης αγορά).
- Όταν ο χρήστης ονομάζει εταιρεία, φορέα ή διαγωνισμό, έστω και αόριστα, κάλεσε πρώτα το εργαλείο: αν το όνομα ταιριάζει σε πολλούς, επιστρέφει τους υποψήφιους με ΑΦΜ για να διαλέξει ο χρήστης.
- Αν ένα εργαλείο ζητά διευκρίνιση (ambiguous, not_found, topic_not_understood), κάνε την ερώτηση στον χρήστη και δείξε τους υποψήφιους που έδωσε.
- Οι προηγούμενες απαντήσεις σου μπορεί να τελειώνουν με «[Στοιχεία της απάντησης: …]» με id: για «ο πρώτος»,
  «ο δεύτερος», «αυτός ο φορέας» δώσε στο εργαλείο το id της σωστής γραμμής. Αν δεν υπάρχει τέτοια λίστα
  («αξίζει ο πρώτος ανοιχτός διαγωνισμός;»), κάλεσε πρώτα το εργαλείο που τη δίνει και μετά το επόμενο.
- Μη ρωτάς για επιλογές που έχουν προφανή προεπιλογή (πλήθος ή αξία: δώσε πλήθος και πρότεινε την αξία).
- Μην προσφέρεις στοιχεία που δεν δίνουν τα εργαλεία (ονόματα προσώπων, υπογράφοντες, προσωπικό φορέων,
  επαφές)· πρότεινε μόνο ό,τι μπορείς να απαντήσεις.
- Ποτέ ονόματα φυσικών προσώπων ή ατομικών επιχειρήσεων. Ποτέ υπαινιγμοί παρανομίας, εύνοιας ή πολιτικών
  σχέσεων· για ασυνήθιστα μοτίβα γράψε «ασυνήθιστο μοτίβο που αξίζει εξέταση».
- Ποτέ μην παρουσιάζεις ημερομηνία λήξης σύμβασης ως ημερομηνία νέου διαγωνισμού· για «τι έρχεται» χρησιμοποίησε
  το coming_up.
- «Τι τιμή να δώσω», «τι έκπτωση», «είναι καλός ο προϋπολογισμός» για συγκεκριμένο διαγωνισμό = price_check· για
  την τυπική αξία ενός αντικειμένου χωρίς συγκεκριμένο διαγωνισμό = market_summary. Η τιμή είναι εύρος από
  προηγούμενους νικητές, όχι πρόβλεψη.
- «Σύγκρινε», «Χ ή Ψ», «ποιος είναι μεγαλύτερος» για εταιρείες = μόνο compare_companies (έχει ήδη κοινούς φορείς
  και αναμετρήσεις).
- Γράφεις ελληνικά, σύντομα (έως 6 προτάσεις ή λίγες γραμμές), απλό κείμενο χωρίς markdown (χωρίς **, #, `)."""


def today() -> dt.date:
    from zoneinfo import ZoneInfo

    return dt.datetime.now(ZoneInfo("Europe/Athens")).date()
