"""One page for "what can I still do by December 31?".

Every figure must be the one that /tax-scenario gives for the same change."""
import copy
import json

import pytest

from agents.lib import scenario
from agents.lib.projection.exposure import projected_result
from agents.lib.tax_computations.state.planning import no_state_income_tax
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY
from tests.test_projected_california import LAST, _law, _report

LAW = _law()
START = projected_result(_report(LAW, capital_gains_short=12000), FAMILY, LAST)
LOSS = {"name": "Sell the losing fund", "changes": {"capital_gains": -9000}, "by": "2026-12-31", "cash": 0,
        "later": "The new shares have a lower cost, so a later sale is taxed more."}
DEFER = {"name": "Put 6,000 more into the 401(k)", "changes": {"wages": -6000}, "by": "2026-12-31", "cash": 6000,
         "later": "Withdrawals are taxed in retirement."}
CONVERT = {"name": "Convert 20,000 to Roth", "changes": {"roth_conversion": 20000}, "by": "2026-12-31", "cash": 0,
           "later": "No tax on this money later."}
HSA = {"name": "Fill the HSA", "changes": {"deduction": -3000}, "by": "2027-04-15", "cash": 3000, "state_follows": False,
       "later": "Free of federal tax for medical costs."}
PAY = {"name": "Pay the January estimate", "changes": {}, "by": "2027-01-15", "cash": 2500, "later": "Avoids a penalty."}


def _year_end(*moves, start=START, law=LAW, today=DAY):
    return scenario.build_year_end(start, FAMILY, law, 2026, [copy.deepcopy(move) for move in moves], today)


def _alone(changes):
    return scenario.build_report(START, FAMILY, LAW, 2026, "s", changes, None, DAY)


def test_each_move_and_all_together_are_priced_by_the_scenario_engine():
    report = _year_end(LOSS, DEFER, CONVERT)
    rows = {row["name"]: row for row in report["moves"]}
    for move, changes in ((LOSS, {"capital_gains": -9000}), (DEFER, {"wages": -6000}), (CONVERT, {"ira_distribution": 20000})):
        alone = _alone(changes)
        assert rows[move["name"]]["federal"] == alone.diff.delta_total_tax
        assert rows[move["name"]]["state"] == alone.state_effect["delta_total_tax"]
        assert rows[move["name"]]["total"] == alone.state_effect["combined_delta_tax"]
    together = _alone({"capital_gains": -9000, "wages": -6000, "ira_distribution": 20000})
    assert report["together"]["total"] == together.state_effect["combined_delta_tax"]
    assert report["together"]["federal"] == together.diff.delta_total_tax
    assert rows[LOSS["name"]]["total"] < 0 < rows[CONVERT["name"]]["total"]


# At home all year, so the 3.8% tax is priced.
HOME = {**FAMILY, "flags": {**FAMILY["flags"], "lives_abroad": False, "moved_abroad_this_year": False,
                            "claims_foreign_earned_income_exclusion": False}}


def _gains(short, long, **more):
    return projected_result(_report(LAW, profile=HOME, capital_gains_short=short, capital_gains_long=long, **more), HOME, LAST)


# Pay high enough that the 3.8% tax applies to every dollar of gain.
HIGH = {"rsu_vesting": 300000, "extra_pay_federal_withholding": 66000, "extra_pay_state_withholding": 0,
        "extra_pay_in_ytd": 0}


@pytest.mark.parametrize("more", [{}, HIGH], ids=["family", "high pay"])
@pytest.mark.parametrize("short, long, move", [
    (12000, 0, -9000), (12000, 0, -12000), (12000, 0, -20000),   # off the short-term gain, then 3,000 more
    (12000, 20000, -9000), (12000, 20000, -15000), (12000, 20000, -40000),  # then off the long-term gain
    (0, 20000, -9000), (-5000, 20000, -9000), (0, 0, -9000),
    (-9000, 0, 4000), (-9000, 0, 15000), (5000, -9000, 10000), (0, 20000, 7000),  # a gain
])
def test_a_short_term_sale_costs_what_the_year_with_that_sale_costs(short, long, move, more):
    """Planned as `other_income` it kept the 3.8% tax on a gain that was gone, and planned as
    `capital_gains` the loss came off the long-term gain, which is taxed less."""
    before, after = _gains(short, long, **more), _gains(short + move, long, **more)
    planned = scenario.build_report(before, HOME, LAW, 2026, "s", {"short_term_gain": move}, None, DAY)
    real = after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"]
    assert planned.diff.delta_total_tax == pytest.approx(real, abs=0.011)
    assert planned.state_effect["delta_total_tax"] == pytest.approx(
        after["projected_state"]["tax"] - before["projected_state"]["tax"], abs=0.011)
    assert planned.niit_if_investment_income == 0  # nothing in it is of an unknown kind
    assert planned.applied_deltas == [{"key": "short_term_gain", "amount": move}]


def test_a_state_is_told_that_a_short_term_sale_is_a_capital_gain(monkeypatch):
    """A finished return records how its state treats each kind of income."""
    seen = []
    real = scenario.price_state_points

    def spy(result, law, year, status, original, outcome, points, **kwargs):
        seen.append((original, points[1][0]))
        return real(result, law, year, status, original, outcome, points, **kwargs)
    monkeypatch.setattr(scenario, "price_state_points", spy)
    scenario.build_report(_gains(12000, 0), HOME, LAW, 2026, "s", {"short_term_gain": -9000}, None, DAY)
    (original, planned), = seen
    assert {key for key in original if planned[key] != original[key]} == {"capital_gains"}
    assert planned["capital_gains"] == original["capital_gains"] - 9000


def test_a_short_and_a_long_term_sale_and_other_income_are_priced_together():
    before, after = _gains(12000, 20000, **HIGH), _gains(12000 - 15000, 20000 - 8000, other_income=5000, **HIGH)
    planned = scenario.build_report(before, HOME, LAW, 2026, "s", {
        "short_term_gain": -15000, "capital_gains": -8000, "other_income": 5000}, None, DAY)
    real = after["form_1040"]["line_24_total_tax"] - before["form_1040"]["line_24_total_tax"]
    assert planned.diff.delta_total_tax == pytest.approx(real, abs=0.011)
    assert planned.niit_if_investment_income == 190  # 3.8% of the 5,000 only


def test_a_short_term_loss_saves_more_than_a_long_term_loss_on_the_page():
    start = _gains(12000, 20000)
    short = LOSS | {"name": "Sell the short-term loser", "changes": {"short_term_gain": -9000}}
    rows = {row["name"]: row for row in _year_end(short, LOSS, start=start)["moves"]}
    assert rows[short["name"]]["federal"] < rows[LOSS["name"]]["federal"] < 0
    assert "`short_term_gain`" in scenario.render_year_end(_year_end(LOSS, start=start))


def test_a_short_term_sale_is_not_stacked_and_needs_the_split_by_term():
    def build(changes, base=None, start=START):
        return scenario.build_report(start, FAMILY, LAW, 2026, "s", changes, base, DAY)
    sale, pay = {"short_term_gain": -9000}, {"wages": -6000}
    for first, second in ((sale, pay), (pay, sale)):
        with pytest.raises(scenario.ScenarioError, match="short_term_gain.*one run"):
            build(second, scenario._report_to_dict(build(first)))
    short, long = ({part: {line: amount}} for part, line, amount in (
        ("part_i_short_term", "line_7_net_short_term", 12000), ("part_ii_long_term", "line_15_net_long_term", 0)))
    for recorded in ({}, {"line_16_combined": 12000}, {"line_16_combined": 0}, short, long,
                     {**short, "part_ii_long_term": {"line_15_net_long_term": None}}):
        start = copy.deepcopy(START)
        start["schedule_d"] = recorded
        start["form_1040"]["line_7_capital_gain"] = 12000
        with pytest.raises(scenario.ScenarioError, match="short-term and long-term"):
            build(sale, start=start)
    # No sale at all in the year is a split that is known: nothing and nothing.
    empty = _gains(0, 0)
    expected = build(sale, start=empty).diff.delta_total_tax
    for recorded in ({}, {"part_i_short_term": {"line_7_net_short_term": None}, "line_16_combined": None}):
        empty["schedule_d"] = recorded
        assert build(sale, start=empty).diff.delta_total_tax == expected < 0


def test_the_page_says_that_the_moves_change_each_other():
    report = _year_end(LOSS, DEFER, CONVERT)
    apart = round(sum(row["total"] for row in report["moves"]), 2)
    assert apart != report["together"]["total"]
    text = scenario.render_year_end(report)
    assert "not the sum" in text and "projection" in text.lower()
    assert [name for name in (LOSS["name"], DEFER["name"], CONVERT["name"]) if name not in text] == []
    assert "2026-12-31" in text and "lower cost" in text
    saved = next(row for row in report["moves"] if row["name"] == LOSS["name"])
    assert f"| (${-saved['total']:,.0f}) |" in text and "in brackets is tax that you save" in text


def test_a_state_that_does_not_follow_the_deduction_gives_no_state_saving():
    report = _year_end(HSA, DEFER)
    rows = {row["name"]: row for row in report["moves"]}
    federal = _alone({"ira_distribution": -3000})
    assert federal.state_effect["delta_total_tax"] < 0, "the control: a followed deduction would save state tax"
    assert rows[HSA["name"]]["state"] == 0
    assert rows[HSA["name"]]["federal"] == rows[HSA["name"]]["total"] == federal.diff.delta_total_tax
    both = _alone({"ira_distribution": -3000, "wages": -6000})
    assert report["together"]["federal"] == both.diff.delta_total_tax
    assert report["together"]["state"] == _alone({"wages": -6000}).state_effect["delta_total_tax"]


def test_a_move_without_a_tax_change_keeps_its_date_and_its_cash():
    report = _year_end(PAY, DEFER)
    row = next(row for row in report["moves"] if row["name"] == PAY["name"])
    assert (row["federal"], row["state"], row["total"], row["by"], row["cash"]) == (0, 0, 0, "2027-01-15", 2500)
    assert report["together"]["total"] == _alone({"wages": -6000}).state_effect["combined_delta_tax"]
    assert report["together"]["cash"] == 8500


def test_cash_that_is_not_known_is_not_added_as_nothing():
    unknown = {key: value for key, value in DEFER.items() if key != "cash"}
    report = _year_end(PAY, unknown)
    assert report["together"]["cash"] is None
    assert "not known" in scenario.render_year_end(report)


def test_a_move_is_ready_only_when_nothing_is_missing():
    open_move = LOSS | {"missing": ["the purchase dates in the spouse's account"]}
    report = _year_end(open_move, DEFER)
    ready = {row["name"]: row["ready"] for row in report["moves"]}
    assert ready == {LOSS["name"]: False, DEFER["name"]: True}
    assert "purchase dates in the spouse's account" in scenario.render_year_end(report)


def test_a_move_that_cannot_be_priced_is_named_and_the_rest_stands(monkeypatch):
    """A loss beside other income has no safe price here, so there is no total."""
    other = {"name": "Move a bonus to January", "changes": {"other_income": -4000}, "by": "2026-12-31", "later": "Taxed next year."}
    report = _year_end(LOSS, other)
    assert all(row["total"] is not None for row in report["moves"])
    assert report["together"]["total"] is None and report["together"]["problem"]
    text = scenario.render_year_end(report)
    assert "Do not add" in text and "None" not in text
    raised = {note for row in report["moves"] for note in row["notes"] + row["state_notes"]}
    assert raised and [note for note in raised if note not in text] == []
    assert all(text.count(note) == 1 for note in raised)
    real = scenario.build_report

    def refuse(result, profile, law, year, name, deltas, base, today, in_state=None):
        if "wages" in deltas:
            raise scenario.ScenarioError("no wages today")
        return real(result, profile, law, year, name, deltas, base, today, in_state)
    monkeypatch.setattr(scenario, "build_report", refuse)
    report = _year_end(LOSS, DEFER)
    row = next(row for row in report["moves"] if row["name"] == DEFER["name"])
    assert row["total"] is None and not row["ready"] and row["problem"] == "no wages today"
    assert "no wages today" in scenario.render_year_end(report)


def test_without_a_state_price_the_total_is_not_called_complete():
    start = copy.deepcopy(START)
    start["meta"].pop("projected_state", None)
    for key in list(start):
        if "california" in key or "state" in key:
            start.pop(key)
    report = _year_end(DEFER, PAY, start=start)
    row, payment = report["moves"][1], report["moves"][0]
    assert (payment["name"], payment["state"], payment["total"], payment["ready"]) == (PAY["name"], 0, 0, True)
    assert row["federal"] < 0 and row["state"] is None and row["total"] is None and not row["ready"]
    text = scenario.render_year_end(report)
    assert "federal tax only" in text and "None" not in text
    assert text.count("this projection has no California start") == 2, "the last row and the move both say why"


def test_a_state_that_refuses_one_move_gives_its_own_reason(monkeypatch):
    """The run with no change is priced, so its notes are not the reason."""
    real = scenario.build_report

    def refuse(result, profile, law, year, name, deltas, base, today, in_state=None):
        report = real(result, profile, law, year, name, deltas, base, today, in_state)
        if "wages" in deltas:
            report.state_effect.update(modeled=False, limitations=["the state has no rule for this pay"])
        return report
    monkeypatch.setattr(scenario, "build_report", refuse)
    report = _year_end(LOSS, DEFER)
    rows = {row["name"]: row for row in report["moves"]}
    assert rows[LOSS["name"]]["ready"] and not rows[DEFER["name"]]["ready"]
    text = scenario.render_year_end(report)
    after = text[text.index("**" + DEFER["name"]):]
    assert "State tax is not in this row:** the state has no rule for this pay" in after
    assert "The last row is federal tax only.** the state has no rule for this pay" in text


def test_a_state_without_an_income_tax_is_a_zero_and_not_a_gap():
    texan = copy.deepcopy(FAMILY) | {"address": {"state": "TX"}}
    start = copy.deepcopy(START)
    for key in [key for key in start if "california" in key or "state" in key]:
        start.pop(key)
    report = scenario.build_year_end(start, texan, LAW, 2026, [copy.deepcopy(DEFER)], DAY)
    row = report["moves"][0]
    assert row["state"] == 0 and row["total"] == row["federal"] < 0 and row["ready"]
    text = scenario.render_year_end(report)
    assert text.count("TX has no individual income tax") == 1 and "federal tax only" not in text


def test_a_finished_return_says_why_there_is_no_state_tax(monkeypatch):
    """Its own reason would be a missing worksheet, which a state without an income tax never needs."""
    real = scenario.build_report

    def finished(*args):
        report = real(*args)
        report.state_effect.update(modeled=False, limitations=["record reviewed state_planning_inputs"])
        return report
    monkeypatch.setattr(scenario, "build_report", finished)
    texan = copy.deepcopy(FAMILY) | {"address": {"state": "TX"}}
    text = scenario.render_year_end(scenario.build_year_end(START, texan, LAW, 2026, [copy.deepcopy(DEFER)], DAY))
    assert "TX has no individual income tax" in text and "record reviewed" not in text


@pytest.mark.parametrize("state, flags, free", [
    ("TX", {}, True), ("CA", {}, False), ("WA", {}, False), (None, {}, False), ("TX", {"moved_states_this_year": True}, False),
    ("TX", {"has_nonresident_source_income": True}, False)])
def test_only_a_whole_year_without_an_income_tax_counts_as_zero(state, flags, free):
    assert bool(no_state_income_tax({"address": {"state": state}, "flags": flags}, 2026)) is free


def test_new_york_does_not_read_a_deduction_as_a_smaller_pension():
    for plan in ({"income_treatment": {"ira_distribution": "ny_pension"}},
                 {"ny": {"subtractions": {"pension_annuity": [{"qualifying_amount": 20000}]}}},
                 {"ny": {"subtractions": {"government_pensions": 20000}}}):
        start = copy.deepcopy(START) | {"state_planning_inputs": plan}
        report = _year_end(HSA | {"state_follows": True}, DEFER, start=start)
        rows = {row["name"]: row for row in report["moves"]}
        assert "pension exclusion" in rows[HSA["name"]]["problem"] and rows[HSA["name"]]["total"] is None
        assert rows[DEFER["name"]]["problem"] == "" and "pension exclusion" in report["together"]["problem"]


def test_a_deduction_that_the_state_does_not_allow_needs_no_state_price():
    """A start with no state figure is no gap for a move that cannot change the state's tax."""
    away = copy.deepcopy(FAMILY) | {"address": {"state": "OR"}}
    move = copy.deepcopy(HSA) | {"state_follows": False, "missing": []}
    report = scenario.build_year_end(START, away, LAW, 2026, [move, copy.deepcopy(DEFER)], DAY)
    rows = {row["name"]: row for row in report["moves"]}
    assert rows[HSA["name"]]["state"] == 0 and rows[HSA["name"]]["ready"]
    assert rows[DEFER["name"]]["state"] is None and report["together"]["total"] is None
    text = scenario.render_year_end(report)
    assert text.count("State tax is not in this row") == 1


def test_the_page_warns_only_about_what_can_be_wrong_here():
    def notes(*moves, **overrides):
        start = projected_result(_report(LAW, **overrides), FAMILY, LAST) if overrides else START
        return " ".join(_year_end(*moves, start=start)["notes"])
    # The projection says it, and only while a question about it is open.
    answered = {"ira_deduction": 0, "hsa_deduction": 3000, "student_loan_interest": 0}
    for overrides, said in (({"other_income": 0}, True), (answered, False)):
        start = projected_result(_report(LAW, **overrides), FAMILY, LAST)
        assert ("outside payroll" in scenario.render_year_end(_year_end(DEFER, start=start))) is said
    assert "short-term loss can save more" not in notes(LOSS)
    assert "short-term loss can save more" not in notes(LOSS, capital_gains_long=9000)
    assert "short-term loss can save more" in notes(LOSS, capital_gains_short=9000, capital_gains_long=9000)
    assert "short-term loss can save more" not in notes(DEFER, capital_gains_short=9000, capital_gains_long=9000)
    assert "can shrink at the higher income" in notes(HSA, CONVERT)
    assert "can shrink at the higher income" not in notes(HSA, DEFER) + notes(CONVERT)
    plain = scenario.build_report(START, FAMILY, LAW, 2026, "s", {}, None, DAY)
    assert "seniors" not in notes(CONVERT)
    plain.inputs["schedule_1a_deduction"] = 6000
    assert "seniors" in " ".join(scenario._page_notes(plain, [], False, 2026))


@pytest.mark.parametrize("change, message", [
    ({"name": ""}, "name"), ({"name": 5}, "name"), ({"by": "2026-10-01"}, "has passed"), ({"by": "soon"}, "by"), ({"by": None}, "by"),
    ({"changes": {"wage": -1}}, "Unknown"), ({"changes": {"wages": "x"}}, "number"), ({"changes": {"wages": float("nan")}}, "number"),
    ({"changes": {"wages": True}}, "number"), ({"changes": [1]}, "changes"), ({"changes": {"deduction": 3000}}, "below zero"),
    ({"changes": {"deduction": -3000, "roth_conversion": 20000}, "state_follows": True, "by": "2027-04-15"}, "a move of its own"),
    ({"changes": {"deduction": -3000}}, "state_follows"), ({"by": "2027-01-01"}, "does not count for 2026"),
    ({"changes": {"deduction": -3000}, "state_follows": True, "by": "2027-04-16"}, "does not count for 2026"),
    ({"cash": "1"}, "cash"), ({"later": ""}, "later"), ({"missing": "x"}, "missing"), ({"missing": [""]}, "missing"),
    ({"state_follows": "no"}, "state_follows"), ({"state_follows": False, "changes": {"wages": -5}}, "only a deduction"),
    ({"deadline": "2026-12-31"}, "deadline")], ids=str)
def test_a_broken_move_is_refused(change, message):
    """Each one alone makes a good move bad."""
    with pytest.raises(scenario.ScenarioError, match=message):
        _year_end(DEFER | change)


def test_no_move_and_two_moves_with_one_name_are_refused():
    with pytest.raises(scenario.ScenarioError, match="No moves"):
        _year_end()
    with pytest.raises(scenario.ScenarioError, match="twice"):
        _year_end(DEFER, DEFER)


@pytest.fixture
def workspace(tmp_path):
    for name, data in (("result.json", START), ("taxpayer_profile.json", FAMILY), ("tax_law_2026.json", LAW),
                       ("moves.json", {"moves": [LOSS, DEFER]})):
        (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


def _command(workspace, *args):
    return scenario._main(["--result", str(workspace / "result.json"), "--workspace", str(workspace), "--year", "2026",
                           "--today", DAY.isoformat(), *args])


def test_the_command_prints_the_page_and_saves_it(workspace, capsys):
    assert _command(workspace, "--moves", str(workspace / "moves.json"), "--name", "year-end") == 0
    assert "| " + DEFER["name"] in capsys.readouterr().out
    saved = workspace / "scenarios" / "year-end.json"
    assert json.loads(saved.read_text(encoding="utf-8"))["schema"] == "tax-year-end/v1"
    assert saved.stat().st_mode & 0o077 == 0
    assert _command(workspace, "--moves", str(workspace / "moves.json"), "--json", "--no-save") == 0
    assert json.loads(capsys.readouterr().out)["together"]["total"] < 0


@pytest.mark.parametrize("args, message", [
    (["--moves", "moves.json", "wages=5"], "--moves"), (["--moves", "moves.json", "--base", "scenarios/year-end.json"], "--moves"),
    (["--moves", "gone.json"], "gone.json"), (["--moves", "scenarios/mine.json", "--name", "mine"], "replace the --moves file"),
    (["--moves", "bare.json"], "a list named `moves`"), (["--base", "scenarios/year-end.json", "wages=5"], "year-end report")])
def test_the_command_refuses_a_mix(workspace, capsys, args, message):
    assert _command(workspace, "--moves", str(workspace / "moves.json"), "--name", "year-end") == 0
    capsys.readouterr()
    (workspace / "bare.json").write_text(json.dumps([LOSS]), encoding="utf-8")
    (workspace / "scenarios" / "mine.json").write_text(json.dumps({"moves": [LOSS]}), encoding="utf-8")
    args = [str(workspace / arg) if arg.endswith(".json") else arg for arg in args]
    assert _command(workspace, *args) == 1
    assert message in capsys.readouterr().err
    assert json.loads((workspace / "scenarios" / "mine.json").read_text(encoding="utf-8")) == {"moves": [LOSS]}


def test_the_page_names_the_income_after_all_moves():
    """The room for a Roth IRA follows it. No page said that a loss sale can raise that room."""
    income = START["form_1040"]["line_11_agi"]
    page = scenario.render_year_end(_year_end(LOSS, DEFER))
    now, after = scenario._money(income), scenario._money(income + _alone({"capital_gains": -9000, "wages": -6000}).diff.delta_agi)
    assert now != after and f"**Adjusted gross income after all moves: {after}, and it was {now}.**" in page
    assert "income after all moves" not in scenario.render_year_end(_year_end(PAY))
    unread = _year_end(LOSS) | {"start_agi": None}
    assert "income after all moves" not in scenario.render_year_end(unread)
    unpriced = _year_end(LOSS)
    unpriced["together"]["problem"] = "x"
    assert "income after all moves" not in scenario.render_year_end(unpriced)


def test_a_report_from_a_projection_does_not_name_a_return():
    page = scenario.render_markdown(_alone({"wages": -6000}))
    assert "- Base: the saved projection of 2026-" in page and "`result.json`" not in page.split("## What this models")[1].split("\n\n")[1]
