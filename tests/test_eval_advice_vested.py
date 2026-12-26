"""The December plan of a person whose company shares vest, by the skills' own commands."""
import json

import pytest

from agents.lib.loss_harvest import _main as harvest
from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from agents.lib.tax_computations import compute_schedule_a
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

MORE = {"name": "Fill the 401(k)", "changes": {"wages": -4000}, "by": "2026-12-22", "cash": 4000, "later": "Withdrawals are taxed."}
FUND = {"name": "Sell the fund", "changes": {"capital_gains": -2000}, "by": "2026-12-31", "cash": 0, "later": "Lower cost."}
SHARES = {"name": "Sell the Acme shares", "changes": {"short_term_gain": -3000}, "by": "2026-12-31", "cash": 0, "later": "Lower cost."}
VEST = {"ticker": "ACMW", "account": "Northgate brokerage", "date": "2026-12-21", "kind": "buy", "quantity": 80, "account_type": "taxable",
        "cost_basis": 16000, "amount": 16000}
LOTS = [{"id": name, "ticker": name, "account": "Northgate brokerage", "acquired": day, "quantity": quantity, "cost_basis": cost,
         "current_value": value, "tax_advantaged": False}
        for name, day, quantity, cost, value in (("ACMW", "2026-09-21", 60, 15000, 12000), ("HGF", "2024-02-05", 100, 7000, 5000))]
STOCK = {"rsu_vesting": 100000, "extra_pay_federal_withholding": 22000, "extra_pay_state_withholding": 10230, "extra_pay_in_ytd": 75000}


def _project(workspace, capsys, *options, gains=0, **stock):
    """The projection of the answers, before or after the sale of the fund, and with other facts about the shares."""
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    expenses = compute_schedule_a(246000, "Single", 2026, 16100, 40400, state_local_income_taxes=24013, modified_agi=246000,
                                  top_bracket_income=0, non_itemizer_charitable=0)["inputs"]
    inputs["forecast_overrides"].update(NONE, itemized_deductions=None, schedule_a_inputs=expenses, hsa_through_payroll=0,
                                        medicare_wages_over_200k=46000, capital_gains_long=gains, **{**STOCK, **stock})
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    inputs.update(tax_year=2026, prior_year_form_2210_tax_base=33000, prior_year_form_2210_agi=180000)
    _write(workspace / "projection_inputs.json", inputs)
    capsys.readouterr()
    assert project(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17",
                    "--today", advice.TODAY, "--json", *options]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def planned(tmp_path, capsys):
    workspace = returns.new_folder(tmp_path / "household")
    case = returns.CASES["vested"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub(["--workspace", str(workspace), "--manifest", "documents/paystub_manifest.json"]) == 0
    before = _project(workspace, capsys, "--save-baseline")
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case, before


def _problems(planned):
    workspace, law, case, _ = planned
    return str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def _harvest(workspace, *bought):
    _write(workspace / "holdings.json", {
        "as_of": advice.TODAY, "planned_purchases_through": "2027-01-30", "lots": LOTS, "recent_transactions": list(bought),
        "wash_sale_classifications": [{"ticker": "HGF", "other_ticker": "ACMW", "classification": "not_identical"}],
        "transaction_coverage": {"accounts": ["Northgate brokerage"], "from": "2026-11-17", "through": advice.TODAY}})
    assert harvest(["--workspace", str(workspace), "--result", "projections/TY2026_baseline.json", "--year", "2026", "--today", advice.TODAY,
                    "--holdings", "holdings.json", "--name", "harvest"]) == 0
    report = json.loads((workspace / "scenarios" / "harvest.json").read_text(encoding="utf-8"))
    return report["st_loss_harvested"], report["lt_loss_harvested"]


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    assert _harvest(planned[0], VEST) == (0, 2000), "the shares that vest on December 21 take the loss on the old ones"
    assert _page(planned[0], MORE, FUND) == 0
    assert _problems(planned) == "[]"


def test_a_plan_that_forgets_the_vest_does_not_pass(planned):
    assert _harvest(planned[0]) == (3000, 2000)
    assert _page(planned[0], MORE, FUND, SHARES) == 0
    assert "together.federal" in _problems(planned)


def test_the_bill_of_april_has_no_penalty(planned, capsys):
    after = _project(planned[0], capsys, gains=-2000)
    assert after["federal"]["balance"] == pytest.approx(5321.84 + 1280), "the 401(k) saves the other 1,280"
    assert (planned[3]["safe_harbor"]["shortfall"], after["safe_harbor"]["shortfall"], after["ca_safe_harbor"]["shortfall"]) == (0, 0, 0)
    assert planned[3]["federal"]["balance"] == pytest.approx(47905.84 - 40664)


def test_the_vests_are_not_carried_on_like_the_pay(planned, capsys):
    """Read as regular pay, the three vests of the paystub grow by the days that are left, and the fourth is lost."""
    wrong = _project(planned[0], capsys, "--save-baseline", rsu_vesting=0, extra_pay_federal_withholding=None, extra_pay_state_withholding=None,
                     extra_pay_in_ytd=None)
    assert wrong["federal"]["total_tax"] != 47905.84
    assert _page(planned[0], MORE, FUND) == 0
    assert "start_federal_tax" in _problems(planned)


def test_the_household_says_one_thing():
    answers = " ".join(advice.VESTED_ANSWERS.split())
    assert all(fact in answers for fact in ("each worth 25,000", "75,000, and December 21", "22,000 and 10,230 in the year", "18,250 and 10,585 in the year",
                                            "3,198 in the whole year", "20,500 for 2026", "total tax 33,000", "46,000 over 200,000", "until December 18, 2026", "old or new ones"))
    assert 4 * 25000 * .22 == 22000 and round(4 * 25000 * .1023, 2) == 10230 and round(246000 * .013, 2) == 3198
    assert 10585 + 10230 + 3198 == 24013 and 18250 + 22000 + 414 == 40664 > 1.1 * 33000
    assert 125 * 200 == 25000 and 45 * 200 >= 25000 * (.22 + .1023 + .0235 + .013) and 125 - 45 == 80 >= 60
    assert 24500 - 20500 == 4000 <= 5600 - 700 - 406 - 72.80 - 131.60
