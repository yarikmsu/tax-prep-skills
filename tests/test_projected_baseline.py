"""Year-end planning before the return exists.

The harvest, Roth and scenario tools start from a finished return, and their
moves must be made by December 31. The projection's own figures, laid out as a
return's lines, let them start from it."""
import dataclasses
import datetime
import json
import os
import shutil
from pathlib import Path

import pytest

from agents.lib import (
    amend, archive, filing_package, loss_harvest, pdf_render, projection as P, return_builder, rollover, roth_ladder, scenario,
    tie_out, withholding, yoy_diff)
from agents.lib.projection.exposure import projected_result
from agents.lib import tax_computations as TC
from tests.test_projection import _build_report, _profile_mfj, _tax_law_2026
from tests.test_projection_exposure import amt_case

FIXTURES = Path(__file__).parent / "fixtures"
DAY = datetime.date(2026, 12, 20)
BUSINESS = {"self_employment_net": 30000, "business_owner_ss_wages": 0}
STOCK = {"rsu_vesting": 300000, "extra_pay_federal_withholding": 66000, "extra_pay_state_withholding": 0,
         "extra_pay_in_ytd": 0}


def _law():
    law = _tax_law_2026()
    law["federal"]["charitable_non_itemizer"] = {"amount": 1000, "joint_amount": 2000}
    law["federal"]["qbi_threshold"] = {"single": 201750, "mfj": 403500}
    law["federal"]["niit"] = {"rate": 0.038, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}}
    return law


def _salt_law():
    law = _law()
    law["federal"]["salt_cap"] = {"amount": 40400, "mfs_amount": 20200}
    law["federal"]["retirement_401k"] = {"elective_deferral": 24500, "total_annual_limit": 72000}
    return law


def _projected(status="MFJ", children=(), recurring=None, flags=None, old_business_loss=0, **overrides):
    profile = {**_profile_mfj(list(children)), "filing_status": status}
    if old_business_loss:
        profile["prior_year"] = {**(profile.get("prior_year") or {}), "qbi_loss_carryforward": old_business_loss}
    ytd = {"wages": 120000, "ss_wages": 120000, "medicare_wages": 126000, "federal_withholding": 14000}
    if flags:
        profile["flags"] = flags
    if status == "Single":
        overrides.pop("business_owner_ss_wages", None)
    report = _build_report(
        {"pay_frequency": "biweekly", "ytd": ytd, "forecast_overrides": overrides,
         "recurring_from_prior": recurring or {"taxable_interest": 900, "ordinary_dividends": 4000,
                                               "qualified_dividends": 3000}},
        profile, _salt_law(), None, 2026, DAY)
    return report, projected_result(report, profile), profile


ANSWERS = {"last_year_capital_loss_short": 0, "last_year_capital_loss_long": 0, "social_security_benefits": 0}
HOUSEHOLDS = {
    "pay": {}, "long-term gain": {"capital_gains_long": 20000}, "short-term gain": {"capital_gains_short": 15000},
    "gain and loss": {"capital_gains_long": 20000, "capital_gains_short": -8000},
    "net loss": {"capital_gains_long": -9000}, "old gain field": {"capital_gains": 12000},
    "vested stock and gain": {**STOCK, "capital_gains_long": 90000}, "itemizer": {"itemized_deductions": 60000},
    "gifts": {"charitable_cash_gifts": 500}, "schedule 1-A": {"schedule_1a": 4000},
    "other income": {"other_income": 7000}, "freelancer": BUSINESS, "business loss": {"self_employment_net": -5000},
    "freelancer with an old loss": {**BUSINESS, "old_business_loss": 10000},
    "freelancer with a large old loss": {**BUSINESS, "old_business_loss": 30000},
    "freelancer with a plan and an old loss": {"self_employment_net": 60000, "business_owner_ss_wages": 0, "old_business_loss": 10000,
                                                     "sep_ira_deduction": 5000},
    "service business over its limit with an old loss": {
        **BUSINESS, **STOCK, "old_business_loss": 10000, "qbi_trade": {"w2_wages": 0, "ubia": 0, "is_sstb": True}},
    "freelancer with a job": {"self_employment_net": 90000, "business_owner_ss_wages": 120000},
    "business over its limit": {**BUSINESS, **STOCK, "qbi_trade": {"w2_wages": 4000, "ubia": 0, "is_sstb": False}},
    "service business over its limit": {**BUSINESS, **STOCK, "qbi_trade": {"w2_wages": 0, "ubia": 0, "is_sstb": True}},
    "freelancer and stock": {**BUSINESS, "rsu_vesting": 20000, "extra_pay_federal_withholding": 4400,
                             "extra_pay_state_withholding": 0, "extra_pay_in_ytd": 0},
}


@pytest.mark.parametrize("status", ["MFJ", "Single"])
@pytest.mark.parametrize("name", HOUSEHOLDS)
def test_the_planners_start_from_the_projected_tax(name, status):
    report, result, profile = _projected(status, [{"ctc_eligible": True, "dob": "2016-05-11"}], **HOUSEHOLDS[name])
    inputs = scenario.extract_baseline_inputs(result)
    planned = scenario.compute_scenario(
        inputs, {}, **scenario._rate_kwargs(profile, _law(), result["meta"]["filing_status"], result))
    scenario.require_the_return(result, planned)
    assert planned["total_federal_tax"] == report.federal.total_tax
    assert planned["agi"] == max(0, report.federal.agi)


def test_the_smallest_business_deduction_is_the_same_on_both_sides(monkeypatch):
    # Section 199A(i): an active business with 1,000 of income deducts at least 400.
    law = _salt_law()
    law["federal"]["qbi_minimum"] = {"income_threshold": 1000, "amount": 400}
    monkeypatch.setitem(globals(), "_salt_law", lambda: law)
    report, result, profile = _projected(flags={"qbi_active_trade": True}, self_employment_net=1500,
                                         business_owner_ss_wages=0)
    assert report.federal.qbi_deduction == 400
    planned = scenario.compute_scenario(
        scenario.extract_baseline_inputs(result), {}, **scenario._rate_kwargs(profile, law, "MFJ", result))
    scenario.require_the_return(result, planned)


def test_a_business_over_its_deduction_limit_is_refused():
    # The deduction then depends on the wages and property of the business, which a projection lacks.
    with pytest.raises(P.ProjectionError, match="wages and property"):
        _projected(**BUSINESS, **STOCK)


@pytest.mark.parametrize("change", [-25000, 40000])
def test_a_plan_over_that_limit_costs_what_two_projections_say(change):
    trade = {"w2_wages": 4000, "ubia": 0, "is_sstb": True}
    (before, result, profile), (after, _, _) = (
        _projected(**BUSINESS, **STOCK, qbi_trade=trade, other_income=amount) for amount in (30000, 30000 + change))
    assert 0 < after.federal.qbi_deduction != before.federal.qbi_deduction > 0
    planned = scenario.compute_scenario(scenario.extract_baseline_inputs(result), {"other_income": change},
                                        **scenario._rate_kwargs(profile, _law(), "MFJ", result))
    assert planned["total_federal_tax"] == after.federal.total_tax


def _schedule_a(wages, **expenses):
    law = _law()["federal"]
    return TC.compute_schedule_a(
        wages, "MFJ", 2026, law["filing_statuses"]["mfj"]["standard_deduction"], 40400, modified_agi=wages,
        top_bracket_income=0, non_itemizer_charitable=0, **expenses)["inputs"]


def test_a_worked_schedule_a_moves_with_the_plan():
    # Medical costs above 7.5% of AGI: 10,000 more income takes 750 off the deduction.
    itemized = _schedule_a(120000, medical_expenses=40000, mortgage_interest=23000)
    report, result, profile = _projected(itemized_deductions=None, schedule_a_inputs=itemized)
    assert report.federal.itemized
    plan = scenario.build_report(result, profile, _salt_law(), 2026, "raise", {"other_income": 10000}, None, DAY)
    assert plan.schedule_a_repriced
    assert plan.diff.delta_taxable_income == 10750
    assert "schedule_a" not in P._report_to_dict(report)["federal"]


def test_a_declared_itemized_total_is_held_and_said():
    _, result, profile = _projected(itemized_deductions=60000)
    plan = scenario.build_report(result, profile, _law(), 2026, "raise", {"other_income": 10000}, None, DAY)
    assert plan.diff.delta_taxable_income == 10000 and not plan.schedule_a_repriced
    assert plan.medical_floor_may_move and plan.salt_cap_may_move


def test_the_baseline_says_what_it_is():
    report, result, _ = _projected()
    assert {**result["meta"], "projection_notes": None} == {
        "tax_year": 2026, "filing_status": "MFJ", "projected_as_of": "2026-12-20", "projection_notes": None}
    assert result["form_1040"]["line_24_total_tax"] == report.federal.total_tax


def test_a_deduction_without_its_fetched_limits_is_said_in_the_plan():
    _, result, _ = _projected(schedule_1a=4000)
    assert "Schedule 1-A override applied WITHOUT fetched caps" in "".join(
        scenario.projection_banner(scenario.projected_start(result)))


def _workspace(tmp_path, **overrides):
    for name in ("projection_inputs", "taxpayer_profile", "tax_law_2026"):
        shutil.copy(FIXTURES / "projection" / f"{name}.json", tmp_path)
    shutil.copy(FIXTURES / "harvest" / "holdings.json", tmp_path)
    path = tmp_path / "projection_inputs.json"
    inputs = json.loads(path.read_text())
    inputs["as_of_date"] = "12-14"
    inputs["ytd"].update(wages=150000, ss_wages=150000, medicare_wages=150000, federal_withholding=20000)
    inputs["forecast_overrides"].update({**ANSWERS, **overrides})
    path.write_text(json.dumps(inputs))
    return ["--workspace", str(tmp_path), "--year", "2026", "--today", "2026-12-15"]


def test_the_saved_projection_keeps_a_zero_of_medicare_wages():
    profile = _profile_mfj([])
    report = _build_report({"pay_frequency": "biweekly", "ytd": {"wages": 300000, "ss_wages": 0, "medicare_wages": 0}},
                           profile, _salt_law(), None, 2026, DAY)
    assert projected_result(report, profile)["form_8959_additional_medicare"]["line_4_total_medicare_wages"] == 0


def test_pay_without_medicare_wages_stays_so_in_a_plan():
    """The plan took the 300,000 of wages for a recorded zero, and its return owed 900 that the projection did not."""
    result = {"meta": {"projected_as_of": "2026-12-31"}, "form_1040": {}, "form_8959_additional_medicare": {"line_4_total_medicare_wages": 0}}
    income = {"wages": 300000, "self_employment_net": 0}
    assert scenario._held_from_return(result, income)["medicare_wages"] == 0
    assert scenario._held_from_return({**result, "meta": {}}, income)["medicare_wages"] == 300000, "a return can hold a zero nobody filled in"


TOOLS = [(loss_harvest, ["--holdings", "holdings.json"]), (roth_ladder, ["--max", "20000"]),
         (scenario, ["wages=10000"])]


@pytest.mark.parametrize("tool, extra", TOOLS, ids=["harvest", "roth", "scenario"])
def test_december_works_from_the_projection_alone(tmp_path, capsys, tool, extra):
    common = _workspace(tmp_path, capital_gains_long=20000)
    (tmp_path / "projections").mkdir(mode=0o755)
    assert P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common]) == 0
    assert "projections/TY2026_baseline.json" in capsys.readouterr().err
    saved = tmp_path / "projections" / "TY2026_baseline.json"
    if os.name == "posix":
        assert (saved.stat().st_mode & 0o777, saved.parent.stat().st_mode & 0o777) == (0o600, 0o700)
    assert not (tmp_path / "result.json").exists()

    assert tool._main(["--result", "projections/TY2026_baseline.json", *extra, *common]) == 0
    out = capsys.readouterr().out
    assert "BASED ON A PROJECTION" in out and "2026-12-14" in out
    # The projection's own warning about its tax goes where its tax goes.
    assert "AMT NOT MODELED" in out
    [plan] = (tmp_path / "scenarios").iterdir()
    assert json.loads(plan.read_text())["projected"]["as_of"] == "2026-12-14"


@pytest.mark.parametrize("tool, extra", TOOLS[1:], ids=["roth", "scenario"])
def test_the_state_tax_missing_from_a_projected_plan_is_named(tmp_path, capsys, tool, extra):
    common = _workspace(tmp_path)
    P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common])
    tool._main(["--result", "projections/TY2026_baseline.json", *extra, *common])
    out = capsys.readouterr().out
    assert "Any state income tax comes on top of the figures here" in out and "on a copy" in out
    assert "record reviewed state_planning_inputs" not in out
    path = tmp_path / "taxpayer_profile.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "address": {"state": "TX"}}))
    tool._main(["--result", "projections/TY2026_baseline.json", *extra, *common])
    out = capsys.readouterr().out
    assert "TX has no individual income tax" in out and "comes on top" not in out


@pytest.mark.parametrize("state, flags, said, unsaid", [
    ("TX", {"moved_states_this_year": True}, "Another state", "has no individual income tax"),
    ("TX", {"has_nonresident_source_income": True}, "Another state", "has no individual income tax"),
    ("WA", {}, "Washington's tax on long-term gains is not in these figures", "other_income"),
    ("CO", {}, "Any state income tax comes on top", "Washington"),
])
def test_the_state_message_fits_the_household(state, flags, said, unsaid):
    _, result, profile = _projected()
    plan = scenario.build_report(result, {**profile, "address": {"state": state}, "flags": flags}, _salt_law(), 2026,
                                 "s", {"capital_gains": 50000}, None, DAY)
    [message] = plan.state_effect["limitations"]
    assert said in message and unsaid not in message


def test_a_harvest_from_the_projection_saves_tax(tmp_path, capsys):
    common = _workspace(tmp_path, capital_gains_long=20000)
    P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common])
    capsys.readouterr()
    loss_harvest._main(["--result", "projections/TY2026_baseline.json", "--holdings", "holdings.json", "--json", *common])
    assert json.loads(capsys.readouterr().out)["fed_savings"] > 0


def test_a_finished_return_carries_no_banner(tmp_path, capsys):
    common = _workspace(tmp_path)
    shutil.copy(FIXTURES / "harvest" / "result.json", tmp_path)
    assert loss_harvest._main(["--result", "result.json", "--holdings", "holdings.json", *common]) == 0
    assert "BASED ON A PROJECTION" not in capsys.readouterr().out
    assert not (tmp_path / "projections").exists()


LOSS = {"last_year_capital_loss_short": 5000, "last_year_capital_loss_long": 15000}


@pytest.mark.parametrize("answers, named", [
    ({"last_year_capital_loss_short": None}, "last_year_capital_loss_short"),
    ({"last_year_capital_loss_long": None}, "last_year_capital_loss_long"),
    # The profile records 20,000: a new loss would look worth more than it is.
    ({"last_year_capital_loss_short": 0, "last_year_capital_loss_long": 0}, "last_year_capital_loss"),
    ({"last_year_capital_loss_long": 7000}, "last_year_capital_loss"),
    ({"social_security_benefits": None}, "social_security_benefits"),
    # More income makes more of the benefits taxable, also where none is today.
    ({"social_security_benefits": 40000}, "Social Security"),
])
@pytest.mark.parametrize("recorded", [{"capital_loss_carryforward": 20000}, {
    "capital_loss_carryforward_short_term": 5000, "capital_loss_carryforward_long_term": 15000}])
def test_the_baseline_needs_its_answers(tmp_path, capsys, recorded, answers, named):
    common = _workspace(tmp_path, **{"capital_gains_long": 20000, **LOSS, **answers})
    _edit(tmp_path / "taxpayer_profile.json", lambda p: p.setdefault("prior_year", {}).update(recorded))
    save = ["--inputs", "projection_inputs.json", "--save-baseline", *common]
    assert P._main(save) == 1
    assert named in capsys.readouterr().err
    assert not (tmp_path / "projections").exists()
    _edit(tmp_path / "projection_inputs.json",
          lambda i: i["forecast_overrides"].update(LOSS, social_security_benefits=0))
    assert P._main(save) == 0


def test_a_loss_of_the_wrong_kind_is_refused(tmp_path, capsys):
    common = _workspace(tmp_path, last_year_capital_loss_short=15000, last_year_capital_loss_long=5000)
    _edit(tmp_path / "taxpayer_profile.json", lambda p: p.setdefault("prior_year", {}).update(
        capital_loss_carryforward_short_term=5000, capital_loss_carryforward_long_term=15000))
    assert P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common]) == 1
    assert "last_year_capital_loss" in capsys.readouterr().err


def _edit(path, change):
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def test_last_years_loss_is_taken_off_this_years_gains():
    counted, _, _ = _projected(capital_gains_short=2000, capital_gains_long=20000, **LOSS)
    by_hand, _, _ = _projected(capital_gains_short=-3000, capital_gains_long=5000)
    assert counted.federal == by_hand.federal and counted.proj == by_hand.proj
    old_field, _, _ = _projected(capital_gains=20000, last_year_capital_loss_long=15000)
    assert old_field.federal.total_tax == _projected(capital_gains=5000)[0].federal.total_tax


def test_an_old_loss_leaves_nothing_for_a_new_one_to_save(tmp_path, capsys):
    # 3,000 of the 20,000 is already this year's limit, so a new loss saves nothing until next year.
    common = _workspace(tmp_path, **LOSS)
    P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common])
    capsys.readouterr()
    assert loss_harvest._main(["--result", "projections/TY2026_baseline.json", "--holdings", "holdings.json",
                               "--json", *common]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["fed_savings"] == 0


@pytest.mark.parametrize("loss, deduction, left", [
    # Half the SE tax on 30,000 is 30,000 x .9235 x .153 / 2 = 2,119.43, so Form 8995 line 2 is 27,880.57.
    (0, 5576.11, None),        # 27,880.57 x 20%
    (10000, 3576.11, "$0"),    # 17,880.57 x 20%
    (-10000, 3576.11, "$0"),   # the form prints a loss as negative
    (30000, 0, "$2,119"),      # 30,000 - 27,880.57 goes on to next year (line 16)
])
def test_last_years_business_loss_comes_off_the_deduction(loss, deduction, left):
    report, _, _ = _projected(old_business_loss=loss, **BUSINESS)
    assert report.federal.qbi_deduction == pytest.approx(deduction, abs=0.02)
    page = P.render_markdown(report)
    assert ("unused business loss" in page) is (left is not None)
    if left:
        assert f"{left} of loss is left for next year" in page


def test_an_old_business_loss_waits_for_a_profit():
    for business in ({}, {"self_employment_net": -5000}):
        with_loss, without = (_projected(old_business_loss=loss, **business)[0] for loss in (10000, 0))
        assert with_loss.federal.total_tax == without.federal.total_tax
        assert "unused business loss" not in P.render_markdown(with_loss)


@pytest.mark.parametrize("value, still_open", [(None, False), (True, False), (False, False), ("", False), ([], False), ("10000", False), (0, True)])
def test_an_old_business_loss_that_nobody_answered_is_no_zero(value, still_open):
    def project(**business):
        profile = {**_profile_mfj([]), "prior_year": {"qbi_loss_carryforward": value}}
        if still_open:
            profile["prior_year"]["import_unresolved"] = {"source_year": 2025, "questions": ["qbi_loss"]}
        return _build_report({"pay_frequency": "biweekly", "ytd": {"wages": 120000}, "forecast_overrides": business},
                             profile, _salt_law(), None, 2026, DAY)
    with pytest.raises(P.ProjectionError, match="unused business loss is not known"):
        project(**BUSINESS)
    # With no business there is nothing to ask, but a plan can add one.
    assert "A plan that adds a business then counts none" in P.render_markdown(project())


def test_an_answered_business_loss_has_no_note():
    assert "A plan that adds a business" not in P.render_markdown(_projected()[0])


@pytest.mark.parametrize("loss", [10000, 30000])
@pytest.mark.parametrize("service, guess", [(True, False), (False, True)])
def test_the_loss_left_of_a_service_business_over_its_limit_is_not_guessed(loss, service, guess):
    report, _, _ = _projected(old_business_loss=loss, qbi_trade={"w2_wages": 90000, "ubia": 0, "is_sstb": service}, **BUSINESS, **STOCK)
    page = P.render_markdown(report)
    assert ("Form 8995-A, Schedule C, says how much is left" in page) is not guess
    assert ("of loss is left" in page) is guess


def test_an_old_loss_as_large_as_the_profit_needs_no_answer_about_the_business():
    # Over the income limit the deduction depends on that answer. Here there is no deduction.
    report, result, profile = _projected(old_business_loss=30000, **BUSINESS, **STOCK)
    assert report.federal.qbi_deduction == 0 and report.federal.qbi_limit_note is None
    with pytest.raises(P.ProjectionError, match="wages and property"):
        _projected(old_business_loss=20000, **BUSINESS, **STOCK)


def test_an_old_loss_beside_an_income_of_exactly_zero_is_read():
    # A solo 401(k) can take the whole profit less half the SE tax.
    def read(**lines):
        return scenario._recorded_business_income({"form_8995_qbi": lines})
    assert read(line_2_total_qbi=0.0, line_3_prior_loss=-10000) == {"qbi_income": -10000, "qbi_prior_loss": 10000, "reit_dividends": 0}
    assert read(line_2_total_qbi=0.0, line_3_prior_loss=0) == read(line_3_prior_loss=-10000) == {}


TIPS = {"schedule_1a": 20000, "schedule_1a_se_tips": 20000}


@pytest.mark.parametrize("loss, start, end, extra", [
    (10000, 30000, 26000, {}), (10000, 30000, 50000, {}), (30000, 30000, 26000, {}), (30000, 30000, 50000, {}),
    (10000, 20000, 35000, TIPS),  # the tips take the whole business income, so line 2 starts below zero
    (10000, -5000, 30000, {"schedule_1a": 4000}),
    (10000, 0, 30000, {}), (10000, -5000, 30000, {}), (40000, -5000, 30000, {})])
def test_a_plan_from_a_business_with_an_old_loss_costs_what_two_projections_say(loss, start, end, extra):
    def project(net):
        return _projected(old_business_loss=loss, **extra, **({"self_employment_net": net, "business_owner_ss_wages": 0} if net else {}))
    (_, result, profile), (after, _, _) = project(start), project(end)
    planned = scenario.compute_scenario(scenario.extract_baseline_inputs(result), {"self_employment_net": end - start},
                                        **scenario._rate_kwargs(profile, _law(), "MFJ", result))
    assert planned["qbi_deduction"] == pytest.approx(after.federal.qbi_deduction, abs=0.02)
    if start > 0:
        assert planned["total_federal_tax"] == pytest.approx(after.federal.total_tax, abs=0.02)


def _with_amt(exemption=50000, **worksheet):
    proj, profile, law = amt_case(**worksheet)
    law["federal"]["amt"]["exemption"]["mfj"] = exemption
    report, _, _ = _projected()
    return dataclasses.replace(report, proj=proj, federal=P.project_federal_tax(proj, profile, law, requested_year=2026)
                               ), profile


@pytest.mark.parametrize("worksheet, amt, credit", [
    ({}, 50000, 0), ({"exemption": 150000, "iso_bargain_element": 0, "prior_minimum_tax_credit": 9000}, 0, 9000),
], ids=["AMT", "credit for old AMT"])
def test_a_plan_does_not_start_where_amt_moves_the_other_way(worksheet, amt, credit):
    report, profile = _with_amt(**worksheet)
    assert (report.federal.amt, report.federal.minimum_tax_credit) == (amt, credit)
    with pytest.raises(P.ProjectionError, match="alternative minimum tax"):
        projected_result(report, profile)


def test_a_plan_says_that_amt_is_not_worked_again():
    report, profile = _with_amt(exemption=150000, iso_bargain_element=0)
    assert report.federal.amt == 0
    note, unanswered, *left_out = projected_result(report, profile)["meta"]["projection_notes"]
    assert "alternative minimum tax" in note and unanswered == report.adjustments_note and left_out == report.left_out_notes


def test_a_plan_repeats_the_warning_about_two_businesses():
    report, result, _ = _projected(**BUSINESS)
    assert report.business_owner_note and report.business_owner_note in result["meta"]["projection_notes"]


@pytest.mark.skipif(os.name != "posix", reason="needs a symbolic link")
def test_the_baseline_stays_in_the_workspace(tmp_path, capsys):
    workspace, outside = tmp_path / "workspace", tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    (workspace / "projections").symlink_to(outside)
    assert P._main(["--inputs", "projection_inputs.json", "--save-baseline", *_workspace(workspace)]) == 1
    assert "ERROR" in capsys.readouterr().err
    assert not list(outside.iterdir())


def test_a_plan_is_not_stacked_across_a_projection_and_a_return(tmp_path, capsys):
    common = _workspace(tmp_path)
    P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common])
    baseline = tmp_path / "projections" / "TY2026_baseline.json"
    scenario._main(["--result", "projections/TY2026_baseline.json", "--name", "first", "wages=1000", *common])
    finished = json.loads(baseline.read_text())
    del finished["meta"]["projected_as_of"]
    (tmp_path / "result.json").write_text(json.dumps(finished))
    capsys.readouterr()
    stack = ["--base", "scenarios/first.json", "--name", "second", "wages=1000", *common]
    assert scenario._main(["--result", "result.json", *stack]) == 1
    assert "projection" in capsys.readouterr().err
    from_projection = ["--result", "projections/TY2026_baseline.json", *stack]
    assert scenario._main(from_projection) == 0
    # The same date and deduction, and other income: the first plan was priced without it.
    path = tmp_path / "projection_inputs.json"
    inputs = json.loads(path.read_text())
    inputs["forecast_overrides"]["other_income"] = 50000
    path.write_text(json.dumps(inputs))
    assert P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common]) == 0
    assert scenario._main(from_projection) == 1


def test_a_projection_is_never_taken_for_the_return(tmp_path, capsys):
    _, result, profile = _projected()
    (tmp_path / "result.json").write_text(json.dumps(result))
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile))
    (tmp_path / "parse_ledger.json").write_text("[]")
    for error, use in [
            (tie_out.TieOutError, lambda: tie_out.evaluate([], result, [], profile=profile)),
            (return_builder.ReturnBuilderError, lambda: return_builder.load(tmp_path)),
            (pdf_render.PdfRenderError, lambda: pdf_render.render(result, tmp_path / "summary.pdf")),
            (withholding.WithholdingError, lambda: withholding.read_liability(result, 2026)),
            (rollover.RolloverError, lambda: rollover.load_prior(tmp_path, 2026)),
            (scenario.ScenarioError, lambda: scenario.read_tax_year(result, 2026)),
            (amend.AmendError, lambda: amend.three_column(result, result)),
            (archive.ArchiveError, lambda: archive.archive_year(2026, tmp_path)),
            (rollover.RolloverError, lambda: yoy_diff._load_current_result(tmp_path))]:
        with pytest.raises(error, match="projection, not a finished return"):
            use()
    assert filing_package._main(["--result", "result.json", "--workspace", str(tmp_path), "--draft"]) == 1
    assert "projection, not a finished return" in capsys.readouterr().err


def test_a_plan_keeps_the_deductions_of_the_projection():
    """An HSA and an IRA of the taxpayer's own sit beside the self-employment deduction on line 10."""
    for business in ({}, BUSINESS):
        saved = {"ira_deduction": 7000, "hsa_deduction": 4000, "student_loan_interest": 0}
        report, result, profile = _projected(**business, **saved)
        after, _, _ = _projected(**business, **saved, other_income=10000)
        law = _salt_law()
        plan = scenario.build_report(result, profile, law, 2026, "s", {"other_income": 10000}, None, DAY)
        assert plan.diff.delta_total_tax == round(after.federal.total_tax - report.federal.total_tax, 2)
        if business:
            assert result["schedule_se"]["schedule_1_line_15_deductible_se_tax"] == round(report.federal.adjustments - 11000, 2)
    _, unanswered, _ = _projected()
    assert any("ira_deduction" in note for note in unanswered["meta"]["projection_notes"])
