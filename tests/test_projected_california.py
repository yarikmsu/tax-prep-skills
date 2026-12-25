"""California's part of a year-end plan that starts from a projection.

The expected change is always two whole projections, before and after the move."""
import copy
import json
from dataclasses import replace

import pytest

from agents.lib import projection as P, roth_ladder, scenario
from agents.lib.projection.exposure import price_california, projected_result, save_baseline
from tests.test_ca_one_calculator import FAMILY, _exemptions, _last_year
from tests.test_projected_baseline import ANSWERS, DAY, _salt_law
from tests.test_projection import _build_report

LAST = _last_year(_exemptions(140, 390, threshold=150000))
SURCHARGE = {"mental_health_surcharge": {"rate": 0.01, "threshold": 1000000}}


def _law(**state):
    law = _salt_law()
    law["state"].update(SURCHARGE, **state)
    law["federal"]["retirement_401k"] = {"elective_deferral": 24500, "total_annual_limit": 72000}
    return law


def _report(law, last=LAST, wages=120000, profile=FAMILY, **overrides):
    return _build_report(
        {"pay_frequency": "biweekly",
         "ytd": {"wages": wages, "ss_wages": min(wages, 184500), "medicare_wages": wages, "federal_withholding": 14000,
                 "state_withholding": 5000},
         "forecast_overrides": overrides,
         "recurring_from_prior": {"taxable_interest": 900, "ordinary_dividends": 4000, "qualified_dividends": 3000}},
        profile, law, None, 2026, DAY, prior_tax_law=last)


def _ladder(result, law, profile=FAMILY, amount=60000):
    return roth_ladder.build_ladder(result, profile, law, 2026, max_amount=amount, step=amount / 3, name="r", today=DAY)


@pytest.mark.parametrize("case", [
    {}, {"wages": 200000}, {"wages": 970000}, {"capital_gains_long": 90000}, {"capital_gains_long": -9000},
    {"state_itemized_deductions": 30000}, {"self_employment_net": 30000, "business_owner_ss_wages": 0}, {"last": None},
    {"self_employment_net": 40000, "business_owner_ss_wages": 0, "sep_ira_deduction": 5000},
    {"wages": 5000, "other_income": -40000}, {"wages": 200000, "hsa_deduction": 4000, "ira_deduction": 7000, "hsa_through_payroll": 4000},
], ids=str)
def test_a_roth_ladder_adds_the_projections_own_california_tax(case):
    law = _law()
    report = _report(law, **case)
    ladder = _ladder(projected_result(report, FAMILY, case.get("last", LAST)), law)
    assert [rung.amount for rung in ladder.rungs] == [0, 20000, 40000, 60000]
    for rung in ladder.rungs:
        after = _report(law, **{**case, "other_income": case.get("other_income", 0) + rung.amount})
        assert rung.state_local_tax == after.state.tax
        assert rung.state_local_cost == round(after.state.tax - report.state.tax, 2)
        assert rung.combined_cost == round(rung.cumulative_cost + rung.state_local_cost, 2)
    assert ladder.rungs[-1].state_local_cost >= 0


@pytest.mark.parametrize("deltas, overrides", [
    ({"wages": 10000}, {"other_income": 10000}), ({"other_income": -7000}, {"other_income": -7000}),
    # Gains of 20,000 less a loss of 30,000: 3,000 of the loss counts, in California too.
    ({"capital_gains": -30000}, {"capital_gains_long": -10000}),
])
def test_a_scenario_adds_the_projections_own_california_tax(deltas, overrides):
    law = _law()
    base = {"capital_gains_long": 20000}
    report, after = _report(law, **base), _report(law, **{**base, **overrides})
    plan = scenario.build_report(projected_result(report, FAMILY, LAST), FAMILY, law, 2026, "s", deltas, None, DAY)
    assert plan.state_effect["delta_total_tax"] == round(after.state.tax - report.state.tax, 2)
    assert plan.state_effect["combined_delta_tax"] == round(
        plan.diff.delta_total_tax + plan.state_effect["delta_total_tax"], 2)
    assert "California" in scenario.render_markdown(plan)


def test_the_ladder_shows_california_and_what_it_leaves_out():
    law = _law()
    report = _report(law, state_itemized_deductions=30000)
    text = roth_ladder.render_markdown(_ladder(projected_result(report, FAMILY, LAST), law))
    assert "| Convert | CA state/local liability |" in text and "State/local tax not modeled" not in text
    # The projection's own notes, and the deduction it holds as entered.
    assert report.state.exemption_note in text and report.state.amt_note in text
    assert "California itemized deductions are held as entered" in text
    assert "California itemized deductions are held" not in roth_ladder.render_markdown(
        _ladder(projected_result(_report(law), FAMILY, LAST), law))


def test_a_baseline_saved_under_other_law_prices_no_state_tax():
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    changed = copy.deepcopy(law)
    changed["state"]["standard_deduction"]["mfj"] = 20000
    ladder = _ladder(result, changed)
    assert ladder.state_effect["modeled"] is False and ladder.rungs[1].state_local_tax is None
    assert "Save the projection again" in ladder.state_effect["limitations"][0]


@pytest.mark.parametrize("profile, state", [
    ({**FAMILY, "address": {"state": "NY"}}, {}),
    ({**FAMILY, "address": {"state": "CO"}}, {"code": "CO"}),
])
def test_another_state_keeps_the_message(profile, state):
    # Its projection is only a bracket estimate, or none.
    law = _law(**state)
    result = projected_result(_report(law, profile=profile), profile, None)
    [limitation] = _ladder(result, law, profile).state_effect["limitations"]
    assert "Any state income tax comes on top" in limitation


def test_a_stack_keeps_one_california_start():
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    first = scenario._report_to_dict(scenario.build_report(result, FAMILY, law, 2026, "a", {"wages": 5000}, None, DAY))
    both = scenario.build_report(result, FAMILY, law, 2026, "b", {"wages": 5000}, first, DAY)
    whole = scenario.build_report(result, FAMILY, law, 2026, "c", {"wages": 10000}, None, DAY)
    assert both.state_effect["points"][1] == whole.state_effect["points"][1]


def test_a_conversion_first_fills_a_loss_in_california_too():
    # 5,000 of pay and 4,900 of investment income less 80,000: income starts 70,100 below zero.
    law = _law()
    result = projected_result(_report(law, wages=5000, other_income=-80000), FAMILY, LAST)
    top = _ladder(result, law, amount=240000).rungs[-1]
    after = _report(law, wages=5000, other_income=160000)
    assert top.state_local_tax == after.state.tax > 0


def test_a_stack_is_refused_after_californias_law_changes():
    # Only the top rate moves, which the first plan's income does not reach.
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    first = scenario._report_to_dict(scenario.build_report(result, FAMILY, law, 2026, "a", {"wages": 5000}, None, DAY))
    changed = copy.deepcopy(law)
    changed["state"]["mental_health_surcharge"]["rate"] = 0.02
    with pytest.raises(scenario.ScenarioError, match="[Ss]tate"):
        scenario.build_report(result, FAMILY, changed, 2026, "b", {"wages": 5000}, first, DAY)


def test_a_change_of_business_profit_is_the_projections_own_tax():
    law = _law()
    before, after = (_report(law, self_employment_net=profit, business_owner_ss_wages=0) for profit in (30000, 35000))
    effect = scenario.build_report(projected_result(before, FAMILY, LAST), FAMILY, law, 2026, "s", {"self_employment_net": 5000},
                                   None, DAY).state_effect
    assert effect["delta_total_tax"] == pytest.approx(after.state.tax - before.state.tax, abs=.02)
    assert any("equipment" in note for note in effect["limitations"])


@pytest.mark.parametrize("flag", ["moved_states_this_year", "statutory_resident_of_another_state",
                                  "has_nonresident_source_income", "moved_abroad_this_year"])
def test_income_that_two_states_may_tax_is_not_priced(flag):
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    profile = {**FAMILY, "flags": {**FAMILY["flags"], flag: True}}
    effect = _ladder(result, law, profile).state_effect
    assert effect["modeled"] is False and "another state may tax" in effect["limitations"][0]


def test_the_saved_file_prices_california_like_the_projection_in_memory(tmp_path):
    law = _law()
    report = _report(law, state_itemized_deductions=30000)
    inputs = {"forecast_overrides": ANSWERS}
    saved = json.loads(save_baseline(tmp_path, report, inputs, FAMILY, LAST).read_text())
    assert saved["projected_state"]["tax"] == report.state.tax
    from_file, in_memory = (_ladder(r, law).state_effect for r in (saved, projected_result(report, FAMILY, LAST)))
    assert from_file == in_memory and from_file["modeled"] is True


def test_california_amt_never_drops_out_between_two_amounts(monkeypatch):
    law = _law()
    report = _report(law)
    result = projected_result(report, FAMILY, LAST)
    real = P.project_state_tax

    def later_points_lose_amt(proj, *args, **kwargs):
        state = real(proj, *args, **kwargs)
        return replace(state, amt=None if proj.other_income else 0.0)
    monkeypatch.setattr(P, "project_state_tax", later_points_lose_amt)
    effect = _ladder(result, law).state_effect
    assert effect["modeled"] is False and "alternative minimum tax" in effect["limitations"][0]


@pytest.mark.parametrize("missing", ["rate", "threshold"])
def test_an_unfetched_surtax_is_not_priced_as_zero(missing):
    law = _law()
    law["state"]["mental_health_surcharge"] = {**SURCHARGE["mental_health_surcharge"], missing: None}
    effect = _ladder(projected_result(_report(law), FAMILY, LAST), law).state_effect
    assert effect["modeled"] is False and "mental health" in effect["limitations"][0]


def test_a_plan_says_when_a_lost_credit_is_not_in_its_cost():
    law = _law()
    said = "a credit that more income takes away is not in the cost"
    without = _ladder(projected_result(_report(law, last=None), FAMILY, None), law).state_effect
    assert without["modeled"] and any(said in note for note in without["limitations"])
    unclear = {**FAMILY, "flags": {**FAMILY["flags"], "ca_has_blind_exemption": not FAMILY["flags"]["ca_has_blind_exemption"]}}
    unanswered = _ladder(projected_result(_report(law, profile=unclear), unclear, LAST), law, unclear).state_effect
    assert unanswered["modeled"] and any(said in note for note in unanswered["limitations"])
    with_credit = _ladder(projected_result(_report(law), FAMILY, LAST), law).state_effect
    assert not any(said in note for note in with_credit["limitations"])
    # Over the income limit the credit is counted, and it is 0: nothing is left to lose.
    report = _report(law, wages=970000)
    assert report.state.exemption_credit == 0
    gone = _ladder(projected_result(report, FAMILY, LAST), law).state_effect
    assert gone["modeled"] and not any(said in note for note in gone["limitations"])


def test_california_is_not_priced_after_the_address_changes():
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    effect = _ladder(result, law, {**FAMILY, "address": {"state": "NV"}}).state_effect
    assert effect["modeled"] is False and "has changed since it was saved" in effect["limitations"][0]


@pytest.mark.parametrize("state", ["ca", "California", None])
def test_a_state_that_is_not_a_code_does_not_read_as_a_move(state):
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    assert price_california(result, {**FAMILY, "address": {"state": state}}, law, [5000]) == price_california(
        result, FAMILY, law, [5000])


def test_a_californian_without_a_saved_start_is_told_to_save_again():
    law = _law()
    result = projected_result(_report(law), FAMILY, LAST)
    del result["projected_state"]
    [message] = _ladder(result, law).state_effect["limitations"]
    assert "Save the projection again" in message and "copy" not in message
