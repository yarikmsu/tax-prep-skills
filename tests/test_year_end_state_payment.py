"""California tax still to pay for the year, paid by December 31: a filer who itemizes deducts it a year earlier.

The expected saving is always two whole projections, before and after the payment. Publication 17: an estimated payment is deductible in
the year it is made, and only with a reasonable basis for it."""
import math

import pytest

from agents.lib import scenario
from tests.test_projected_baseline import DAY
from agents.lib.projection.exposure import projected_result
from tests.test_projected_california import _report
from tests.test_year_end_itemizer import FAMILY, LAW, _page, _price, _separate, _start

PAY = {"name": "Pay the last California estimate in December", "changes": {"state_income_tax": -2000}, "by": "2026-12-31", "cash": 2000,
       "state_income_tax_confirmed": True, "later": "2027 has no such payment to deduct in January."}


def _left(start):
    """What the projection shows as California tax still to pay."""
    state = start["projected_state"]
    return round(state["tax"] - state["inputs"]["state_withholding"] - state["inputs"]["estimated_state_paid"], 2)


@pytest.mark.parametrize("case, start, federal_moves", [
    ("under the federal limit", {}, True),
    ("over the federal limit", {"state_local_income_taxes": 38000}, False),
    ("the limit is reached on the way", {"state_local_income_taxes": 33000}, True),
    ("the payment tips the choice", {"mortgage_interest": 16500}, True),
    ("under the standard deduction", {"mortgage_interest": 1000}, False),
    ("a larger sales tax was chosen", {"state_local_income_taxes": 0, "state_local_sales_taxes": 9000}, False),
    ("a part of the payment passes the sales tax", {"state_local_income_taxes": 8000, "state_local_sales_taxes": 9000}, True),
])
def test_a_december_payment_saves_what_a_whole_new_projection_saves(case, start, federal_moves):
    before = _start(**start)
    after = _start(**{**start, "state_local_income_taxes": start.get("state_local_income_taxes", 9000) + 2000})
    report = _price({"state_income_tax": -2000}, before)
    federal = after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"]
    assert report.diff.delta_total_tax == pytest.approx(federal, abs=.02) and (federal < 0) is federal_moves, case
    assert report.diff.delta_agi == 0
    # California gives no deduction for its own income tax.
    assert report.state_effect["modeled"] and report.state_effect["delta_total_tax"] == 0


def test_the_payment_is_held_to_what_is_still_to_pay():
    start = _start()
    left = _left(start)
    assert left > 2000 and _price({"state_income_tax": -left}, start).diff.delta_total_tax < 0
    # A payment is made in whole dollars.
    _price({"state_income_tax": -float(int(left) + 1)}, start)
    with pytest.raises(scenario.ScenarioError, match=f"{int(left) + 1:,}"):
        _price({"state_income_tax": -(int(left) + 2)}, start)


def test_a_sep_ira_leaves_less_to_pay():
    start = _start(more={"self_employment_net": 60000, "business_owner_ss_wages": 0})
    saved = -_price({"sep_ira": -5000}, start).state_effect["delta_total_tax"]
    most = int(_left(start) - saved) + 1
    assert saved > 200
    _price({"sep_ira": -5000, "state_income_tax": -most}, start)
    with pytest.raises(scenario.ScenarioError, match="still to pay"):
        _price({"sep_ira": -5000, "state_income_tax": -(most + 1)}, start)


def test_a_short_term_loss_leaves_less_to_pay():
    start = _start()
    saved = -_price({"short_term_gain": -3000}, start).state_effect["delta_total_tax"]
    most = int(_left(start) - saved) + 1
    _price({"short_term_gain": -3000, "state_income_tax": -most}, start)
    with pytest.raises(scenario.ScenarioError, match="still to pay"):
        _price({"short_term_gain": -3000, "state_income_tax": -(most + 1)}, start)


def test_estimates_already_paid_leave_less_to_pay():
    start = _start()
    start["projected_state"]["inputs"]["estimated_state_paid"] = _left(start) - 1000
    assert _left(start) == 1000 and _price({"state_income_tax": -1000}, start).diff.delta_total_tax < 0
    with pytest.raises(scenario.ScenarioError, match="1,000"):
        _price({"state_income_tax": -1001}, start)


def test_other_changes_of_the_run_move_what_is_still_to_pay():
    start = _start()
    more = int(_left(start)) + 1500
    with pytest.raises(scenario.ScenarioError, match="still to pay"):
        _price({"state_income_tax": -more}, start)
    assert _price({"state_income_tax": -more, "ira_distribution": 30000}, start).state_effect["delta_total_tax"] > 1500
    less = int(_left(start)) - 100
    _price({"state_income_tax": -less}, start)
    with pytest.raises(scenario.ScenarioError, match="still to pay"):
        _price({"state_income_tax": -less, "ira_distribution": -10000}, start)


def test_a_raise_brings_its_withholding():
    """The employer withholds on the new pay, so the raise leaves what is still to pay as it is."""
    start = _start()
    most = int(_left(start)) + 1
    assert _price({"state_income_tax": -most, "wages": 20000}, start).state_effect["modeled"]
    with pytest.raises(scenario.ScenarioError, match="still to pay") as stop:
        _price({"state_income_tax": -(most + 1), "wages": 20000}, start)
    assert "pay cut" not in str(stop.value)


def test_a_pay_cut_does_not_count_on_less_withholding():
    """An employer can withhold the same on the last paycheck. Then the tax falls and the withholding does not."""
    start = _start()
    saved = -_price({"wages": -10000}, start).state_effect["delta_total_tax"]
    most = math.ceil(_left(start) - saved)
    assert saved > 500 and most > 0
    _price({"state_income_tax": -most, "wages": -10000}, start)
    with pytest.raises(scenario.ScenarioError, match="still to pay") as stop:
        _price({"state_income_tax": -(most + 1), "wages": -10000}, start)
    assert "pay cut" in str(stop.value) and "take it off this list" in str(stop.value)


def test_new_income_beside_a_pay_cut_leaves_the_tax_as_it_is():
    """The deferral and the conversion take each other's place, so California's tax stays, and so does the withholding."""
    start = _start(wages=140000)
    tax = start["projected_state"]["tax"]
    cut = {"wages": -24500}
    start["projected_state"]["inputs"]["state_withholding"] = tax - 1000
    most = 1000
    whole = {**cut, "ira_distribution": 24500}
    assert _price(whole, start).state_effect["delta_total_tax"] == 0
    _price({**whole, "state_income_tax": -most}, start)
    with pytest.raises(scenario.ScenarioError, match="still to pay"):
        _price({**whole, "state_income_tax": -(most + 1)}, start)


@pytest.mark.parametrize("key", ["property_tax", "mortgage_interest", "cash_gift"])
def test_a_saving_that_california_may_give_is_not_paid_as_tax(key):
    """With no California itemized total, nobody knows if another payment of the run counts there. The limit takes it as counted."""
    start = _start(state=0, average_mortgage_balance=480000)
    most = int(_left(start)) + 1
    _price({"state_income_tax": -most}, start)
    with pytest.raises(scenario.ScenarioError, match="no California itemized total"):
        _price({"state_income_tax": -most, key: -3000}, start)
    saved = -_price({"ira_distribution": -3000}, start).state_effect["delta_total_tax"]
    _price({"state_income_tax": -int(most - saved), key: -3000}, start)


@pytest.mark.parametrize("key", ["state_income_tax", "property_tax"])
@pytest.mark.parametrize("room", [None, 5000])
def test_a_payment_and_a_gift_can_reach_the_itemized_deduction_together(key, room):
    """Beside the standard deduction 2,000 of the gift counts. With the payment the couple itemizes, and more of it does."""
    start = _start(state=0, mortgage_interest=13000)
    start["minimum_tax_room"] = room
    both = _price({key: -5000, "cash_gift": -4000}, start)
    more = {"state_income_tax": {"state_local_income_taxes": 14000}, "property_tax": {"real_estate_taxes": 11000}}[key]
    after = _start(state=0, mortgage_interest=13000, charitable_cash=4000, more={"charitable_cash_gifts": 4000}, **more)
    assert both.diff.delta_total_tax == pytest.approx(
        after["form_1040"]["line_24_total_tax"] - start["form_1040"]["line_24_total_tax"], abs=.02)
    assert both.scenario_outcome.taxable_income < start["form_1040"]["line_15_taxable_income"] - 2000


def test_a_washingtonian_can_owe_another_state():
    start = _start()
    del start["projected_state"]
    works_in_oregon = {**FAMILY, "address": {"state": "WA"}, "flags": {**(FAMILY.get("flags") or {}), "has_nonresident_source_income": True}}
    report = scenario.build_report(start, works_in_oregon, LAW, 2026, "s", {"state_income_tax": -2000}, None, DAY)
    assert report.diff.delta_total_tax < 0


def test_a_deduction_that_california_does_not_allow_leaves_the_tax_to_pay():
    start = _start()
    most = int(_left(start)) + 1
    hsa = {"name": "Fill the HSA", "changes": {"deduction": -4000}, "state_follows": False, "by": "2027-04-15", "cash": 4000, "later": "None."}
    ira = {**hsa, "name": "An IRA", "state_follows": True}
    pay = {**PAY, "changes": {"state_income_tax": -most}, "cash": most}
    page = _page(pay, hsa, start=start)
    assert page["together"]["total"] is not None and page["together"]["state"] == 0
    page = _page(pay, ira, start=start)
    assert page["together"]["total"] is None and "still to pay" in page["together"]["problem"]


@pytest.mark.parametrize("payment", [100, 25000])
def test_no_payment_is_priced_where_california_is_not(payment):
    """California counts a part of the interest only, and nothing here can tell which: what is still to pay is not known."""
    start = _start(average_mortgage_balance=1200000)
    with pytest.raises(scenario.ScenarioError, match="1,000,000"):
        _price({"state_income_tax": -payment, "mortgage_interest": -10}, start)
    assert _price({"state_income_tax": -100}, start).state_effect["modeled"]


@pytest.mark.parametrize("state", ["TX", "WA"])
def test_a_state_with_no_income_tax_takes_no_payment(state):
    start = _start()
    del start["projected_state"]
    with pytest.raises(scenario.ScenarioError, match="no income tax"):
        scenario.build_report(start, {**FAMILY, "address": {"state": state}}, LAW, 2026, "s", {"state_income_tax": -2000}, None, DAY)


def test_a_californian_needs_the_start_of_california():
    start = _start()
    del start["projected_state"]
    with pytest.raises(scenario.ScenarioError, match="no California start"):
        _price({"state_income_tax": -100}, start)


def test_a_tax_that_reads_high_is_no_basis_for_a_payment():
    """Without the exemption credits the projection's tax is too high, and so is what it leaves to pay."""
    start = _start()
    assert start["projected_state"]["exemption_left_out"] is False
    without = projected_result(_report(LAW, last=None, wages=240000, itemized_deductions=None, state_itemized_deductions=30000,
                                       schedule_a_inputs=start["schedule_a"]["inputs"], state_itemized_cut_included=False), FAMILY, None)
    assert without["projected_state"]["exemption_left_out"] is True
    del start["projected_state"]["exemption_left_out"]
    for one in (start, without):
        with pytest.raises(scenario.ScenarioError, match="exemption credits"):
            _price({"state_income_tax": -100}, one)


def test_nothing_is_priced_where_a_refund_is_due():
    start = _start()
    start["projected_state"]["inputs"]["state_withholding"] = start["projected_state"]["tax"] + 500
    with pytest.raises(scenario.ScenarioError, match="nothing"):
        _price({"state_income_tax": -100}, start)


def test_the_payment_needs_no_itemized_total_of_california():
    effect = _price({"state_income_tax": -2000}, _start(state=0)).state_effect
    assert effect["modeled"] and effect["delta_total_tax"] == 0 and "itemized total" not in str(effect["limitations"])


def test_a_state_that_is_not_priced_leaves_the_check_to_the_question():
    start = _start()
    del start["projected_state"]
    report = scenario.build_report(start, {**FAMILY, "address": {"state": "CO"}}, LAW, 2026, "s", {"state_income_tax": -2000}, None, DAY)
    assert report.diff.delta_total_tax < 0 and not report.state_effect["modeled"]
    [limitation] = report.state_effect["limitations"]
    assert "never in `other_income`" in limitation and "`schedule_a_inputs` only" in limitation


def test_it_adds_to_a_property_tax_under_one_limit():
    before = _start(state_local_income_taxes=31000)
    both = _price({"state_income_tax": -2000, "property_tax": -3000}, before)
    after = _start(state=33000, state_local_income_taxes=33000, real_estate_taxes=9000)
    federal = after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"]
    assert both.diff.delta_total_tax == pytest.approx(federal, abs=.02)
    assert both.state_effect["delta_total_tax"] == pytest.approx(
        after["projected_state"]["tax"] - before["projected_state"]["tax"], abs=.02)


def test_the_minimum_tax_takes_no_deduction_for_it():
    start = _start()
    saved = -_price({"state_income_tax": -2000}, start).diff.delta_total_tax
    for room, fits in ((saved, True), (saved - .02, False)):
        start["minimum_tax_room"] = round(room, 2)
        if fits:
            assert _price({"state_income_tax": -2000}, start).diff.delta_total_tax == -saved
        else:
            with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
                _price({"state_income_tax": -2000}, start)


def test_it_does_not_count_as_a_deduction_of_the_minimum_tax():
    """With a pay rise the test takes the most that this tax can grow, and the payment does not lower it."""
    start, moves = _start(), {"state_income_tax": -2000, "ira_distribution": 1000}
    whole = _price(moves, start)
    needed = whole.base_outcome.tax_before_credits - whole.scenario_outcome.tax_before_credits + .42 * 1000
    for room, fits in ((needed + .01, True), (needed - .02, False)):
        start["minimum_tax_room"] = round(room, 2)
        if fits:
            assert _price(moves, start).diff == whole.diff
        else:
            with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
                _price(moves, start)


def test_the_minimum_tax_allows_only_what_the_gift_beside_it_gives():
    """The first 0.5% of 252,357.63 saves nothing, and the cut at the top rate takes 2/37 of the other 2,738.21. A gift of 4,000 lowers the
    minimum tax by 26% of 2,590.20, and the payment by nothing."""
    start, moves = _start(), {"state_income_tax": -2000, "cash_gift": -4000}
    whole = _price(moves, start)
    assert start["form_1040"]["line_11_agi"] == 252357.63
    needed = whole.base_outcome.tax_before_credits - whole.scenario_outcome.tax_before_credits - .26 * 2590.2
    for room, fits in ((needed + .01, True), (needed - .02, False)):
        start["minimum_tax_room"] = round(room, 2)
        if fits:
            assert _price(moves, start).diff == whole.diff
        else:
            with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
                _price(moves, start)


def test_a_separate_filer_gets_no_price_for_a_changed_choice():
    standard = _separate(1000, 0)[3]
    start, profile, law, _ = _separate(standard - 500, 0)
    start["projected_state"]["inputs"]["state_withholding"] = 0
    with pytest.raises(scenario.ScenarioError, match="same choice as the spouse"):
        scenario.build_report(start, profile, law, 2026, "s", {"state_income_tax": -1500}, None, DAY)


def test_the_page_asks_if_the_tax_is_owed():
    for answer in (None, False, "yes"):
        [row] = _page({**PAY, "state_income_tax_confirmed": answer})["moves"]
        assert not row["ready"]
        for word in ("still owe", "refund", "state_local_income_taxes", "withh"):
            assert word in str(row["missing"]), word
    page = _page(PAY)
    assert page["moves"][0]["ready"] and page["moves"][0]["answers"] == {"state_income_tax_confirmed": True}
    assert page["together"]["state"] == 0 and page["together"]["federal"] < 0
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**PAY, "by": "2027-01-15"})
    with pytest.raises(scenario.ScenarioError, match="state_income_tax_confirmed"):
        _page({**PAY, "changes": {"wages": -100}})


def test_a_move_that_makes_the_tax_can_hold_its_payment():
    """A conversion adds California tax. Alone, the payment is more than what is still to pay."""
    more = int(_left(_start())) + 1500
    convert = {"name": "Convert to Roth", "changes": {"roth_conversion": 30000}, "by": "2026-12-31", "cash": 0, "later": "No tax later."}
    pay = {**PAY, "changes": {"state_income_tax": -more}, "cash": more}
    page = _page(convert, pay)
    alone = next(row for row in page["moves"] if row["name"] == PAY["name"])
    assert alone["total"] is None and "one move" in alone["problem"] and page["together"]["total"] is not None
    whole = _page({**convert, "changes": {**convert["changes"], **pay["changes"]}, "state_income_tax_confirmed": True})
    assert whole["moves"][0]["ready"] and whole["together"]["total"] == page["together"]["total"]


def test_the_page_says_each_thing_once():
    """A note of the page and the same note of one move, or of all moves together, are one paragraph."""
    more = int(_left(_start())) + 1500
    for moves in ([PAY], [PAY, {"name": "Convert to Roth", "changes": {"roth_conversion": 3000}, "by": "2026-12-31", "cash": 0, "later": "No tax later."}],
                  [PAY, {**PAY, "name": "Pay too much", "changes": {"state_income_tax": -more}}]):
        lines = [line.strip() for line in scenario.render_year_end(_page(*moves)).splitlines() if line.strip().startswith("- ")]
        assert len(lines) == len(set(lines)) and scenario.STATE_TAX_NOTE in lines


def test_the_page_says_what_the_payment_does():
    for text in (str(_page(PAY)["notes"]), scenario.render_markdown(_price({"state_income_tax": -2000}))):
        for word in ("next year's deduction", "minimum tax", "December 31", "refund"):
            assert word in text, word


@pytest.mark.parametrize("case, message", [
    ("only a total", "schedule_a_inputs"), ("a finished return", "projection"), ("above zero", "below zero"), ("stacked", "stacked"),
])
def test_a_payment_that_cannot_be_priced_is_refused(case, message):
    start, amount, base = _start(), -500, None
    if case == "only a total":
        start["schedule_a"] = {"use_itemized": True, "itemized_total": 40000}
    elif case == "a finished return":
        del start["meta"]["projected_as_of"]
    elif case == "above zero":
        amount = 500
    else:
        base = scenario._report_to_dict(_price({"wages": -100}, start))
    with pytest.raises(scenario.ScenarioError, match=message):
        _price({"state_income_tax": amount}, start, base=base)
