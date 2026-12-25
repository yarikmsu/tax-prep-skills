"""The larger standard deduction for age 65 or blindness: Rev. Proc. 2024-40 section 2.15(3) for 2025, 2025-32 section 4.14(3) for 2026."""
import copy
import json

import pytest

from agents.lib import material_evidence, projection
from agents.lib.tax_computations import additional_standard_deduction, age_and_blind_boxes
from agents.lib.tax_computations.federal import applicable_law
from agents.lib.tax_law_fetcher import TaxLawSetError, check_freshness
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_california import _law, _report
from tests.test_projection import _forecast_law, _proj, _schedule_a_forecast
from tests.test_tax_law_fetcher import _fresh_cache, _read, _set, _write_cache

ADDED = {"married": 1600, "unmarried": 2000}  # 2025
OLD = {"flags": {"age_65_plus_primary": True}}


@pytest.mark.parametrize("status, boxes, added", [
    ("Single", 1, 2000), ("HoH", 2, 4000), ("MFJ", 1, 1600), ("MFJ", 4, 6400), ("MFS", 1, 1600), ("QSS", 1, 1600), ("Single", 0, 0),
])
def test_each_box_adds_the_published_amount(status, boxes, added):
    assert additional_standard_deduction(status, boxes, ADDED) == added


@pytest.mark.parametrize("amounts", [None, {}, {"married": None}, {"married": 0}, {"married": float("nan")}, {"married": True}, {"unmarried": 2000}])
def test_an_amount_that_is_not_fetched_stops(amounts):
    with pytest.raises(ValueError, match="additional_standard_deduction.married"):
        additional_standard_deduction("MFJ", 1, amounts)
    assert additional_standard_deduction("MFJ", 0, amounts) == 0


def test_the_spouse_counts_only_on_a_joint_return():
    profile = {"flags": {"age_65_plus_primary": True, "age_65_plus_spouse": True},
               "ca_exemptions": {"primary_blind": True, "spouse_blind": False}}
    assert age_and_blind_boxes(profile, "MFJ") == 3
    assert [age_and_blind_boxes(profile, status) for status in ("MFS", "Single", "HoH", "QSS")] == [2] * 4
    assert age_and_blind_boxes({}, "MFJ") == 0


def _line_12(amount, profile, status="MFJ", added=ADDED, method="standard_worksheet"):
    law = {"federal": {"additional_standard_deduction": added,
                       "filing_statuses": {key: {"standard_deduction": base} for key, base in (("mfj", 31500), ("mfs", 15750), ("single", 15750))}}}
    result = {"meta": {"filing_status": status}, "form_1040": {"line_12_standard_deduction": amount}}
    return material_evidence._deduction_problem(result, {"filing_status": status, **profile}, law, method)


@pytest.mark.parametrize("amount, status, right", [
    (33100, "MFJ", True), (33099, "MFJ", False), (36500, "MFJ", False), (17750, "Single", True), (17350, "Single", False),
    (17350, "MFS", True), (18950, "MFS", False),
])
def test_line_12_must_be_the_exact_amount(amount, status, right):
    assert (_line_12(amount, OLD, status) == "") is right


@pytest.mark.parametrize("own, spouse, right", [
    (0, 1, [15750, 17350]), (1, 1, [17350, 18950]), (0, 2, [15750, 17350, 18950]), (1, 0, [17350]), (0, 0, []),
])
def test_a_separate_return_can_count_the_recorded_boxes_of_the_spouse(own, spouse, right):
    facts = {"flags": {"age_65_plus_primary": own == 1, "age_65_plus_spouse": spouse > 0}, "ca_exemptions": {"spouse_blind": spouse == 2}}
    amounts = (15750, 17350, 18950, 20550)
    assert [amount for amount in amounts if _line_12(amount, facts, "MFS") == ""] == right
    # The basic amount stays right where the spouse has income, and it needs no fetched figure.
    assert (_line_12(15750, facts, "MFS", added=None, method="standard") == "") is (own == 0)


def test_an_old_spouse_block_adds_no_box_to_a_single_return():
    both = {"flags": {"age_65_plus_primary": True, "age_65_plus_spouse": True}}
    assert [_line_12(amount, both, "Single") == "" for amount in (17750, 19750)] == [True, False]


def test_a_dependent_of_65_gets_no_more_than_both_parts():
    claimed = {**OLD, "ca_exemptions": {"primary_can_be_claimed": True}}
    assert [_line_12(amount, claimed, "Single") == "" for amount in (2000, 2001, 17750, 17751)] == [False, True, True, False]


def test_without_the_amount_the_check_names_what_to_fetch():
    assert "federal.additional_standard_deduction" in _line_12(33100, OLD, added={"married": None, "unmarried": None})


def _older(spouse=False):
    return copy.deepcopy(FAMILY) | {"flags": {**FAMILY["flags"], "age_65_plus_primary": True, "age_65_plus_spouse": spouse}}


def _added_law():
    law = _law()
    law["federal"]["additional_standard_deduction"] = {"married": 1650, "unmarried": 2050}
    return law


def test_the_projection_counts_it():
    law = _added_law()
    base, one, both = (_report(law, profile=profile).federal for profile in (FAMILY, _older(), _older(True)))
    assert (one.deduction - base.deduction, both.deduction - base.deduction) == (1650, 3300)
    assert base.total_tax - both.total_tax == 660  # 20% in the made-up law
    itemized = _report(law, profile=_older(), itemized_deductions=base.deduction + 1000).federal
    assert not itemized.itemized and itemized.deduction == one.deduction


@pytest.mark.parametrize("mortgage, itemized", [(31000, False), (40000, True)])
@pytest.mark.parametrize("entered", [30000, 31650])
def test_a_schedule_a_forecast_can_hold_the_basic_amount(entered, mortgage, itemized):
    law = _forecast_law()
    law["federal"]["additional_standard_deduction"] = {"married": 1650}
    inputs = _schedule_a_forecast(mortgage_interest=mortgage) | {"standard_deduction": entered}
    priced = projection.project_federal_tax(_proj(schedule_a_inputs=inputs), {"filing_status": "MFJ", **OLD}, law)
    assert (priced.itemized, priced.deduction) == (itemized, 40000 if itemized else 31650)


def test_a_schedule_a_forecast_with_another_amount_stops():
    law = _forecast_law()
    law["federal"]["additional_standard_deduction"] = {"married": 1650}
    inputs = _schedule_a_forecast(mortgage_interest=31000) | {"standard_deduction": 28350}
    with pytest.raises(projection.ProjectionError, match="standard deduction differs"):
        projection.project_federal_tax(_proj(schedule_a_inputs=inputs), {"filing_status": "MFJ", **OLD}, law)


@pytest.mark.parametrize("changes, asked", [
    ({}, ["primary.dob", "spouse.dob"]),  # the template's false answers
    ({"flags": {"age_65_plus_primary": True, "age_65_plus_spouse": True}}, []),
    ({"ca_exemptions": {"primary_blind": None, "spouse_blind": False}}, ["ca_exemptions.primary_blind"]),
    ({"ca_exemptions": {"primary_blind": False}}, ["ca_exemptions.spouse_blind"]),
    ({"ca_exemptions": {"primary_blind": False}, "filing_status": "Single"}, []),
    ({"flags": {}, "primary": {}}, ["primary.dob"]),
    ({"flags": {}}, []),
])
def test_the_projection_asks_for_an_answer_nobody_gave(changes, asked):
    known = {"primary": {"dob": "1980-01-02"}, "spouse": {"dob": "1980-01-02"}} if changes and "age_65_plus_primary" not in str(changes) else {}
    profile = FAMILY | known | changes
    note = projection._larger_deduction_note(profile, profile["filing_status"])
    assert ("" if note is None else note).count("`") == 2 * len(asked)
    assert all(f"`{name}`" in note for name in asked)


def test_a_separate_return_names_the_boxes_of_the_spouse():
    assert "spouse has no income" in projection._larger_deduction_note(FAMILY, "MFS")
    unanswered = FAMILY | {"ca_exemptions": {}}
    assert "ca_exemptions.primary_blind" in projection.render_markdown(_report(_law(), profile=unanswered))


def test_the_projection_names_the_missing_amount():
    with pytest.raises(projection.ProjectionError, match="additional_standard_deduction.married"):
        _report(_law(), profile=_older())
    assert _report(_law(), profile=FAMILY).federal.deduction > 0


def test_the_projection_says_that_the_senior_deduction_is_not_counted():
    law, said = _added_law(), "SENIOR DEDUCTION NOT COUNTED"
    assert said in projection.render_markdown(_report(law, profile=_older(True)))
    for report in (_report(law, profile=FAMILY), _report(law, profile=_older(), schedule_1a=6000)):
        assert said not in projection.render_markdown(report)


def test_in_a_projection_the_birth_date_decides():
    law = _added_law()
    base = _report(law, profile=FAMILY).federal.deduction
    turned = FAMILY | {"primary": {"dob": "1961-06-01"}, "spouse": {"dob": "1970-06-01"}}  # the flags still say false
    assert _report(law, profile=turned).federal.deduction == base + 1650
    assert _report(law, profile=_older() | {"primary": {"dob": "1970-06-01"}}).federal.deduction == base
    assert "SENIOR DEDUCTION NOT COUNTED" in projection.render_markdown(_report(law, profile=turned))
    with pytest.raises(projection.ProjectionError, match="primary.dob"):
        _report(law, profile=FAMILY | {"primary": {"dob": "1961"}})


def test_a_total_without_the_senior_deduction_gets_a_question():
    said = projection._senior_deduction_note({"filing_status": "MFJ", **OLD}, "MFJ", {"schedule_1a": 1200}, 2026)
    assert "check that" in said and "NOT COUNTED" not in said


@pytest.mark.parametrize("status, year, said", [("MFJ", 2028, True), ("Single", 2025, True), ("MFS", 2026, False), ("MFJ", 2029, False)])
def test_who_can_have_the_senior_deduction(status, year, said):
    profile = {"filing_status": status, **OLD}
    assert (projection._senior_deduction_note(profile, status, {}, year) is not None) is said


def test_an_old_spouse_block_stops_only_a_joint_projection():
    profile = {"spouse": {"dob": "1961"}, **OLD}
    assert projection._with_ages({"filing_status": "Single", **profile}, 2026)["flags"] == OLD["flags"]
    with pytest.raises(projection.ProjectionError, match="spouse.dob"):
        projection._with_ages({"filing_status": "MFJ", **profile}, 2026)


@pytest.mark.parametrize("profile, status, needed", [
    (OLD, "mfj", {"married"}), (OLD, "qss", {"married"}), (OLD, "single", {"unmarried"}), (OLD, "hoh", {"unmarried"}),
    ({"ca_exemptions": {"primary_blind": True}}, "mfs", {"married"}), ({"flags": {"age_65_plus_spouse": True}}, "mfs", {"married"}), ({}, "mfj", set()),
])
def test_the_filing_check_asks_for_the_right_amount(profile, status, needed):
    name = "federal.additional_standard_deduction."
    fields = applicable_law._federal_figures({}, profile, {}, 2025, status)
    assert {field.removeprefix(name) for field in fields if field.startswith(name)} == needed


def test_the_cache_takes_a_whole_dollar_amount(tmp_path):
    _fresh_cache(tmp_path)
    for value in (0, -1650, 1650.5):
        with pytest.raises(TaxLawSetError):
            _set(tmp_path, "federal.additional_standard_deduction.married", value)
    _set(tmp_path, "federal.additional_standard_deduction.married", 1650)
    assert _read(tmp_path)["federal"]["additional_standard_deduction"] == {"married": 1650, "unmarried": None}


def test_the_other_amount_is_not_a_gap(tmp_path):
    _write_cache(tmp_path, 2025)
    path = tmp_path / "tax_law_2025.json"
    data = json.loads(path.read_text())
    data["federal"]["additional_standard_deduction"] = {"married": 1600, "unmarried": None}
    path.write_text(json.dumps(data))
    assert check_freshness(2025, str(tmp_path))["status"] == "FRESH"
