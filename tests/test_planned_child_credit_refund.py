"""A plan counts the part of the child credit that comes back as a refund.

Schedule 8812, with synthetic law: 2,200 a child, of which 1,700 can be
refunded, 15% of earned income over 2,500. The one bracket is 10%.
"""
import copy
import dataclasses
import datetime
import json
from pathlib import Path

import pytest

from agents.lib import loss_harvest, roth_ladder, scenario
from agents.lib.projection.exposure import projected_result
from agents.lib.tax_computations import compute_scenario
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY
from tests.test_projected_california import LAST, _law, _report

LAW = {"brackets": [{"min": 0, "max": None, "rate": 0.10}], "deduction": 30000, "num_ctc_children": 3,
       "ctc_per_child": 2200, "ctc_phase_out_start": 400000, "ctc_refundable_limit": 1700}


def _price(delta=None, law=LAW, **income):
    return compute_scenario(income, delta or {}, **law)


def test_unused_credit_comes_back():
    # Tax 10% x (60,000 - 30,000) = 3,000. Credit 6,600, unused 3,600, under
    # the 5,100 that three children can get back.
    out = _price(wages=60000)
    assert (out["ctc_refund"], out["total_federal_tax"]) == (3600, -3600)


def test_a_conversion_uses_up_the_refund():
    # Income tax rises by 2,000. No tax is due on either side, and the refund
    # falls by the whole 2,000.
    before, after = _price(wages=60000), _price({"ira_distribution": 20000}, wages=60000)
    assert after["ctc_refund"] == 1600
    assert after["total_federal_tax"] - before["total_federal_tax"] == 2000


def test_the_yearly_limit_holds_the_refund():
    # Tax 700, unused 5,900: only 5,100 comes back, so the first 800 of tax is free.
    before, after = _price(wages=37000), _price({"ira_distribution": 20000}, wages=37000)
    assert before["ctc_refund"] == 5100
    assert after["total_federal_tax"] - before["total_federal_tax"] == 1200


def test_earned_income_holds_the_refund():
    # 15% x (12,500 - 2,500) = 1,500, and a pay cut of 2,000 takes 300 off it.
    before, after = _price(wages=12500), _price({"wages": -2000}, wages=12500)
    assert (before["ctc_refund"], after["ctc_refund"]) == (1500, 1200)


def test_business_profit_is_earned_after_half_of_its_own_tax():
    # SE tax on 10,000 is 10,000 x .9235 x .153 = 1,412.96, half 706.48.
    # 15% x (10,000 - 706.48 - 2,500) = 1,019.03.
    out = _price(self_employment_net=10000)
    assert out["ctc_refund"] == 1019.03
    assert out["total_federal_tax"] == pytest.approx(1412.96 - 1019.03, abs=0.011)


@pytest.mark.parametrize("change", [{"num_ctc_children": 0}, {"ctc_per_child": None}])
def test_no_credit_and_no_refund(change):
    assert _price(law={**LAW, **change}, wages=60000)["ctc_refund"] == 0


def test_a_credit_that_the_tax_uses_up_leaves_no_refund():
    # Tax 7,000 is over the 6,600 credit, and no refund limit is needed.
    out = _price(law={**LAW, "ctc_refundable_limit": None}, wages=100000)
    assert (out["ctc_refund"], out["total_federal_tax"]) == (0, 400)


def test_a_missing_limit_stops_where_the_refund_matters():
    with pytest.raises(ValueError, match="refundable_limit"):
        _price(law={**LAW, "ctc_refundable_limit": None}, wages=60000)


CHILDREN = {**FAMILY, "dependents": [{"name": f"Synthetic Child {n}", "ctc_eligible": True, "dob": "2016-05-11"} for n in range(3)]}
CONVERT = {"name": "Move 5,000 to a Roth IRA", "changes": {"ira_distribution": 5000}, "by": "2026-12-31",
           "later": "The money grows without tax."}


def _family(profile=CHILDREN, limit=1700):
    """A projection of 60,000 of wages, where the credit is more than the tax."""
    law = copy.deepcopy(_law())
    law["federal"]["child_tax_credit"] = {"amount_per_child": 2200, "refundable_limit": limit,
                                          "phase_out_start": {"mfj": 400000, "single": 200000}}
    return projected_result(_report(law, wages=60000, profile=profile), profile, LAST), profile, law


def test_the_year_end_page_charges_a_conversion_for_the_lost_refund():
    start, profile, law = _family()
    page = scenario.build_year_end(start, profile, law, 2026, [CONVERT], DAY)
    # 5,000 in the 20% bracket of the synthetic law: free for a page that forgets the refund.
    assert page["moves"][0]["federal"] == 1000
    assert any("The refund of the child credit goes from" in note for note in page["moves"][0]["notes"])
    assert "credit for savers (Form 8880)" in page["notes"][0]


def test_a_filer_with_form_2555_has_no_refund_to_lose():
    start, profile, law = _family({**CHILDREN, "flags": {**CHILDREN["flags"], "claims_foreign_earned_income_exclusion": True}})
    assert scenario.build_report(start, profile, law, 2026, "s", CONVERT["changes"], None, DAY).diff.delta_total_tax == 0


def test_the_roth_ladder_charges_it_too():
    start, profile, law = _family()
    ladder = roth_ladder.build_ladder(start, profile, law, 2026, max_amount=5000, step=5000, name="r", today=DAY)
    assert ladder.rungs[-1].cumulative_cost == 1000


def test_a_partners_pay_is_earned_income():
    # 60,000 of guaranteed payments: SE tax 8,477.73, half 4,238.87. Income tax
    # 10% x (60,000 - 4,238.87 - 30,000) = 2,576.11, unused credit 4,023.89.
    partner = {"net": 60000, "ss_wages": 0, "exempt": False}
    out = _price(other_income=60000, held={"wages": 0, "se_net": 0, "se_half": 4238.87, "se_owners": [partner]})
    assert out["ctc_refund"] == pytest.approx(4023.89, abs=0.02)


def test_the_credits_of_schedule_3_come_first():
    # Tax 3,000 less 1,200 of dependent care credit leaves 1,800 for the child
    # credit, so 4,800 is unused. Line 22 is 0 with or without them.
    held = {"wages": 60000, "schedule_3_credits": 1200}
    assert _price(wages=60000, held=held)["ctc_refund"] == 4800
    # Tax 7,000 less 1,200 and 5,800 of the child credit.
    out = _price(wages=100000, held={**held, "wages": 100000})
    assert (out["ctc_refund"], out["total_federal_tax"]) == (800, -800)


def test_line_17_is_tax_that_the_child_credit_pays_too():
    # Tax 3,000 and 1,500 of repaid premium credit leave 2,100 of 6,600 unused.
    out = _price(wages=60000, held={"wages": 60000, "schedule_2_part_1": 1500})
    assert (out["ctc_refund"], out["total_federal_tax"]) == (2100, -2100)
    out = _price(wages=100000, held={"wages": 100000, "schedule_2_part_1": 1500})
    assert out["total_federal_tax"] == 7000 + 1500 - 6600


def test_an_older_dependent_uses_up_some_of_the_tax():
    # One child and one 17-year-old: 2,200 + 500 less a tax of 800 leaves
    # 1,900, and one child can get back 1,700.
    law = {**LAW, "num_ctc_children": 1, "num_other_dependents": 1}
    before, after = _price(law=law, wages=38000), _price({"wages": -1000}, law=law, wages=38000)
    assert before["ctc_refund"] == after["ctc_refund"] == 1700
    # 500 for a parent alone, and nothing comes back.
    out = _price(law={**LAW, "num_ctc_children": 0, "num_other_dependents": 1}, wages=60000)
    assert (out["ctc_refund"], out["total_federal_tax"]) == (0, 2500)


def test_the_planner_reads_both_from_the_return():
    start, profile, law = _family({**CHILDREN, "dependents": [
        *CHILDREN["dependents"], {"name": "Older", "ctc_eligible": False}, {"name": "Not answered"},
        {"name": "", "ctc_eligible": False, "_template_placeholder": True}]})
    start["form_1040"]["line_17_schedule2_part1"] = 40
    assert scenario.extract_baseline_inputs(start)["held"]["schedule_2_part_1"] == 40
    start["form_1040"]["line_20_schedule3_line8"] = 900
    assert scenario.extract_baseline_inputs(start)["held"]["schedule_3_credits"] == 900
    assert scenario._rate_kwargs(profile, law, "MFJ", start)["num_other_dependents"] == 1


@pytest.mark.parametrize("dob, too_old", [("2009-12-31", True), ("2010-01-01", False), (None, False), ("06/15/2009", True)])
def test_a_child_who_turns_17_in_the_planned_year_has_no_child_credit(dob, too_old):
    """Last year's yes stood in the December plan: each total had 2,200 for a child who counts for 500."""
    start, profile, law = _family()
    old = {**profile, "dependents": [{**profile["dependents"][0], "dob": dob}]}
    if not too_old:
        assert scenario._rate_kwargs(old, law, "MFJ", start)["num_ctc_children"] == 1 and _family(old)
        return
    said = "Dependent #1 .* 17 or older at the end of 2026" if dob == "2009-12-31" else "Dependent #1 .* is not a date"
    with pytest.raises(scenario.ScenarioError, match=said):
        scenario._rate_kwargs(old, law, "MFJ", start)
    with pytest.raises(Exception, match=said):
        _family(old)


def test_each_total_is_line_24_less_the_refund():
    start, profile, law = _family()
    report = scenario.build_report(start, profile, law, 2026, "s", CONVERT["changes"], None, DAY)
    refunds = report.base_outcome.ctc_refund, report.scenario_outcome.ctc_refund
    # The credit is more than the tax on both sides, so line 24 is 0.
    assert start["form_1040"]["line_24_total_tax"] == 0
    assert (report.diff.baseline_anchored_total_tax, report.diff.anchored_scenario_total_tax) == (-refunds[0], -refunds[1])
    ladder = roth_ladder.build_ladder(start, profile, law, 2026, max_amount=5000, step=5000, name="r", today=DAY)
    assert [rung.total_tax for rung in ladder.rungs] == [-refunds[0], -refunds[1]]
    for text in (scenario.render_markdown(report), roth_ladder.render_markdown(ladder)):
        assert "Every federal total here is line 24 less that refund" in text
        assert "Schedule 3-A" in text and "A work or student visa alone is not enough" in text
    assert "The earned income credit is not counted" in text


def test_a_start_from_a_projection_counts_an_older_dependent():
    """Line 24 of the projection and the planner's own start are one figure."""
    start, profile, law = _family({**CHILDREN, "dependents": [CHILDREN["dependents"][0], {"name": "Older", "ctc_eligible": False}]})
    report = scenario.build_report(start, profile, law, 2026, "s", CONVERT["changes"], None, DAY)
    assert start["form_1040"]["line_24_total_tax"] == report.base_outcome.total_federal_tax == 4752.88 - 2700


def test_only_a_plan_with_a_refund_talks_about_it():
    assert scenario.child_refund_caveat(2026, 0.0, 0.0) == []
    assert "Schedule 3-A" not in scenario.child_refund_caveat(2025, 100.0, 0.0)[0]
    assert "Schedule 3-A" in scenario.child_refund_caveat(2026, 100.0, 0.0)[0]


@pytest.mark.parametrize("change", ["limit", "form 2555"])
def test_a_stack_keeps_one_refund_limit(change):
    start, profile, law = _family()
    saved = scenario._report_to_dict(scenario.build_report(start, profile, law, 2026, "s", CONVERT["changes"], None, DAY))
    if change == "limit":
        law["federal"]["child_tax_credit"]["refundable_limit"] = 1800
    else:
        profile = {**profile, "flags": {**profile["flags"], "claims_foreign_earned_income_exclusion": True}}
    with pytest.raises(scenario.ScenarioError, match="child credit"):
        scenario.build_report(start, profile, law, 2026, "t", CONVERT["changes"], saved, DAY)


def test_a_page_without_the_limit_says_what_to_fetch():
    start, profile, law = _family(limit=None)
    with pytest.raises((scenario.ScenarioError, ValueError), match="refundable_limit"):
        scenario.build_report(start, profile, law, 2026, "s", CONVERT["changes"], None, DAY)


def test_a_harvest_that_raises_the_refund_saves_it():
    start, profile, law = _family()
    holdings = json.loads((Path(__file__).parent / "fixtures" / "harvest" / "holdings.json").read_text())
    report = loss_harvest.build_harvest(start, profile, law, holdings, 2026, name="h", today=datetime.date(2026, 12, 15))
    before, after = report.ctc_refunds
    # The losses take 3,000 off income at 20%, and line 24 is 0 on both sides.
    assert report.fed_savings == round(after - before, 2) == 600
    assert (report.baseline_fed_tax, report.harvested_fed_tax) == (-before, -after)
    text = loss_harvest.render_markdown(report)
    assert "Every federal total here is line 24 less that refund" in text and "line 24 ($0)" in text


def test_a_projection_hands_over_its_foreign_tax_credit():
    law = _family()[2]
    report = _report(law, wages=60000, profile=CHILDREN)
    report = dataclasses.replace(report, federal=dataclasses.replace(report.federal, foreign_tax_credit=250.0))
    assert projected_result(report, CHILDREN, LAST)["form_1040"]["line_20_schedule3_line8"] == 250
