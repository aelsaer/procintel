"""Score the same reviewed notice versions and lots for every participating tool."""

import argparse
import json
from pathlib import Path
from statistics import median
from typing import Self
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


class Observation(Record):
    seen: AwareDatetime
    alerted: AwareDatetime | None = None
    files: set[str]
    terms: set[str]
    links: set[str] | None = None
    excluded: bool | None = None
    review_minutes: float | None = Field(default=None, ge=0)


class Case(Record):
    adam: str = Field(min_length=1)
    version: str = Field(min_length=1)
    lot: str = Field(min_length=1)
    owner: str = Field(min_length=1)
    source: str = Field(min_length=1)
    route: str = Field(min_length=1)
    published: AwareDatetime
    files: set[str]
    terms: set[str]
    verified_links: set[str] = set()
    rejected_links: set[str] = set()
    eligible: bool | None = None
    products: dict[str, Observation | None]

    @model_validator(mode="after")
    def consistent(self) -> Self:
        if self.verified_links & self.rejected_links:
            raise ValueError("A link cannot be both verified and rejected")
        for record in self.products.values():
            if record and (
                record.seen < self.published
                or (record.alerted and record.alerted < record.seen)
            ):
                raise ValueError("Check sighting and alert chronology")
        return self


def evaluate(cases: list[Case]):
    if not cases:
        raise ValueError("An owner-reviewed cohort is required")
    keys = {(c.adam, c.version, c.lot) for c in cases}
    products = sorted(cases[0].products)
    if (
        len(keys) != len(cases)
        or not products
        or any(sorted(c.products) != products for c in cases)
    ):
        raise ValueError(
            "Use unique notice/version/lot keys and the same product roster. Use null for a missed notice."
        )

    def score(name, sample):
        seen = [(c, c.products[name]) for c in sample if c.products[name] is not None]
        latencies = [
            (o.alerted - c.published).total_seconds() / 60 for c, o in seen if o.alerted
        ]
        reviews = [o.review_minutes for c, o in seen if o.review_minutes is not None]
        compared = [(c, o) for c, o in seen if o.links is not None]
        return dict(
            cases=len(sample),
            found=len(seen),
            alerts=len(latencies),
            median_alert_minutes=median(latencies) if latencies else None,
            timed_reviews=len(reviews),
            median_review_minutes=median(reviews) if reviews else None,
            required_files=sum(len(c.files) for c in sample),
            found_files=sum(len(c.files & o.files) for c, o in seen),
            mandatory=sum(len(c.terms) for c in sample),
            found_mandatory=sum(len(c.terms & o.terms) for c, o in seen),
            assessed_eligible=sum(
                c.eligible is True and o.excluded is not None for c, o in seen
            ),
            false_exclusions=sum(
                c.eligible is True and o.excluded is True for c, o in seen
            ),
            assessed_networks=len(compared),
            verified_links=sum(len(c.verified_links) for c, o in compared),
            found_verified_links=sum(
                len(c.verified_links & o.links) for c, o in compared
            ),
            false_links=sum(len(c.rejected_links & o.links) for c, o in compared),
            unreviewed_links=sum(
                len(o.links - c.verified_links - c.rejected_links) for c, o in compared
            ),
        )

    return dict(
        unique_lots=len({(c.adam, c.lot) for c in cases}),
        versions=len(keys),
        products={
            name: dict(
                overall=score(name, cases),
                routes={
                    r: score(name, [c for c in cases if c.route == r])
                    for r in sorted({c.route for c in cases})
                },
            )
            for name in products
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", type=Path)
    raw = json.loads(parser.parse_args().cohort.read_text(encoding="utf-8-sig"))
    print(
        json.dumps(
            evaluate([Case.model_validate(item) for item in raw]),
            indent=2,
            ensure_ascii=False,
        )
    )
