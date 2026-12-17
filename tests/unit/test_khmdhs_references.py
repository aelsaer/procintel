"""References between ΚΗΜΔΗΣ records and the groups they form."""

from __future__ import annotations

import uuid

from services.ingestion.connectors.khmdhs.normalize import extract_references
from services.ingestion.connectors.khmdhs.references import LINKS, plan_groups


def test_each_resource_names_its_relatives():
    award = {
        "referenceNumber": "26AWRD020185324", "noticeRefNo": "26PROC020107071", "contractRefNo": ["26SYMV020200001", None],
        "approvedRequestsList": [{"code": "26REQ019999999"}, {"code": ""}], "paymentRefNo": [],
        "amendedAuctionADAM": "26AWRD020185324",                       # itself: not a reference
        "title": "Σε συνέχεια της 25AWRD010000000", "cancellationADA": "26REQ000000001",  # free text and other uses
    }
    assert extract_references(award, resource="auction") == [
        ("referenceNumber", "26AWRD020185324"), ("approvedRequestsList.code", "26REQ019999999"),
        ("noticeRefNo", "26PROC020107071"), ("contractRefNo", "26SYMV020200001"),
    ]
    contract = {"referenceNumber": "26symv020200001", "auctionRefNo": " 26AWRD020185324* ",
                "objectDetailsList": [{"requestRefNo": "26AWRD020185324"}, {"requestRefNo": "πρωτ. 123"}]}
    assert extract_references(contract, resource="contract") == [
        ("referenceNumber", "26SYMV020200001"), ("objectDetailsList.requestRefNo", "26AWRD020185324"),
        ("auctionRefNo", "26AWRD020185324"),
    ]
    assert extract_references({"referenceNumber": "26PAY1"}, resource="payment") == [("referenceNumber", "26PAY1")]


def test_every_link_rule_names_a_field_that_is_read():
    from services.ingestion.connectors.khmdhs.normalize import REFERENCE_FIELDS

    resource = {"REQUEST": "request", "NOTICE": "notice", "AWARD": "auction", "CONTRACT": "contract", "PAYMENT": "payment"}
    assert all(field in REFERENCE_FIELDS[resource[act]] for act, field in LINKS)


def test_groups_join_through_shared_numbers_and_existing_processes():
    notice, lot_1, lot_2, direct, late, p1, p2, p3 = (uuid.uuid4() for _ in range(8))
    plan = plan_groups([
        # two lots name a notice that is not loaded: still one procurement
        ("PROC1", lot_1, None), ("AWRD1", lot_1, None), ("PROC1", lot_2, None), ("AWRD2", lot_2, None),
        ("AWRD3", direct, None),                                        # a direct award stands alone
        ("PROC2", notice, p1), ("PROC2", late, None), ("SYMV1", late, None),  # joins its notice's process
        ("REQ1", uuid.uuid4(), p2), ("REQ1", uuid.uuid4(), p3),          # two processes that are one
    ])
    found = {(frozenset(acts), frozenset(processes)) for acts, processes in plan}
    assert found == {
        (frozenset({lot_1, lot_2}), frozenset()), (frozenset({direct}), frozenset()),
        (frozenset({late}), frozenset({p1})), (frozenset(), frozenset({p2, p3})),
    }
