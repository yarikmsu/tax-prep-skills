"""December moves of a filer who itemizes: a property tax bill paid early, and a gift.

The expected saving is always two whole projections, before and after the move."""
import pytest

from agents.lib import scenario
from agents.lib.projection.exposure import projected_result
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY, _schedule_a
from tests.test_projected_california import LAST, _report
from tests.test_year_end_business import COST
from tests.test_year_end_gift import LAW

TAX = {"name": "Pay the second half of the property tax", "changes": {"property_tax": -6000}, "by": "2026-12-31", "cash": 6000,
       "property_tax_confirmed": True, "later": "Next year's deduction is smaller by the same amount."}
GIFT = {"name": "Give to the food bank", "changes": {"cash_gift": -4000}, "by": "2026-12-31", "cash": 4000, "gift_is_new": True,
        "later": "Nothing changes."}
HOME = {"mortgage_interest": 24000, "real_estate_taxes": 6000, "state_local_income_taxes": 9000}


def _start(state=30000, wages=240000, law=LAW, more=None, **expenses):
    """`state`: California's own itemized total."""
    return projected_result(_report(
        law, wages=wages, itemized_deductions=None, schedule_a_inputs=_schedule_a(wages, **{**HOME, **expenses}),
        state_itemized_deductions=state, state_itemized_cut_included=False, **(more or {})), FAMILY, LAST)


def _price(changes, start=None, law=LAW, base=None):
    return scenario.build_report(start or _start(), FAMILY, law, 2026, "s", changes, base, DAY)


def _page(*moves, start=None):
    return scenario.build_year_end(start or _start(), FAMILY, LAW, 2026, list(moves), DAY)


def _saves(report, before, after):
    federal = after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"]
    state = after["projected_state"]["tax"] - before["projected_state"]["tax"]
    assert report.diff.delta_total_tax == pytest.approx(federal, abs=.02)
    assert report.state_effect["delta_total_tax"] == pytest.approx(state, abs=.02)
    assert report.diff.delta_agi == 0
    return federal, state


@pytest.mark.parametrize("case, start, federal_moves", [
    ("under the federal limit", {}, True),
    ("over the federal limit", {"state_local_income_taxes": 38000}, False),
    ("the limit is reached on the way", {"state_local_income_taxes": 31000}, True),
    ("California cuts the total", {"wages": 330000}, True),
    ("only California itemizes", {"mortgage_interest": 9000, "state": 15000}, False),
    ("the tax tips the choice", {"mortgage_interest": 12000, "state": 18000}, True),
    ("under both standard deductions", {"mortgage_interest": 1000, "state": 7000, "state_local_income_taxes": 0}, False),
])
def test_a_property_tax_saves_what_a_whole_new_projection_saves(case, start, federal_moves):
    before = _start(**start)
    after = _start(**{**start, "state": start.get("state", 30000) + 6000, "real_estate_taxes": 12000})
    federal, state = _saves(_price({"property_tax": -6000}, before), before, after)
    assert (federal < 0) is federal_moves and state < 0, case


@pytest.mark.parametrize("case, start, gift", [
    ("above the first 0.5% of income", {"charitable_cash": 3000}, 4000),
    ("the first 0.5% saves nothing", {}, 4000),
    ("only California itemizes", {"mortgage_interest": 9000, "state": 15000}, 1500),
    ("the gift tips the choice", {"mortgage_interest": 12500, "state": 18500}, 9000),
])
def test_a_gift_of_an_itemizer_saves_what_a_whole_new_projection_saves(case, start, gift):
    before = _start(**start)
    # Beside the standard deduction only the first 2,000 of a couple's gifts count.
    more = {"charitable_cash_gifts": start.get("charitable_cash", 0) + gift}
    after = _start(**{**start, "state": start.get("state", 30000) + gift, "more": more,
                      "charitable_cash": start.get("charitable_cash", 0) + gift})
    federal, state = _saves(_price({"cash_gift": -gift}, before), before, after)
    assert federal < 0 and state < 0, case


def test_the_two_moves_share_one_deduction():
    before = _start()
    after = _start(state=40000, real_estate_taxes=12000, charitable_cash=4000)
    _saves(_price({"property_tax": -6000, "cash_gift": -4000}, before), before, after)
    page = _page(TAX, GIFT, start=before)
    assert all(row["ready"] for row in page["moves"]), page
    assert page["together"]["federal"] == _price({"property_tax": -6000, "cash_gift": -4000}, before).diff.delta_total_tax


def test_an_earlier_gift_uses_up_the_limit_of_the_standard_side():
    """2,000 beside the standard 30,000, never 1,500 and 1,000. More pay raises the 0.5% floor, so 32,434 itemized
    (34,288 less 2/37) is close to both."""
    def start(gift, pay):
        return _start(mortgage_interest=18150, charitable_cash=gift, more={"charitable_cash_gifts": gift, "other_income": pay}, state=30000 + gift)
    before, after = start(1500, 0), start(2500, 20000)
    assert before["schedule_a"]["use_itemized"] and after["schedule_a"]["use_itemized"] and after["schedule_a"]["itemized_total"] < 32500
    report = _price({"cash_gift": -1000, "other_income": 20000}, before)
    assert report.scenario_outcome.taxable_income == after["form_1040"]["line_15_taxable_income"]


def test_a_gift_over_the_limit_of_a_standard_filer_is_refused():
    """4,000 more leaves the total under the standard deduction, where 2,000 counts."""
    with pytest.raises(scenario.ScenarioError, match=r"at most \$2,000 beside"):
        _price({"cash_gift": -4000}, _start(mortgage_interest=5000))


def _held(**changes):
    start = _start()
    start.update(changes)
    return start


@pytest.mark.parametrize("key", ["property_tax", "cash_gift"])
@pytest.mark.parametrize("case, message", [
    ("only a total", "schedule_a_inputs"), ("no Schedule A", "schedule_a_inputs"), ("a finished return", "projection"),
    ("above zero", "below zero"), ("stacked", "stacked"), ("tax cannot be worked again", "schedule_a_inputs"),
])
def test_a_move_that_cannot_be_priced_is_refused(key, case, message):
    start, amount, base = _start(), -500, None
    if case == "only a total":
        start["schedule_a"] = {"use_itemized": True, "itemized_total": 40000}
    elif case == "no Schedule A":
        if key == "cash_gift":
            pytest.skip("the standard deduction takes a gift")
        del start["schedule_a"]
    elif case == "a finished return":
        del start["meta"]["projected_as_of"]
    elif case == "above zero":
        amount = 500
    elif case == "stacked":
        base = scenario._report_to_dict(_price({"wages": -100}, start))
    else:
        start["schedule_a"]["inputs"]["investment_interest"] = 1000
        with pytest.raises(scenario.ScenarioError, match=message):
            _price({key: amount, "wages": -100}, start)
        return
    with pytest.raises(scenario.ScenarioError, match=message):
        _price({key: amount}, start, base=base)


def test_a_filer_with_the_alternative_minimum_tax_gets_no_price_for_a_property_tax():
    """That tax takes no deduction for property tax, so the regular rate is too much."""
    start = _start()
    start["form_1040"]["line_17_schedule2_part1"] = 1500
    start["form_1040"]["line_24_total_tax"] += 1500
    with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
        _price({"property_tax": -6000}, start)
    assert _price({"cash_gift": -4000}, start).diff.delta_total_tax < 0


def test_a_worked_california_minimum_tax_is_not_guessed(monkeypatch):
    from agents.lib.projection import exposure
    monkeypatch.setattr(exposure, "_price_ca_amt", lambda *a, **k: 100.0)
    start = _start()
    effect = _price({"property_tax": -6000}, start).state_effect
    assert not effect["modeled"] and "minimum tax" in effect["limitations"][0]


def test_a_california_total_that_was_not_entered_is_said():
    effect = _price({"property_tax": -6000}, _start(state=0)).state_effect
    assert effect["delta_total_tax"] == 0 and "state_itemized_deductions" in str(effect["limitations"])
    assert "state_itemized_deductions" not in str(_price({"wages": -100}, _start(state=0)).state_effect["limitations"])


def test_gifts_over_half_of_the_income_get_no_california_price():
    """Half of the AGI of 252,357.63 is 126,178.81. Goods count too."""
    start = _start(charitable_cash=70000, charitable_noncash=25000, more={"schedule_a_charitable_limits_confirmed": True})
    assert _price({"cash_gift": -31000}, start).state_effect["modeled"]
    effect = _price({"cash_gift": -31500}, start).state_effect
    assert not effect["modeled"] and "half" in effect["limitations"][0]
    assert _price({"property_tax": -500}, _start(charitable_cash=127000)).state_effect["modeled"], "no new gift"


def test_the_page_asks_about_the_bill():
    for answer in (None, False, "yes"):
        [row] = _page({**TAX, "property_tax_confirmed": answer})["moves"]
        assert not row["ready"]
        for word in ("billed", "lender", "rental", "real_estate_taxes"):
            assert word in str(row["missing"]), word
    page = _page(TAX)
    assert page["moves"][0]["ready"] and page["moves"][0]["answers"] == {"property_tax_confirmed": True}
    with pytest.raises(scenario.ScenarioError, match="property_tax_confirmed"):
        _page({**GIFT, "property_tax_confirmed": True})
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**TAX, "by": "2027-01-15"})


def test_the_page_says_what_the_early_payment_does():
    for text in (str(_page(TAX)["notes"]), scenario.render_markdown(_price({"property_tax": -6000}))):
        for word in ("next year's deduction", "minimum tax", "already billed"):
            assert word in text, word
    assert "already billed" not in str(_page(GIFT)["notes"]) and COST["name"]
