"""The extra deferral into a solo 401(k) from age 50: Publication 560's worksheet, steps 16 to 18."""
import pytest

from agents.lib import scenario
from tests.test_projected_california import _law
from tests.test_year_end_business import COST, _page, _price, _start
from tests.test_year_end_report import _command, workspace  # noqa: F401
from tests.test_year_end_solo_401k import SOLO

LAW = _law()
LAW["federal"]["retirement_401k"] |= {"catch_up_50_plus": 8000, "catch_up_60_63": 11250}
CATCH = {**SOLO, "changes": {"solo_deferral": -24500, "solo_catch_up": -8000}, "owner_age": 50}


def _priced(changes, profit=100000, **more):
    return _price(changes, _start(profit, law=LAW, **more), law=LAW)


def _paged(*moves):
    return _page(*moves, start=_start(100000, law=LAW), law=LAW)


def test_a_catch_up_saves_what_a_sep_of_the_same_amount_saves():
    extra, sep = _priced({"solo_catch_up": -8000}), _priced({"sep_ira": -8000})
    assert extra.diff.delta_total_tax == sep.diff.delta_total_tax < 0
    assert extra.state_effect["delta_total_tax"] == sep.state_effect["delta_total_tax"] < 0


@pytest.mark.parametrize("profit, paid, employer, most", [
    (40000, 0, 6337, 6337),  # 37,174.09 less 24,500 and 6,337
    (40000, 2000, 4337, 6337),  # the SEP-IRA is a part of the business too
    (100000, 0, 18587, 11250),  # the highest yearly amount
])
def test_a_catch_up_stops_at_the_profit_and_at_the_limit(profit, paid, employer, most):
    changes = {"solo_deferral": -24500, "solo_employer": -employer}
    assert _priced(changes | {"solo_catch_up": -most}, profit, sep_ira_deduction=paid).diff.delta_total_tax < 0
    with pytest.raises(scenario.ScenarioError, match=rf"at most \${most:,} "):
        _priced(changes | {"solo_catch_up": -most - 1}, profit, sep_ira_deduction=paid)


def test_a_catch_up_leaves_the_part_of_the_business_alone():
    """72,000 a year is for the other two parts: a low limit of 30,000 leaves 5,500 with or without the extra."""
    law = _law()
    law["federal"]["retirement_401k"] = LAW["federal"]["retirement_401k"] | {"total_annual_limit": 30000}
    start = _start(100000, law=law)
    for extra in ({}, {"solo_catch_up": -8000}):
        assert _price({"solo_deferral": -24500, "solo_employer": -5500} | extra, start, law=law).diff.delta_total_tax < 0
        with pytest.raises(scenario.ScenarioError, match=r"at most \$5,500 "):
            _price({"solo_deferral": -24500, "solo_employer": -5501} | extra, start, law=law)


@pytest.mark.parametrize("age, most", [(49, 0), (50, 8000), (59, 8000), (60, 11250), (63, 11250), (64, 8000)])
def test_the_page_knows_the_limit_of_each_age(age, most):
    def page(amount):
        return _paged({**CATCH, "owner_age": age, "changes": {"solo_deferral": -24500, "solo_catch_up": -amount}})
    if most:
        assert page(most)["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match=rf"at most \${most:,} "):
        page(most + 1)


def test_the_extra_comes_after_the_whole_normal_limit():
    """Over every job: 14,500 there and 10,000 here are the normal limit. 27,000 there has used 2,500 of the extra."""
    def page(deferral, elsewhere, extra):
        changes = {"solo_deferral": -deferral, "solo_catch_up": -extra} if deferral else {"solo_catch_up": -extra}
        return _paged({**CATCH, "changes": changes, "deferrals_elsewhere": elsewhere})
    assert page(10000, 14500, 8000)["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match="solo_deferral.*first"):
        page(9000, 14500, 8000)
    assert page(0, 27000, 5500)["moves"][0]["ready"]
    with pytest.raises(scenario.ScenarioError, match=r"at most \$5,500 "):
        page(0, 27000, 5501)


def test_the_page_needs_the_age_and_the_choice():
    for wrong in (None, True, 50.5, "50", 0):
        with pytest.raises(scenario.ScenarioError, match="owner_age"):
            _paged({**CATCH, "owner_age": wrong})
    for key in ("deferrals_elsewhere", "deferral_choice"):
        with pytest.raises(scenario.ScenarioError, match=key):
            _paged({name: value for name, value in CATCH.items() if name != key} | {"changes": {"solo_catch_up": -8000}})
    with pytest.raises(scenario.ScenarioError, match="does not count"):
        _paged({**CATCH, "by": "2027-04-16"})
    with pytest.raises(scenario.ScenarioError, match="one move"):
        _paged({**CATCH, "changes": {"solo_deferral": -24500}},
               {**CATCH, "name": "Extra", "changes": {"solo_catch_up": -8000}, "deferrals_elsewhere": 24500})


def test_the_extra_alone_follows_the_rules_of_a_deferral():
    """A job took the normal limit. The last day and the warning beside a pay cut are the same as for a normal deferral."""
    alone = {**CATCH, "changes": {"solo_catch_up": -8000}, "deferrals_elsewhere": 24500}
    pay_cut = {"name": "More 401(k) at work", "changes": {"wages": -1000}, "by": "2026-12-31", "cash": 0, "later": "Taxed later."}
    assert "use the same limit" in str(_paged(alone, pay_cut)["notes"])
    for move in ({**alone, "by": "2027-04-16"}, {**alone, "by": "2027-01-01", "deferral_choice": "by_december_31"}):
        with pytest.raises(scenario.ScenarioError, match="does not count"):
            _paged(move)


def test_the_saved_page_keeps_the_answers_it_was_priced_with():
    row = _paged(CATCH)["moves"][0]
    assert row["answers"] == {key: CATCH[key] for key in ("solo_confirmed", "deferrals_elsewhere", "deferral_choice", "owner_age")}
    assert _paged(COST)["moves"][0]["answers"] == {}


@pytest.mark.parametrize("answer", ["yes, SSN " + "-".join(("123", "45", "6789")), 10 ** 8, float("nan"), None, ["yes"], {"note": "yes"}], ids=str)
@pytest.mark.parametrize("key", ["solo_confirmed", "deferrals_elsewhere", "deferral_choice", "owner_age"])
def test_the_saved_page_keeps_no_free_text_as_an_answer(key, answer):
    """The employer part alone does not read these answers, so nothing else refuses them."""
    row = _paged({**CATCH, "changes": {"solo_employer": -1000}, key: answer})["moves"][0]
    assert row["answers"] == {name: CATCH[name] for name in ("solo_confirmed", "deferrals_elsewhere", "deferral_choice", "owner_age") if name != key}


def test_the_limit_must_be_fetched():
    law = _law()
    with pytest.raises(scenario.ScenarioError, match="catch_up_50_plus"):
        _price({"solo_catch_up": -1000}, _start(100000, law=law), law=law)


def test_a_single_run_refuses_the_extra(workspace, capsys):  # noqa: F811
    """Only the page asks for the age and for the deferrals at every job, and both decide how much counts."""
    assert _command(workspace, "solo_catch_up=-1000", "--no-save") == 1
    assert "--moves" in capsys.readouterr().err
    assert _command(workspace, "wages=-1000", "--no-save") == 0


def _law_without(key):
    law = _law()
    law["federal"]["retirement_401k"] = {**LAW["federal"]["retirement_401k"], key: None}
    return law


@pytest.mark.parametrize("key", ["elective_deferral", "catch_up_50_plus"])
@pytest.mark.parametrize("changes", [CATCH["changes"], {"solo_catch_up": -8000}], ids=["both", "extra alone"])
def test_a_limit_that_is_not_fetched_stops_its_own_row_only(key, changes):
    law = _law_without(key)
    move = {**CATCH, "changes": changes, "deferrals_elsewhere": 24500 + changes.get("solo_deferral", 0)}
    page = _page(COST, move, start=_start(100000, law=law), law=law)
    assert page["moves"][0]["federal"] < 0 and page["moves"][1]["federal"] is None and key in page["moves"][1]["problem"]


def test_without_the_higher_limit_an_owner_of_61_gets_the_normal_extra():
    """34,500 at other jobs has used 10,000 of an extra of 8,000."""
    law = _law_without("catch_up_60_63")

    def page(extra, elsewhere):
        return _page({**CATCH, "owner_age": 61, "changes": {"solo_catch_up": -extra}, "deferrals_elsewhere": elsewhere},
                     start=_start(100000, law=law), law=law)
    assert page(8000, 24500)["moves"][0]["ready"]
    for extra, elsewhere, most in ((8001, 24500, "8,000"), (8000, 34500, "0"), (8000, 30000, "2,500")):
        with pytest.raises(scenario.ScenarioError, match=rf"at most \${most} "):
            page(extra, elsewhere)
