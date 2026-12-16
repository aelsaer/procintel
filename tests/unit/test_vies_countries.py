"""Only suppliers VIES can answer for are sent to it."""

from services.ingestion.connectors.vies.resolve import vies_checkable


def test_eu_member_states_and_northern_ireland_are_checked():
    assert vies_checkable("DE") and vies_checkable("ie") and vies_checkable("XI")


def test_greek_non_eu_and_missing_countries_are_not():
    assert not vies_checkable("GR")  # Greek suppliers are looked up in ΓΕΜΗ
    assert not vies_checkable("JP") and not vies_checkable("GB") and not vies_checkable("US")
    assert not vies_checkable(None) and not vies_checkable("")
