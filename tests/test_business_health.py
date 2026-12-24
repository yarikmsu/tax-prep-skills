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
    with pytest.raises(ValueError, match="974"):
        health(*case)
    ledger.append(replace(_source("974", "primary", pub_974_eligible_premiums=400),
                          source_form={"tax_year": 2025}))
    policy = settled["inputs"]["health"]["policies"][0]
    policy.update(marketplace=True, coordination_reviewed=True, worksheet="974",
                  reviewed_8962=dict(result["form_8962"]))
    settled["inputs"]["remaining_adjustments"] = 500
    assert health(*case)["health_by_trade"] == {"a": 400}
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


def test_marketplace_statement_without_advance_credit_requires_review(case):
    _, _, ledger, _ = case
    ledger.append(replace(_source("exchange", "primary"), form_type="1095-A"))
    with pytest.raises(ValueError, match="974"):
        health(*case)
