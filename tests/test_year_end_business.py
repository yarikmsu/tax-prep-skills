"""The side business on the year-end page: a cost paid by December 31, and a SEP-IRA."""
import copy

import pytest

from agents.lib import scenario
from agents.lib.projection import ProjectionError
from agents.lib.projection.exposure import projected_result
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY
from tests.test_projected_california import LAST, _law, _report

LAW = _law()
COST = {"name": "Buy the laptop", "changes": {"self_employment_net": -5000}, "by": "2026-12-31", "cash": 5000, "state_follows": True,
        "later": "No cost is left for later years."}
SEP = {"name": "Pay into a SEP-IRA", "changes": {"sep_ira": -5000}, "by": "2027-04-15", "cash": 5000, "state_follows": True,
       "sep_confirmed": True, "later": "Withdrawals are taxed in retirement."}


def _start(profit=40000, law=LAW, **more):
    more = {"business_owner_ss_wages": 0} | more
    return projected_result(_report(law, self_employment_net=profit, **more), FAMILY, LAST)


def _price(changes, start=None, law=LAW, base=None):
    return scenario.build_report(start or _start(), FAMILY, law, 2026, "s", changes, base, DAY)


def _page(*moves, start=None, law=LAW):
    return scenario.build_year_end(start or _start(), FAMILY, law, 2026, [copy.deepcopy(move) for move in moves], DAY)


def test_a_cost_must_say_if_the_state_allows_it():
    """Equipment written off in one year saves less in California than in the federal return."""
    silent = {key: value for key, value in COST.items() if key != "state_follows"}
    with pytest.raises(scenario.ScenarioError, match="state_follows.*[Ee]quipment"):
        _page(silent)
    federal_only, whole = _page({**COST, "state_follows": False}), _page(COST)
    assert federal_only["moves"][0]["state"] == federal_only["together"]["state"] == 0 > whole["moves"][0]["state"]
    assert federal_only["moves"][0]["federal"] == whole["moves"][0]["federal"] < 0
    assert _page({**silent, "changes": {"self_employment_net": 5000}})["moves"][0]["state"] > 0, "more profit needs no answer"
    with pytest.raises(scenario.ScenarioError, match="state_follows"):
        _page({**COST, "changes": {"self_employment_net": 5000}, "state_follows": False})
    with pytest.raises(scenario.ScenarioError, match="state_follows"):
        _page({**COST, "changes": {"self_employment_net": -5000, "wages": -1}, "state_follows": False})


@pytest.mark.parametrize("profit, cost", [(40000, -5000), (40000, -40000), (3000, -5000), (0, -5000)])
def test_a_business_cost_saves_what_a_whole_new_projection_saves(profit, cost):
    before, after = _start(profit), _start(profit + cost)
    report = _price({"self_employment_net": cost}, before)
    assert report.diff.delta_total_tax == pytest.approx(
        after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"], abs=.02)
    assert report.state_effect["delta_total_tax"] == pytest.approx(
        after["projected_state"]["tax"] - before["projected_state"]["tax"], abs=.02)
    assert any("equipment" in note for note in report.state_effect["limitations"])


def test_a_sep_also_lowers_the_deduction_for_the_business():
    """5,000 less income, and 1,000 less of the 20% deduction: 4,000 in the 20% bracket of this test law. California: 5,000 at 7.2%."""
    report = _price({"sep_ira": -5000})
    assert (report.diff.delta_agi, report.diff.delta_taxable_income, report.diff.delta_total_tax) == (-5000, -4000, -800)
    assert report.scenario_outcome.se_tax == report.base_outcome.se_tax, "it does not lower the self-employment tax"
    assert report.state_effect["delta_total_tax"] == _price({"ira_distribution": -5000}).state_effect["delta_total_tax"] == -360
    assert report.applied_deltas == [{"key": "sep_ira", "amount": -5000}]


def test_a_return_with_form_8995_gives_the_same_saving():
    """The return records the income of the business after half the SE tax: 40,000 less 2,825.91."""
    start = _start()
    start["form_8995_qbi"] = {"line_2_total_qbi": 37174.09, "line_3_prior_loss": 0, "line_6_reit_dividends": 0,
                              "line_7_prior_reit_ptp_loss": 0}
    assert _price({"sep_ira": -5000}, start).diff.delta_total_tax == -800


def test_the_page_prices_a_cost_and_a_sep_together():
    page = _page(COST, SEP)
    rows = {row["name"]: row for row in page["moves"]}
    assert rows[SEP["name"]]["federal"] == -800 and rows[SEP["name"]]["state"] == -360
    assert page["together"]["federal"] == _price({"self_employment_net": -5000, "sep_ira": -5000}).diff.delta_total_tax
    assert page["together"]["state"] is not None and page["together"]["cash"] == 10000


# 40,000 less 2,825.91 is 37,174.09, and 20% of it is 7,434.81. After a cost of 5,000: 35,000 less 2,472.67, so 6,505.46.
@pytest.mark.parametrize("cost, most", [(0, 7434.81), (-5000, 6505.46)])
def test_the_most_that_a_sep_can_take_follows_the_profit(cost, most):
    changes = {"self_employment_net": cost} if cost else {}
    assert _price({**changes, "sep_ira": -most}).diff.delta_agi < 0
    with pytest.raises(scenario.ScenarioError, match=rf"at most \${int(most):,}"):
        _price({**changes, "sep_ira": -most - .02})


def test_a_partnership_does_not_change_the_limit_of_the_business():
    """Half the SE tax on 60,000 is 4,238.86, and two thirds of it belong to the 40,000 of this business: 2,825.91 again."""
    start = _start()
    start["schedule_se"]["by_owner"]["primary"]["other_net_profit"] = 20000
    with pytest.raises(scenario.ScenarioError, match=r"at most \$7,434 "):
        _price({"sep_ira": -9000}, start)


def test_the_yearly_limit_stops_a_sep_too():
    law = copy.deepcopy(LAW)
    law["federal"]["retirement_401k"]["total_annual_limit"] = 6000
    _price({"sep_ira": -6000}, law=law)
    with pytest.raises(scenario.ScenarioError, match=r"at most \$6,000"):
        _price({"sep_ira": -6001}, law=law)
    law["federal"]["retirement_401k"]["total_annual_limit"] = None
    with pytest.raises(scenario.ScenarioError, match="tax-setup"):
        _price({"sep_ira": -6000}, law=law)


@pytest.mark.parametrize("case", ["no business", "two owners", "minister", "a plan already", "stacked", "stacked on one",
                                  "above zero", "New York pension"])
def test_a_sep_that_cannot_be_priced_is_refused(case):
    start, changes, base = _start(), {"sep_ira": -1000}, None
    owners = start["schedule_se"]["by_owner"]
    if case == "no business":
        start = _start(0)
    elif case == "two owners":
        owners["spouse"] = {"schedule_c_net_subject_to_se": 10, "line_8d_social_security_wages": 0}
    elif case == "minister":
        owners["primary"]["approved_form_4361"] = True
    elif case == "a plan already":
        # On a finished return the plan can be a solo 401(k), which shares the limit in another way.
        start = _start(sep_ira_deduction=500)
        del start["meta"]["projected_as_of"]
    elif case == "stacked":
        base = scenario._report_to_dict(_price({"wages": -100}, start))
    elif case == "stacked on one":
        base, changes = scenario._report_to_dict(_price(changes, start)), {"wages": -100}
    elif case == "New York pension":
        start["state_planning_inputs"] = {"ny": {"subtractions": {"pension_annuity": 5000}}}
    else:
        changes = {"sep_ira": 1000}
    with pytest.raises(scenario.ScenarioError, match="SEP"):
        _price(changes, start, base=base)


@pytest.mark.parametrize("answer", [None, False, "yes"])
def test_a_sep_is_not_ready_before_the_owner_confirms_its_limit(answer):
    """A projection holds the household's profit as one owner's, and no plan money that is already paid."""
    row = _page({**SEP, "sep_confirmed": answer})["moves"][0]
    assert row["federal"] == -800 and not row["ready"]
    assert all(word in str(row["missing"]) for word in ("sep_ira_deduction", "solo 401(k)", "one person", "employees"))
    assert _page(SEP)["moves"][0]["missing"] == []
    with pytest.raises(scenario.ScenarioError, match="sep_confirmed"):
        _page({**COST, "sep_confirmed": True})


def _with_premiums(deducted, limit):
    start = _start()
    start["schedule_se"] |= {"schedule_1_line_17_health": deducted, "forms_7206": [
        {"line_13_limit": limit, "line_14_deduction": deducted}]}
    return start


@pytest.mark.parametrize("changes, room", [({"sep_ira": -5000}, 5000), ({"solo_deferral": -4000, "solo_employer": -1000}, 5000), ({"self_employment_net": -5000}, 4646.76)])
def test_a_move_that_shrinks_the_deduction_for_health_premiums_is_refused(changes, room):
    """Form 7206 stops at the profit less half the SE tax and the plan, so there the deduction falls by what the move takes."""
    assert _price(changes, _with_premiums(3000, 3000 + room)).diff.delta_total_tax < 0
    with pytest.raises(scenario.ScenarioError, match="health insurance"):
        _price(changes, _with_premiums(3000, 3000 + room - 1))
    no_form = _with_premiums(3000, 9000)
    del no_form["schedule_se"]["forms_7206"]
    with pytest.raises(scenario.ScenarioError, match="health insurance"):
        _price(changes, no_form)
    assert _price({"wages": -1000}, no_form).diff.delta_agi == -1000
    assert _price({"self_employment_net": 1000}, no_form).diff.delta_agi > 0


def test_stacked_costs_are_measured_from_the_return():
    """Two costs of 4,000 lower the limit of Form 7206 by about 7,435 together, and more profit first gives room back."""
    start = _with_premiums(3000, 8000)
    first = scenario._report_to_dict(_price({"self_employment_net": -4000}, start))
    with pytest.raises(scenario.ScenarioError, match="health insurance"):
        _price({"self_employment_net": -4000}, start, base=first)
    full = _with_premiums(3000, 3000)
    more = scenario._report_to_dict(_price({"self_employment_net": 5000}, full))
    assert _price({"self_employment_net": -3000}, full, base=more).diff.delta_total_tax < 0


def test_a_cost_cannot_leave_a_plan_deduction_above_its_limit():
    """After a cost of 5,000 the most is 6,505.46, and the return check allows a dollar for a worksheet in whole dollars."""
    start = _start(sep_ira_deduction=6506)
    assert _price({"self_employment_net": -5000}, start).diff.delta_total_tax < 0
    start = _start(sep_ira_deduction=6507)
    with pytest.raises(scenario.ScenarioError, match="retirement plan"):
        _price({"self_employment_net": -5000}, start)
    # A solo 401(k) can lawfully pass that share with the owner's own deferral, so other moves stay priced.
    assert _price({"self_employment_net": 5000}, start).diff.delta_total_tax > 0 > _price({"wages": -1000}, start).diff.delta_total_tax
    start = _start()
    start["schedule_se"]["schedule_1_line_16_retirement"] = 20000
    start["form_8995_qbi"] = {"line_2_total_qbi": 37174.09, "line_3_prior_loss": 0, "line_6_reit_dividends": 0,
                              "line_7_prior_reit_ptp_loss": 0}
    assert _price({"wages": -1000}, start).diff.delta_total_tax < 0


def test_a_sep_already_paid_saves_what_a_planned_one_saves():
    """The projection holds it, so a plan starts from the lower income and never counts it again."""
    before, after, plan = _start(), _start(sep_ira_deduction=5000), _price({"sep_ira": -5000})
    moved = {name: round(after["form_1040"][name] - before["form_1040"][name], 2) for name in ("line_11_agi", "line_13a_qbi_deduction",
                                                                                            "line_24_total_tax")}
    assert moved == {"line_11_agi": -5000, "line_13a_qbi_deduction": -1000, "line_24_total_tax": -800}
    assert plan.diff.delta_total_tax == -800
    assert after["projected_state"]["tax"] - before["projected_state"]["tax"] == pytest.approx(plan.state_effect["delta_total_tax"], abs=.02)
    # Another 2,000 from there is worth what 7,000 is worth from the start, less the first 5,000.
    more, whole = _price({"sep_ira": -2000}, after), _price({"sep_ira": -7000})
    assert more.diff.delta_total_tax == pytest.approx(whole.diff.delta_total_tax + 800, abs=.02)
    assert more.state_effect["delta_total_tax"] == pytest.approx(
        whole.state_effect["delta_total_tax"] - plan.state_effect["delta_total_tax"], abs=.02)


def test_a_sep_already_paid_can_shrink_an_ira_deduction():
    """The SEP-IRA is a plan at work, if this list pays it or the start already holds it."""
    ira = {"name": "Pay into an IRA", "changes": {"deduction": -7000}, "by": "2027-04-15", "cash": 7000, "state_follows": True,
           "later": "Withdrawals are taxed."}
    told = [("counts as a plan at work" in str(_page(move, start=_start(sep_ira_deduction=paid))["notes"]))
            for move, paid in ((ira, 5000), (ira, 0), (COST, 5000), (SEP, 0))]
    assert told == [True, False, False, True]
    notes = [_report(LAW, self_employment_net=40000, business_owner_ss_wages=0, sep_ira_deduction=sep, ira_deduction=own).adjustments_note
             or "" for sep, own in ((5000, 7000), (0, 7000), (5000, 0))]
    assert ["plan at work" in note for note in notes] == [True, False, False]


def test_the_question_fits_the_start():
    """A finished return never reads the projection, so there the paid amount must be on the return."""
    unsure = {**SEP, "sep_confirmed": False}
    finished = _start()
    del finished["meta"]["projected_as_of"]
    assert "sep_ira_deduction" in str(_page(unsure)["moves"][0]["missing"])
    asked = str(_page(unsure, start=finished)["moves"][0]["missing"])
    assert "sep_ira_deduction" not in asked and "nothing is paid yet" in asked and "one person" in asked


def test_a_joint_projection_says_whose_limit_it_checked():
    """20% of 60,000 passes, and is too much for a spouse who earned half of it."""
    notes = [_report(LAW, self_employment_net=60000, business_owner_ss_wages=0, sep_ira_deduction=paid).business_owner_note
             for paid in (9000, 0)]
    assert ["SEP-IRA" in note for note in notes] == [True, False]


def test_a_sep_already_paid_uses_up_the_limit():
    """The most is 7,434 at this profit."""
    start = _start(sep_ira_deduction=5000)
    assert _price({"sep_ira": -2434}, start).diff.delta_total_tax < 0
    with pytest.raises(scenario.ScenarioError, match=r"at most \$2,434 more"):
        _price({"sep_ira": -2435}, start)
    with pytest.raises(scenario.ScenarioError, match="retirement plan"):
        _price({"self_employment_net": -20000}, start)


@pytest.mark.parametrize("profit, paid, ok", [(40000, 7434, True), (40000, 7436, False), (0, 100, False), (-5000, 100, False),
                                              (600000, 72000, True), (600000, 72001, False)])
def test_a_projection_refuses_a_sep_above_its_limit(profit, paid, ok):
    """A deduction above the limit would make the tax, and every payment, too low."""
    facts = {"self_employment_net": profit, "business_owner_ss_wages": 0, "sep_ira_deduction": paid}
    if profit >= 600000:  # over the limit of the 20% deduction, which then needs its own answer
        facts["qbi_trade"] = {"w2_wages": 0, "ubia": 0, "is_sstb": False}
    if ok:
        assert _report(LAW, **facts).federal.adjustments > paid
    else:
        with pytest.raises(ProjectionError, match="sep_ira_deduction"):
            _report(LAW, **facts)


def test_a_sep_needs_the_years_limit():
    law = _law()
    del law["federal"]["retirement_401k"]
    with pytest.raises(ProjectionError, match="total_annual_limit"):
        _report(law, self_employment_net=40000, business_owner_ss_wages=0, sep_ira_deduction=5000)
    assert _report(law, self_employment_net=40000, business_owner_ss_wages=0, sep_ira_deduction=0).federal.agi > 0


def test_only_a_business_owner_is_asked_about_a_sep():
    asked = [_report(LAW, self_employment_net=profit, business_owner_ss_wages=owner, **more).adjustments_note or ""
             for profit, owner, more in ((40000, 0, {}), (40000, 0, {"sep_ira_deduction": 0}), (0, None, {}))]
    assert ["sep_ira_deduction" in note for note in asked] == [True, False, False]


def test_a_sep_has_its_own_last_day_and_row():
    assert _page({**SEP, "by": "2027-10-15"})["moves"][0]["ready"]
    for wrong in ({"by": "2027-10-16"}, {"changes": {"sep_ira": -5000, "wages": -1}}, {"changes": {"sep_ira": 5000}}):
        with pytest.raises(scenario.ScenarioError):
            _page({**SEP, **wrong})
    assert _page({**SEP, "state_follows": False})["moves"][0]["state"] == 0


def test_the_page_says_only_what_fits_these_moves():
    raised = {"name": "Convert to Roth", "changes": {"roth_conversion": 3000}, "by": "2026-12-31", "cash": 0, "later": "No tax later."}
    ira = {key: value for key, value in SEP.items() if key != "sep_confirmed"} | {"name": "Pay into an IRA", "changes": {"deduction": -1000}}
    assert "An IRA deduction can shrink" in str(_page(ira, raised)["notes"])
    assert "An IRA deduction can shrink" not in str(_page(SEP, raised)["notes"])
    assert "counts as a plan at work" in str(_page(SEP)["notes"]) and "counts as a plan at work" not in str(_page(ira)["notes"])
    text = scenario.render_year_end(_page({**COST, "state_follows": False}, {**ira, "state_follows": False}))
    assert "does not allow this cost in full this year" in text and "does not allow this deduction" in text
