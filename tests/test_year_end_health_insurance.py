"""The year-end page and the Roth ladder beside a Marketplace plan: the premium tax credit ends at an income, and no row holds it."""

import copy

import pytest

from agents.lib import roth_ladder, scenario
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


def _page(income_added, family, law):
    move = {"name": "Convert", "changes": {"roth_conversion": income_added}, "by": "2026-12-31", "later": "x", "cash": 0}
    return scenario.render_year_end(scenario.build_year_end(_start(), family, law, 2026, [move], DAY))


def test_the_page_says_when_the_moves_go_over_the_line():
    before = scenario._get(_start(), "form_1040.line_11_agi", default=None)
    people = next(count for count in range(20) if scenario.health_credit_facts(_family(dependents=count), _law(), 2026)["limit"] > before)
    family = _family(dependents=people)
    room = scenario.health_credit_facts(family, _law(), 2026)["limit"] - before
    assert "go over that line" not in _page(room, family, _law()) and "is not in these figures" in _page(room, family, _law())
    assert "**The moves together go over that line" in _page(room + 1, family, _law())
    assert "premium tax credit" not in _page(room + 1, copy.deepcopy(FAMILY), _law())


def test_the_roth_ladder_names_the_same_line():
    def warning(family):
        return roth_ladder.build_ladder(_start(), family, _law(), 2026, max_amount=1000, step=1000, name="r", today=DAY).marketplace_credit_warning
    assert "Above a household income of $84,600 (four times the poverty line, tax family of 2)" in warning(_family(lives_abroad=False))
    assert warning(copy.deepcopy(FAMILY)) is None
