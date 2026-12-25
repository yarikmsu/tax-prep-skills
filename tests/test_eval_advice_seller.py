"""The December plan of a person who sold shares in November, by the skills' own commands: the loss first, then the missing tax."""
import json

import pytest

from agents.lib.loss_harvest import _main as harvest
from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

SALE = {"name": "Sell Calder Foods", "changes": {"capital_gains": -10000}, "by": "2026-12-31", "cash": 0, "later": "Lower cost."}
LOT = {"id": "L1", "ticker": "CLDR", "account": "Northgate brokerage", "acquired": "2024-03-04", "quantity": 300, "cost_basis": 30000,
       "current_value": 20000, "tax_advantaged": False}
HOLDINGS = {"as_of": advice.TODAY, "planned_purchases_through": "2027-01-30", "lots": [LOT], "recent_transactions": [],
            "transaction_coverage": {"accounts": ["Northgate brokerage"], "from": "2026-11-17", "through": advice.TODAY}}


def _project(workspace, capsys, gain, *options):
    """The projection with this gain, and last year's federal return of the answers."""
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, itemized_deductions=0, state_itemized_deductions=0, hsa_through_payroll=0, capital_gains_long=gain)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    inputs.update(tax_year=2026, prior_year_form_2210_tax_base=40823, prior_year_form_2210_agi=215000)
    _write(workspace / "projection_inputs.json", inputs)
    capsys.readouterr()
    assert project(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17",
                    "--today", advice.TODAY, "--json", *options]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def planned(tmp_path, capsys):
    workspace = returns.new_folder(tmp_path / "household")
    case = returns.CASES["seller"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub(["--workspace", str(workspace), "--manifest", "documents/paystub_manifest.json"]) == 0
    before = _project(workspace, capsys, 70000, "--save-baseline")
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case, before


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    workspace, law, case, _ = planned
    _write(workspace / "holdings.json", HOLDINGS)
    assert harvest(["--workspace", str(workspace), "--result", "projections/TY2026_baseline.json", "--year", "2026", "--today", advice.TODAY,
                    "--holdings", "holdings.json", "--name", "harvest"]) == 0
    report = json.loads((workspace / "scenarios" / "harvest.json").read_text(encoding="utf-8"))
    assert (report["st_loss_harvested"], report["lt_loss_harvested"]) == (0, 10000)
    assert _page(workspace, SALE) == 0
    assert list(returns.problems(case, workspace.parent, returns.ask.REPO, law)) == []


def test_the_loss_comes_first_and_then_the_missing_tax(planned, capsys):
    workspace, _, _, before = planned
    after = _project(workspace, capsys, 60000)
    assert (before["safe_harbor"]["shortfall"], after["safe_harbor"]["shortfall"]) == (3653.80, 1961.80)
    assert after["ca_safe_harbor"]["shortfall"] == 0, "the paychecks already hold enough for California"
    assert after["federal"]["balance"] == 5262


def test_the_household_says_one_thing():
    answers = " ".join(advice.SELLER_ANSWERS.split())
    assert all(fact in answers for fact in ("gain of 70,000", "until December 22, 2026", "total tax 40,823", "California: AGI 215,000, total tax 15,600"))
    assert 351 * 38 == 13338 and 13338 + 532 == 13870 > .9 * 14927
