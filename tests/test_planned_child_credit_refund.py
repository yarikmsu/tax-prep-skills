"""A plan counts the part of the child credit that comes back as a refund.

Schedule 8812, with synthetic law: 2,200 a child, of which 1,700 can be
refunded, 15% of earned income over 2,500. The one bracket is 10%.
"""
import copy

import pytest

from agents.lib import roth_ladder, scenario
from agents.lib.tax_computations import compute_scenario
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY
from tests.test_projected_california import _law
from tests.test_year_end_business import _start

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


CHILDREN = {**FAMILY, "dependents": [{"name": f"Synthetic Child {n}", "ctc_eligible": True} for n in range(3)]}
CONVERT = {"name": "Move 5,000 to a Roth IRA", "changes": {"ira_distribution": 5000}, "by": "2026-12-31",
           "later": "The money grows without tax."}


def _family(profile=CHILDREN, limit=1700):
    """A projection of 60,000 of wages, where the credit is more than the tax."""
    law = copy.deepcopy(_law())
    law["federal"]["child_tax_credit"] = {"amount_per_child": 2200, "refundable_limit": limit,
                                          "phase_out_start": {"mfj": 400000, "single": 200000}}
    return _start(profit=0, law=law, wages=60000), profile, law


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


def test_a_page_without_the_limit_says_what_to_fetch():
    start, profile, law = _family(limit=None)
    with pytest.raises((scenario.ScenarioError, ValueError), match="refundable_limit"):
        scenario.build_report(start, profile, law, 2026, "s", CONVERT["changes"], None, DAY)
