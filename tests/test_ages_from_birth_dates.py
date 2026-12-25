"""The birth date decides the age answers. The template says false for each, so a forgotten question read as "too young"."""
import pytest

from agents.lib import capabilities
from agents.lib import retirement_dashboard as rd
from tests.test_capabilities import _profile
from tests.test_retirement_dashboard import _tax_law_2026

def _born(primary=None, spouse=None, status="MFJ", year=2026, **flags):
    return _profile(flags) | {
        "filing_status": status, "tax_year": year, "primary": {"dob": primary}, "spouse": {"dob": spouse}}


@pytest.mark.parametrize("dob, age, is_65", [
    ("1961-12-31", 65, True),
    ("1962-01-01", 64, True),  # the law counts 65 from the day before the birthday, so on December 31
    ("1962-01-02", 64, False),
    (None, None, None),
])
def test_the_age_at_the_end_of_the_year(dob, age, is_65):
    profile = _born(dob)
    assert capabilities.age_at_year_end(profile, "primary", 2026) == age
    assert capabilities.is_65_by_year_end(profile, "primary", 2026) is is_65


@pytest.mark.parametrize("dob", ["31.12.1961", "1961", 1961, "2027-01-01"])
def test_a_birth_date_that_cannot_be_read_stops(dob):
    with pytest.raises(capabilities.CapabilityError, match="primary.dob") as stop:
        capabilities.evaluate(_born(dob))
    assert str(dob) not in str(stop.value)


@pytest.mark.parametrize("profile, wrong", [
    (_born("1950-05-05"), "age_65_plus_primary must be true"),
    (_born("1950-05-05", age_65_plus_primary=True), None),
    (_born("1980-05-05", age_65_plus_primary=True), "age_65_plus_primary must be false"),
    (_born("1980-05-05", "1950-05-05"), "age_65_plus_spouse must be true"),
    (_born("1980-05-05", "1950-05-05", age_65_plus_spouse=True), None),
    (_born("1980-05-05", "1950-05-05", status="Single"), None),
    (_born("1980-05-05"), None),
    (_born(age_65_plus_primary=True), None),  # no birth date, so the answer stands
])
def test_the_gate_stops_where_the_answer_and_the_birth_date_differ(profile, wrong):
    if wrong is None:
        capabilities.evaluate(profile)
        return
    with pytest.raises(capabilities.CapabilityError, match=wrong) as stop:
        capabilities.evaluate(profile)
    assert "1950" not in str(stop.value) and "1980" not in str(stop.value)


@pytest.mark.parametrize("dob, died, is_65", [
    ("1961-12-31", "2026-03-01", False),
    ("1961-05-10", "2026-05-08", False),
    ("1961-05-10", "2026-05-09", True),  # Publication 501: 65 on the day before the birthday
    ("1960-02-29", "2025-02-27", False),
    ("1960-02-29", "2025-02-28", True),
    ("1950-05-05", "2026-01-02", True),
    ("1950-05-05", "2027-02-01", True),  # after the tax year, before the return is filed
])
def test_a_person_who_died_must_have_reached_65(dob, died, is_65):
    year = min(2026, int(died[:4]))
    for answer in (True, False):
        profile = _born(dob, year=year, age_65_plus_primary=answer)
        profile["primary"]["date_of_death"] = died
        if answer is is_65:
            capabilities.evaluate(profile)
        else:
            with pytest.raises(capabilities.CapabilityError, match="age_65_plus_primary"):
                capabilities.evaluate(profile)


def _limits(primary=None, spouse=None, status="MFJ", **flags):
    profile = {"filing_status": status, "tax_year": 2026, "address": {"state": "CA"}, "flags": flags,
               "primary": {"dob": primary}, "spouse": {"dob": spouse}}
    inputs = {"tax_year": 2026, "retirement_ytd": {"hsa_coverage": "family", "hsa_eligible_months": 12, "hsa_december_eligible": True,
                                                   "hsa_spouse_eligible_months": 12, "hsa_spouse_december_eligible": True,
                                                   "taxable_compensation": 100000, "prior_year_fica_wages": 100000}}
    report = rd.build_dashboard(profile, inputs, _tax_law_2026(), modified_agi=100000, tax_year=2026,
                                marginal_fed_rate=.22, marginal_state_rate=.093)
    return {a.name: a.annual_limit for a in report.accounts}


@pytest.mark.parametrize("dob, flags", [
    ("1980-05-05", {}),
    ("1976-12-31", {"age_50_plus_primary": True}),
    ("1971-06-01", {"age_55_plus_primary": True}),
    ("1964-06-01", {"age_60_63_primary": True}),
    ("1962-06-01", {"age_55_plus_primary": True}),  # 64: the larger limit of 60 to 63 is over
])
def test_the_dashboard_takes_the_age_from_the_birth_date(dob, flags):
    assert _limits(dob) == _limits(None, **flags) == _limits(dob, **flags)


def test_a_spouse_of_55_adds_to_the_family_account():
    assert _limits("1980-05-05", "1970-05-05")["HSA"] == _limits(None, age_55_plus_spouse=True)["HSA"] > _limits("1980-05-05")["HSA"]


@pytest.mark.parametrize("dob, flag", [("1980-05-05", "age_50_plus_primary"), ("1974-05-05", "age_55_plus_primary"), ("1962-05-05", "age_60_63_primary")])
def test_an_age_answer_that_is_too_old_stops(dob, flag):
    with pytest.raises(rd.RetirementError, match=flag):
        _limits(dob, **{flag: True})


def test_an_old_spouse_block_stops_nobody_else():
    assert _limits("1980-05-05", "05/05/1962", status="Single", age_60_63_spouse=True) == _limits("1980-05-05", status="Single")


@pytest.mark.parametrize("died, age", [("2026-05-09", 64), ("2026-05-10", 65), ("2027-02-01", 65), (None, 65)])
def test_the_age_stops_at_a_death(died, age):
    profile = _born("1961-05-10")
    profile["primary"]["date_of_death"] = died
    assert capabilities.age_at_year_end(profile, "primary", 2026) == age


@pytest.mark.parametrize("born, died", [
    ("1955-05-05", "2016-03-01"), ("1955-05-05", "2025-12-31"), (None, "2016-03-01"), ("2026-06-01", "2026-03-01")])
def test_a_death_before_the_tax_year_or_the_birth_stops(born, died):
    profile = _born(born)
    profile["primary"]["date_of_death"] = died
    with pytest.raises(capabilities.CapabilityError, match="primary.date_of_death"):
        capabilities.evaluate(profile)


@pytest.mark.parametrize("person", ["Synthetic Person", [{"dob": "1950-05-05"}]])
def test_a_person_that_is_not_an_object_stops(person):
    with pytest.raises(capabilities.CapabilityError, match="primary in taxpayer_profile.json must be a JSON object"):
        capabilities.evaluate(_born() | {"primary": person})
