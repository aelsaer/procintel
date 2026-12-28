"""Source excerpts for review, bounded to current notice attachments."""

import re
import sqlalchemy as sa
from .proof import normalized


def score_hints(pages):
    found = []
    cue = re.compile(
        r"ΤΕΧΝΙΚ\w*\s+(?:ΠΡΟΣΦΟΡ\w*|ΑΞΙΟΛΟΓ\w*|ΒΑΘΜΟΛΟΓ\w*)|TECHNICAL (?:OFFER|SCORE|WEIGHT)"
    )
    price = re.compile(
        r"ΟΙΚΟΝΟΜΙΚ\w*\s+(?:ΠΡΟΣΦΟΡ\w*|ΒΑΘΜΟΛΟΓ\w*)|PRICE (?:OFFER|SCORE|WEIGHT)"
    )
    for page in pages:
        raw = " ".join(page["text"].split())
        text = normalized(raw)
        for start in cue.finditer(text):
            segment = text[start.start() : start.start() + 260]
            percentages = [
                float(s.replace(",", "."))
                for s in re.findall(r"(?<![\d.,])(\d{1,3}(?:[.,]\d+)?)\s*%", segment)
            ]
            p = price.search(segment)
            if (
                p
                and len(percentages) == 2
                and all(0 < x < 100 for x in percentages)
                and abs(sum(percentages) - 100) < 1e-6
                and segment[: p.start()].count("%") == 1
            ):
                found.append(
                    dict(
                        document=str(page["document_id"]),
                        page=page["page_number"],
                        technical_weight=percentages[0],
                        price_weight=percentages[1],
                        excerpt=raw[start.start() : start.start() + 260],
                    )
                )
                break
        if len(found) == 20:
            break
    return found


async def scoring_sources(conn, files):
    if not files:
        return []
    pages = (
        await conn.execute(
            sa.text("""
      SELECT document_id,page_number,left(text,30000) AS text FROM document_pages
      WHERE document_id=ANY(CAST(:ids AS uuid[])) AND position('%' IN text)>0
      ORDER BY document_id,page_number LIMIT 150
    """),
            dict(ids=[d["id"] for d in files]),
        )
    ).mappings()
    return score_hints(pages)
