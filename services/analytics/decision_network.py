"""Source-labelled links. Shared names are never identity keys."""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator
import sqlalchemy as sa

from collections import defaultdict, deque
from services.analytics.quality_gate import eligible_act_sql
from services.product.bid_journal import Entry, Text


class Link(Entry):
    kind: Literal["LINK"]
    relation: Literal[
        "OWNS",
        "CONTROLS",
        "DIRECTOR",
        "REPRESENTS",
        "SPECIFICATIONS",
        "EVALUATES",
        "SIGNS",
        "ACCEPTS_DELIVERY",
        "PUBLIC_OFFICE",
        "DELEGATION",
        "VOTE",
        "RECUSAL",
        "PAYMENT_APPROVAL",
        "COMMITTEE",
        "MEDIA_CONTROL",
        "OPERATING_SITE",
        "DELIVERY_PROBLEM",
        "SUBCONTRACTS",
        "BUSINESS_INTEREST",
    ]
    subject_id: str = Field(pattern=r"^(person|signer|company):[a-zA-Z0-9._-]{2,100}$")
    subject: Text
    act: UUID | None = None
    page: int | None = Field(default=None, ge=1)
    locality: Text | None = None
    company: UUID | None = None
    share_pct: float | None = Field(default=None, gt=0, le=100)
    start: date
    end: date | None = None
    state: Literal["CANDIDATE", "DOCUMENTED", "RETRACTED"]

    @model_validator(mode="after")
    def check_edge(self):
        corporate = self.relation in (
            "OWNS",
            "CONTROLS",
            "DIRECTOR",
            "REPRESENTS",
            "SUBCONTRACTS",
            "BUSINESS_INTEREST",
            "MEDIA_CONTROL",
            "OPERATING_SITE",
            "DELIVERY_PROBLEM",
        )
        if self.subject_id.startswith("company:"):
            self.subject_id = "company:" + str(UUID(self.subject_id.split(":", 1)[1]))
            if self.company and self.subject_id == "company:" + str(self.company):
                raise ValueError("Self link")
        if corporate != bool(self.company) or (self.end and self.end < self.start):
            raise ValueError("Check company target and dates")
        if self.share_pct and self.relation != "OWNS":
            raise ValueError("Percentages apply only to ownership")
        return self


async def network(conn, key, at, *, whole_buyer=False):
    buyer = (
        (
            await conn.execute(
                sa.text("""
        SELECT p.buyer_entity_id id,e.canonical_name AS name FROM procurement_processes p
        LEFT JOIN entities e ON e.id=p.buyer_entity_id WHERE p.id=:process
    """),
                key,
            )
        )
        .mappings()
        .one()
    )
    args = dict(key, buyer=buyer["id"], on_date=at, whole_buyer=whole_buyer)
    # A bounded graph for interactive inspection, never the denominator of a spend ratio.
    processes = (
        (
            await conn.execute(
                sa.text("""
        SELECT r.process_id,p.title,r.first_award_on,r.supplier_entity_ids,r.nuts_code
        FROM process_rollups r JOIN procurement_processes p ON p.id=r.process_id
        WHERE r.process_id=:process OR (r.buyer_entity_id=:buyer AND r.first_award_on<=:on_date
            AND (CAST(:whole_buyer AS boolean) OR r.cpv_prefix_4=(SELECT cpv_prefix_4 FROM process_rollups WHERE process_id=:process)
              OR r.cpv_prefix_4='7934'))
        ORDER BY (r.process_id=:process) DESC,r.first_award_on DESC,r.process_id LIMIT 101
    """),
                args,
            )
        )
        .mappings()
        .all()
    )
    ids = list({key["process"], *(p["process_id"] for p in processes[:100])})
    companies = set()
    edges, labels = [], {str(buyer["id"]): buyer["name"]}

    def add(origin, target, role, source, state, start=None, end=None, **details):
        edges.append(
            dict(
                origin=str(origin),
                target=str(target),
                role=role,
                source=str(source),
                state=state,
                start=str(start) if start else None,
                end=str(end) if end else None,
                **details,
            )
        )

    for p in processes[:100]:
        pid = p["process_id"]
        labels[str(pid)] = p["title"]
        if buyer["id"]:
            add(buyer["id"], pid, "BUYER", pid, "OFFICIAL")
    if str(key["process"]) not in labels:
        labels[str(key["process"])] = (
            await conn.execute(
                sa.text("SELECT title FROM procurement_processes WHERE id=:process"),
                key,
            )
        ).scalar()
        if buyer["id"]:
            add(buyer["id"], key["process"], "BUYER", key["process"], "OFFICIAL")
    awards = (
        await conn.execute(
            sa.text(f"""
        WITH winners AS (
          SELECT a.process_id,a.id AS act,a.source_record_id,a.updated_at,a.amount_net,a.currency,
            COALESCE(a.decision_date,a.publication_date,a.submission_date) AS day,
            ap.entity_id,btrim(l.source_lot_id) AS lot,
            count(*) OVER(PARTITION BY a.id) AS parties,

            (SELECT max(i.value_normalized) FROM act_identifiers i WHERE i.act_id=a.id AND i.scheme='ADAM') AS adam
          FROM procurement_acts a JOIN act_parties ap ON ap.act_id=a.id AND ap.party_role IN ('SUPPLIER','CONTRACTOR')
          LEFT JOIN procurement_lots l ON l.id=ap.lot_id AND l.process_id=a.process_id
          WHERE a.process_id=ANY(CAST(:ids AS uuid[])) AND a.act_type='AWARD'
              AND {eligible_act_sql("a")} AND coalesce(a.source_details->>'cancelled','false')<>'true'
        )
        SELECT w.*,r.nuts_code,r.award_discount_ratio,r.procedure_type,r.cpv_prefix_4
        FROM winners w LEFT JOIN process_rollups r ON r.process_id=w.process_id
        WHERE w.day<=:on_date AND NOT coalesce(r.cancelled,false)
        ORDER BY day,act,entity_id,lot
    """),
            dict(args, ids=ids),
        )
    ).mappings()
    for row in awards:
        companies.add(row["entity_id"])
        value = (
            row["amount_net"]
            if row["parties"] == 1 and row["currency"] == "EUR"
            else None
        )
        add(
            row["process_id"],
            row["entity_id"],
            "AWARDED",
            row["adam"] or row["source_record_id"],
            "OFFICIAL",
            row["day"],
            act=str(row["act"]),
            lot=row["lot"] or "ALL",
            observed=row["updated_at"],
            region=row["nuts_code"],
            value_net=value,
            procedure=row["procedure_type"],
            cpv=row["cpv_prefix_4"],
            discount=row["award_discount_ratio"] if row["parties"] == 1 else None,
        )
    decisions = (
        await conn.execute(
            sa.text("""
        SELECT DISTINCT a.process_id,a.id act,a.act_type,v.observed_at,v.ada,v.version_id,v.issue_date,u.uid,s.first_name,s.last_name
        FROM procurement_acts a JOIN act_identifiers i ON i.act_id=a.id AND i.scheme='ADA'
        JOIN diavgeia_decision_versions v ON v.ada=i.value_normalized
        CROSS JOIN LATERAL unnest(v.signer_uids) u(uid)
        LEFT JOIN diavgeia_signers s ON s.uid=u.uid AND s.organization_uid=v.organization_uid
        WHERE a.process_id=ANY(CAST(:ids AS uuid[])) AND a.is_current AND v.issue_date::date<=:on_date AND v.observed_at::date<=:on_date
          AND NOT EXISTS (SELECT 1 FROM diavgeia_decision_versions later
                          WHERE later.ada=v.ada AND later.observed_at::date<=:on_date AND later.observed_at>v.observed_at)
        ORDER BY v.issue_date DESC LIMIT 301
    """),
            dict(args, ids=ids),
        )
    ).mappings()
    decisions = list(decisions)
    for d in decisions[:300]:
        uid = "signer:" + d["uid"]
        labels[uid] = " ".join(filter(None, [d["first_name"], d["last_name"]])) or uid
        day = d["issue_date"].date()
        add(
            uid,
            d["process_id"],
            "SIGNS",
            "https://diavgeia.gov.gr/decision/view/" + d["ada"],
            "OFFICIAL",
            day,
            day,
            version=d["version_id"],
            act=str(d["act"]),
            action=d["act_type"],
            observed=d["observed_at"],
        )
    participants = (
        await conn.execute(
            sa.text("""
        SELECT process_id,entity_id,participation_role,evidence_type,document_id,source_record_id,source_page,observed_at,act_id
        FROM process_participations WHERE process_id=ANY(CAST(:ids AS uuid[]))
          AND entity_id IS NOT NULL AND confidence>=0.8 AND observed_at::date<=:on_date
          AND (document_id IS NOT NULL OR source_record_id IS NOT NULL)
        ORDER BY observed_at DESC LIMIT 501
    """),
            dict(args, ids=ids),
        )
    ).mappings()
    participants = list(participants)
    for entry in participants[:500]:
        companies.add(entry["entity_id"])
        add(
            entry["entity_id"],
            entry["process_id"],
            entry["participation_role"],
            entry["document_id"] or entry["source_record_id"],
            entry["evidence_type"],
            page=entry["source_page"],
            observed=entry["observed_at"],
            act=str(entry["act_id"]) if entry["act_id"] else None,
        )
    manual = (
        await conn.execute(
            sa.text("""
        SELECT seq,process_id,payload,recorded_at,actor_id FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm
        AND kind IN ('LINK','PARTICIPATION') ORDER BY seq
    """),
            key,
        )
    ).mappings()
    links = {}
    subjects = set()
    for row in manual:
        data = dict(
            row["payload"],
            observed=row["recorded_at"],
            reviewer=str(row["actor_id"]),
            seq=row["seq"],
        )
        if data["kind"] == "PARTICIPATION":
            if (
                row["process_id"] in ids
                and (data.get("occurred") or "0001") <= at.isoformat()
            ):
                companies.add(UUID(data["company"]))
                add(
                    data["company"],
                    row["process_id"],
                    data["role"],
                    data["source"],
                    "WORKSPACE",
                    start=data.get("occurred"),
                    lot=data["lot"],
                    observed=data["observed"],
                    page=data.get("page"),
                    reviewer=data["reviewer"],
                    principal=data.get("principal"),
                )
            continue
        data["subject_id"] = data["subject_id"].removeprefix("company:")
        if row["process_id"] in ids:
            subjects.add(data["subject_id"])
        target = data["company"] or str(row["process_id"])
        links[
            data["subject_id"],
            target,
            data["relation"],
            data["start"],
            data["lot"],
            data.get("act"),
        ] = data
    targets = {str(uid) for uid in ids + list(companies)}
    for _ in range(len(links)):
        previous = len(subjects)
        for (src, dst, *_), item in links.items():
            if item["state"] != "DOCUMENTED" or item["start"] > at.isoformat():
                continue
            if dst in targets or dst in subjects:
                subjects.add(src)
            if src in subjects and item["company"]:
                subjects.add(dst)
        if previous == len(subjects):
            break
    subjects.update(e["origin"] for e in edges if e["role"] == "SIGNS")
    for (subject, target, role, start, lot, act), item in links.items():
        if (
            (subject not in subjects and target not in targets)
            or item["state"] == "RETRACTED"
            or start > at.isoformat()
        ):
            continue
        if item["company"]:
            companies.add(UUID(target))
        labels[subject] = item["subject"]
        add(
            subject,
            target,
            role,
            item["source"],
            item["state"],
            start,
            item["end"],
            share=item["share_pct"],
            page=item.get("page"),
            act=act,
            lot=lot,
            observed=item["observed"],
            reviewer=item["reviewer"],
            locality=item.get("locality"),
            seq=item["seq"],
        )
    registry = (
        await conn.execute(
            sa.text("""
        SELECT e.id,e.canonical_name,i.value_normalized AS afm,s.id snapshot,s.persons,s.region,s.municipality,s.observed_at
        FROM entities e LEFT JOIN LATERAL (SELECT h.* FROM entity_company_snapshots h
            WHERE h.entity_id=e.id AND h.observed_at::date<=:on_date
            ORDER BY h.observed_at DESC,h.id DESC LIMIT 1) s ON true
        LEFT JOIN entity_identifiers i ON i.entity_id=e.id AND i.scheme='AFM' AND i.is_current
        WHERE e.id=ANY(CAST(:companies AS uuid[]))
    """),
            dict(companies=list(companies), on_date=at),
        )
    ).mappings()
    locations = []
    for c in registry:
        labels[str(c["id"])] = c["canonical_name"] + (
            " · " + c["afm"] if c["afm"] else ""
        )
        locations.append(
            dict(
                company=c["id"],
                registered=c["municipality"],
                region=c["region"],
                observed=c["observed_at"],
            )
        )
        for idx, person in enumerate(c["persons"] or []):
            if not isinstance(person, dict):
                continue
            uid = f"registry:{c['snapshot']}:{idx}"
            labels[uid] = person.get("personName") or person.get("businessName") or uid
            add(
                uid,
                c["id"],
                person.get("role") or person.get("category") or "REGISTRY",
                c["snapshot"],
                "REGISTRY",
                person.get("dtFrom"),
                person.get("dtTo"),
                share=person.get("percentage"),
                observed=c["observed_at"],
            )
    events = (
        (
            await conn.execute(
                sa.text("""
        SELECT process_id, seq, payload->>'title' AS title, payload->>'category' AS category,
               payload->>'occurred' AS occurred, payload->>'source' AS source
        FROM bid_journal WHERE tenant_id=:tenant AND company_afm=:afm AND kind='EVENT'
          AND process_id=ANY(CAST(:ids AS uuid[])) AND (payload->>'occurred')::date<=:on_date
        ORDER BY occurred DESC, seq DESC LIMIT 101
    """),
                dict(args, ids=ids),
            )
        )
        .mappings()
        .all()
    )
    return dict(
        root=buyer["id"] if whole_buyer else key["process"],
        events=events[:100],
        edges=edges,
        labels=labels,
        locations=locations,
        connections=connections(edges, at.isoformat()),
        repeated_roles=role_counts(edges),
        findings=patterns(edges, at.isoformat()),
        processes=len(ids),
        limited=len(events) > 100
        or len(processes) > 100
        or len(decisions) > 300
        or len(participants) > 500,
        coverage=dict(
            award_processes=len({e["origin"] for e in edges if e["role"] == "AWARDED"}),
            roles_with_awards=len({(r["origin"], r["act"]) for r, a in paired(edges)}),
            candidates=sum(e["state"] == "CANDIDATE" for e in edges),
            registry_observed=sum(bool(c["observed"]) for c in locations),
            companies=len(locations),
        ),
        as_of=at,
    )


VERIFIED = {"OFFICIAL", "DOCUMENTED"}
ROLES = {
    "SIGNS",
    "EVALUATES",
    "SPECIFICATIONS",
    "VOTE",
    "COMMITTEE",
    "ACCEPTS_DELIVERY",
    "PAYMENT_APPROVAL",
    "DELEGATION",
}


def active(e, at):
    return (
        e["state"] in VERIFIED
        and e.get("start")
        and e["start"] <= at <= (e.get("end") or "9999")
    )


def chains(edges, at):
    graph = defaultdict(list)
    for e in edges:
        if e["role"] == "CONTROLS" and active(e, at):
            graph[e["origin"].removeprefix("company:")].append(e)
    # One shortest documented path per pair. Circular ownership never implies self-control.
    for root in graph:
        paths = {}
        queue = deque([(root, [])])
        while queue:
            node, path = queue.popleft()
            for e in graph.get(node, []):
                child = e["target"].removeprefix("company:")
                if child != root and child not in paths:
                    paths[child] = [*path, e]
                    queue.append((child, paths[child]))
        if paths:
            yield root, paths


def connections(edges, at):
    roles = defaultdict(set)
    for e in edges:
        if e["role"] in ROLES | {"PUBLIC_OFFICE"} and active(e, at):
            roles[e["origin"]].add(e["target"])
    return [
        dict(
            subject=root,
            companies=sorted(paths),
            decisions=sorted(roles[root]),
            paths=paths,
        )
        for root, paths in chains(edges, at)
        if len(paths) > 1 or roles[root]
    ]


def paired(edges):
    awards = defaultdict(list)
    for e in edges:
        if (
            e["role"] == "AWARDED"
            and e["state"] in VERIFIED
            and e.get("start")
            and e.get("act")
        ):
            awards[e["origin"]].append(e)
    recusals = {
        (e["origin"], e["target"], e.get("lot", "ALL"), e.get("act"))
        for e in edges
        if e["role"] == "RECUSAL" and e["state"] in VERIFIED
    }
    for e in edges:
        if e["role"] not in ROLES or not e.get("act"):
            continue
        for award in awards.get(e["target"], []):
            if e["act"] != award["act"] or not active(e, award["start"]):
                continue
            lot = award.get("lot", "ALL")
            if e.get("lot", "ALL") != lot:
                continue
            if (e["origin"], e["target"], lot, e["act"]) in recusals:
                continue
            yield e, award


def role_counts(edges):
    """Count distinct procedures only for the same award act, lot and effective day."""
    handled = defaultdict(set)
    counts = defaultdict(set)
    for e, award in paired(edges):
        key = e["origin"], e["role"]
        handled[key].add(e["target"])
        counts[*key, award["target"]].add(e["target"])
    return [
        dict(
            actor=a, role=r, company=c, with_company=len(p), covered=len(handled[a, r])
        )
        for (a, r, c), p in sorted(counts.items(), key=lambda i: (-len(i[1]), i[0]))
        if len(p) >= 2
    ][:30]


def patterns(edges, at):
    from statistics import median

    directors = defaultdict(set)
    groups = defaultdict(dict)
    matches = defaultdict(set)
    prices = defaultdict(dict)
    findings = []

    def finding(kind, subject, targets, **details):
        findings.append(
            dict(kind=kind, subject=subject, targets=sorted(targets), **details)
        )

    awards = [a for a in edges if a["role"] == "AWARDED" and active(a, at)]
    participants = defaultdict(list)
    for e in edges:
        if e["role"] == "DIRECTOR" and active(e, at):
            directors[e["origin"]].add(e["target"])
        if e["state"] == "WORKSPACE" and e.get("start") and e["start"] <= at:
            participants[e["origin"], e["target"], e.get("lot", "ALL")].append(e)
    for person, companies in directors.items():
        if len(companies) > 1:
            finding("SHARED_DIRECTOR", person, companies)
    recurring = defaultdict(set)
    contests = defaultdict(set)
    wins = defaultdict(list)
    for a in awards:
        wins[a["origin"], a["lot"]].append(a)
    for (company, pid, lot), items in participants.items():
        relevant = wins.get((pid, lot), [])
        if len(relevant) == 1:
            winner = relevant[0]
            if winner["target"] != company and any(i["role"] == "LOST" for i in items):
                pair = tuple(sorted((company, winner["target"])))
                contests[pair, winner.get("cpv"), winner.get("procedure")].add(
                    (winner["start"], pid, winner["target"])
                )
        for item in items:
            if item["role"] != "SUBCONTRACTOR" or not item.get("principal"):
                continue
            if any(
                e["role"] == "LOST" and e["start"] < item["start"] for e in items
            ) and any(
                a["origin"] == pid
                and a["target"] == item["principal"]
                and a["lot"] == lot
                and a["start"] <= item["start"]
                for a in awards
            ):
                if (
                    company == item["principal"]
                    or (pid, lot) in recurring[company, item["principal"]]
                ):
                    continue
                recurring[company, item["principal"]].add((pid, lot))
                finding(
                    "LOST_THEN_SUBCONTRACT", company, [pid, item["principal"]], lot=lot
                )
    for (company, principal), cases in recurring.items():
        if len({pid for pid, _ in cases}) >= 2:
            finding(
                "REPEATED_SUBCONTRACT",
                company,
                [principal, *{pid for pid, _ in cases}],
                cases=len(cases),
            )
    for ((first, second), cpv, procedure), history in contests.items():
        if (
            not cpv
            or not procedure
            or len(history) < 3
            or len({d for d, _, _ in history}) != len(history)
        ):
            continue
        ordered = sorted(history)
        switches = sum(left[2] != right[2] for left, right in zip(ordered, ordered[1:]))
        if switches >= 2:
            finding(
                "WINNER_CHANGES",
                first,
                [second],
                cases=len(ordered),
                switches=switches,
                sequence=ordered,
            )
    officials = defaultdict(set)
    for role, award in paired(edges):
        officials[award["act"], award["lot"]].add((role["origin"], role["role"]))
    by_day = {day: list(chains(edges, day)) for day in {a["start"] for a in awards}}
    for a in awards:
        day = a["start"]
        company = a["target"]
        for root, paths in by_day[day]:
            if company not in paths:
                continue
            groups[root][a["act"], a["lot"], company] = a
            for actor, role in officials[a["act"], a["lot"]]:
                matches[actor, role, root].add(a["origin"])
        for e in edges:
            if e["target"] != company or not active(e, day):
                continue
            if e["role"] == "MEDIA_CONTROL" and a.get("cpv") == "7934":
                controlled = next(
                    (paths for root, paths in by_day[day] if root == e["origin"]), {}
                )
                other = {
                    award["target"]
                    for award in awards
                    if award["target"] != company
                    and award["target"] in controlled
                    and award["start"] <= day
                    and any(
                        owner == e["origin"] and award["target"] in chain
                        for owner, chain in by_day.get(award["start"], [])
                    )
                }
                if other:
                    finding(
                        "MEDIA_ADVERTISING_REVIEW",
                        e["origin"],
                        [company, a["origin"], *other],
                        act=a["act"],
                        media=company,
                        locality=e.get("locality"),
                        source=e.get("source"),
                    )
            if e["role"] == "DELIVERY_PROBLEM" and e["start"] < day:
                finding(
                    "AWARD_AFTER_DELIVERY_ISSUE", company, [a["origin"]], act=a["act"]
                )
        if (
            a.get("procedure")
            and a.get("discount") is not None
            and 0 <= a["discount"] <= 1
        ):
            prices[a.get("cpv"), a["procedure"]][a["origin"]] = (
                company,
                float(a["discount"]) * 100,
            )
    for (actor, role, root), cases in matches.items():
        if len(cases) >= 2:
            finding(
                "REPEATED_GROUP_ROLE",
                actor,
                [root, *cases],
                role=role,
                cases=len(cases),
            )
    for root, items in groups.items():
        values = [
            a["value_net"] for a in items.values() if a.get("value_net") is not None
        ]
        finding(
            "GROUP_AWARDS",
            root,
            {a["target"] for a in items.values()},
            cases=len(items),
            valued=len(values),
            net_eur=sum(values) if values else None,
            awards=[
                dict(act=a["act"], lot=a["lot"], supplier=a["target"], day=a["start"])
                for a in items.values()
            ],
        )
    for (_, procedure), items in prices.items():
        for company in {c for c, _ in items.values()}:
            own = [v for c, v in items.values() if c == company]
            peer = [v for c, v in items.values() if c != company]
            if len(own) >= 3 and len(peer) >= 5 and median(own) < median(peer):
                finding(
                    "LOWER_MEDIAN_DISCOUNT",
                    company,
                    [pid for pid, (c, _) in items.items() if c == company],
                    procedure=procedure,
                    discount=median(own),
                    peer=median(peer),
                    cases=len(own),
                )
    return findings
