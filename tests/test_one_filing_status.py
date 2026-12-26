"""The return and the profile name one filing status, and Schedule 1-A agrees with the profile and the income.

An outside review corrected the status in the profile only. Both PDFs kept the old one, 8,929 away from the right refund.
"""
import copy

import pytest

from agents.lib import receipt
from agents.lib.return_builder import Blocked, _check_schedule_1a, _filing_status
from agents.lib.scenario import ScenarioError, _rate_kwargs
from evals import ca_filing_2025 as release


@pytest.mark.parametrize("result, profile, status", [
    ("MFJ", "MFJ", "MFJ"), ("mfj ", "MFJ", "mfj "), ("Single", None, "Single"), (None, "HoH", "HoH"),
    ("MFJ", "Single", None), ("Single", "MFJ", None), ("QSS", "MFJ", None), ("MFS", "MFJ", None), ("HoH", "Single", None)])
def test_the_two_files_name_one_status(result, profile, status):
    """QSS and MFJ share the brackets, but not the credit limits or the Medicare limit."""
    files = {"filing_status": profile}, {"meta": {"filing_status": result}}
    if status is not None:
        assert _filing_status(*files) == status
        return
    with pytest.raises(Blocked, match="filing status") as said:
        _filing_status(*files)
    assert result.upper() in str(said.value) and profile.upper() in str(said.value)


@pytest.mark.parametrize("result, profile, named", [("Single", "Head of Household", "taxpayer_profile.json"), ("Married", "Single", "result.json")])
def test_a_status_spelled_out_is_not_skipped(result, profile, named):
    """The reader took the good one of the two and never looked at the corrected one."""
    with pytest.raises(Blocked, match=f"{named}.*Single/MFJ/MFS/HoH/QSS"):
        _filing_status({"filing_status": profile}, {"meta": {"filing_status": result}})


@pytest.fixture(scope="module")
def filed(tmp_path_factory):
    folder = tmp_path_factory.mktemp("filed")
    release.make_workspace(folder)
    release.compute(folder)
    return folder


def test_a_status_corrected_after_the_return_stops_the_builder_the_receipt_and_the_plans(filed):
    profile = release.read_json(filed / "taxpayer_profile.json")
    assert profile["filing_status"] == "Single" and not receipt.verify(filed, for_filing=True).reasons
    release.write_json(filed / "taxpayer_profile.json", {**profile, "filing_status": "HoH"})
    try:
        assert "HOH" in release.run(filed, "return_builder", expected=2)
        assert "HOH" in release.run(filed, "return_builder", "--check", expected=2)
        assert any("filing status" in reason and "HOH" in reason for reason in receipt.verify(filed, for_filing=True).reasons)
        with pytest.raises(ScenarioError, match="filing status"):
            _rate_kwargs({"filing_status": "HoH"}, release.read_json(filed / release.LAW), "Single", release.read_json(filed / "result.json"))
    finally:
        release.write_json(filed / "taxpayer_profile.json", profile)


# Schedule 1-A of 2025: 6,000 a person from 65, less 6% of the income over 75,000 (150,000 joint); tips and overtime less 100 for each
# whole 1,000 over 150,000 (300,000 joint); car loan interest less 200 for each 1,000 or part of it over 100,000 (200,000 joint).
LAW = {"federal": {"schedule_1a": {
    "tips_cap": 25000, "overtime_cap": {"single": 12500, "mfj": 25000}, "tips_overtime_phaseout_start": {"single": 150000, "mfj": 300000},
    "car_loan_cap": 10000, "car_loan_phaseout_start": {"single": 100000, "mfj": 200000},
    "senior_amount_per_person": 6000, "senior_phaseout_start": {"single": 75000, "mfj": 150000}}}}
PRIMARY, BOTH = {"age_65_plus_primary": True}, {"age_65_plus_primary": True, "age_65_plus_spouse": True}


def _sheet(agi, flags=None, status="Single", magi=0, law=LAW, year=2025, **parts):
    sheet = {name: {"raw": 0, "allowed": 0} for name in ("tips", "overtime", "car_loan", "senior")}
    sheet |= {name: {"raw": raw, "allowed": allowed} for name, (raw, allowed) in parts.items()} | {"magi": magi}
    total = sum(sheet[name]["allowed"] for name in ("tips", "overtime", "car_loan", "senior"))
    result = {"schedule_1a": sheet, "form_1040": {"line_13b_schedule_1a_deductions": total}}
    _check_schedule_1a(result, {"line_11_agi": agi, "line_13b_schedule_1a_deductions": total}, {"flags": flags or {}}, law, status, year)


@pytest.mark.parametrize("agi, flags, status, allowed", [
    (60000, PRIMARY, "Single", 6000), (142500, PRIMARY, "Single", 1950), (100000, BOTH, "MFJ", 12000), (170000, BOTH, "MFJ", 9600),
    (170000, PRIMARY, "MFJ", 4800), (60000, BOTH, "HoH", 6000), (175000, PRIMARY, "Single", 0), (60000, {}, "Single", 0), (60000, PRIMARY, "MFS", 0)])
def test_the_senior_deduction_is_the_one_of_the_age_answers_and_the_income(capsys, agi, flags, status, allowed):
    _sheet(agi, flags, status, senior=(6000, allowed))
    assert "NOTE" not in capsys.readouterr().err
    with pytest.raises(Blocked, match="senior"):
        _sheet(agi, flags, status, senior=(6000, allowed + 10))


@pytest.mark.parametrize("part, raw, agi, allowed", [
    ("tips", 8000, 90000, 8000), ("tips", 30000, 90000, 25000), ("tips", 8000, 152900, 7800),
    ("overtime", 5000, 90000, 5000), ("overtime", 20000, 90000, 12500), ("car_loan", 3000, 101100, 2600), ("car_loan", 12000, 90000, 10000)])
def test_each_other_part_is_the_one_of_its_own_amount(capsys, part, raw, agi, allowed):
    _sheet(agi, **{part: (raw, allowed)})
    assert "NOTE" not in capsys.readouterr().err
    with pytest.raises(Blocked, match=part):
        _sheet(agi, **{part: (raw, allowed + 10)})
    with pytest.raises(Blocked, match=part):
        _sheet(agi, **{part: (0, allowed)})  # its own amount was never recorded


def test_an_income_from_before_the_return_changed_does_not_raise_the_deduction():
    """MAGI is AGI plus excluded foreign income, so it is never the smaller one."""
    _sheet(142500, PRIMARY, magi=142500, senior=(6000, 1950))
    _sheet(100000, PRIMARY, magi=142500, senior=(6000, 1950))
    with pytest.raises(Blocked, match="1,950.00"):
        _sheet(142500, PRIMARY, magi=60000, senior=(6000, 6000))


def test_excluded_foreign_income_needs_its_own_income_figure(capsys):
    """60,000 of AGI and 120,000 excluded are 180,000, and nothing is left of the 6,000 there."""
    abroad = {**PRIMARY, "claims_foreign_earned_income_exclusion": True}
    for magi in (0, 60000):
        with pytest.raises(Blocked, match="schedule_1a.magi.*Form 2555"):
            _sheet(60000, abroad, magi=magi, senior=(6000, 6000))
        _sheet(60000, abroad, magi=magi)
    with pytest.raises(Blocked, match="at most 0.00"):
        _sheet(60000, abroad, magi=180000, senior=(6000, 6000))
    assert "NOTE" not in capsys.readouterr().err
    _sheet(60000, abroad, magi=80000, senior=(6000, 5700))


def test_whole_dollars_and_cents_are_both_right_at_a_step(capsys):
    """The form rounds 100,000.40 to 100,000, and the car loan interest loses 200 for any part of the next 1,000."""
    for allowed in (2800, 3000):
        _sheet(100000.40, car_loan=(3000, allowed))
    assert "NOTE" not in capsys.readouterr().err
    with pytest.raises(Blocked, match="car_loan"):
        _sheet(100000.60, car_loan=(3000, 3000))


def test_a_deduction_left_out_is_a_note(capsys):
    """A person without a Social Security number cannot have it, and the profile does not say."""
    _sheet(60000, PRIMARY)
    assert "6,000.00" in capsys.readouterr().err
    _sheet(60000, PRIMARY, year=2029)
    assert capsys.readouterr().err == ""


def test_a_claim_without_the_years_limits_stops():
    law = copy.deepcopy(LAW)
    law["federal"]["schedule_1a"]["tips_cap"] = None
    with pytest.raises(Blocked, match="tips_cap"):
        _sheet(90000, law=law, tips=(8000, 8000))
    _sheet(90000, PRIMARY, law={"federal": {}})  # nothing is claimed
