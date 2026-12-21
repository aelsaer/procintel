"""Which mistyped-ΑΦΜ companies are merged without a person, and which stay apart."""

from __future__ import annotations

import uuid

from services.entity_resolution.mistyped_afm import (
    LIKELY,
    SAME_NAME_ONLY,
    SEVERAL,
    SAME_REGISTERED_NAME,
    TYPO,
    Registered,
    Registry,
    Suspect,
    merge_rule,
    one_keystroke_away,
    suggest,
)
from services.ingestion.connectors.khmdhs.afm import valid_greek_afm


def afm(first_eight: str) -> str:
    """A valid Greek ΑΦΜ from its first eight digits."""
    total = sum(int(digit) * 2 ** (8 - index) for index, digit in enumerate(first_eight))
    number = first_eight + str(total % 11 % 10)
    assert valid_greek_afm(number)
    return number


def broken(number: str, index: int = 3) -> str:
    """The same ΑΦΜ with one digit changed so that the check digit fails."""
    for digit in "0123456789":
        typo = number[:index] + digit + number[index + 1:]
        if typo != number and not valid_greek_afm(typo):
            return typo
    raise AssertionError("no failing variant")


def company(number: str, name: str, *, entity_type: str = "COMPANY") -> Registered:
    return Registered(entity_id=uuid.uuid4(), afm=number, name=name, entity_type=entity_type, has_gemi=True, acts=10)


def suspect(number: str, name: str) -> Suspect:
    return Suspect(entity_id=uuid.uuid4(), afm_raw=number, afm=number, name=name, entity_type="COMPANY", awards=3, acts=3)


KALTEK = company(afm("99930711"), "ΚΑΛΤΕΚ ΜΟΝ. Α.Ε.")
CHATZIS = company(afm("14264127"), "ΧΑΤΖΗΣ ΑΓΓΕΛΟΣ")
OTHER = company(afm("80049765"), "ΤΕΛΕΙΩΣ ΑΛΛΗ ΕΤΑΙΡΕΙΑ Α.Ε.")
REGISTRY = Registry([KALTEK, CHATZIS, OTHER])


def test_one_keystroke_away_finds_a_changed_swapped_missing_or_extra_digit() -> None:
    real = KALTEK.afm
    assert (real, "one digit different") in one_keystroke_away(broken(real), REGISTRY)
    missing = real[:4] + real[5:]
    assert (real, "one digit missing") in one_keystroke_away(missing, REGISTRY)
    extra = real[:4] + "7" + real[4:]
    assert (real, "one digit extra") in one_keystroke_away(extra, REGISTRY)
    swapped = next(
        real[:i] + real[i + 1] + real[i] + real[i + 2:] for i in range(8)
        if real[i] != real[i + 1] and not valid_greek_afm(real[:i] + real[i + 1] + real[i] + real[i + 2:])
    )
    assert (real, "two digits swapped") in one_keystroke_away(swapped, REGISTRY)


def test_a_typo_with_the_same_company_name_is_merged() -> None:
    found = suggest(suspect(broken(KALTEK.afm), "ΚΑΛΤΕΚ - ΕΜΠΟΡΙΑ ΙΑΤΡΙΚΩΝ ΕΙΔΩΝ ΜΟΝΟΠΡΟΣΩΠΗ ΑΝΩΝΥΜΗ ΕΤΑΙΡΙΑ"), REGISTRY)
    assert (found.verdict, found.best, merge_rule(found)) == (LIKELY, KALTEK, TYPO)


def test_a_person_with_a_typo_in_the_afm_is_merged_but_not_by_name_alone() -> None:
    typo = suggest(suspect(CHATZIS.afm[:4] + CHATZIS.afm[5:], "ΧΑΤΖΗΣ ΑΓΓΕΛΟΣ"), REGISTRY)
    assert merge_rule(typo) == TYPO
    # Same person's name, digits nowhere near: people share names, so it stays apart.
    by_name = suggest(suspect("123456789", "ΧΑΤΖΗΣ ΑΓΓΕΛΟΣ"), REGISTRY)
    assert by_name.verdict == SAME_NAME_ONLY and merge_rule(by_name) is None


def test_the_same_registered_company_name_is_merged_even_with_other_digits() -> None:
    found = suggest(suspect("123456789", "ΚΑΛΤΕΚ Α.Ε."), REGISTRY)
    assert (found.verdict, found.best, merge_rule(found)) == (SAME_NAME_ONLY, KALTEK, SAME_REGISTERED_NAME)


def test_close_digits_with_another_name_stay_apart() -> None:
    found = suggest(suspect(broken(OTHER.afm), "ΚΑΘΑΡΙΣΜΟΙ ΔΕΛΤΑ Ο.Ε."), REGISTRY)
    assert found.best == OTHER and merge_rule(found) is None


def test_two_afm_in_one_field_and_foreign_vat_numbers_stay_apart() -> None:
    joint = suggest(suspect(KALTEK.afm + OTHER.afm, "ΚΑΛΤΕΚ ΜΟΝ. Α.Ε. - ΤΕΛΕΙΩΣ ΑΛΛΗ ΕΤΑΙΡΕΙΑ Α.Ε."), REGISTRY)
    assert merge_rule(joint) is None
    foreign = suggest(Suspect(entity_id=uuid.uuid4(), afm_raw="DE811234567", afm="811234567",
                              name="ΚΑΛΤΕΚ Α.Ε.", entity_type="COMPANY", awards=1, acts=1), REGISTRY)
    assert merge_rule(foreign) is None


def test_two_possible_companies_stay_apart() -> None:
    typo = broken(KALTEK.afm)
    twin_afm = next(
        typo[:index] + digit + typo[index + 1:] for index in range(9) for digit in "0123456789"
        if valid_greek_afm(typo[:index] + digit + typo[index + 1:]) and typo[:index] + digit + typo[index + 1:] != KALTEK.afm
    )
    twin = company(twin_afm, "ΚΑΛΤΕΚ ΕΛΛΑΣ Α.Ε.")
    found = suggest(suspect(typo, "ΚΑΛΤΕΚ Α.Ε."), Registry([KALTEK, twin]))
    assert found.verdict == SEVERAL and merge_rule(found) is None


def test_the_same_name_with_another_legal_form_is_another_company() -> None:
    partnership = company(afm("80124961"), "ΑΝΕΛΙΞΗ ΜΟΝ.ΙΚΕ")
    found = suggest(suspect("801603658", "ΑΝΕΛΙΞΗ Ο.Ε"), Registry([partnership]))
    assert found.verdict == SAME_NAME_ONLY and merge_rule(found) is None
    same_form = suggest(suspect("801603658", "ΑΝΕΛΙΞΗ Ι.Κ.Ε."), Registry([partnership]))
    assert merge_rule(same_form) == SAME_REGISTERED_NAME


def test_buyers_and_other_kinds_of_entity_are_never_merged_by_this_rule() -> None:
    authority = company(afm("09000004"), "ΔΗΜΟΣ ΑΛΦΑ", entity_type="AUTHORITY")
    found = suggest(Suspect(entity_id=uuid.uuid4(), afm_raw=broken(authority.afm), afm=broken(authority.afm),
                            name="ΔΗΜΟΣ ΑΛΦΑ", entity_type="AUTHORITY", awards=1, acts=1), Registry([authority]))
    assert merge_rule(found) is None


def test_a_batch_that_loses_a_deadlock_is_run_again_and_counted_once(monkeypatch) -> None:
    import asyncio
    import contextlib
    from collections import Counter

    from sqlalchemy.exc import DBAPIError

    import scripts.fix_mistyped_afm as script

    class Deadlock(Exception):
        sqlstate = "40P01"

    class Engine:
        def __init__(self) -> None:
            self.transactions = 0

        @contextlib.asynccontextmanager
        async def begin(self):
            self.transactions += 1
            yield self.transactions

    async def work(conn, item):
        if conn == 1 and item == 2:  # the first try of the first batch deadlocks halfway
            raise DBAPIError("UPDATE", {}, Deadlock())
        return Counter(done=1)

    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(script, "BATCH", 3)
    monkeypatch.setattr(script.asyncio, "sleep", no_sleep)
    engine = Engine()
    result = asyncio.run(script._in_batches(engine, [1, 2, 3, 4], work))
    assert result == Counter(done=4, **{"batches retried": 1})
    assert engine.transactions == 3


def test_other_database_errors_are_not_retried(monkeypatch) -> None:
    import asyncio
    import contextlib

    import pytest
    from sqlalchemy.exc import DBAPIError

    import scripts.fix_mistyped_afm as script

    class Broken(Exception):
        sqlstate = "23505"

    class Engine:
        @contextlib.asynccontextmanager
        async def begin(self):
            yield None

    async def work(conn, item):
        raise DBAPIError("INSERT", {}, Broken())

    with pytest.raises(DBAPIError):
        asyncio.run(script._in_batches(Engine(), [1], work))
