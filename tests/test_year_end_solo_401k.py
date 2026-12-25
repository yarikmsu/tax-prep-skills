"""A solo 401(k) on the year-end page, against Publication 560's deduction worksheet for the self-employed."""
import datetime

import pytest

from agents.lib import scenario
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_california import _law
from tests.test_year_end_business import COST, SEP, _page, _price, _start

# Profit 40,000: half the SE tax is 2,825.91, so step 3 is 37,174.09. With a deferral of 24,500, step 12 is half of 12,674.09 = 6,337.04,
# less than 20% of step 3 = 7,434.81.
SOLO = {"name": "Open a solo 401(k)", "changes": {"solo_deferral": -10000, "solo_employer": -7434}, "by": "2027-04-15", "cash": 17434,
        "state_follows": True, "solo_confirmed": True, "deferrals_elsewhere": 0, "deferral_choice": "plan_opens_next_year", "later": "Withdrawals are taxed in retirement."}


def test_a_solo_401k_saves_what_a_sep_of_the_same_amount_saves():
    """Both come off AGI and off the income of the business. 5,000 less income and 1,000 less of the 20% deduction, at 20%."""
    for changes in ({"solo_deferral": -5000}, {"solo_employer": -5000}, {"solo_deferral": -3000, "solo_employer": -2000}):
        plan, sep = _price(changes), _price({"sep_ira": -5000})
        assert plan.diff.delta_total_tax == sep.diff.delta_total_tax == -800
        assert plan.state_effect["delta_total_tax"] == sep.state_effect["delta_total_tax"] < 0


@pytest.mark.parametrize("profit, paid, deferral, most, reason", [
    (40000, 0, 0, 7434, "20% of the profit"), (40000, 0, 24500, 6337, "half of what the deferral leaves"),
    (40000, 5000, 0, 2434, "a SEP-IRA shares the 20%"), (40000, 5000, 24500, 1337, "and the half"),
    (100000, 0, 24500, 5500, "30,000 for both parts"), (100000, 4000, 24500, 1500, "30,000 with the SEP-IRA"),
])
def test_the_part_of_the_business_stops_at_the_worksheet(profit, paid, deferral, most, reason):
    law = _law()
    law["federal"]["retirement_401k"]["total_annual_limit"] = 30000 if profit == 100000 else 72000  # a projection stops at a high income
    start = _start(profit, law=law, sep_ira_deduction=paid)
    assert _price({"solo_deferral": -deferral, "solo_employer": -most}, start, law=law).diff.delta_total_tax < 0, reason
    with pytest.raises(scenario.ScenarioError, match=rf"at most \${most:,}( more)? "):
        _price({"solo_deferral": -deferral, "solo_employer": -most - 1}, start, law=law)


def test_the_deferral_stops_at_the_profit_and_at_the_limit():
    """Profit 10,000: step 3 is 9,293.52."""
    assert _price({"solo_deferral": -9293}, _start(10000)).diff.delta_agi == -9293
    with pytest.raises(scenario.ScenarioError, match=r"at most \$9,293 "):
        _price({"solo_deferral": -9294}, _start(10000))
    assert _price({"solo_deferral": -24500}).diff.delta_agi == -24500
    with pytest.raises(scenario.ScenarioError, match=r"at most \$24,500 "):
        _price({"solo_deferral": -24501})
    # A SEP-IRA of 1,000 may not pass half of what the deferral leaves (step 12), so 2,000 of the 9,293.52 must stay.
    with pytest.raises(scenario.ScenarioError, match=r"at most \$7,293 more "):
        _price({"solo_deferral": -7294}, _start(10000, sep_ira_deduction=1000))


def test_a_cost_lowers_the_limit_of_the_plan():
    """After a cost of 5,000 step 3 is 32,527.33, and 20% of it 6,505.46."""
    page = _page(COST, SOLO)
    assert page["together"]["total"] is None and "at most $6,505 " in page["together"]["problem"]
    fits = _page(COST, {**SOLO, "changes": {"solo_deferral": -10000, "solo_employer": -6505}})
    assert fits["together"]["total"] < 0 and all(move["ready"] for move in fits["moves"])


@pytest.mark.parametrize("case, message", [
    ("with a SEP", "one of them"), ("above zero", "below zero"), ("no elective limit", "elective_deferral"), ("stacked", "stacked"),
    ("no business", "one owner"), ("a finished return with a plan", "already deducts"),
])
def test_a_solo_401k_that_cannot_be_priced_is_refused(case, message):
    start, changes, base, law = _start(), {"solo_deferral": -1000}, None, _law()
    if case == "with a SEP":
        changes = changes | {"sep_ira": -1000}
    elif case == "above zero":
        changes = {"solo_deferral": 1000}
    elif case == "no elective limit":
        law["federal"]["retirement_401k"]["elective_deferral"] = None
    elif case == "stacked":
        base = scenario._report_to_dict(_price({"wages": -100}, start))
    elif case == "no business":
        start = _start(0)
    else:
        start = _start(sep_ira_deduction=500)
        del start["meta"]["projected_as_of"]
    with pytest.raises(scenario.ScenarioError, match=message):
        _price(changes, start, law=law, base=base)


@pytest.mark.parametrize("answer", [None, False, "yes"])
def test_the_page_asks_before_it_says_ready(answer):
    row = _page({**SOLO, "solo_confirmed": answer})["moves"][0]
    assert not row["ready"] and row["federal"] < 0
    assert all(word in str(row["missing"]) for word in ("no employees", "another plan of the business", "5305-SEP", "sep_ira_deduction"))
    assert _page(SOLO)["moves"][0]["ready"]


def test_the_deferral_shares_one_limit_with_every_job():
    """24,500 a person: 14,500 at the job leaves 10,000."""
    assert _page({**SOLO, "deferrals_elsewhere": 14500})["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match=r"at most \$9,999 "):
        _page({**SOLO, "deferrals_elsewhere": 14501})
    silent = {key: value for key, value in SOLO.items() if key != "deferrals_elsewhere"}
    for wrong in (silent, {**SOLO, "deferrals_elsewhere": -1}, {**SOLO, "deferrals_elsewhere": "0"}, {**SOLO, "deferrals_elsewhere": True}):
        with pytest.raises(scenario.ScenarioError, match="deferrals_elsewhere"):
            _page(wrong)
    assert _page({**silent, "changes": {"solo_employer": -5000}})["moves"][0]["ready"], "the business part has no such limit"
    with pytest.raises(scenario.ScenarioError, match="SIMPLE IRA.*Thrift Savings Plan"):
        _page(silent)


def test_the_whole_deferral_is_one_move():
    """Two moves would each pass the limit that they share, and the row with everything would not."""
    half = {**SOLO, "changes": {"solo_deferral": -10000}, "deferrals_elsewhere": 14500}
    with pytest.raises(scenario.ScenarioError, match="one move"):
        _page(half, {**half, "name": "Again"})
    employer = {**SOLO, "name": "The business part", "changes": {"solo_employer": -5000}}
    del employer["deferrals_elsewhere"], employer["deferral_choice"]
    assert _page(half, employer)["together"]["total"] < 0


def test_a_pay_cut_beside_a_deferral_is_named():
    """More 401(k) at a job is entered as less pay. If it is the owner's own, it uses the same limit."""
    defer = {"name": "More 401(k) at work", "changes": {"wages": -10000}, "by": "2026-12-31", "cash": 0, "later": "Taxed later."}
    told = ["use the same limit" in str(_page(*moves)["notes"]) for moves in ((SOLO, defer), (SOLO,), (defer,), (SEP, defer))]
    assert told == [True, False, False, False]


@pytest.mark.parametrize("changes, choice, last", [
    ({"solo_deferral": -1000}, "by_december_31", "2026-12-31"), ({"solo_deferral": -1000}, "plan_opens_next_year", "2027-04-15"),
    ({"solo_deferral": -1000}, "made", "2027-04-15"), ({"solo_deferral": -1000, "solo_employer": -1000}, "by_december_31", "2026-12-31"),
    ({"solo_employer": -1000}, None, "2027-10-15"),
])
def test_the_last_day_depends_on_the_choice_of_the_deferral(changes, choice, last):
    """A plan of this year needs the choice in the year. The part of the business can wait for an extended deadline."""
    move = SOLO | {"changes": changes, "by": last, "deferral_choice": choice}
    if choice is None:
        del move["deferrals_elsewhere"], move["deferral_choice"]
    assert _page(move)["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**move, "by": {"2026-12-31": "2027-01-01", "2027-04-15": "2027-04-16", "2027-10-15": "2027-10-16"}[last]})


def test_a_choice_made_in_time_can_be_paid_after_the_year():
    move = SOLO | {"deferral_choice": "made"}
    page = scenario.build_year_end(_start(), FAMILY, _law(), 2026, [move], datetime.date(2027, 2, 1))
    assert page["moves"][0]["ready"]


def test_a_deferral_says_when_it_is_chosen():
    for wrong in (None, "no", True, ["made"]):
        with pytest.raises(scenario.ScenarioError, match="deferral_choice"):
            _page({**SOLO, "deferral_choice": wrong})
    with pytest.raises(scenario.ScenarioError, match="deferral_choice"):
        _page({**SEP, "deferral_choice": "made"})


@pytest.mark.parametrize("move", [SEP, {key: value for key, value in SOLO.items() if key not in ("deferrals_elsewhere", "deferral_choice")}
                                  | {"changes": {"solo_employer": -5000}}], ids=["sep", "solo"])
def test_a_day_after_the_filing_deadline_needs_an_extension(move):
    told = ["needs an extension" in str(_page({**move, "by": day})["notes"]) for day in ("2027-04-15", "2027-04-16", "2027-10-15")]
    assert told == [False, True, True]


def test_a_solo_401k_is_a_move_of_its_own_until_the_deadline():
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _page({**SOLO, "by": "2027-04-16"})
    with pytest.raises(scenario.ScenarioError, match="a move of its own"):
        _page({**SOLO, "changes": {"solo_deferral": -1000, "wages": -1000}})
    with pytest.raises(scenario.ScenarioError, match="state_follows"):
        _page({key: value for key, value in SOLO.items() if key != "state_follows"})
    with pytest.raises(scenario.ScenarioError, match="solo_confirmed"):
        _page({**SEP, "solo_confirmed": True})
    page = _page(SOLO, SEP)
    assert page["together"]["total"] is None and "one of them" in page["together"]["problem"]
    assert "counts as a plan at work" in str(_page(SOLO)["notes"])


def test_a_single_run_says_that_the_limit_covers_every_job():
    text = scenario.render_markdown(_price({"solo_deferral": -5000}))
    assert "every other 401(k)" in text and "SIMPLE IRA" in text
    assert "every other 401(k)" not in scenario.render_markdown(_price({"solo_employer": -5000}))
