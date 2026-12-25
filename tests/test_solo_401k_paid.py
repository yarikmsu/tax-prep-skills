"""Money already paid into a solo 401(k), in the projection and on the year-end page that starts from it."""
import pytest

from agents.lib import scenario
from agents.lib.projection import ProjectionError
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_california import _law, _report
from tests.test_year_end_business import COST, SEP, _page, _price, _start
from tests.test_year_end_solo_401k import SOLO

LAW = _law()
LAW["federal"]["retirement_401k"] |= {"catch_up_50_plus": 8000, "catch_up_60_63": 11250}
OLDER = FAMILY | {"flags": FAMILY["flags"] | {"age_60_63_primary": True}}
MORE = {**SOLO, "deferral_choice": "by_december_31", "by": "2026-12-31"}


def _paid(deferral=0, catch_up=0, employer=0):
    return {"deferral": deferral, "catch_up": catch_up, "employer": employer}


def _from(paid, profit=40000, **more):
    more = {"profile": OLDER} | more
    return _start(profit, law=LAW, solo_401k_paid=paid, **more)


def _project(paid, profit=40000, law=LAW, **more):
    more = {"profile": OLDER} | more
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
        assert _project(paid, profit, sep_ira_deduction=sep).federal.adjustments > sum(paid.values()) + sep
    else:
        with pytest.raises(ProjectionError, match="solo_401k_paid"):
            _project(paid, profit, sep_ira_deduction=sep)


@pytest.mark.parametrize("answer", [5000, "0", True, [], {"deferral": 100}, {**_paid(), "roth": 1}, _paid(-1), _paid(float("nan")), _paid("some"),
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


def test_the_report_asks_only_an_owner_and_says_what_it_did_not_check():
    asked = ["solo_401k_paid" in (_project(paid, profit, **more).adjustments_note or "") for paid, profit, more in (
        (None, 40000, {}), (0, 40000, {}), (_paid(), 40000, {}))]
    assert asked == [True, False, False]
    assert "solo_401k_paid" not in (_report(LAW, self_employment_net=0).adjustments_note or "")
    told = ["every job" in (_project(paid).adjustments_note or "") for paid in (_paid(deferral=1000), _paid(employer=1000), 0)]
    assert told == [True, False, False]
    told = ["age 50" in (_project(paid).adjustments_note or "") for paid in (_paid(24500, 1000), _paid(1000))]
    assert told == [True, False]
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
    start = _from(_paid(1000, 3000, 1000), 10000)  # 9,293.52: 4,293 is left, below the 7,293 of step 12
    assert _price({"solo_deferral": -4293}, start, law=LAW).diff.delta_agi == -4293
    with pytest.raises(scenario.ScenarioError, match=r"at most \$4,293 more "):
        _price({"solo_deferral": -4294}, start, law=LAW)


@pytest.mark.parametrize("flags, filing_status, most", [
    ({}, "MFJ", 0), ({"age_50_plus_primary": True}, "MFJ", 8000), ({"age_50_plus_spouse": True}, "MFJ", 8000),
    ({"age_60_63_spouse": True}, "MFJ", 11250), ({"age_50_plus_primary": True, "age_60_63_primary": True}, "MFJ", 11250),
    ({"age_60_63_spouse": True}, "Single", 0),
])
def test_the_extra_follows_the_ages_on_the_profile(flags, filing_status, most):
    profile = FAMILY | {"filing_status": filing_status, "flags": FAMILY["flags"] | flags}
    owner = {"business_owner_ss_wages": None} if filing_status == "Single" else {}

    def project(extra):
        return _report(LAW, profile=profile, self_employment_net=100000, solo_401k_paid=_paid(24500, extra),
                       **{"business_owner_ss_wages": 0} | owner)
    if most:
        assert project(most).federal.adjustments > 24500 + most
    with pytest.raises(ProjectionError, match="solo_401k_paid.*" + (f"{most:,}" if most else "age_50_plus_primary")):
        project(most + 1)


def test_the_higher_extra_names_the_limit_that_is_not_fetched():
    law = _law()
    law["federal"]["retirement_401k"] = LAW["federal"]["retirement_401k"] | {"catch_up_60_63": None}
    assert _project(_paid(24500, 8000), 100000, law=law).federal.adjustments > 32500
    with pytest.raises(ProjectionError, match="catch_up_60_63.*fetch"):
        _project(_paid(24500, 8001), 100000, law=law)


def test_an_extra_is_a_normal_deferral_until_the_normal_limit_is_full():
    """9,293.52 less 7,400 leaves 1,893.52, and the business can pay half of it (step 12). 946 there, and not 20% of all, 1,858."""
    assert _project(_paid(0, 7400, 946), 10000).federal.adjustments > 8346
    with pytest.raises(ProjectionError, match="solo_401k_paid.*normal limit"):
        _project(_paid(0, 7400, 1858), 10000)
    start = _from(_paid(0, 7400), 10000)
    assert _price({"solo_employer": -946}, start, law=LAW).diff.delta_agi == -946
    with pytest.raises(scenario.ScenarioError, match=r"at most \$946 more "):
        _price({"solo_employer": -947}, start, law=LAW)
    # After a cost of 5,000 the business may pay 80 at most: 4,646.76 less 4,485 is 161.76.
    for paid, fits in ((_paid(0, 4485, 80), True), (_paid(0, 4485, 160), False)):
        row = _page(COST, start=_from(paid, 10000), law=LAW)["moves"][0]
        assert (row["total"] is not None) is fits


def test_the_page_refuses_an_extra_paid_too_early():
    """20,000 and an extra of 3,000: the first 3,000 over 20,000 is still under the normal limit."""
    move = {**MORE, "owner_age": 61, "changes": {"solo_deferral": -4500}}
    with pytest.raises(scenario.ScenarioError, match="solo_401k_paid.*normal limit"):
        _page(move, start=_from(_paid(20000, 3000), 100000), law=LAW)
    with pytest.raises(scenario.ScenarioError, match="solo_401k_paid.*normal limit"):
        _page({**move, "changes": {"solo_catch_up": -1000}}, start=_from(_paid(20000, 3000), 100000), law=LAW)
    move["changes"], move["deferrals_elsewhere"] = {"solo_catch_up": -1000}, 4500
    assert _page(move, start=_from(_paid(20000, 3000), 100000), law=LAW)["moves"][0]["ready"]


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
