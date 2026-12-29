"""An answer that nobody gave is not a zero, a text is not a yes, and a profile of another year is not this year's.

The household is the invented one of tests/fixtures/projection: $60,000 of pay by June 30, $343 owed for the year."""

import json
import shutil
from pathlib import Path

import pytest

from agents.lib import projection as P
from agents.lib import withholding as wh
from agents.lib.tax_computations import child_age_problem

FIXTURE = Path(__file__).parent / "fixtures" / "projection"


def _load(name):
    return json.loads((FIXTURE / name).read_text(encoding="utf-8"))


@pytest.fixture
def report(tmp_path, capsys):
    """The /tax-project command on a copy of the household: the report as a dict, or the line it stopped with."""
    def run(change=None, profile_change=None, law_change=None):
        workspace = tmp_path / "ws"
        shutil.rmtree(workspace, ignore_errors=True)
        shutil.copytree(FIXTURE, workspace)
        for name, edit in (("projection_inputs.json", change), ("taxpayer_profile.json", profile_change),
                           ("tax_law_2026.json", law_change)):
            data = _load(name)
            if edit:
                edit(data)
            (workspace / name).write_text(json.dumps(data), encoding="utf-8")
        code = P._main(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--today", "2026-08-12", "--json"])
        printed = capsys.readouterr()
        return json.loads(printed.out) if code == 0 else printed.err
    return run


def _without(key, how):
    def change(inputs):
        if how == "absent":
            del inputs["ytd"][key]
        else:
            inputs["ytd"][key] = None
    return change


def _child(**answers):
    return lambda profile: profile["dependents"][0].update(answers)


@pytest.mark.parametrize("how", ["absent", "null"])
@pytest.mark.parametrize("key", ["wages", "federal_withholding"])
def test_a_missing_pay_figure_beside_the_others_stops(report, key, how):
    """Wages read as 0 turned $343 owed into a $14,116 refund. Withholding read as 0 asked for $1,301 more from each paycheck."""
    assert f"ytd.{key} is not answered" in report(_without(key, how))


def test_a_zero_is_an_answer(report):
    federal = report(lambda inputs: inputs["ytd"].update(federal_withholding=0))["federal"]
    assert (federal["withholding"], federal["total_tax"]) == (0, 14458.90)


def test_a_household_without_a_job_leaves_the_pay_blank(report):
    """The template starts every pay figure at null. A business owner or a retiree has nothing to enter there."""
    def no_job(inputs):
        inputs["ytd"] = dict.fromkeys(inputs["ytd"])
        inputs["forecast_overrides"]["other_income"] = 90000
    found = report(no_job)
    assert found["federal"]["total_tax"] > 0 and found["state"]["code"] == "CA"


def test_a_bonus_is_pay_too(report):
    def only_a_bonus(inputs):
        inputs["ytd"] = dict.fromkeys(inputs["ytd"])
        inputs["forecast_overrides"].update(year_end_bonus=20000, extra_pay_in_ytd=0, extra_pay_federal_withholding=4400,
                                            extra_pay_state_withholding=2000)
    assert "ytd.wages is not answered" in report(only_a_bonus)


@pytest.mark.parametrize("answer", ["business_owner_ss_wages", "medicare_wages_over_200k", "hsa_through_payroll"])
def test_other_answers_about_a_job_are_signs_of_pay(report, answer):
    """A couple with every pay figure blank and 90,000 of Social Security wages entered got a refund: nothing priced the wages."""
    def change(inputs):
        inputs["ytd"] = dict.fromkeys(inputs["ytd"])
        inputs["forecast_overrides"][answer] = 5000
    assert "ytd.wages is not answered" in report(change)


def test_a_projection_without_wages_says_so(report):
    """A retiree and a person who forgot the paystub look the same, so it is said and not refused."""
    def notes(**found):
        return " ".join(found["left_out_notes"])
    assert "NO WAGES ENTERED" not in notes(**report())
    assert "NO WAGES ENTERED" in notes(**report(lambda inputs: inputs.update(ytd=dict.fromkeys(inputs["ytd"]))))


def test_tax_withheld_from_a_pension_says_what_to_enter(report):
    def pension(inputs):
        inputs["ytd"] = {**dict.fromkeys(inputs["ytd"]), "federal_withholding": 4000}
        inputs["forecast_overrides"]["other_income"] = 60000
    assert "enter 0 if nobody has a job" in report(pension)


@pytest.mark.parametrize("key", ["federal_withholding", "state_withholding"])
def test_a_retiree_is_not_told_that_the_withholding_is_zero(key):
    """Told "enter 0" without a paystub, a retiree would lose the tax that the pension withheld."""
    problem = wh.pay_figure_problem({"ytd": {}}, key, 12000)
    assert "pensions" in problem and "only if nothing was" in problem


@pytest.mark.parametrize("state, stops", [({}, True), ({"code": "TX", "type": "none", "brackets": {}}, False)])
def test_state_withholding_is_asked_where_the_state_taxes_pay(report, state, stops):
    """California showed the whole year's tax as still to pay. A paystub in Texas has no such line."""
    found = report(_without("state_withholding", "null"), law_change=lambda law: law["state"].update(state))
    assert ("ytd.state_withholding is not answered" in found) is stops


@pytest.mark.parametrize("blank, stops", [(["federal_withholding"], True), (["state_withholding"], True), (["wages"], False),
                                          (["wages", "federal_withholding", "ss_wages", "medicare_wages", "medicare_withheld"], True),
                                          (["wages", "state_withholding", "ss_wages", "medicare_wages", "medicare_withheld"], True)])
def test_the_withholding_command_stops_too(tmp_path, capsys, blank, stops):
    """It compares the withholding with a finished return, so it does not read the wages of the file: the return says that there is pay."""
    workspace = tmp_path / "ws"
    shutil.copytree(FIXTURE, workspace)
    inputs = _load("projection_inputs.json")
    inputs["ytd"] = {**inputs["ytd"], **dict.fromkeys(blank)}
    if len(blank) > 1:  # what stays is a zero, so only the return shows the pay
        inputs["ytd"] = {name: None if value is None else 0 for name, value in inputs["ytd"].items()}
    (workspace / "projection_inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
    (workspace / "result.json").write_text(json.dumps({"meta": {"tax_year": 2026, "filing_status": "MFJ"}, "form_1040": {
        "line_1a_wages": 122000, "line_11_agi": 122000, "line_12_standard_deduction": 30000, "line_24_total_tax": 14000},
        "california_540": {"ca_agi": 122000, "ca_total_tax": 5000}}), encoding="utf-8")
    code = wh._main(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--result", "result.json", "--year", "2026",
                     "--today", "2026-08-12"])
    printed = capsys.readouterr()
    assert (code != 0) is stops, printed.err
    assert ("_withholding is not answered" in printed.err) is stops


@pytest.mark.parametrize("line", ["line_1z_total_wages", "line_25b_1099_withholding", "line_25d_total_withholding"])
def test_withholding_on_the_finished_return_is_a_sign_too(line):
    """A retiree has no line 1a, and tax withheld from the pension."""
    assert wh.pay_figure_problem({"ytd": {}}, "federal_withholding", wh._pay_on({"form_1040": {line: 5000}}))
    assert not wh.pay_figure_problem({"ytd": {}}, "federal_withholding", wh._pay_on({"form_1040": {line: 0}}))


@pytest.mark.parametrize("answer", ["false", "true", "no", 0, 1])
def test_an_answer_about_a_child_is_true_or_false(report, answer):
    """The text "false" is not empty, so it counted as a yes and took $1,500 off the tax."""
    found = report(profile_change=_child(ctc_eligible=answer))
    assert "Dependent #1" in found and "not true or false" in found


def test_a_child_born_after_the_year_does_not_count(report):
    found = report(profile_change=_child(dob="2027-02-01"))
    assert "Dependent #1" in found and "after 2026" in found and "take this person out" in found
    # California gives its credit for every dependent on the profile, so an open answer stops too.
    assert "after 2026" in report(profile_change=_child(dob="2027-02-01", ctc_eligible=None))
    assert report(profile_change=_child(dob="2026-12-31"))["federal"]["total_tax"] == 14458.90


def test_blank_rows_and_open_answers_of_a_child_still_pass():
    people = [{"ctc_eligible": "yes", "_template_placeholder": True}, {"ctc_eligible": None}, {"first_name": "Kid"}]
    assert child_age_problem({"dependents": people}, 2026) == ""


def test_the_review_frame_needs_the_wages_alone(tmp_path, capsys):
    workspace = tmp_path / "ws"
    shutil.copytree(FIXTURE, workspace)
    for key, code in (("federal_withholding", 0), ("wages", 1)):
        inputs = _load("projection_inputs.json")
        inputs["ytd"][key] = None
        (workspace / "projection_inputs.json").write_text(json.dumps(inputs), encoding="utf-8")
        assert P._main(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--today", "2026-08-12",
                        "--review-frame"]) == code, capsys.readouterr().err


def test_the_profile_is_of_the_projected_year(report):
    assert "taxpayer_profile.json is for TY2025, not TY2026" in report(profile_change=lambda profile: profile.update(tax_year=2025))
    quoted = report(profile_change=lambda profile: profile.update(tax_year="2026"))
    assert "written as a number" in quoted and "/tax-setup" not in quoted
