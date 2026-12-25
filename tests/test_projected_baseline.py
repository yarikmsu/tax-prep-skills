"""Year-end planning before the return exists.

The harvest, Roth and scenario tools start from a finished return, and their
moves must be made by December 31. The projection's own figures, laid out as a
return's lines, let them start from it."""
import datetime
import json
import os
import shutil
from pathlib import Path

import pytest

from agents.lib import (
    filing_package, loss_harvest, pdf_render, projection as P, return_builder, rollover, roth_ladder, scenario,
    tie_out, withholding)
from agents.lib.projection.baseline import projected_result
from agents.lib import tax_computations as TC
from tests.test_projection import _build_report, _profile_mfj, _tax_law_2026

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
    return law


def _projected(status="MFJ", children=(), recurring=None, **overrides):
    profile = {**_profile_mfj(list(children)), "filing_status": status}
    ytd = {"wages": 120000, "ss_wages": 120000, "medicare_wages": 126000, "federal_withholding": 14000}
    if status == "Single":
        overrides.pop("business_owner_ss_wages", None)
    report = _build_report(
        {"pay_frequency": "biweekly", "ytd": ytd, "forecast_overrides": overrides,
         "recurring_from_prior": recurring or {"taxable_interest": 900, "ordinary_dividends": 4000,
                                               "qualified_dividends": 3000}},
        profile, _salt_law(), None, 2026, DAY)
    return report, projected_result(report, profile), profile


HOUSEHOLDS = {
    "pay": {}, "long-term gain": {"capital_gains_long": 20000}, "short-term gain": {"capital_gains_short": 15000},
    "gain and loss": {"capital_gains_long": 20000, "capital_gains_short": -8000},
    "net loss": {"capital_gains_long": -9000}, "old gain field": {"capital_gains": 12000},
    "vested stock and gain": {**STOCK, "capital_gains_long": 90000}, "itemizer": {"itemized_deductions": 60000},
    "gifts": {"charitable_cash_gifts": 500}, "schedule 1-A": {"schedule_1a": 4000},
    "other income": {"other_income": 7000}, "freelancer": BUSINESS, "business loss": {"self_employment_net": -5000},
    "freelancer with a job": {"self_employment_net": 90000, "business_owner_ss_wages": 120000},
    "freelancer and stock": {**BUSINESS, "rsu_vesting": 20000, "extra_pay_federal_withholding": 4400,
                             "extra_pay_state_withholding": 0, "extra_pay_in_ytd": 0},
}


@pytest.mark.parametrize("status", ["MFJ", "Single"])
@pytest.mark.parametrize("name", HOUSEHOLDS)
def test_the_planners_start_from_the_projected_tax(name, status):
    report, result, profile = _projected(status, [{"ctc_eligible": True}], **HOUSEHOLDS[name])
    inputs = scenario.extract_baseline_inputs(result)
    planned = scenario.compute_scenario(
        inputs, {}, **scenario._rate_kwargs(profile, _law(), result["meta"]["filing_status"], result))
    scenario.require_the_return(result, planned)
    assert planned["total_federal_tax"] == report.federal.total_tax
    assert planned["agi"] == max(0, report.federal.agi)


def test_a_business_over_its_deduction_limit_is_refused():
    # The deduction then depends on the wages and property of the business, which a projection lacks.
    with pytest.raises(P.ProjectionError, match="wages and property"):
        _projected(**BUSINESS, **STOCK)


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
    assert result["meta"] == {"tax_year": 2026, "filing_status": "MFJ", "projected_as_of": "2026-12-20"}
    assert result["form_1040"]["line_24_total_tax"] == report.federal.total_tax


def _workspace(tmp_path, **overrides):
    for name in ("projection_inputs", "taxpayer_profile", "tax_law_2026"):
        shutil.copy(FIXTURES / "projection" / f"{name}.json", tmp_path)
    shutil.copy(FIXTURES / "harvest" / "holdings.json", tmp_path)
    path = tmp_path / "projection_inputs.json"
    inputs = json.loads(path.read_text())
    inputs["as_of_date"] = "12-14"
    inputs["ytd"].update(wages=150000, ss_wages=150000, medicare_wages=150000, federal_withholding=20000)
    inputs["forecast_overrides"].update({"last_year_capital_loss_included": True, **overrides})
    path.write_text(json.dumps(inputs))
    return ["--workspace", str(tmp_path), "--year", "2026", "--today", "2026-12-15"]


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
    [plan] = (tmp_path / "scenarios").iterdir()
    assert json.loads(plan.read_text())["projected_as_of"] == "2026-12-14"


@pytest.mark.parametrize("tool, extra", TOOLS[1:], ids=["roth", "scenario"])
def test_the_state_tax_missing_from_a_projected_plan_is_named(tmp_path, capsys, tool, extra):
    common = _workspace(tmp_path)
    P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common])
    tool._main(["--result", "projections/TY2026_baseline.json", *extra, *common])
    out = capsys.readouterr().out
    assert "The state tax comes on top of the figures here" in out and "record reviewed state_planning_inputs" not in out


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


@pytest.mark.parametrize("answer", [None, False, "yes"])
def test_last_years_capital_loss_must_be_answered(tmp_path, capsys, answer):
    # Left out, an unused loss from last year makes a new one look worth more than it is.
    common = _workspace(tmp_path, capital_gains_long=20000, last_year_capital_loss_included=answer)
    assert P._main(["--inputs", "projection_inputs.json", "--save-baseline", *common]) == 1
    assert "last_year_capital_loss_included" in capsys.readouterr().err
    assert not (tmp_path / "projections").exists()
    assert P._main(["--inputs", "projection_inputs.json", *common]) == 0  # the projection itself still runs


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
    assert scenario._main(["--result", "projections/TY2026_baseline.json", *stack]) == 0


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
            (scenario.ScenarioError, lambda: scenario.read_tax_year(result, 2026))]:
        with pytest.raises(error, match="projection, not a finished return"):
            use()
    assert filing_package._main(["--result", "result.json", "--workspace", str(tmp_path), "--draft"]) == 1
    assert "projection, not a finished return" in capsys.readouterr().err
