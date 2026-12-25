"""Money already paid into a solo 401(k), in the projection and on the year-end page that starts from it."""
import pytest

from agents.lib import scenario
from agents.lib.projection import ProjectionError
from tests.test_projected_california import _law, _report
from tests.test_year_end_business import COST, SEP, _page, _price, _start
from tests.test_year_end_solo_401k import SOLO

LAW = _law()
LAW["federal"]["retirement_401k"] |= {"catch_up_50_plus": 8000, "catch_up_60_63": 11250}
MORE = {**SOLO, "deferral_choice": "by_december_31", "by": "2026-12-31"}


def _paid(deferral=0, catch_up=0, employer=0, elsewhere=None, age=61):
    """An extra starts where the normal limit of 24,500 is full, so a job took the rest of it."""
    if elsewhere is None:
        elsewhere = max(0, 24500 - deferral) if catch_up else 0
    return {"deferral": deferral, "catch_up": catch_up, "employer": employer, "deferrals_elsewhere": elsewhere, "owner_age": age}


def _from(paid, profit=40000, **more):
    return _start(profit, law=LAW, solo_401k_paid=paid, **more)


def _project(paid, profit=40000, law=LAW, **more):
    if profit >= 600000:  # over the limit of the 20% deduction, which then needs its own answer
        more["qbi_trade"] = {"w2_wages": 0, "ubia": 0, "is_sstb": False}
    return _report(law, self_employment_net=profit, business_owner_ss_wages=0, solo_401k_paid=paid, **more)


@pytest.mark.parametrize("deferral, catch_up, employer", [(5000, 0, 0), (0, 0, 5000), (3000, 0, 2000), (24500, 6000, 6000)])
def test_money_already_paid_saves_what_planned_money_saves(deferral, catch_up, employer):
    """The projection and the page are two ways to the same tax, the 20% deduction and California too."""
    before, after = _from(0), _from(_paid(deferral, catch_up, employer))
    plan = _price({"solo_deferral": -deferral, "solo_catch_up": -catch_up, "solo_employer": -employer}, before, law=LAW)
    assert plan.diff.delta_agi == -(deferral + catch_up + employer)
    assert after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"] == pytest.approx(
        plan.diff.delta_total_tax, abs=.02)
    assert after["projected_state"]["tax"] - before["projected_state"]["tax"] == pytest.approx(
        plan.state_effect["delta_total_tax"], abs=.02)
    assert after["form_1040"]["line_13a_qbi_deduction"] < before["form_1040"]["line_13a_qbi_deduction"]


def test_more_money_is_worth_the_rest_of_the_whole():
    after = _from(_paid(deferral=3000, employer=1000))
    more, whole, first = (_price(changes, start, law=LAW) for changes, start in (
        ({"solo_deferral": -4000, "solo_employer": -2000}, after), ({"solo_deferral": -7000, "solo_employer": -3000}, _from(0)),
        ({"solo_deferral": -3000, "solo_employer": -1000}, _from(0))))
    assert more.diff.delta_total_tax == pytest.approx(whole.diff.delta_total_tax - first.diff.delta_total_tax, abs=.02)


@pytest.mark.parametrize("profit, paid, sep, ok", [
    (40000, _paid(deferral=24500), 0, True), (40000, _paid(deferral=24501), 0, False),
    (10000, _paid(deferral=9293), 0, True), (10000, _paid(deferral=9295), 0, False),  # 9,293.52 is left of the profit
    (40000, _paid(employer=7434), 0, True), (40000, _paid(employer=7436), 0, False),  # 20% of 37,174.09
    (40000, _paid(24500, 0, 6337), 0, True), (40000, _paid(24500, 0, 6339), 0, False),  # half of what the deferral leaves
    (40000, _paid(employer=5000), 2434, True), (40000, _paid(employer=5000), 2436, False),  # a SEP-IRA shares the 20%
    (40000, _paid(24500, 6337, 6337), 0, True), (40000, _paid(24500, 6339, 6337), 0, False),  # the extra takes the rest
    (100000, _paid(24500, 11250), 0, True), (100000, _paid(24500, 11251), 0, False),
    (600000, _paid(24500, 0, 47500), 0, True), (600000, _paid(24500, 0, 47501), 0, False),  # 72,000 for both parts
    (0, _paid(deferral=100), 0, False), (-5000, _paid(employer=100), 0, False),
])
def test_a_projection_refuses_more_than_the_worksheet_allows(profit, paid, sep, ok):
    """Publication 560. More would make the tax and every payment too low."""
    if ok:
        assert _project(paid, profit, sep_ira_deduction=sep).federal.adjustments > sum(paid[part] for part in ("deferral", "catch_up", "employer")) + sep
    else:
        with pytest.raises(ProjectionError, match="solo_401k_paid"):
            _project(paid, profit, sep_ira_deduction=sep)


@pytest.mark.parametrize("answer", [5000, "0", True, [], {"deferral": 100}, {"owner_age": 61}, {**_paid(), "roth": 1}, _paid(-1), _paid(float("nan")), _paid("some"),
                                    _paid(None), _paid(True)], ids=str)
def test_an_answer_that_is_not_clear_is_refused(answer):
    with pytest.raises(ProjectionError, match="solo_401k_paid"):
        _project(answer)


@pytest.mark.parametrize("key", ["elective_deferral", "total_annual_limit"])
def test_the_limits_must_be_fetched(key):
    law = _law()
    law["federal"]["retirement_401k"][key] = None
    with pytest.raises(ProjectionError, match=key):
        _project(_paid(deferral=1000), law=law)
    assert _project(0, law=law).federal.agi == _project(None, law=law).federal.agi == _project(_paid(), law=law).federal.agi


def test_the_report_asks_only_an_owner():
    asked = ["solo_401k_paid" in (_project(paid, profit, **more).adjustments_note or "") for paid, profit, more in (
        (None, 40000, {}), (0, 40000, {}), (_paid(), 40000, {}))]
    assert asked == [True, False, False]
    assert "solo_401k_paid" not in (_report(LAW, self_employment_net=0).adjustments_note or "")
    told = ["plan at work" in (_project(paid, ira_deduction=7000).adjustments_note or "") for paid in (_paid(1000), 0)]
    assert told == [True, False]
    assert "both spouses earned it" in _project(_paid(employer=1000)).business_owner_note


@pytest.mark.parametrize("paid, changes, elsewhere, most", [
    (_paid(deferral=10000), {"solo_deferral": -14500}, 0, "14,500"),
    (_paid(deferral=10000), {"solo_deferral": -4500}, 10000, "4,500"),
    (_paid(employer=5000), {"solo_employer": -2434}, None, "2,434"),
    (_paid(deferral=24500), {"solo_employer": -6337}, None, "6,337"),
    (_paid(deferral=24500, employer=2000), {"solo_employer": -4337}, None, "4,337"),
])
def test_the_page_leaves_room_for_what_is_paid(paid, changes, elsewhere, most):
    move = {**MORE, "changes": changes}
    if elsewhere is None:
        del move["deferrals_elsewhere"], move["deferral_choice"]
    else:
        move["deferrals_elsewhere"] = elsewhere
    assert _page(move, start=_from(paid), law=LAW)["moves"][0]["ready"]
    [(key, amount)] = changes.items()
    over = {**move, "changes": {key: amount - 1}}
    try:
        told = str(_page(over, start=_from(paid), law=LAW)["moves"][0].get("problem"))
    except scenario.ScenarioError as error:
        told = str(error)
    assert f"at most ${most} " in told


def test_the_extra_counts_what_is_paid_of_both_limits():
    """The normal limit is full with 20,000 paid and 4,500 now. Of the extra of 8,000, 3,000 is paid."""
    def page(paid, changes, elsewhere=0):
        return _page({**MORE, "owner_age": 50, "deferrals_elsewhere": elsewhere, "changes": changes}, start=_from(paid, 100000), law=LAW)
    assert page(_paid(20000), {"solo_deferral": -4500, "solo_catch_up": -8000})["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match="solo_deferral.*first"):
        page(_paid(20000), {"solo_deferral": -4499, "solo_catch_up": -8000})
    assert page(_paid(24500, 3000), {"solo_catch_up": -5000})["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match=r"at most \$5,000 "):
        page(_paid(24500, 3000), {"solo_catch_up": -5001})
    with pytest.raises(scenario.ScenarioError, match=r"at most \$3,000 "):
        page(_paid(24500, 3000), {"solo_catch_up": -3001}, elsewhere=2000)


def test_the_engine_counts_what_is_paid():
    """The highest yearly amount is 11,250, and 3,000 of it is paid."""
    start = _from(_paid(24500, 3000))
    assert _price({"solo_catch_up": -8250}, start, law=LAW).diff.delta_agi == -8250
    with pytest.raises(scenario.ScenarioError, match=r"at most \$8,250 more "):
        _price({"solo_catch_up": -8251}, start, law=LAW)


def test_new_money_never_pushes_out_an_extra_already_paid():
    """37,174.09 less 24,500 and 8,000 leaves 4,674 for the business, below its half of 6,337."""
    start = _from(_paid(24500, 8000))
    assert _price({"solo_employer": -4674}, start, law=LAW).diff.delta_agi == -4674
    with pytest.raises(scenario.ScenarioError, match=r"at most \$4,674 more "):
        _price({"solo_employer": -4675}, start, law=LAW)
    with pytest.raises(scenario.ScenarioError, match=r"at most \$0 more "):  # an extra means that the normal limit is full
        _price({"solo_deferral": -1}, _from(_paid(1000, 3000, 1000), 10000), law=LAW)


@pytest.mark.parametrize("age, most", [(49, 0), (50, 8000), (59, 8000), (60, 11250), (63, 11250), (64, 8000)])
def test_the_extra_follows_the_age_of_the_owner(age, most):
    """The age of the owner, and not of a spouse. 27,000 at a job has used 2,500 of the extra."""
    if most:
        assert _project(_paid(24500, most, age=age), 100000).federal.adjustments > 24500 + most
        assert _project(_paid(0, most - 2500, elsewhere=27000, age=age), 100000).federal.adjustments > most - 2500
        with pytest.raises(ProjectionError, match="solo_401k_paid.*at most"):
            _project(_paid(0, most - 2499, elsewhere=27000, age=age), 100000)
    with pytest.raises(ProjectionError, match=rf"solo_401k_paid.*at most \${most:,} "):
        _project(_paid(24500, most + 1, age=age), 100000)


@pytest.mark.parametrize("wrong", [{"owner_age": None}, {"owner_age": True}, {"owner_age": 50.5}, {"owner_age": "61"}, {"owner_age": 0},
                                   {"deferrals_elsewhere": None}, {"deferrals_elsewhere": -1}, {"deferrals_elsewhere": True}], ids=str)
def test_the_owner_answers_what_the_limits_need(wrong):
    [key] = wrong
    paid = _paid(24500, 1000) | wrong
    silent = {name: value for name, value in paid.items() if name != key}
    for answer in (paid, silent):
        with pytest.raises(ProjectionError, match=key):
            _project(answer, 100000)
    parts = {"deferral": 0, "catch_up": 0, "employer": 5000}
    assert _project(parts).federal.adjustments > 5000, "the part of the business needs neither"
    assert _project(parts | {"deferral": 1000, "deferrals_elsewhere": 0}).federal.adjustments > 6000, "a normal deferral needs no age"


def test_a_job_shares_the_normal_limit():
    assert _project(_paid(10000, elsewhere=14500)).federal.adjustments > 10000
    with pytest.raises(ProjectionError, match=r"solo_401k_paid.*at most \$9,999 "):
        _project(_paid(10000, elsewhere=14501))
    assert _project(_paid(employer=1000, elsewhere=30000)).federal.adjustments > 1000


def test_the_higher_extra_names_the_limit_that_is_not_fetched():
    law = _law()
    law["federal"]["retirement_401k"] = LAW["federal"]["retirement_401k"] | {"catch_up_60_63": None}
    assert _project(_paid(24500, 8000), 100000, law=law).federal.adjustments > 32500
    with pytest.raises(ProjectionError, match="catch_up_60_63.*fetch"):
        _project(_paid(24500, 8001), 100000, law=law)


def test_an_extra_before_the_normal_limit_is_full_is_refused():
    """It is a normal deferral then, and leaves less for the business."""
    assert _project(_paid(20000, 3000, elsewhere=4500), 100000).federal.adjustments > 23000
    with pytest.raises(ProjectionError, match="solo_401k_paid.*normal limit"):
        _project(_paid(20000, 3000, elsewhere=4499), 100000)


def test_an_extra_beside_a_full_limit_at_a_job_leaves_the_business_alone():
    """The 72,000 are for the business alone when a job took the normal limit."""
    assert _project(_paid(0, 8000, 72000), 600000).federal.adjustments > 80000
    start = _from(_paid(0, 8000), 50000)  # 46,467.61 after half the SE tax: 20% is 9,293
    assert _price({"solo_employer": -9293}, start, law=LAW).diff.delta_agi == -9293
    with pytest.raises(scenario.ScenarioError, match=r"at most \$9,293 more "):
        _price({"solo_employer": -9294}, start, law=LAW)


def test_the_page_takes_the_higher_answer_about_other_jobs():
    """The projection was given 20,000 at a job, and the move says 0 or 22,000."""
    def page(amount, elsewhere):
        move = {**MORE, "changes": {"solo_deferral": -amount}, "deferrals_elsewhere": elsewhere}
        return _page(move, start=_from(_paid(1000, elsewhere=20000)), law=LAW)["moves"][0]
    assert page(3500, 0)["ready"] and page(1500, 22000)["ready"]
    for amount, elsewhere, most in ((3501, 0, "3,500"), (1501, 22000, "1,500")):
        with pytest.raises(scenario.ScenarioError, match=rf"at most \${most} "):
            page(amount, elsewhere)
    with pytest.raises(scenario.ScenarioError, match=r"at most \$3,500 more "):
        _price({"solo_deferral": -3501}, _from(_paid(1000, elsewhere=20000)), law=LAW)


def test_a_plan_that_holds_money_is_not_opened_next_year():
    """Its deferral must be chosen in the year, so April 15 without a choice would lose the deduction."""
    move = {**SOLO, "changes": {"solo_deferral": -1000}}
    assert _page(move, start=_from(0), law=LAW)["moves"][0]["ready"]
    for paid in (_paid(1000), _paid(employer=1000)):
        with pytest.raises(scenario.ScenarioError, match="plan_opens_next_year"):
            _page(move, start=_from(paid), law=LAW)
        assert _page({**move, "deferral_choice": "made"}, start=_from(paid), law=LAW)["moves"][0]["ready"]


def test_a_pay_cut_beside_a_deferral_already_paid_is_named():
    cut = {"name": "More 401(k) at work", "changes": {"wages": -10000}, "by": "2026-12-31", "cash": 0, "later": "Taxed later."}
    told = ["use the same limit" in str(_page(cut, start=_from(paid), law=LAW)["notes"])
            for paid in (_paid(24500), _paid(0, 1000), _paid(employer=1000), 0)]
    assert told == [True, True, False, False]


def test_the_page_asks_if_the_projection_holds_all_of_it():
    unsure = {**MORE, "solo_confirmed": False}
    asked = str(_page(unsure, start=_from(_paid(1000)), law=LAW)["moves"][0]["missing"])
    assert "solo_401k_paid" in asked and "no Roth money" in asked and "5305-SEP" in asked and "no employees" in asked and "nothing is paid yet" not in asked
    finished = _from(0)
    del finished["meta"]["projected_as_of"]
    asked = str(_page(unsure, start=finished, law=LAW)["moves"][0]["missing"])
    assert "solo_401k_paid" not in asked and "nothing is paid yet" in asked


def test_a_new_sep_beside_a_paid_solo_plan_is_refused():
    row = _page(SEP, start=_from(_paid(1000)), law=LAW)["moves"][0]
    assert row["total"] is None and "solo 401(k)" in row["problem"]


def test_a_cost_after_a_lawful_deferral_is_still_priced():
    """A deferral may pass 20% of the profit. After the cost, 32,527.33 is left: half of what the deferral leaves is 4,013.67."""
    assert _page(COST, start=_from(_paid(24500)), law=LAW)["moves"][0]["total"] < 0
    assert _page(COST, start=_from(_paid(24500, 0, 4013)), law=LAW)["moves"][0]["total"] < 0
    for paid in (_paid(24500, 0, 4016), _paid(24500, 6000, 4013)):
        row = _page(COST, start=_from(paid), law=LAW)["moves"][0]
        assert row["total"] is None and "retirement plan" in row["problem"]
