"""The year-end page and the Roth ladder beside a Marketplace plan: the premium tax credit ends at an income, and no row holds it."""

import copy

import pytest

from agents.lib import roth_ladder, scenario
from tests import test_scenario_social_security as retired
from tests.test_year_end_business import DAY, FAMILY, LAW, _start

CREDIT = {"has_marketplace_insurance": True, "has_advance_premium_credit": True, "claims_premium_tax_credit": True}
LINES = {"contiguous": {"rows": [15650, 21150, 26650, 32150, 37650, 43150, 48650, 54150], "each_additional": 5500},
         "alaska": {"rows": [19550], "each_additional": 6880}, "hawaii": {"rows": [17990], "each_additional": 6330}}


def _law(lines=LINES):
    law = copy.deepcopy(LAW)
    law["federal"]["premium_tax_credit"] = {"poverty_lines": lines}
    return law


def _family(state="CA", dependents=0, status="MFJ", **flags):
    return copy.deepcopy(FAMILY) | {"filing_status": status, "flags": CREDIT | flags, "address": {"state": state}, "dependents": [{}] * dependents}


@pytest.mark.parametrize("family, limit", [
    (_family(status="Single"), 62600), (_family(), 84600), (_family(dependents=2), 128600), (_family(dependents=8), 4 * (54150 + 2 * 5500)),
    (_family("AK", status="Single"), 78200), (_family("HI", dependents=1), 4 * (17990 + 2 * 6330))])
def test_the_credit_ends_at_four_times_the_poverty_line_of_the_family(family, limit):
    """Tables 1-1 to 1-3 of the 2026 Form 8962 instructions."""
    assert scenario.health_credit_facts(family, _law(), 2026)["limit"] == limit


def test_no_credit_no_word_and_no_end_from_2021_to_2025():
    assert scenario.health_credit_facts(_family(has_marketplace_insurance=False, has_advance_premium_credit=False, claims_premium_tax_credit=False),
                                        _law(), 2026) is None
    assert scenario.health_credit_facts(_family(has_advance_premium_credit=False, claims_premium_tax_credit=False), _law(), 2026) is None
    assert scenario.health_credit_end(scenario.health_credit_facts(_family(), _law(), 2025)) == ""
    unanswered = scenario.health_credit_facts(_family(has_advance_premium_credit=None, claims_premium_tax_credit=None), LAW, 2026)
    assert "four times the poverty line there is no credit" in scenario.health_credit_end(unanswered)
    with pytest.raises(scenario.ScenarioError):
        scenario.health_credit_facts(_family(has_advance_premium_credit="yes"), _law(), 2026)


def _page(family, *incomes, of_dependents=0, **start):
    moves = [{"name": f"Move {number}", "changes": {"roth_conversion": income} if income > 0 else {"deduction": income}, "by": "2026-12-31",
              "later": "x", "cash": 0, "state_follows": True} for number, income in enumerate(incomes, 1)]
    result = _start()
    result["form_1040"].update({"line_2a_tax_exempt_interest": 0} | start)
    if of_dependents is not None:
        result["form_8962"] = {"line_2b_dependents_modified_agi": of_dependents}
    return scenario.render_year_end(scenario.build_year_end(result, family, _law(), 2026, moves, DAY))


def _room():
    """A family that starts below its line, and how far below."""
    before = _start()["form_1040"]["line_11_agi"]
    people = next(count for count in range(20) if scenario.health_credit_facts(_family(dependents=count), _law(), 2026)["limit"] > before)
    family = _family(dependents=people)
    return family, round(scenario.health_credit_facts(family, _law(), 2026)["limit"] - before, 2)


def test_the_page_says_when_the_moves_go_over_the_line():
    family, room = _room()
    below, over = _page(family, room), _page(family, room + 1)
    assert "It does not go over that line." in below and "Alone, this goes" not in below
    assert "**Together they go over that line and lose the credit.**" in over and "loses the credit:** Move 1." in over
    assert "premium tax credit" not in _page(copy.deepcopy(FAMILY), room + 1)


def test_a_deduction_beside_it_does_not_hide_a_move_that_goes_over():
    family, room = _room()
    page = _page(family, room + 1000, -2000)
    assert "loses the credit:** Move 1." in page and "It does not go over that line." in page


def test_a_household_that_starts_over_the_line():
    family, room = _room()
    exempt = {"line_2a_tax_exempt_interest": room + 1000}  # it counts, although it is not in the adjusted gross income
    back = "**That brings it back to that line or below it, which can save the whole credit.**"
    assert back in _page(family, -1000, **exempt)
    assert "**It stays over that line, so there is no credit.**" in _page(family, -999, **exempt)
    hidden = _page(family, -2000, 5000, **exempt)
    assert "can save the whole credit:** Move 1." in hidden and "**It stays over that line" in hidden and back not in hidden


def test_a_start_without_tax_exempt_interest_gets_no_all_clear():
    """A projection never writes line 2a. More income can only break the line, so that warning stays."""
    family, room = _room()
    below, over = (_page(family, income, line_2a_tax_exempt_interest=None) for income in (room, room + 1))
    assert "**Tax-exempt interest is not in it" in below and "does not go over" not in below
    assert "**Together they go over that line and lose the credit.**" in over


def test_the_income_of_a_dependent_counts():
    """Form 8962 line 3 is line 2a and line 2b together."""
    family, room = _room()
    below, over = (_page(family, room - 1000, of_dependents=income) for income in (1000, 1001))
    assert "It does not go over that line." in below and "**Together they go over that line and lose the credit.**" in over
    assert "**It stays over that line, so there is no credit.**" in _page(family, 1, of_dependents=room + 1)


def test_a_start_without_the_income_of_a_dependent_gets_no_all_clear():
    family, room = _room()
    below, over = (_page(family, income, of_dependents=None) for income in (room, room + 1))
    assert "It does not go over that line." not in below and "Without such income it does not go over that line." in below
    assert "**Together they go over that line and lose the credit.**" in over
    back = _page(family, -1000, of_dependents=None, line_2a_tax_exempt_interest=room + 1000)
    assert "can save the whole credit" not in back and "Without such income it comes back to that line or below it." in back


def test_a_household_without_dependents_needs_no_answer_about_them():
    page = _facts(50000, 1)
    assert "It does not go over that line." in page and "dependent who must file" not in page


def _facts(start, change, limit=62600, known=True):
    row = {"name": "IRA", "household_change": change, "problem": ""}
    return "".join(scenario._health_insurance({"health_credit": {"people": 1, "dependents": 0, "ends": True, "limit": limit},
                                               "start_household_income": start, "dependent_income_known": False, "exempt_interest_known": known, "moves": [row], "together": row}))


def test_a_cent_of_rounding_does_not_lose_the_credit():
    assert 132000.14 - 3400.14 > 128600
    exact = _facts(132000.14, -3400.14, 128600)
    assert "**That brings it back" in exact and "can save the whole credit:** IRA." in exact
    assert "stays over" in _facts(132000.14, -3400.13, 128600)


def test_social_security_that_becomes_taxable_is_no_new_household_income():
    """All of the benefits count from the start, so 600 less of other income is 600 less, however much of the benefits is taxed."""
    start = retired.baseline()
    changed = retired.report(start, {"ira_distribution": -600}).diff.delta_agi
    price = scenario.move_pricer(start, retired.PROFILE, retired.LAW, 2026, retired.TODAY)
    moved = price([{"changes": {"ira_distribution": -600}, "state_follows": False, "is_deduction": True}])
    assert changed < -600 and moved["agi_change"] == changed and moved["household_change"] == -600
    lines = {"line_11_agi": 50325, "line_6a_social_security": 30000, "line_6b_taxable_ss": 16825}
    assert scenario._household_income({"form_1040": lines}) == 63500 and "stays over" in _facts(63500, -600)


def test_the_empty_row_of_the_template_is_no_person():
    family = _family(status="Single") | {"dependents": [{"_template_placeholder": True}]}
    assert scenario.health_credit_facts(family, _law(), 2026)["limit"] == 62600
    with pytest.raises(scenario.ScenarioError, match="confirmed dependent list"):
        scenario.health_credit_facts(family | {"dependents": "two"}, _law(), 2026)


def test_the_roth_ladder_names_the_same_line():
    def warning(family):
        return roth_ladder.build_ladder(_start(), family, _law(), 2026, max_amount=1000, step=1000, name="r", today=DAY).marketplace_credit_warning
    assert "Above a household income of $84,600 (four times the poverty line, tax family of 2)" in warning(_family(lives_abroad=False))
    assert warning(copy.deepcopy(FAMILY)) is None
