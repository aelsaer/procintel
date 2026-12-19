"""Read-only review list: companies whose ΑΦΜ fails the check digit, each with
the company it most likely is. Nothing is merged; a person decides.

Usage: DATABASE_URL=postgresql://... python scripts/review_mistyped_afm.py OUT.csv
The CSV is UTF-8 with BOM so Excel shows Greek correctly."""
import asyncio
import csv
import os
import re
import sys
from collections import Counter, defaultdict

import asyncpg

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from services.competitors.bidder_lists import name_keys, similar_names  # noqa: E402
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm  # noqa: E402

DSN = os.environ.get("DATABASE_URL", "postgresql://procintel:procintel@127.0.0.1:5432/procintel")
OUT = sys.argv[1]

STATS = """
WITH sup AS (
  SELECT ap.entity_id,
         count(*) FILTER (WHERE a.act_type IN ('AWARD','CONTRACT')) AS awards,
         coalesce(sum(ap.amount) FILTER (WHERE a.act_type = 'CONTRACT'), 0) AS contract_value,
         count(*) FILTER (WHERE a.act_type = 'PAYMENT') AS payments,
         count(*) AS acts,
         min(a.submission_date) AS first_seen, max(a.submission_date) AS last_seen
  FROM act_parties ap JOIN procurement_acts a ON a.id = ap.act_id
  WHERE ap.party_role = 'SUPPLIER' AND ap.entity_id = ANY($1::uuid[])
  GROUP BY ap.entity_id)
SELECT * FROM sup
"""


async def main():
    c = await asyncpg.connect(DSN, server_settings={"default_transaction_read_only": "on", "statement_timeout": "900000"})
    rows = await c.fetch("""
        SELECT ei.entity_id, ei.value_raw, ei.value_normalized, ei.identifier_valid, e.canonical_name,
               e.entity_type, e.status
        FROM entity_identifiers ei JOIN entities e ON e.id = ei.entity_id
        WHERE ei.scheme = 'AFM' AND ei.is_current""")
    gemi = {r["entity_id"] for r in await c.fetch("SELECT DISTINCT entity_id FROM entity_identifiers WHERE scheme='GEMI'")}
    eu_vat = defaultdict(set)
    for r in await c.fetch("SELECT entity_id, value_normalized FROM entity_identifiers WHERE scheme='EU_VAT'"):
        eu_vat[re.sub(r"\D", "", r["value_normalized"])].add(r["entity_id"])

    valid_by_afm, invalid, has_valid = {}, [], set()
    for r in rows:
        if r["status"] != "ACTIVE":
            continue
        if r["identifier_valid"] and valid_greek_afm(r["value_normalized"]):
            valid_by_afm.setdefault(r["value_normalized"], r)
            has_valid.add(r["entity_id"])
        else:
            invalid.append(r)
    invalid = [r for r in invalid if r["entity_id"] not in has_valid]

    ids = list({r["entity_id"] for r in invalid} | {r["entity_id"] for r in valid_by_afm.values()})
    stats = {r["entity_id"]: r for r in await c.fetch(STATS, ids)}
    await c.close()

    # names of valid companies -> owners
    by_key = defaultdict(set)
    for afm, r in valid_by_afm.items():
        if r["entity_type"] == "COMPANY":
            for key in name_keys(r["canonical_name"]):
                by_key[key].add(afm)

    def acts(eid):
        s = stats.get(eid)
        return s["acts"] if s else 0

    def edits(v):
        out = []
        if len(v) == 9:
            for i in range(9):
                for d in "0123456789":
                    if d != v[i]:
                        out.append((v[:i] + d + v[i + 1:], "one digit different"))
            for i in range(8):
                if v[i] != v[i + 1]:
                    out.append((v[:i] + v[i + 1] + v[i] + v[i + 2:], "two digits swapped"))
        elif len(v) == 10:
            for i in range(10):
                out.append((v[:i] + v[i + 1:], "one digit extra"))
        elif len(v) == 8:
            for i in range(9):
                for d in "0123456789":
                    out.append((v[:i] + d + v[i:], "one digit missing"))
        seen, kept = set(), []
        for afm, how in out:
            if afm not in seen and valid_greek_afm(afm) and afm in valid_by_afm:
                seen.add(afm)
                kept.append((afm, how))
        return kept

    out_rows, kinds = [], Counter()
    for r in invalid:
        s = stats.get(r["entity_id"])
        if not s or r["entity_type"] != "COMPANY":
            continue  # only companies that won or were paid
        raw, v, name = r["value_raw"].strip(), r["value_normalized"], r["canonical_name"]
        prefix = re.match(r"^\s*([A-Za-z]{2})", raw)
        cands = []  # (afm, how)
        if prefix and prefix.group(1).upper() not in ("EL", "GR"):
            kind = "foreign VAT number recorded as Greek ΑΦΜ"
        elif re.search(r"\d{9}\D+\d{9}", raw) or (len(v) == 18 and valid_greek_afm(v[:9])):
            kind = "two ΑΦΜ in one field"
            cands = [(p, "first of the two") for p in (v[:9],) if p in valid_by_afm] + \
                    [(p, "second of the two") for p in (v[9:],) if p in valid_by_afm]
        elif len(v) in (8, 9, 10):
            kind = {8: "ΑΦΜ one digit short", 9: "ΑΦΜ fails check digit", 10: "ΑΦΜ one digit long"}[len(v)]
            cands = edits(v)
        else:
            kind = f"not an ΑΦΜ ({len(v)} digits)"
        name_afms = set()
        for key in name_keys(name):
            name_afms |= by_key.get(key, set())
        for afm in sorted(name_afms):
            if afm not in {a for a, _ in cands}:
                cands.append((afm, "same name"))

        def score(c):
            afm, how = c
            cr = valid_by_afm[afm]
            agree = how == "same name" or similar_names(name, cr["canonical_name"])
            return (agree, how != "same name", cr["entity_id"] in gemi, acts(cr["entity_id"]))
        cands.sort(key=score, reverse=True)
        agreeing = [c for c in cands if score(c)[0]]
        best = cands[0] if cands else None
        if kind.startswith("foreign") and best:
            verdict = "foreign company; a Greek company has the same name (its branch?): keep apart unless sure"
        elif best and score(best)[0] and score(best)[1]:
            verdict = "likely the same company" if len(agreeing) == 1 or len({valid_by_afm[a]['entity_id'] for a, _ in agreeing}) == 1 else "check: more than one possible company"
        elif best and score(best)[0]:
            verdict = "same name only: check" if len(name_afms) == 1 else "same name, several companies: check"
        elif best:
            verdict = "digits close, name different: check"
        elif kind.startswith("foreign"):
            verdict = "foreign company, no Greek ΑΦΜ expected"
        else:
            verdict = "no suggestion"
        kinds[verdict] += 1
        cr = valid_by_afm[best[0]] if best else None
        cs = stats.get(cr["entity_id"]) if cr else None
        out_rows.append({
            "suggestion": verdict,
            "problem": kind,
            "company_as_recorded": name,
            "afm_as_recorded": raw,
            "awards_and_contracts": s["awards"],
            "contract_value_eur": f"{s['contract_value']:.2f}",
            "payments": s["payments"],
            "first_seen": s["first_seen"], "last_seen": s["last_seen"],
            "suggested_company": cr["canonical_name"] if cr else "",
            "suggested_afm": best[0] if best else "",
            "how_found": best[1] if best else "",
            "suggested_has_gemi": ("yes" if cr["entity_id"] in gemi else "no") if cr else "",
            "suggested_awards_and_contracts": cs["awards"] if cs else (0 if cr else ""),
            "other_possible": "; ".join(f"{a} {valid_by_afm[a]['canonical_name']} ({h})" for a, h in cands[1:4]),
            "your_decision (merge / keep / ?)": "",
            "entity_id": str(r["entity_id"]),
            "suggested_entity_id": str(cr["entity_id"]) if cr else "",
        })
    order = ["likely the same company", "check: more than one possible company", "same name only: check",
             "same name, several companies: check", "digits close, name different: check",
             "foreign company; a Greek company has the same name (its branch?): keep apart unless sure",
             "foreign company, no Greek ΑΦΜ expected", "no suggestion"]
    out_rows.sort(key=lambda x: (order.index(x["suggestion"]), -int(x["awards_and_contracts"]), -float(x["contract_value_eur"])))
    with open(OUT, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(out_rows[0]))
        w.writeheader()
        w.writerows(out_rows)
    print("invalid AFM entities (no valid AFM on same entity):", len(invalid))
    print("companies with supplier acts:", len(out_rows))
    for k in order:
        sub = [x for x in out_rows if x["suggestion"] == k]
        print(f"{k}: {len(sub)} rows, {sum(int(x['awards_and_contracts']) for x in sub)} awards/contracts, "
              f"€{sum(float(x['contract_value_eur']) for x in sub):,.0f}")
    print(Counter(x["problem"] for x in out_rows).most_common())


asyncio.run(main())
