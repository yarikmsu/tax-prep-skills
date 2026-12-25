"""The credit for savers (IRC 25B, Form 8880) falls in steps, so a small December move can cost or bring all of it.

The planners do not price it. They say what it can be before and after a move. The figures are those of the 2026 Form 8880."""
import copy
import re

import pytest

from agents.lib import roth_ladder, scenario
from agents.lib.tax_law_fetcher import TaxLawSetError, _check_against, _reference_for
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY
from tests.test_year_end_business import _start
from tests.test_year_end_gift import LAW

BLOCK = {"max_contribution": 2000, "rates": [0.5, 0.2, 0.1],
         "agi_limits": {"mfj": [48500, 52500, 80500], "hoh": [36375, 39375, 60375], "other": [24250, 26250, 40250]}}
SAVERS = copy.deepcopy(LAW)
SAVERS["federal"]["savers_credit"] = BLOCK


def _at(agi):
    """A start with exactly this income."""
    known = _start(0, law=LAW, wages=30000)["form_1040"]["line_11_agi"]
    start = _start(0, law=LAW, wages=30000, other_income=round(agi - known, 2))
    assert start["form_1040"]["line_11_agi"] == agi
    return start


def _report(change, agi, law=SAVERS, profile=FAMILY, key="ira_distribution"):
    return scenario.build_report(_at(agi), profile, law, 2026, "s", {key: change} if change else {}, None, DAY)


def _note(report):
    return " ".join(line for line in scenario._open_points(report) if "Form 8880" in line)


@pytest.mark.parametrize("agi, change, before, after", [
    (80500, 1, "$400", "$0"),          # the last dollar of the last step
    (80501, -1, "$0", "$400"),
    (52500, 1, "$800", "$400"),
    (48500, 1, "$2,000", "$800"),
    (48500, 40000, "$2,000", "$0"),
    (90000, -45000, "$0", "$2,000"),
])
def test_a_move_over_a_step_says_what_the_credit_can_be(agi, change, before, after):
    """Two people, up to 2,000 each, at 50%, 20% and 10%."""
    note = _note(_report(change, agi))
    assert f"up to {before} before" in note and f"up to {after} after" in note
    assert "not in the figures" in note and "student" in note


@pytest.mark.parametrize("agi, change", [(80501, 1), (90000, -9499), (200000, -500)])
def test_nothing_is_said_over_the_last_step(agi, change):
    assert not _note(_report(change, agi))


def test_new_savings_under_the_last_step_can_bring_the_credit():
    note = _note(_report(-2000, 70000))
    assert "10% of" in note and "$2,000" in note and "before" not in note
    assert not _note(_report(0, 70000)), "nothing changes"


@pytest.mark.parametrize("status, limits, people", [
    ("MFJ", (48500, 52500, 80500), 2), ("HoH", (36375, 39375, 60375), 1), ("Single", (24250, 26250, 40250), 1),
    ("MFS", (24250, 26250, 40250), 1), ("QSS", (24250, 26250, 40250), 1),
])
def test_each_status_reads_its_own_column(status, limits, people):
    """A surviving spouse reads the column of a single filer, not of a couple. The form is filled in whole dollars."""
    for limit, rate, lower in zip(limits, (.5, .2, .1), (.2, .1, 0), strict=True):
        assert scenario.savers_credit_steps(SAVERS, status, 2026, limit + .49, limit + .5) == (
            pytest.approx(rate * 2000 * people), pytest.approx(lower * 2000 * people), lower)


def test_without_the_figures_of_the_year_the_page_keeps_its_standing_line():
    assert not _note(_report(1, 80500, law=LAW))
    assert "Form 8880" in scenario.NOT_COUNTED


@pytest.mark.parametrize("flags, said", [
    ({"claims_foreign_earned_income_exclusion": True}, True), ({}, True),
    ({"lives_abroad": False, "moved_abroad_this_year": False, "claims_foreign_earned_income_exclusion": False}, False),
])
def test_income_from_abroad_counts_for_the_steps(flags, said):
    """Form 8880, line 8, adds back what the return leaves out."""
    note = _note(_report(1, 80500, profile={**FAMILY, "flags": flags}))
    assert "January 1, 2024" in note and ("Income from abroad" in note) is said


def test_the_year_end_page_and_the_saved_scenario_say_it():
    move = {"name": "Convert to a Roth IRA", "changes": {"ira_distribution": 1000}, "by": "2026-12-31", "cash": 0, "later": "Tax-free growth."}
    page = scenario.build_year_end(_at(80000), FAMILY, SAVERS, 2026, [move], DAY)
    assert "Form 8880" in str(page["moves"][0]["notes"])
    assert "up to $400 before" in scenario.render_year_end(page)
    assert "up to $400 before" in scenario.render_markdown(_report(1000, 80000))


def _page(agi, *changes, law=SAVERS):
    moves = [{"name": f"Move {n}", "changes": change, "by": "2026-12-31", "cash": 0, "later": "-"} for n, change in enumerate(changes)]
    return scenario.render_year_end(scenario.build_year_end(_at(agi), FAMILY, law, 2026, moves, DAY))


@pytest.mark.parametrize("agi, changes, before, after", [
    (81030, ({"wages": -1000}, {"ira_distribution": 5000}), "$0", "$0"),     # one move brings it, the other loses it again
    (80000, ({"ira_distribution": 400}, {"short_term_gain": 400}), "$400", "$0"),   # neither crosses the step alone
    (81030, ({"wages": -300}, {"wages": -300}), "$0", "$400"),
])
def test_the_page_says_what_all_moves_do_to_the_credit(agi, changes, before, after):
    """A note under a move is about that move alone. Beside the total it read as if the credit were there."""
    page = _page(agi, *changes)
    table = page.split("## Each move")[0]
    assert f"**All moves together: the credit for savers (Form 8880) can be up to {before} before them and up to {after} after them.**" in table


@pytest.mark.parametrize("agi, changes, crossing", [
    (80000, ({"ira_distribution": 1000}, {"wages": -100}), ["Move 0: $400 before, $0 after"]),
    (81030, ({"wages": -600}, {"wages": -700}, {"ira_distribution": 5000}),
     ["Move 0: $0 before, $400 after", "Move 1: $0 before, $400 after"]),
])
def test_every_move_that_crosses_a_step_says_so(agi, changes, crossing):
    """The long note stands on the page once. Where it is left out, the move still names its own step."""
    each = _page(agi, *changes).split("## Each move")[1].split("## What the figures")[0]
    said = []
    for move in each.split("- **Move ")[1:]:
        assert move.count("crosses a step") <= 1, "the long note is not repeated in short"
        step = re.search(r"crosses a step .*up to (\S+) before .*up to (\S+) after", move)
        said += [f"Move {move[0]}: {step[1]} before, {step[2]} after"] if step else []
    assert sorted(said) == crossing


@pytest.mark.parametrize("agi, changes", [
    (80000, ({"ira_distribution": 1000},)),                               # one move: its own note says all
    (80000, ({"ira_distribution": 1000}, {"short_term_gain": 1000})),     # each one ends where the list ends
    (90000, ({"ira_distribution": 1000}, {"short_term_gain": 1000})),
    (81030, ({"wages": -1000}, {})),                                      # a tax payment changes no tax and has no income of its own
])
def test_no_line_when_the_moves_end_where_the_list_ends(agi, changes):
    assert "All moves together: the credit" not in _page(agi, *changes)


def test_a_move_without_a_price_and_a_list_without_one_do_not_break_the_page():
    todo = _page(81030, {"wages": -1000}, {}, {"ira_distribution": 5000})
    assert "All moves together: the credit" in todo, "a move that changes no tax is not compared"
    assert "All moves together: the credit" not in _page(81030, {"wages": -1000}, {"ira_distribution": 5000}, law=LAW)
    refused = _page(81030, {"wages": -1000}, {"cash_gift": 1500}, {"cash_gift": 1500})
    assert "There is no figure for all moves together" in refused and "All moves together: the credit" not in refused


def _ladder(agi, law=SAVERS, amount=12000):
    return roth_ladder.build_ladder(_at(agi), FAMILY, law, 2026, max_amount=amount, step=4000, name="r", today=DAY)


def test_the_roth_ladder_names_the_rung_that_crosses_a_step():
    """From 50,000: 54,000 is over the step at 52,500, and the next step is at 80,500."""
    ladder = _ladder(50000)
    assert [bool(rung.flags) for rung in ladder.rungs] == [False, True, False, False]
    [crossing] = [item for item in ladder.crossings if item.kind == "savers"]
    assert (crossing.at_amount, crossing.magi) == (4000, 54000)
    text = roth_ladder.render_markdown(ladder)
    assert "from up to $800 to up to $400" in text and "is not in the cost" in text


def test_a_large_rung_can_cross_two_steps_and_none_is_left_after_the_last():
    [crossing] = [item for item in _ladder(50000, amount=40000).crossings if item.kind == "savers" and item.magi > 80500]
    assert "from up to $400 to up to $0" in crossing.label
    assert not [item for item in _ladder(80501).crossings if item.kind == "savers"]
    assert not [item for item in _ladder(50000, law=LAW).crossings if item.kind == "savers"]
    assert "Form 8880" in roth_ladder.render_markdown(_ladder(50000, law=LAW)), "the standing line stays"


@pytest.mark.parametrize("change", [1000, 1])
def test_the_step_is_measured_from_line_11_and_not_from_the_planners_own_sum(change):
    """A return in whole dollars can sit up to 0.99 off the sum of its lines."""
    start = _at(80500)
    start["form_1040"]["line_11_agi"] = 80499.40
    report = scenario.build_report(start, FAMILY, SAVERS, 2026, "s", {"ira_distribution": change}, None, DAY)
    assert ("crosses a step" in _note(report)) is (change == 1000)
    start = _at(80500.90)
    start["form_1040"]["line_11_agi"] = 80500
    assert "up to $400 before" in _note(scenario.build_report(start, FAMILY, SAVERS, 2026, "s", {"ira_distribution": change}, None, DAY))


def test_money_of_an_employer_or_a_business_does_not_count():
    note = _note(_report(-1000, 70000))
    assert "own money" in note and "SEP-IRA" in note and "employer" in note


def test_from_2027_another_rule_replaces_this_credit():
    """The 2026 Form 8880 says it: from 2027 returns a match by the government replaces the credit for these accounts."""
    assert scenario.savers_credit_steps(SAVERS, "MFJ", 2027, 80500, 80501) == (0, 0, 0)
    with pytest.raises(TaxLawSetError, match="not in the schema"):
        _reference_for("federal.savers_credit", {"federal": {}}, BLOCK, 2027)


@pytest.mark.parametrize("path, value", [("rates", [0.5, 0.2, 0.1]), ("max_contribution", 2000), ("agi_limits.mfj", [1, 2, 3])])
def test_the_block_is_written_as_a_whole(path, value):
    """One leaf alone leaves the others empty, and an empty column would turn the warning off."""
    with pytest.raises(TaxLawSetError, match="complete"):
        _reference_for(f"federal.savers_credit.{path}", {"federal": {}}, value, 2026)


@pytest.mark.parametrize("broken", [
    {**BLOCK, "max_contribution": None}, {**BLOCK, "rates": []}, {**BLOCK, "agi_limits": {**BLOCK["agi_limits"], "mfj": []}},
    {"max_contribution": 2000}, "text",
], ids=str)
def test_a_block_that_is_not_complete_is_refused_by_name(broken):
    law = copy.deepcopy(SAVERS)
    law["federal"]["savers_credit"] = broken
    with pytest.raises(scenario.ScenarioError, match="federal.savers_credit"):
        _report(1, 80500, law=law)
    with pytest.raises((scenario.ScenarioError, roth_ladder.RothLadderError), match="federal.savers_credit"):
        _ladder(50000, law=law)


def test_the_ladder_counts_income_from_abroad():
    """Form 8880 adds it back. A confirmed amount moves the step, and without one the ladder says so."""
    abroad = {**FAMILY, "flags": {"claims_foreign_earned_income_exclusion": True}}

    def ladder(profile, agi=50000, law=SAVERS, **more):
        report = roth_ladder.build_ladder(_at(agi), profile, law, 2026, max_amount=4000, step=4000, name="r", today=DAY, **more)
        return [item.label for item in report.crossings if item.kind == "savers"], "Income from abroad" in roth_ladder.render_markdown(report)
    assert ladder(abroad)[1]
    assert ladder(abroad, 36000) == ([], True), "no step on the income of the return, and maybe one with the rest"
    assert ladder(abroad, law=LAW)[1] is False
    assert ladder(abroad, niit_magi_addbacks=60000) == ([], False)
    [text], said = ladder(abroad, niit_magi_addbacks=29000)
    assert "from up to $400 to up to $0" in text and not said
    home = {**FAMILY, "flags": {"lives_abroad": False, "moved_abroad_this_year": False, "claims_foreign_earned_income_exclusion": False}}
    labels, said = ladder(home)
    assert labels and not said


@pytest.mark.parametrize("agi", [70000, 80500])
def test_a_credit_that_the_return_already_claims_is_not_counted_twice(agi):
    """Line 20 is held, so both figures already have it taken off."""
    start = _at(agi)
    assert "line 20" not in _note(scenario.build_report(start, FAMILY, SAVERS, 2026, "s", {"ira_distribution": 1000}, None, DAY))
    start["form_1040"]["line_20_schedule3_line8"] = 400
    start["form_1040"]["line_24_total_tax"] -= 400
    note = _note(scenario.build_report(start, FAMILY, SAVERS, 2026, "s", {"ira_distribution": 1000}, None, DAY))
    assert "$400 of credits on Form 1040 line 20" in note and "do not add it again" in note


@pytest.mark.parametrize("case, value", [
    ("two steps", {**BLOCK, "agi_limits": {**BLOCK["agi_limits"], "mfj": [48500, 80500]}}),
    ("not rising", {**BLOCK, "agi_limits": {**BLOCK["agi_limits"], "hoh": [39375, 36375, 60375]}}),
    ("rates that rise", {**BLOCK, "rates": [0.1, 0.2, 0.5]}),
    ("a percent", {**BLOCK, "rates": [50, 20, 10]}),
    ("a zero amount", {**BLOCK, "max_contribution": 0}),
    ("cents", {**BLOCK, "max_contribution": 2000.5}),
    ("an empty column", {**BLOCK, "agi_limits": {**BLOCK["agi_limits"], "other": []}}),
    ("no amount", {**BLOCK, "max_contribution": None}),
    ("a status is missing", {**BLOCK, "agi_limits": {"mfj": [48500, 52500, 80500]}}),
])
def test_the_cache_refuses_a_block_that_is_not_the_table(case, value):
    data = {"federal": {}}
    reference = _reference_for("federal.savers_credit", data, value, 2026)
    _check_against("federal.savers_credit", reference, BLOCK, year=2026)
    with pytest.raises(TaxLawSetError):
        _check_against("federal.savers_credit", reference, value, year=2026)
