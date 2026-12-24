"""Form 7206 monthly eligibility, source evidence and coordination."""

from dataclasses import replace

import pytest

from agents.lib.tax_computations.federal.business_deductions import health
from tests.test_business_retirement import _source


@pytest.fixture
def case():
    months = [dict(month=i, premium=100, own_employer=i == 1, spouse_employer=i > 9,
                   other_family_employer=i == 2) for i in range(1, 13)]
    policy = dict(source="premium", activity_id="a", months=months,
                  established_under_trade=True, marketplace=False)
    review = dict(confirmed=True, regular_schedule_c_only=True, policies=[policy],
                  other_medical=0, other_adjustments=0)
    result = {"schedule_c": {"activities": [
        dict(person="primary", activity_id="a", line_31_net=800),
        dict(person="primary", activity_id="b", line_31_net=200),
        dict(person="primary", activity_id="c", line_31_net=-500)]}}
    settled = dict(computed_tax_year=2025, inputs=dict(remaining_adjustments=720, health=review),
                   by_owner={"primary": dict(line_13_deductible_half=100, other_net_profit=0,
                                             approved_form_4361=False)},
                   schedule_1_line_16_retirement=100, retirement_by_trade={"a": 100})
    ledger = [replace(_source("premium", "primary", se_health_premiums=1200), source_form={"tax_year": 2025})]
    return result, {}, ledger, settled


def test_form_7206_earnings_limit_and_unused_premiums(case):
    result, _, _, settled = case
    # Seven eligible months. Earnings cap = 800 - (800/1000 × 100) - 100.
    paper = health(*case)
    assert paper["health_by_trade"] == {"a": 620}
    assert paper["forms_7206"][0]["line_1_premiums"] == 700
    review = settled["inputs"]["health"]
    review["schedule_a_by_trade"] = {"a": 580}
    result["schedule_a"] = {"medical_expenses": 580}
    assert health(*case)["schedule_1_line_17_health"] == 620
    review["schedule_a_by_trade"]["a"] = 581
    result["schedule_a"]["medical_expenses"] = 581
    with pytest.raises(ValueError, match="Schedule A"):
        health(*case)


@pytest.mark.parametrize("year,source_year,refusal", [
    (2026, 2026, None), (2026, 2025, "source"), (2027, 2027, "separately"), (2024, 2024, "separately")])
def test_only_a_year_with_a_reviewed_form_is_computed(case, year, source_year, refusal):
    # The final 2026 Form 7206 keeps the 2025 lines 1 and 4 through 14.
    _, _, ledger, settled = case
    settled["computed_tax_year"] = year
    ledger[0] = replace(ledger[0], source_form={"tax_year": source_year})
    if refusal is None:
        assert health(*case)["schedule_1_line_17_health"] == 620
    else:
        with pytest.raises(ValueError, match=refusal):
            health(*case)


def test_pub_974_review_is_bound_to_the_worked_form(case):
    result, profile, ledger, settled = case
    profile["flags"] = {"has_marketplace_insurance": True}
    result["form_8962"] = dict(line_24_total_ptc=300, line_25_advance_ptc=100)
    settled["inputs"]["health"]["policies"][0]["marketplace"] = True
    with pytest.raises(ValueError, match="974"):
        health(*case)
    ledger.append(replace(_source("974", "primary", pub_974_eligible_premiums=400),
                          source_form={"tax_year": 2025}))
    policy = settled["inputs"]["health"]["policies"][0]
    policy.update(marketplace=True, coordination_reviewed=True, worksheet="974",
                  reviewed_8962=dict(result["form_8962"]))
    settled["inputs"]["remaining_adjustments"] = 500
    assert health(*case)["health_by_trade"] == {"a": 400}
    # The credit already counted the rest of these premiums.
    settled["inputs"]["health"]["schedule_a_by_trade"] = {"a": 100}
    result["schedule_a"] = {"medical_expenses": 100}
    with pytest.raises(ValueError, match="coordinated with Form 8962"):
        health(*case)
    del settled["inputs"]["health"]["schedule_a_by_trade"], result["schedule_a"]
    # Seven eligible months of 100: a worksheet cannot allow more.
    ledger[-1] = replace(ledger[-1], key_boxes=(("pub_974_eligible_premiums", 701),))
    with pytest.raises(ValueError, match="monthly eligible premiums"):
        health(*case)
    ledger[-1] = replace(ledger[-1], key_boxes=(("pub_974_eligible_premiums", 400),))
    result["form_8962"]["line_24_total_ptc"] += 1
    with pytest.raises(ValueError, match="974"):
        health(*case)


@pytest.mark.parametrize("defect", ["duplicate", "incomplete", "unknown", "nan", "source", "owner", "medical"])
def test_health_refusals(case, defect):
    result, _, ledger, settled = case
    rows = settled["inputs"]["health"]["policies"]
    months = rows[0]["months"]
    if defect == "duplicate":
        rows.append(rows[0])
    elif defect == "incomplete":
        months.pop()
    elif defect == "unknown":
        months[0]["own_employer"] = None
    elif defect == "nan":
        months[0]["premium"] = float("nan")
    elif defect == "source":
        months[0]["premium"] = 99
    elif defect == "owner":
        ledger[0] = replace(ledger[0], person="spouse")
    else:
        result["schedule_a"] = {"medical_expenses": 1200}
    with pytest.raises(ValueError):
        health(*case)


def _coordinate(case, **flags):
    result, profile, _, settled = case
    profile["flags"] = flags
    settled["inputs"]["health"]["policies"][0]["marketplace"] = True
    return case


@pytest.mark.parametrize("flags", [
    {}, {"has_marketplace_insurance": True}, {"has_marketplace_insurance": True, "claims_premium_tax_credit": True},
    {"has_marketplace_insurance": True, "has_advance_premium_credit": True, "claims_premium_tax_credit": False}])
def test_a_marketplace_policy_with_a_possible_credit_requires_review(case, flags):
    with pytest.raises(ValueError, match="974"):
        health(*_coordinate(case, **flags))


def test_a_marketplace_policy_at_full_price_is_ordinary(case):
    # Two noes need no Form 8962, so there is nothing to coordinate.
    _coordinate(case, has_marketplace_insurance=True, has_advance_premium_credit=False, claims_premium_tax_credit=False)
    assert health(*case)["schedule_1_line_17_health"] == 620
    # A worked credit outranks the two noes.
    case[0]["form_8962"] = {"line_24_total_ptc": 300}
    with pytest.raises(ValueError, match="974"):
        health(*case)
    del case[0]["form_8962"]
    case[3]["inputs"]["health"]["policies"][0]["marketplace"] = None
    with pytest.raises(ValueError, match="bought through the Marketplace"):
        health(*case)


def test_a_relatives_marketplace_plan_leaves_an_ordinary_policy_alone(case):
    result, profile, ledger, settled = case
    profile["flags"] = {"has_marketplace_insurance": True, "claims_premium_tax_credit": True}
    result["form_8962"] = dict(line_24_total_ptc=300, line_25_advance_ptc=100)
    ledger.append(replace(_source("exchange", "primary"), form_type="1095-A"))
    settled["inputs"]["health"]["schedule_a_by_trade"] = {"a": 580}
    result["schedule_a"] = {"medical_expenses": 580}
    assert health(*case)["schedule_1_line_17_health"] == 620


def test_an_empty_policy_list_cannot_hide_a_premium(case):
    _, _, ledger, settled = case
    ledger.clear()
    review = settled["inputs"]["health"]
    review.update(policies=[], other_adjustments=0)
    with pytest.raises(ValueError, match="premium with no policy"):
        health(*case)
    review["other_adjustments"] = 620
    assert health(*case) == {}
    del review["other_adjustments"]
    with pytest.raises(ValueError, match="apart from lines"):
        health(*case)


def test_a_premium_is_not_deducted_again_in_california(case):
    # Itemizing for California beside the federal standard deduction is common.
    result, _, _, settled = case
    for section in ({"medical_expenses": 1200, "use_itemized": True}, {"medical_deductible": 700, "use_itemized": True}):
        result["schedule_ca_itemized"] = section
        with pytest.raises(ValueError, match="schedule_ca_itemized.medical_expenses"):
            health(*case)
    settled["inputs"]["health"]["other_medical"] = 500
    for section in ({"use_itemized": True}, {"medical_expenses": 1120, "use_itemized": True}):
        result["schedule_ca_itemized"] = section
        with pytest.raises(ValueError, match="schedule_ca_itemized.medical_expenses"):
            health(*case)
    result["schedule_ca_itemized"] = {"medical_expenses": 500, "use_itemized": True}
    assert health(*case)["schedule_1_line_17_health"] == 620
    from agents.lib.tax_computations import compute_ca_itemized
    assert compute_ca_itemized(1000, 1000, 2025, medical_expenses=500, ca_standard_deduction=1,
                               phaseout_threshold=5000)["medical_expenses"] == 500


def test_planning_inputs_cannot_hold_a_deducted_premium(case):
    # The planning tools price Schedule A again from these inputs.
    result = case[0]
    result["schedule_a"] = {"medical_expenses": None, "use_itemized": False, "inputs": {"medical_expenses": 1200}}
    with pytest.raises(ValueError, match="schedule_a.medical_expenses"):
        health(*case)


def test_a_form_1095a_policy_is_a_marketplace_policy(case):
    ledger = case[2]
    ledger[0] = replace(ledger[0], form_type="1095-A")
    with pytest.raises(ValueError, match="Form 1095-A"):
        health(*case)


def test_a_credit_answer_that_is_not_true_or_false_is_refused(case):
    case[1]["flags"] = {"claims_premium_tax_credit": "nope"}
    with pytest.raises(ValueError, match="true or false") as refusal:
        health(*case)
    assert "nope" not in str(refusal.value)


def test_other_medical_costs_need_a_schedule_a_only_when_it_is_used(case):
    result, _, _, settled = case
    settled["inputs"]["health"]["other_medical"] = 500
    assert health(*case)["schedule_1_line_17_health"] == 620
    result["schedule_a"] = {"medical_expenses": None, "use_itemized": False, "inputs": {"medical_expenses": 0}}
    assert health(*case)["schedule_1_line_17_health"] == 620
    for used in ({"use_itemized": True}, {"medical_expenses": 1120}):
        result["schedule_a"] = {"medical_expenses": 0, "use_itemized": False, **used}
        with pytest.raises(ValueError, match="schedule_a.medical_expenses"):
            health(*case)


def test_only_the_policy_holders_own_income_narrows_the_form(case):
    _, profile, _, settled = case
    spouse = dict(line_13_deductible_half=1000, other_net_profit=20000, approved_form_4361=False)
    settled["by_owner"]["spouse"] = spouse
    profile["flags"] = {"lives_abroad": True}
    assert health(*case)["schedule_1_line_17_health"] == 620
    profile["flags"]["claims_foreign_earned_income_exclusion"] = True
    with pytest.raises(ValueError, match="separately"):
        health(*case)
    del profile["flags"]["claims_foreign_earned_income_exclusion"]
    for field, value in (("other_net_profit", 1), ("approved_form_4361", True)):
        owner = settled["by_owner"]["primary"]
        settled["by_owner"]["primary"] = {**owner, field: value}
        with pytest.raises(ValueError, match="separately"):
            health(*case)
        settled["by_owner"]["primary"] = owner
