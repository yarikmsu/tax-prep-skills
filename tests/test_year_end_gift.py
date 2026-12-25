"""A cash gift on the year-end page, for a filer who takes the standard deduction (IRC 170(p), from 2026)."""
import pytest

from agents.lib import scenario
from tests.test_projected_baseline import DAY, _projected, _schedule_a
from tests.test_projected_california import _law
from tests.test_year_end_business import COST, _page, _price, _start

GIFT = {"name": "Give to the food bank", "changes": {"cash_gift": -500}, "by": "2026-12-31", "cash": 500, "later": "Nothing changes."}


def _capped(amount=1000, joint=2000):
    law = _law()
    law["federal"]["charitable_non_itemizer"] = {"amount": amount, "joint_amount": joint}
    return law


LAW = _capped()


@pytest.mark.parametrize("profit, before, gift", [(0, 0, 500), (0, 300, 200), (40000, 0, 1000)])
def test_a_gift_saves_what_a_whole_new_projection_saves(profit, before, gift):
    """The gift comes off taxable income only: AGI and California stay."""
    start, after = (_start(profit, law=LAW, charitable_cash_gifts=amount) for amount in (before, before + gift))
    report = _price({"cash_gift": -gift}, start, law=LAW)
    assert report.diff.delta_total_tax == pytest.approx(
        after["form_1040"]["line_24_total_tax"] - start["form_1040"]["line_24_total_tax"], abs=.02)
    assert report.diff.delta_total_tax < 0 == report.diff.delta_agi == report.state_effect["delta_total_tax"]
    assert after["projected_state"]["tax"] == start["projected_state"]["tax"]
    assert report.applied_deltas == [{"key": "cash_gift", "amount": -gift}]


@pytest.mark.parametrize("before, room", [(0, "2,000"), (300, "1,700 more"), (2500, "0 more")])
def test_a_gift_stops_at_the_yearly_limit(before, room):
    """2,000 for a couple."""
    with pytest.raises(scenario.ScenarioError, match=rf"at most \${room} "):
        _price({"cash_gift": -2001}, _start(0, law=LAW, charitable_cash_gifts=before), law=LAW)


def _itemizer():
    start = _start(0, law=LAW)
    start["schedule_a"] = {"use_itemized": True, "itemized_total": 40000}
    return start


@pytest.mark.parametrize("case, message", [
    ("an itemizer", "Schedule A"), ("a section with no answer", "Schedule A"), ("above zero", "below zero"),
    ("no limit fetched", "charitable_non_itemizer"), ("stacked", "stacked"),
])
def test_a_gift_that_cannot_be_priced_is_refused(case, message):
    start, amount, law, base = _start(0, law=LAW), -500, LAW, None
    if case == "an itemizer":
        start = _itemizer()
    elif case == "a section with no answer":
        start["schedule_a"] = {"itemized_total": 15000}
    elif case == "above zero":
        amount = 500
    elif case == "no limit fetched":
        law = _capped(None, None)
    else:
        base = scenario._report_to_dict(_price({"wages": -100}, start, law=LAW))
    with pytest.raises(scenario.ScenarioError, match=message):
        _price({"cash_gift": amount}, start, law=law, base=base)


def test_a_filer_who_weighed_schedule_a_and_took_the_standard_deduction_can_give():
    start = _start(0, law=LAW)
    start["schedule_a"] = {"use_itemized": False, "itemized_total": 9000}
    assert _price({"cash_gift": -500}, start, law=LAW).diff.delta_total_tax < 0


def test_a_gift_never_counts_on_top_of_itemized_deductions():
    """At an AGI of 123,728.81 the medical floor is 9,279.66, so with the mortgage 29,950 is itemized, under the standard 30,000.
    10,000 less pay lowers the floor by 750, and 30,700 wins. Itemized gifts count above 0.5% of AGI, here 568.64."""
    itemized = _schedule_a(120000, medical_expenses=16229.66, mortgage_interest=23000)
    _, start, profile = _projected(recurring={"taxable_interest": 0}, itemized_deductions=None, schedule_a_inputs=itemized)

    def price(changes):
        return scenario.build_report(start, profile, LAW, 2026, "s", changes, None, DAY)
    assert price({"cash_gift": -500}).schedule_a_repriced and price({"cash_gift": -500}).diff.delta_taxable_income == -500
    assert price({"wages": -10000}).diff.delta_taxable_income == -10700
    assert price({"wages": -10000, "cash_gift": -500}).diff.delta_taxable_income == -10700, "30,700 beats 30,500"
    assert price({"wages": -10000, "cash_gift": -2000}).diff.delta_taxable_income == -12131.36, "30,700 and 1,431.36 beat 32,000"
    # 5,000 less pay: 30,325 itemized loses to 30,000 and the whole gift of 2,000.
    assert price({"wages": -5000, "cash_gift": -2000}).diff.delta_taxable_income == -7000


def test_the_page_adds_the_gift_to_the_other_moves():
    start = _start(law=LAW)
    page = _page(COST, GIFT, start=start, law=LAW)
    assert all(row["ready"] for row in page["moves"]) and page["moves"][1]["state"] == 0
    assert page["together"]["federal"] == _price(COST["changes"] | GIFT["changes"], start, law=LAW).diff.delta_total_tax
    again = _page({**GIFT, "changes": {"cash_gift": -1600}}, {**GIFT, "name": "Again"}, start=start, law=LAW)
    assert again["together"]["total"] is None and "at most $2,000 " in again["together"]["problem"]
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**GIFT, "by": "2027-01-01"}, start=start, law=LAW)


def test_a_gift_only_in_the_recorded_schedule_a_is_asked_about():
    """Schedule A holds it for the itemized side, although no gift is on line 13c."""
    _, start, profile = _projected(recurring={"taxable_interest": 0}, itemized_deductions=None,
                                   schedule_a_inputs=_schedule_a(120000, mortgage_interest=9000, charitable_cash=2000))
    row = scenario.build_year_end(start, profile, LAW, 2026, [GIFT], DAY)["moves"][0]
    assert start["form_1040"]["line_13c_charitable_non_itemizer"] == 0 and not row["ready"] and "$2,000" in str(row["missing"])


def test_a_schedule_a_limit_does_not_stop_a_gift_beside_the_standard_deduction():
    """At an AGI of 40,000 money and goods share a limit of 20,000: 7,000 and 12,000 fit, and 2,000 more money does not.
    Itemizing stays far under the standard 30,000 all the same."""
    recorded = _schedule_a(40000, charitable_cash=7000, charitable_noncash=12000)
    _, start, profile = _projected(recurring={"taxable_interest": 0}, itemized_deductions=None, schedule_a_inputs=recorded, other_income=-83728.81)
    assert start["form_1040"]["line_11_agi"] == 40000
    price = scenario.build_report(start, profile, LAW, 2026, "s", {"cash_gift": -2000}, None, DAY)
    assert price.schedule_a_repriced and price.diff.delta_taxable_income == -2000
    with pytest.raises(scenario.ScenarioError, match="cap binds"):  # with no gift planned, the question about the recorded gifts stays
        scenario.build_report(start, profile, LAW, 2026, "s", {"wages": -5000}, None, DAY)


def test_a_gift_already_in_the_start_is_asked_about():
    """Its saving is in the starting tax, so the same gift as a move would count twice."""
    planned = _start(0, law=LAW, charitable_cash_gifts=1000)
    for answer in (None, False, "yes"):
        row = _page({**GIFT, "gift_is_new": answer}, start=planned, law=LAW)["moves"][0]
        assert not row["ready"] and "$1,000" in str(row["missing"])
    assert _page({**GIFT, "gift_is_new": True}, start=planned, law=LAW)["moves"][0]["ready"]
    assert _page(GIFT, start=_start(0, law=LAW), law=LAW)["moves"][0]["ready"], "no gift is in this start"
    with pytest.raises(scenario.ScenarioError, match="gift_is_new"):
        _page({**COST, "gift_is_new": True}, start=_start(law=LAW), law=LAW)


def test_the_page_says_which_gifts_count():
    notes = [str(_page(move, start=_start(law=LAW), law=LAW)["notes"]) for move in (GIFT, COST)]
    text = scenario.render_markdown(_price({"cash_gift": -500}, _start(0, law=LAW), law=LAW))
    for word in ("costs more than it saves", "donor-advised fund", "$250", "charitable_cash_gifts"):
        assert [word in shown for shown in (*notes, text)] == [True, False, True], word
