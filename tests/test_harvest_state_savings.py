"""The state savings of /tax-harvest: the shared state calculator where it can price the start, and brackets elsewhere."""
import copy
import dataclasses
import datetime
import json
from pathlib import Path

import pytest

from agents.lib import loss_harvest, scenario
from agents.lib.projection.exposure import projected_result
from tests.test_ca_one_calculator import FAMILY
from tests.test_loss_harvest import TODAY, _load
from tests.test_projected_california import LAST, _law, _report
from tests.test_state_planning import case

HOLDINGS = json.loads((Path(__file__).parent / "fixtures" / "harvest" / "holdings.json").read_text())
LAW = _law()


def _harvest(start, profile=FAMILY, law=LAW):
    return loss_harvest.build_harvest(start, profile, law, copy.deepcopy(HOLDINGS), 2026, name="h", today=datetime.date(2026, 12, 15))


@pytest.mark.parametrize("wages, gain", [(120000, 50000), (55000, 9000), (120000, 0), (60000, 2000)])
def test_a_projection_start_saves_what_a_whole_new_projection_saves(wages, gain):
    before = _report(LAW, wages=wages, capital_gains_long=gain)
    report = _harvest(projected_result(before, FAMILY, LAST))
    after = _report(LAW, wages=wages, capital_gains_long=gain - report.lt_loss_harvested, capital_gains_short=-report.st_loss_harvested)
    assert report.state_savings == round(before.state.tax - after.state.tax, 2) > 0
    assert report.total_savings == round(report.fed_savings + report.state_savings, 2)
    text = loss_harvest.render_markdown(report)
    assert "worked again at the lower income" in text and "simplified" not in text
    assert "California tax is the projection's own estimate" in text


def test_a_projection_without_a_california_start_is_simplified_unless_another_state_shares_the_income():
    start = projected_result(_report(LAW, capital_gains_long=50000), FAMILY, LAST)
    del start["projected_state"]
    report = _harvest(start)
    assert report.state_savings > 0 and not report.state_repriced
    assert "Save the projection again" in loss_harvest.render_markdown(report)
    shared = _harvest(start, {**FAMILY, "flags": {**FAMILY["flags"], "has_nonresident_source_income": True}})
    assert shared.state_savings == 0 and "Another state may tax" in shared.state_refusal


def _crossing(depth):
    """The finished return of the fixtures, with a California bracket that ends `depth` under its taxable income."""
    law, profile = _load("tax_law_2026.json"), _load("taxpayer_profile.json")
    law["state"]["code"], profile["address"] = "CA", {"state": "CA"}
    flat = loss_harvest.build_harvest(_load("result.json"), profile, law, _load("holdings.json"), 2026, name="h", today=TODAY)
    start = scenario.build_report(_load("result.json"), profile, law, 2026, "s", {}, None, TODAY)
    edge = start.base_outcome.taxable_income - depth
    brackets = [{"rate": .06, "min": 0, "max": edge}, {"rate": .093, "min": edge, "max": None}]
    law["state"]["brackets"] = brackets if isinstance(law["state"]["brackets"], list) else dict.fromkeys(law["state"]["brackets"], brackets)
    return flat, loss_harvest.build_harvest(_load("result.json"), profile, law, _load("holdings.json"), 2026, name="h", today=TODAY)


def test_without_the_calculator_a_loss_still_moves_down_the_brackets():
    flat, crossed = _crossing(1000)
    reduction = flat.state_savings / .093
    assert crossed.state_savings == round(1000 * .093 + (reduction - 1000) * .06, 2) < flat.state_savings
    assert "simplified" in loss_harvest.render_markdown(crossed)


def _finished(treatment="taxable", state="CA", short=0, home="CA", reviewed=True, recorded=8840, screen=1000000, brackets=None, table=None):
    """A finished California return with its state inputs reviewed: 10% flat, and an exemption credit that shrinks from 100,000."""
    result, law = case("CA", 102000)
    result["state_planning_inputs"]["income_treatment"]["capital_gains"] = treatment
    result["california_540"]["ca_total_tax"] = recorded  # 8,840: 10% of 92,000, less a credit of 400 that is 40 smaller
    result["form_1040"]["line_1z_total_wages"] -= short  # the gain is part of the same AGI
    result["schedule_d"] = {"part_i_short_term": {"line_7_net_short_term": short}, "part_ii_long_term": {"line_15_net_long_term": 0}}
    law["state"]["code"], law["state"]["amt_screening"] = state, {"mfj": screen}
    law["state"]["tax_table"] = table or law["state"]["tax_table"]
    if brackets is not None:
        law["state"]["brackets"] = dict.fromkeys(law["state"]["brackets"], brackets)
    if not reviewed:
        del result["state_planning_inputs"]
    holdings = json.loads(json.dumps(HOLDINGS).replace("2025-", "2024-").replace("2026-", "2025-"))
    profile = {"filing_status": "MFJ", "address": {"state": home}, "flags": {}}
    day = datetime.date(2025, 12, 15)
    plan = scenario.build_report(result, profile, law, 2025, "s", {"capital_gains": -3000}, None, day) if state == "CA" else None
    return loss_harvest.build_harvest(result, profile, law, holdings, 2025, name="h", today=day), plan


def test_a_finished_return_uses_the_same_calculator():
    report, plan = _finished()
    assert report.state_savings == -plan.state_effect["delta_total_tax"] > 300  # 10% of 3,000, and more of the exemption credit
    assert report.state_repriced


def test_without_reviewed_inputs_the_estimate_says_why():
    report, _ = _finished(reviewed=False)
    assert not report.state_repriced and report.state_savings == 300
    assert "record reviewed state_planning_inputs" in loss_harvest.render_markdown(report)


@pytest.mark.parametrize("change, reason", [
    ({"treatment": "unreviewed"}, "income_treatment for capital_gains"),
    ({"recorded": 9999}, "do not reproduce the recorded liability"),
    ({"screen": 90000}, "Schedule P"),  # a minimum tax can take the saving back
])
def test_a_refused_state_return_counts_nothing_and_says_why(change, reason):
    report, _ = _finished(**change)
    assert (report.state_modeled, report.state_savings, report.total_savings) == (False, 0, report.fed_savings)
    assert reason in report.state_refusal and reason in loss_harvest.render_markdown(report)
    assert loss_harvest._report_to_dict(report)["state_refusal"] == report.state_refusal
    # Each lot loses the state's 10% as well, and keeps its place.
    counted = _finished(reviewed=False)[0]
    assert [(lot.id, lot.est_value_per_dollar) for lot in report.lots] == [
        (lot.id, round(lot.est_value_per_dollar - .1, 4) if lot.allowed_loss > 0 else 0) for lot in counted.lots]


def test_brackets_that_stop_too_early_leave_the_federal_figures():
    closed = [{"rate": .1, "min": 0, "max": 50000}]
    report, _ = _finished(reviewed=False, brackets=closed)
    assert (report.state_modeled, report.state_savings) == (False, 0) and report.fed_savings > 0
    assert "brackets cannot be used" in loss_harvest.render_markdown(report)


def test_the_tax_table_alone_can_price_the_state():
    """The rate schedules are still the empty template, and the income is inside the published table."""
    rows = [{"min": low, "max": low + 100, "tax": {"mfj": low / 10}} for low in range(0, 100000, 100)]
    report, _ = _finished(brackets=[], table={"max_taxable_income": 100000, "rows": rows})
    assert report.state_repriced and report.state_modeled and report.state_savings > 0
    assert "not modeled" not in loss_harvest.render_markdown(report).lower().split("state tax savings")[1].splitlines()[0]


def test_losses_against_a_short_term_gain_need_the_same_review():
    # Federally the whole change is ordinary income here; to the state it is still a capital gain.
    assert _finished(short=50000)[0].state_repriced
    assert not _finished("unreviewed", short=50000)[0].state_repriced


def test_figures_of_another_state_price_nothing():
    projected = projected_result(_report(LAW, capital_gains_long=50000), FAMILY, LAST)
    elsewhere = dict(LAW, state=dict(LAW["state"], code="NC"))
    for report in (_finished(state="NC")[0], _finished(home="NC")[0], _harvest(projected, law=elsewhere)):
        assert report.state_cache_mismatch and (report.state_savings, report.state_repriced) == (0, False)


def test_only_a_simplified_estimate_talks_about_the_held_deduction():
    said = "The state estimate keeps the held deduction"
    exact = dataclasses.replace(_finished()[0], schedule_a_repriced=True)
    assert said not in loss_harvest.render_markdown(exact)
    assert said in loss_harvest.render_markdown(dataclasses.replace(exact, state_repriced=False))


def test_the_saved_json_says_which_way_it_was_priced():
    exact = loss_harvest._report_to_dict(_harvest(projected_result(_report(LAW, capital_gains_long=50000), FAMILY, LAST)))
    assert exact["state_modeled"] is exact["state_repriced"] is True and exact["state_limitations"]
