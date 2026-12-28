"""Seed a migrated, disposable local ProcIntel test database for ux-review.spec.ts."""

import asyncio
import asyncpg
import uuid
import os
from urllib.parse import urlparse
from datetime import datetime, timezone, timedelta


async def seed():
    url = os.environ["DATABASE_URL"]
    db = urlparse(url)
    if db.hostname not in ("localhost", "127.0.0.1") or db.path != "/procintel_ux_test":
        raise ValueError("Use the disposable local procintel_ux_test database")
    c = await asyncpg.connect(url)
    t = uuid.UUID("4983e094-6ced-40fe-adf8-839d3c9c04b8")
    b = uuid.UUID("00000000-0000-0000-0000-000000000209")
    when = datetime.now(timezone.utc)
    async with c.transaction():
        await c.execute(
            "INSERT INTO tenants(id,name,plan) VALUES($1,'Δοκιμή ευχρηστίας','PROFESSIONAL')",
            t,
        )
        await c.execute(
            "INSERT INTO business_profiles(id,tenant_id,company_afm,company_name,description,cpv_prefixes,classification_version) VALUES(gen_random_uuid(),$1,'123456789','Δοκιμαστική Τεχνολογία ΑΕ','Synthetic company',ARRAY['3021'],1)",
            t,
        )
        await c.execute(
            "INSERT INTO entities(id,entity_type,canonical_name,normalized_name) VALUES($1,'PUBLIC_BODY','Δήμος Δοκιμής','δημοσ δοκιμησ')",
            b,
        )
        company = uuid.UUID("00000000-0000-0000-0000-000000000210")
        await c.execute(
            "INSERT INTO entities(id,entity_type,canonical_name,normalized_name) VALUES($1,'COMPANY','Δοκιμή Δικτύου ΑΕ','δοκιμη δικτυου')",
            company,
        )
        await c.execute(
            "INSERT INTO entity_identifiers(id,entity_id,scheme,value_normalized,value_raw,is_current) VALUES(gen_random_uuid(),$1,'AFM','111223344','111223344',true)",
            company,
        )
        for n, title in enumerate(
            [
                "Προμήθεια εξοπλισμού πληροφορικής και εγκατάσταση σε σχολικές μονάδες του δήμου",
                "Αναβάθμιση σταθμών εργασίας και οθονών",
                "Προμήθεια εξυπηρετητών και παρελκομένων",
                "Υπηρεσίες συντήρησης δικτύων",
                "Προμήθεια φορητών υπολογιστών για τα δημοτικά σχολεία",
                "Εξοπλισμός αιθουσών συνεδριάσεων",
                "Υποστήριξη του πληροφοριακού συστήματος",
            ]
        ):
            p = uuid.UUID("00000000-0000-0000-0000-00000000030" + str(n + 1))
            s, a = uuid.uuid4(), uuid.uuid4()
            await c.execute(
                "INSERT INTO source_records (id,source_system,resource_type,source_native_id,content_sha256,payload_uri,fetched_at,license_code,attribution_text,parse_status) VALUES ($1,'KHMDHS','notice',$2,$3,'test://notice',now(),'TEST','Fixture','PARSED')",
                s,
                str(s),
                s.hex * 2,
            )
            await c.execute(
                "INSERT INTO procurement_processes(id,public_id,title,buyer_entity_id) VALUES($1,$2,$3,$4)",
                p,
                str(p),
                title,
                b,
            )
            await c.execute(
                "INSERT INTO procurement_acts (id,process_id,title,act_type,publication_date,submission_deadline,amount_net,amount_gross,procedure_type,source_record_id) VALUES($1,$2,$3,$4,current_date,$5,$6,$7,'OPEN',$8)",
                a,
                p,
                title,
                "REQUEST" if n == 3 else "NOTICE",
                when + timedelta(days=n + 8) if n != 3 else None,
                None if n in (1, 2) else 100000 + n * 1250,
                None if n == 1 else 124000 + n * 1550,
                s,
            )
            await c.execute(
                "INSERT INTO act_cpv_codes(act_id,cpv_code,is_primary) VALUES($1,'30213000',true)",
                a,
            )
            if n == 0:
                for label in ("1", "2"):
                    lot = await c.fetchval(
                        "INSERT INTO procurement_lots(process_id,act_id,source_lot_id,title,estimated_value) VALUES($1,$2,$3,$4,50000) RETURNING id",
                        p,
                        a,
                        label,
                        "Εξοπλισμός " + label,
                    )
                    await c.execute(
                        "INSERT INTO procurement_line_items(id,act_id,lot_id,source_record_id,source_line_id,description,specification_key,cpv_code,quantity,unit,unit_price,evidence) VALUES(gen_random_uuid(),$1,$2,$3,$4,'Οθόνες υπολογιστή','LCD','30213000',480,'τεμ.',100,'{}')",
                        a,
                        lot,
                        s,
                        label,
                    )
            await c.execute(
                "INSERT INTO opportunity_scores(id,tenant_id,process_id,profile_version,total_score,cpv_company_fit_score,buyer_affinity_score,timing_score,competitive_attractiveness_score,contract_value_fit_score,data_confidence_score,evidence) VALUES(gen_random_uuid(),$1,$2,1,$3,1,1,1,1,1,1,'[]')",
                t,
                p,
                98 - n,
            )
            v = [
                "CONSIDER",
                None,
                "GO",
                "WATCH",
                "GO_WITH_PARTNER",
                "CHECK_INVITATION",
                "SKIP",
            ][n]
            if v:
                await c.execute(
                    "INSERT INTO tender_verdicts(tenant_id,process_id,verdict,headline,decided_by,certainty) VALUES($1,$2,$3,$4,'FIXTURE','LOW')",
                    t,
                    p,
                    v,
                    [
                        "Επιλέξτε τμήμα της τελευταίας διακήρυξης.",
                        "",
                        "Συγκρίνετε τις προηγούμενες αναθέσεις.",
                        "Αναμένεται δημοσίευση.",
                        "Ελέγξτε τις προϋποθέσεις συμμετοχής.",
                        "Επιβεβαιώστε την πρόσκληση.",
                        "Δεν καλύπτεται υποχρεωτικός όρος.",
                    ][n],
                )
    await c.close()


if __name__ == "__main__":
    asyncio.run(seed())
