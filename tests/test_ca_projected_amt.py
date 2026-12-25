"""California AMT (Form 540 line 61) in the yearly projection. Synthetic law, worked by hand."""

import datetime
from dataclasses import replace

import pytest

from agents.lib import projection as P
from agents.lib.tax_computations.state import ca
from tests.test_ca_540_builder import inputs as return_inputs
from tests.test_ca_one_calculator import FAMILY, STATUSES, _exemptions, _last_year, _law
from tests.test_projection import _build_report, _declared_standard, _proj
from tests.test_projection_exposure import amt_case


def _amt_law(exemption=50000, phaseout_start=500000, **changes):
    """The joint figures; the other statuses get amounts no test expects."""
    def by_status(joint):
        return {"single": 1, "mfj": joint, "mfs": 2, "hoh": 3}
    return {"amt": {"exemption": by_status(exemption), "phaseout_start": by_status(phaseout_start),
                    "tmt_rate": .07, "phaseout_rate": .25, **changes}}


LAW = {**_exemptions(150, 400), **_amt_law()}


def _worksheet(**changes):
    """A reviewed Form 6251 worksheet at 131,000 of wages with a 200,000 option spread."""
    return {**amt_case()[0].amt_projection, "federal_agi_at_review": 131000,
            "iso_bargain_element": 200000, "california_adjustments": 0,
            "california_deduction_at_review": 11000, **changes}


def _project(law, worksheet, *, status="MFJ", last_year=None, profile=FAMILY, **inputs):
    proj = _proj(**{"wages": 131000, "amt_projection": worksheet, **inputs})
    return P.project_state_tax(proj, None, law, status, resident_state="CA", profile=profile,
                               prior_tax_law=last_year)


def test_an_option_exercise_adds_california_amt():
    # Regular: 131,000 - 11,000 = 120,000 -> 5,200 on line 31, 4,500 after the credits of 700.
    # AMT income: 120,000 + 11,000 standard deduction + 200,000 = 331,000; less 50,000 = 281,000.
    # 7% is 19,670; less line 31's 5,200 = 14,470, added to 4,500.
    state = _project(_law(LAW), _worksheet())
    assert (state.amt, state.tax, state.balance) == (14470, 18970, round(18970 - state.withholding, 2))
    assert state.amt_note is None


def test_the_exemption_shrinks_with_amt_income():
    # 331,000 is 131,000 over 200,000: 25% is 32,750, so 17,250 is left.
    # 7% x 313,750 = 21,962.50; less 5,200.
    assert _project(_law({**LAW, **_amt_law(phaseout_start=200000)}), _worksheet()).amt == 16762.5


def test_an_itemizer_adds_back_only_the_declared_items():
    # Itemized 31,000: taxable 100,000 -> 4,200. AMT income 100,000 + 9,000 property tax + 200,000
    # = 309,000; less 50,000 = 259,000; 7% = 18,130; less 4,200. The deduction itself stays off.
    state = _project(_law(LAW), _worksheet(california_adjustments=9000, california_deduction_at_review=31000),
                     state_itemized_deductions=31000)
    assert (state.itemized, state.amt) == (True, 13930)


def test_california_adjustments_may_reduce_amt_income():
    # A deferral item can be negative: 331,000 - 1,000, so 70 less than 14,470.
    assert _project(_law(LAW), _worksheet(california_adjustments=-1000)).amt == 14400


def test_a_deduction_larger_than_income_is_not_added_back_twice():
    # Line 15 is 5,000 - 11,000 = -6,000 when line 19 is zero; 5,000 + 200,000 - 50,000 = 155,000 x 7%.
    state = _project(_law(LAW), _worksheet(federal_agi_at_review=5000), wages=5000)
    assert (state.taxable_income, state.amt) == (0, 10850)


def test_no_preferences_means_a_worked_zero():
    # 131,000 - 90,000 = 41,000 x 7% = 2,870, below line 31's 5,200.
    law = _law({**LAW, **_amt_law(exemption=90000)})
    state = _project(law, _worksheet(iso_bargain_element=0))
    assert (state.amt, state.tax, state.amt_note) == (0, 4500, None)


@pytest.mark.parametrize("worksheet", [None, _worksheet(california_adjustments=None),
                                       {k: v for k, v in _worksheet().items() if k != "california_adjustments"}])
def test_without_the_california_answer_amt_is_left_out_and_said(worksheet):
    state = _project(_law(LAW), worksheet)
    assert (state.amt, state.tax) == (None, 4500)
    assert "CALIFORNIA AMT NOT MODELED" in state.amt_note and "too low" in state.amt_note
    assert "california_adjustments" in state.amt_note


@pytest.mark.parametrize("bad", ["0", True, float("nan"), float("inf")])
def test_an_unusable_california_answer_leaves_only_california_amt_out(bad):
    state = _project(_law(LAW), _worksheet(california_adjustments=bad))
    assert (state.amt, state.tax) == (None, 4500)
    assert "CALIFORNIA AMT NOT MODELED: amt_projection.california_adjustments" in state.amt_note


@pytest.mark.parametrize("damaged", [
    None, {}, "x", _amt_law(exemption=None)["amt"], _amt_law(exemption=0)["amt"], _amt_law(tmt_rate=None)["amt"],
    _amt_law(tmt_rate=7)["amt"], _amt_law(phaseout_rate=None)["amt"], _amt_law(exemption="50000")["amt"]])
def test_unfetched_or_damaged_amounts_leave_amt_out(damaged):
    # Last year's amounts never stand in: its lower exemption would overstate the tax.
    last = _last_year({**_exemptions(140, 390), **_amt_law(exemption=40000)})
    state = _project(_law({**_exemptions(150, 400), "amt": damaged}), _worksheet(), last_year=last)
    assert (state.amt, state.tax) == (None, 4500)
    assert "state.amt" in state.amt_note and "too low" in state.amt_note


@pytest.mark.parametrize("reviewed,declared", [(31000, 9000), (None, 0), (11000, 31000), ("11000", 0)])
def test_the_california_answer_belongs_to_one_deduction(reviewed, declared):
    # Property tax is added back only for a filer who itemizes, so an answer
    # prepared for the other deduction would move the tax.
    worksheet = _worksheet(california_adjustments=9000, california_deduction_at_review=reviewed)
    state = _project(_law(LAW), worksheet, state_itemized_deductions=declared)
    assert state.amt is None and "california_deduction_at_review" in state.amt_note


@pytest.mark.parametrize("claimed,child,modeled", [
    (True, True, False), (True, None, False), (True, False, True), (False, None, True), (None, None, False)])
def test_a_claimed_childs_limited_exemption_is_not_priced(claimed, child, modeled):
    # Schedule P line 22 limits it to earned income plus a yearly base. The return refuses it too,
    # and an unanswered question with it.
    student = {**FAMILY, "filing_status": "Single", "dependents": [],
               "ca_exemptions": {"primary_can_be_claimed": claimed, "primary_blind": False,
                                 "primary_schedule_p_child": child}}
    law = _law(LAW)
    law["state"]["amt"]["exemption"]["single"] = law["state"]["amt"]["phaseout_start"]["single"] = 50000
    deduction = law["state"]["standard_deduction"]["single"]
    state = _project(law, _worksheet(california_deduction_at_review=deduction), status="Single", profile=student)
    assert (state.amt is not None) is modeled
    assert ("CALIFORNIA AMT NOT MODELED" in (state.amt_note or "")) is not modeled


def test_a_joint_return_has_no_child_limit():
    joint = {**FAMILY, "ca_exemptions": {**FAMILY["ca_exemptions"], "primary_can_be_claimed": True}}
    assert _project(_law(LAW), _worksheet(), profile=joint).amt == 14470


@pytest.mark.parametrize("worksheet", [None, _worksheet()])
def test_a_credit_from_last_years_amt_is_said_to_be_left_out(worksheet):
    damaged = {**FAMILY, "prior_year": {"ca_amt_credit_carryforward": "3000"}}
    assert "credit is not counted" in _project(_law(LAW), worksheet, profile=damaged).amt_note
    # Last year's option AMT comes back as a credit (FTB 3510), which this projection does not price.
    profile = {**FAMILY, "prior_year": {"ca_amt_credit_carryforward": 3000}}
    assert "$3,000" in _project(_law(LAW), worksheet, profile=profile).amt_note
    without = {**FAMILY, "prior_year": {"ca_amt_credit_carryforward": 0}}
    assert "FTB 3510" not in (_project(_law(LAW), worksheet, profile=without).amt_note or "")


@pytest.mark.parametrize("status", STATUSES)
def test_the_projection_and_the_return_agree(status):
    data = return_inputs()
    law = data["state_law"]
    law["amt"].update(exemption={"single": 30000, "mfj": 50000, "mfs": 20000, "hoh": 40000},
                      phaseout_start={"single": 310000, "mfj": 320000, "mfs": 300000, "hoh": 305000})
    agi, spread = 131000, 200000
    shown = "HoH" if status == "hoh" else status.upper()
    data.update(filing_status=shown, federal_agi=agi, schedule_ca_additions=0, schedule_ca_subtractions=0,
                deduction_method="standard", iso_bargain_element=spread, ca_preference_adjustments=700,
                personal_count=2 if status in ("mfj", "qss") else 1, blind_count=0, senior_count=0, dependent_count=0)
    key = "single" if status == "mfs" else "mfj" if status == "qss" else status
    data["deduction"] = law["standard_deduction"][key]
    worksheet = _worksheet(california_adjustments=700, california_deduction_at_review=data["deduction"])
    data["components"] = dict.fromkeys(data["components"], 0)
    form = ca.compute_ca_540(**data)
    projected = _project({**_law(), "state": {**law, "code": "CA"}}, worksheet, status=shown,
                         profile={"ca_exemptions": {"primary_can_be_claimed": False}})
    assert projected.amt == form["line_61"] > 0
    assert projected.tax == round(form["line_31"] + form["line_61"] + form["line_62"], 2)


def _report(worksheet):
    inputs = _declared_standard({"tax_year": 2026, "pay_frequency": "biweekly", "amt_projection": worksheet,
                                 "ytd": {"wages": 131000}})
    _, profile, law = amt_case()
    law["state"].update(LAW)
    return _build_report(inputs, {**FAMILY, **profile, "dependents": [{"name": "Synthetic Child", "ctc_eligible": False}]}, law, None, 2026,
                         datetime.date(2026, 12, 31))


def test_amt_reaches_the_payment_target_and_the_report():
    plain, full = _report(None), _report(_worksheet())
    assert full.state.tax - plain.state.tax == 14470
    # 90% of the extra 14,470.
    assert round(full.ca_safe_harbor.pct90_current - plain.ca_safe_harbor.pct90_current, 2) == 13023
    text = P.render_markdown(full)
    assert "| State (CA) AMT (Schedule P) | $14,470 |" in text and "CALIFORNIA AMT NOT MODELED" not in text
    assert "CALIFORNIA AMT NOT MODELED" in P.render_markdown(plain)
    assert P._report_to_dict(full)["state"]["amt"] == 14470


def test_a_stale_california_answer_keeps_the_federal_report():
    good, stale = _report(_worksheet()), _report(_worksheet(california_deduction_at_review=10999))
    assert stale.state.amt is None and stale.federal == good.federal and stale.safe_harbor == good.safe_harbor
    assert "CALIFORNIA AMT NOT MODELED" in P.render_markdown(stale)


def test_another_state_says_nothing_about_california_amt():
    law = _law(LAW)
    law["state"]["code"] = "OR"
    state = P.project_state_tax(replace(_proj(), amt_projection=None), None, law, "MFJ", resident_state="OR")
    assert (state.amt, state.amt_note) == (None, None)
