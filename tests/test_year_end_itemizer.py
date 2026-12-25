"""December moves of a filer who itemizes: a property tax bill paid early, and a gift.

The expected saving is always two whole projections, before and after the move."""
import copy
import datetime

import pytest

from agents.lib import projection as P, scenario
from agents.lib.projection.exposure import AMT_HELD, projected_result
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY, _schedule_a
from tests.test_projected_california import LAST, _report
from tests.test_projection import _declared_standard
from tests.test_year_end_business import COST
from tests.test_year_end_gift import LAW

TAX = {"name": "Pay the second half of the property tax", "changes": {"property_tax": -6000}, "by": "2026-12-31", "cash": 6000,
       "property_tax_confirmed": True, "later": "Next year's deduction is smaller by the same amount."}
GIFT = {"name": "Give to the food bank", "changes": {"cash_gift": -4000}, "by": "2026-12-31", "cash": 4000, "gift_is_new": True,
        "later": "Nothing changes."}
HOME = {"mortgage_interest": 24000, "real_estate_taxes": 6000, "state_local_income_taxes": 9000}


LIMIT = {**LAST, "state": {**LAST["state"], "itemized_phaseout": {"single": 100000, "mfj": 200000}}}


def _start(state=30000, wages=240000, law=LAW, more=None, **expenses):
    """`state`: California's own itemized total."""
    return projected_result(_report(
        law, last=LIMIT, wages=wages, itemized_deductions=None, schedule_a_inputs=_schedule_a(wages, **{**HOME, **expenses}),
        state_itemized_deductions=state, state_itemized_cut_included=False, **(more or {})), FAMILY, LIMIT)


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
    ("under both standard deductions", {"mortgage_interest": 1000, "state": 10000, "state_local_income_taxes": 0}, False),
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


MORTGAGE = {"name": "Make the January mortgage payment", "changes": {"mortgage_interest": -2000}, "by": "2026-12-31", "cash": 4500,
            "mortgage_interest_confirmed": True, "later": "2027 holds one payment less."}


@pytest.mark.parametrize("case, start, federal_moves", [
    ("a small loan", {"average_mortgage_balance": 480000}, True),
    ("over the federal limit for a loan", {"average_mortgage_balance": 900000}, True),
    ("only California itemizes", {"average_mortgage_balance": 480000, "mortgage_interest": 9000, "state": 15000}, False),
    ("the interest tips the choice", {"average_mortgage_balance": 480000, "mortgage_interest": 16000, "state": 22000}, True),
])
def test_december_interest_saves_what_a_whole_new_projection_saves(case, start, federal_moves):
    """The federal return counts 750 of 900 at a loan of 900,000. California's own limit is 1,000,000."""
    before = _start(**start)
    after = _start(**{**start, "state": start.get("state", 30000) + 2000, "mortgage_interest": start.get("mortgage_interest", 24000) + 2000})
    federal, state = _saves(_price({"mortgage_interest": -2000}, before), before, after)
    assert (federal < 0) is federal_moves and state < 0, case


def test_a_loan_over_the_limit_of_california_leaves_its_part_open():
    for balance, modeled in ((1000000, True), (1000001, False)):
        effect = _price({"mortgage_interest": -2000}, _start(average_mortgage_balance=balance)).state_effect
        assert effect["modeled"] is modeled and ("1,000,000" in effect["limitations"][0]) is not modeled


def test_the_limit_of_california_is_half_for_a_separate_filer():
    for balance, modeled in ((500000, True), (500001, False)):
        start, profile, law, _ = _separate(40000, 50000, balance)
        effect = scenario.build_report(start, profile, law, 2026, "s", {"mortgage_interest": -2000}, None, DAY).state_effect
        assert effect["modeled"] is modeled and ("500,000" in effect["limitations"][0]) is not modeled


@pytest.mark.parametrize("balance", [None, 0, 0.0])
def test_the_interest_needs_the_balance_of_the_loan(balance):
    """Without it, or with a zero left in its place, Schedule A takes all of the interest, whatever the loan is."""
    with pytest.raises(scenario.ScenarioError, match="average_mortgage_balance"):
        _price({"mortgage_interest": -2000}, _start(average_mortgage_balance=balance))


def test_interest_lowers_the_minimum_tax_as_a_gift_does():
    start = _start(average_mortgage_balance=480000)
    whole = _price({"mortgage_interest": -2000}, start)
    needed = whole.base_outcome.tax_before_credits - whole.scenario_outcome.tax_before_credits + .26 * whole.diff.delta_taxable_income
    for room, fits in ((needed + .01, True), (needed - .02, False)):
        start["minimum_tax_room"] = round(room, 2)
        if fits:
            assert _price({"mortgage_interest": -2000}, start).diff == whole.diff
        else:
            with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
                _price({"mortgage_interest": -2000}, start)


def test_the_page_asks_what_the_mortgage_payment_holds():
    start = _start(average_mortgage_balance=480000)
    for answer in (None, False, "yes"):
        [row] = _page({**MORTGAGE, "mortgage_interest_confirmed": answer}, start=start)["moves"]
        assert not row["ready"]
        for word in ("until December 31", "principal", "Form 1098", "rental", "`mortgage_interest`", "state_itemized_deductions"):
            assert word in str(row["missing"]), word
    page = _page(MORTGAGE, start=start)
    assert page["moves"][0]["ready"] and page["moves"][0]["answers"] == {"mortgage_interest_confirmed": True}
    with pytest.raises(scenario.ScenarioError, match="mortgage_interest_confirmed"):
        _page({**TAX, "mortgage_interest_confirmed": True})
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**MORTGAGE, "by": "2027-01-01"}, start=start)
    for text in (str(page["notes"]), scenario.render_markdown(_price(MORTGAGE["changes"], start))):
        assert "one payment less" in text and "already billed" not in text
    assert "one payment less" not in str(_page(TAX)["notes"])


def test_all_three_moves_share_one_deduction():
    before = _start(average_mortgage_balance=480000)
    after = _start(average_mortgage_balance=480000, state=42000, real_estate_taxes=12000, charitable_cash=4000, mortgage_interest=26000)
    _saves(_price({"property_tax": -6000, "cash_gift": -4000, "mortgage_interest": -2000}, before), before, after)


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
        _price({"cash_gift": -4000}, _start(mortgage_interest=5000, state=0))


@pytest.mark.parametrize("inputs", [True, False])
def test_a_gift_over_the_federal_limit_still_counts_in_california(inputs):
    """2,000 beside the federal standard deduction, and all 5,000 on California's own total."""
    start = _start(mortgage_interest=5000, state=15000)
    if not inputs:
        start["schedule_a"] = {"use_itemized": False, "itemized_total": 0}
    capped, whole = _price({"cash_gift": -2000}, start), _price({"cash_gift": -5000}, start)
    assert whole.diff.delta_total_tax == capped.diff.delta_total_tax < 0
    after = _start(mortgage_interest=5000, state=20000)["projected_state"]["tax"]
    assert whole.state_effect["delta_total_tax"] == pytest.approx(after - start["projected_state"]["tax"], abs=.02)


def _held(**changes):
    start = _start()
    start.update(changes)
    return start


@pytest.mark.parametrize("key", ["property_tax", "mortgage_interest", "cash_gift"])
@pytest.mark.parametrize("case, message", [
    ("only a total", "schedule_a_inputs"), ("no Schedule A", "schedule_a_inputs"), ("a finished return", "projection"),
    ("above zero", "below zero"), ("stacked", "stacked"), ("tax cannot be worked again", "schedule_a_inputs"),
])
def test_a_move_that_cannot_be_priced_is_refused(key, case, message):
    start, amount, base = _start(average_mortgage_balance=480000), -500, None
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


def test_a_property_tax_stops_where_the_minimum_tax_starts():
    """That tax takes no deduction for property tax, so the regular tax can fall only to its level."""
    start = _start()
    saved = -_price({"property_tax": -6000}, start).diff.delta_total_tax
    for room, fits in ((saved, True), (saved - .02, False), (0, False)):
        start["minimum_tax_room"] = round(room, 2)
        if fits:
            assert _price({"property_tax": -6000}, start).diff.delta_total_tax == -saved
        else:
            with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
                _price({"property_tax": -6000}, start)


def test_added_income_does_not_hide_the_fall_from_a_property_tax():
    """20,000 more income can raise the minimum tax by 8,400, and the regular tax by about 6,000."""
    start, moves = _start(), {"property_tax": -6000, "ira_distribution": 20000}
    start["minimum_tax_room"] = 500
    with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
        _price(moves, start)
    start["minimum_tax_room"] = 9000
    assert _price(moves, start).diff.delta_total_tax > 0


def test_a_pay_cut_is_not_trusted_to_lower_the_minimum_tax():
    """Under its exemption that tax is zero already, so the whole fall of the regular tax needs room."""
    start, moves = _start(), {"property_tax": -6000, "wages": -20000}
    whole = _price(moves, start)
    fall = whole.base_outcome.tax_before_credits - whole.scenario_outcome.tax_before_credits
    start["minimum_tax_room"] = round(fall + .01, 2)
    assert _price(moves, start).diff == whole.diff
    start["minimum_tax_room"] = round(fall - 1, 2)
    with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
        _price(moves, start)


def test_a_gift_lowers_the_minimum_tax_less_than_a_high_regular_tax():
    """The gift counts for 26% there. Whatever its regular saving is above that needs room."""
    start = _start(charitable_cash=3000, wages=330000)
    whole = _price({"cash_gift": -20000}, start)
    over = whole.base_outcome.tax_before_credits - whole.scenario_outcome.tax_before_credits + .26 * whole.diff.delta_taxable_income
    assert over > 100
    for room, fits in ((over + .01, True), (over - .02, False)):
        start["minimum_tax_room"] = round(room, 2)
        if fits:
            assert _price({"cash_gift": -20000}, start).diff == whole.diff
        else:
            with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
                _price({"cash_gift": -20000}, start)


@pytest.mark.parametrize("other, rise", [({"property_tax": -6000}, 0), ({"ira_distribution": 1000}, 420)])
def test_only_the_part_of_a_gift_that_counts_lowers_the_minimum_tax(other, rise):
    """The first 0.5% of the income is taken off the gift, also beside another move."""
    start, moves = _start(), {"cash_gift": -4000, **other}
    alone = {key: value for key, value in other.items() if key != "property_tax"}
    counted = _price(alone, start).scenario_outcome.taxable_income - _price({**alone, "cash_gift": -4000}, start).scenario_outcome.taxable_income
    assert 2000 < counted < 3000
    whole = _price(moves, start)
    needed = whole.base_outcome.tax_before_credits - whole.scenario_outcome.tax_before_credits + rise - .26 * counted
    start["minimum_tax_room"] = round(needed + 5, 2)
    assert _price(moves, start).diff == whole.diff
    start["minimum_tax_room"] = round(needed - 25, 2)
    with pytest.raises(scenario.ScenarioError, match="alternative minimum tax"):
        _price(moves, start)


def test_an_older_baseline_with_a_worked_minimum_tax_is_saved_again():
    start = _start()
    start["meta"]["projection_notes"] = [AMT_HELD]
    for key in ("property_tax", "cash_gift"):
        with pytest.raises(scenario.ScenarioError, match="Save it again"):
            _price({key: -1000}, start)
    assert _price({"wages": -1000}, start).diff.delta_total_tax < 0


def test_the_baseline_keeps_the_room_above_the_minimum_tax():
    law = copy.deepcopy(LAW)
    law["federal"]["amt"] = {"exemption": {"mfj": 100000}, "phaseout_start": {"mfj": 500000}, "rate_28_breakpoint": 200000, "phaseout_rate": None}
    worksheet = {"tax_year": 2026, "filing_status": "MFJ", "full_year_inputs_confirmed": True, "federal_agi_at_review": 120000,
                 "unsupported_items": [], **dict.fromkeys(("iso_bargain_element", "private_activity_bond_interest", "salt_deducted", "senior_deduction",
                                                           "section_68_reduction", "regular_foreign_tax_credit", "amt_foreign_tax_credit",
                                                           "prior_minimum_tax_credit"), 0)}
    inputs = {"tax_year": 2026, "pay_frequency": "biweekly", "ytd": dict.fromkeys(("wages", "ss_wages", "medicare_wages"), 120000),
              "amt_projection": worksheet, "forecast_overrides": {},
              "recurring_from_prior": dict.fromkeys(("taxable_interest", "ordinary_dividends", "qualified_dividends"), 0)}
    report = P.build_report(_declared_standard(inputs), {**FAMILY, "tax_year": 2026, "dependents": []}, law, None, 2026, datetime.date(2026, 12, 31))
    tax = report.federal.tax_before_credits
    # 120,000 less 100,000 at 26% is 5,200.
    assert projected_result(report, FAMILY, LAST)["minimum_tax_room"] == round(tax - 5200, 2) > 0
    assert "minimum_tax_room" not in _start()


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


@pytest.mark.parametrize("gift, modeled", [(100000, True), (102000, False)])
def test_earlier_gifts_count_without_schedule_a_inputs(gift, modeled):
    """25,000 is already in the projection, and half of the AGI is 126,178.81."""
    start = projected_result(_report(LAW, wages=240000, charitable_cash_gifts=25000, state_itemized_deductions=30000,
                                     state_itemized_cut_included=False), FAMILY, LAST)
    assert "schedule_a" not in start
    assert _price({"cash_gift": -gift}, start).state_effect["modeled"] is modeled


def test_another_state_is_not_told_to_enter_a_deduction_as_income():
    profile = {**FAMILY, "address": {"state": "CO"}}
    law = copy.deepcopy(LAW)
    law["state"]["code"] = "CO"
    start = projected_result(_report(law, wages=240000, profile=profile, itemized_deductions=None,
                                     schedule_a_inputs=_schedule_a(240000, **HOME)), profile, None)
    for changes, told in (({"property_tax": -6000}, "never in `other_income`"), ({"wages": -6000}, "added to `other_income`")):
        [note] = scenario.build_report(start, profile, law, 2026, "s", changes, None, DAY).state_effect["limitations"]
        assert told in note


@pytest.mark.parametrize("key", ["property_tax", "cash_gift"])
@pytest.mark.parametrize("case, total, included, wages, modeled", [
    ("the cut takes 80%", 1500, True, 330000, False), ("the cut takes 6% of the income over the limit", 30000, True, 330000, True),
    ("nobody said, over the limit", 30000, None, 330000, False), ("nobody said, under the limit", 30000, None, 120000, True),
    ("worked here", 30000, False, 330000, True), ("worked here, where the cut takes 80%", 1500, False, 330000, True),
])
def test_california_counts_an_addition_only_where_all_of_it_counts(key, case, total, included, wages, modeled):
    """The limit is 200,000 here: 6% of the rest is more than four times 1,500."""
    start = projected_result(_report(LAW, last=LIMIT, wages=wages, itemized_deductions=None, schedule_a_inputs=_schedule_a(wages, **HOME),
                                     state_itemized_deductions=total, state_itemized_cut_included=included), FAMILY, LIMIT)
    effect = _price({key: -4000}, start).state_effect
    assert effect["modeled"] is modeled, (case, effect["limitations"])
    if not modeled:
        assert "cut at high income" in effect["limitations"][0]


@pytest.mark.parametrize("total, modeled", [(20000, False), (30000, True)])
def test_a_missing_california_limit_is_not_read_as_no_cut(total, modeled):
    """6% of the income of 342,357.63 is 20,541. That is more than 80% of 20,000, and less than 80% of 30,000."""
    law = copy.deepcopy(LAW)
    law["state"].pop("itemized_phaseout", None)
    start = projected_result(_report(law, last=None, wages=330000, itemized_deductions=None, schedule_a_inputs=_schedule_a(330000, **HOME),
                                     state_itemized_deductions=total, state_itemized_cut_included=False), FAMILY, None)
    effect = _price({"property_tax": -4000}, start, law=law).state_effect
    assert effect["modeled"] is modeled and ("run /tax-setup" in effect["limitations"][0]) is not modeled


def _separate(mortgage, state, balance=300000):
    law, profile = copy.deepcopy(LAW), {**FAMILY, "filing_status": "MFS"}
    for block in (law["federal"]["filing_statuses"], law["federal"]["capital_gains_rates"]["zero_pct_limit"],
                  law["federal"]["capital_gains_rates"]["fifteen_pct_limit"], law["state"]["standard_deduction"]):
        block.setdefault("mfs", block["single"])
    inputs = {**_schedule_a(100000, mortgage_interest=mortgage, average_mortgage_balance=balance), "filing_status": "MFS", "salt_cap": 20200,
              "standard_deduction": law["federal"]["filing_statuses"]["mfs"]["standard_deduction"]}
    report = _report(law, wages=100000, profile=profile, itemized_deductions=None, schedule_a_inputs=inputs,
                     state_itemized_deductions=state, state_itemized_cut_included=False)
    return projected_result(report, profile, LAST), profile, law, inputs["standard_deduction"]


@pytest.mark.parametrize("key", ["property_tax", "mortgage_interest"])
def test_a_separate_filer_gets_no_price_for_a_changed_choice(key):
    """Both spouses must itemize, or neither."""
    standard = _separate(1000, 0)[3]
    def price(mortgage, state):
        start, profile, law, _ = _separate(mortgage, state)
        return scenario.build_report(start, profile, law, 2026, "s", {key: -3000}, None, DAY)
    with pytest.raises(scenario.ScenarioError, match="same choice as the spouse"):
        price(standard - 1000, 0)
    assert price(standard + 1000, 40000).state_effect["modeled"], "both itemize before and after"
    effect = price(1000, 4000).state_effect
    assert not effect["modeled"] and "same choice as the spouse" in effect["limitations"][0]


def test_the_page_asks_about_the_bill():
    for answer in (None, False, "yes"):
        [row] = _page({**TAX, "property_tax_confirmed": answer})["moves"]
        assert not row["ready"]
        for word in ("billed", "lender", "rental", "real_estate_taxes", "state_itemized_deductions"):
            assert word in str(row["missing"]), word
    page = _page(TAX)
    assert page["moves"][0]["ready"] and page["moves"][0]["answers"] == {"property_tax_confirmed": True}
    with pytest.raises(scenario.ScenarioError, match="property_tax_confirmed"):
        _page({**GIFT, "property_tax_confirmed": True})
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**TAX, "by": "2027-01-15"})


def test_a_gift_can_be_in_the_state_total_alone():
    unsure = {key: value for key, value in GIFT.items() if key != "gift_is_new"}
    [row] = _page(unsure)["moves"]
    assert not row["ready"] and "$30,000 of state itemized deductions" in str(row["missing"])
    [row] = _page(unsure, start=_start(charitable_cash=500))["moves"]
    assert "$500 of gifts or the $30,000 of state" in str(row["missing"]) and _page(GIFT)["moves"][0]["ready"]


def test_the_page_says_what_the_early_payment_does():
    for text in (str(_page(TAX)["notes"]), scenario.render_markdown(_price({"property_tax": -6000}))):
        for word in ("next year's deduction", "minimum tax", "already billed"):
            assert word in text, word
    assert "already billed" not in str(_page(GIFT)["notes"]) and COST["name"]
