"""The birth date decides the age answers. The template says false for each, so a forgotten question read as "too young"."""
import pytest

from agents.lib import capabilities
from agents.lib import retirement_dashboard as rd
from tests.test_capabilities import _profile
from tests.test_retirement_dashboard import _tax_law_2026

RULE = "age_65_answer_differs"


def _born(primary=None, spouse=None, status="MFJ", year=2026, acknowledged=None, **flags):
    return _profile(flags, acknowledged) | {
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


@pytest.mark.parametrize("profile, blocked", [
    (_born("1950-05-05"), True),
    (_born("1950-05-05", age_65_plus_primary=True), False),
    (_born("1980-05-05", age_65_plus_primary=True), True),
    (_born("1980-05-05", "1950-05-05"), True),
    (_born("1980-05-05", "1950-05-05", age_65_plus_spouse=True), False),
    (_born("1980-05-05", "1950-05-05", status="Single"), False),
    (_born("1980-05-05"), False),
    (_born(age_65_plus_primary=True), False),  # no birth date, so the answer stands
])
def test_the_gate_stops_where_the_answer_and_the_birth_date_differ(profile, blocked):
    found = [f for f in capabilities.evaluate(profile).blocking if f.rule_id == RULE]
    assert bool(found) is blocked
    assert all("1950" not in f.note and "1980" not in f.note for f in found)


def test_a_filer_who_died_before_65_can_be_acknowledged():
    report = capabilities.evaluate(_born("1961-12-31", acknowledged=[RULE]))
    assert RULE in [f.rule_id for f in report.acknowledged] and not [f for f in report.blocking if f.rule_id == RULE]


def _limits(primary=None, spouse=None, **flags):
    profile = {"filing_status": "MFJ", "tax_year": 2026, "address": {"state": "CA"}, "flags": flags,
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
