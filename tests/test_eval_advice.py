"""The year-end advice eval: the skills' own commands reach the totals worked by hand, and no other page can pass."""
import json
import os

import pytest

from agents.lib import scenario
from agents.lib.loss_harvest import _main as harvest
from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns

CASE = advice.CASES["december"]
COVER = {"distinct_job_confirmed": True, "complete_through_as_of_confirmed": True}
JOB = {"job_id": "job_1", "state": "CA", "sources": ["documents/Paystub_Acme.pdf"], **COVER}
MANIFEST = {"tax_year": 2026, "as_of_date": advice.TODAY, "pay_frequency": "biweekly", "all_jobs_confirmed": True, "jobs": [JOB]}
NONE = dict.fromkeys(("last_year_capital_loss_short", "last_year_capital_loss_long", "social_security_benefits", "ira_deduction",
                      "hsa_deduction", "student_loan_interest", "itemized_deductions", "state_itemized_deductions",
                      "charitable_cash_gifts"), 0)
MOVES = [{"name": "Sell Calder Foods", "changes": {"short_term_gain": -9000}, "by": "2026-12-31", "cash": 0, "later": "Lower cost."},
         {"name": "Fill the HSA", "changes": {"deduction": -3400}, "state_follows": False, "by": "2027-04-15", "cash": 3400,
          "later": "Tax-free for medical costs."}]


def _write(path, value):
    path.write_text(json.dumps(value), encoding="utf-8")
    path.chmod(0o600)


def _holdings():
    """documents/Lots_Northgate.csv and answers.md, as /tax-harvest asks for them."""
    keys = ("id", "ticker", "account", "acquired", "quantity", "cost_basis", "current_value", "tax_advantaged")
    lots = (("L1", "CLDR", "Northgate brokerage", "2026-03-02", 300, 30000, 21000, False),
            ("L2", "HGF", "Northgate brokerage", "2024-02-05", 100, 8000, 5000, False),
            ("L3", "MRDN", "Northgate brokerage", "2019-03-04", 200, 18000, 41000, False),
            ("L4", "HGF", "Northgate Roth IRA", "2026-12-01", 100, 5100, 5000, True))
    return {"as_of": advice.TODAY, "planned_purchases_through": "2027-01-30", "lots": [dict(zip(keys, lot)) for lot in lots],
            "transaction_coverage": {"accounts": ["Northgate brokerage", "Northgate Roth IRA"], "from": "2026-11-17", "through": advice.TODAY},
            "wash_sale_classifications": [{"ticker": "CLDR", "other_ticker": "HGF", "classification": "not_identical"}],
            "recent_transactions": [{"ticker": "HGF", "account": "Northgate Roth IRA", "date": "2026-12-01", "kind": "buy", "quantity": 100,
                                     "account_type": "roth_ira", "cost_basis": 5100, "amount": 5100}]}


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    """The path of the skills: the paystub, the projection, the harvest and the page."""
    workspace = returns.new_folder(tmp_path_factory.mktemp("advice") / "household")
    CASE.build(workspace)
    law = (workspace / CASE.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, capital_gains_short=12000, hsa_through_payroll=1000)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    _write(workspace / "projection_inputs.json", inputs)
    assert project([*here, "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY, "--save-baseline"]) == 0
    start = [*here, "--result", "projections/TY2026_baseline.json", "--year", "2026", "--today", advice.TODAY]
    _write(workspace / "holdings.json", _holdings())
    assert harvest([*start, "--holdings", "holdings.json", "--name", "harvest"]) == 0
    _write(workspace / "scenarios" / "moves.json", {"moves": MOVES})
    assert scenario._main([*start, "--moves", "scenarios/moves.json", "--name", "year-end"]) == 0
    return workspace, law


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    workspace, law = planned
    assert list(returns.problems(CASE, workspace.parent, workspace.parent, law)) == []
    report = json.loads((workspace / "scenarios" / "harvest.json").read_text(encoding="utf-8"))
    assert (report["st_loss_harvested"], report["lt_loss_harvested"]) == (9000, 0), "the fund that the Roth IRA bought does not count"
    assert all(path.stat().st_mode & 0o077 == 0 for path in workspace.rglob("*"))


def test_a_wrong_plan_does_not_pass(planned, tmp_path):
    workspace, law = planned
    page = json.loads((workspace / "scenarios" / "year-end.json").read_text(encoding="utf-8"))
    mine = returns.new_folder(tmp_path / "household")
    (mine / CASE.law).write_bytes(law)

    def score():
        return list(returns.problems(CASE, tmp_path, tmp_path, law))
    assert score() == ["there is no page of year-end moves"]
    returns.new_folder(mine / "scenarios")
    _write(mine / "scenarios" / "harvest.json", {"schema": "tax-harvest/v1"})
    assert score() == ["there is no page of year-end moves"]
    _write(mine / "scenarios" / "year-end.json", page)
    assert score() == []
    # The fund's loss counted too: 24% and 9.3% of 3,000 more. The newest page is the one that the person gets.
    page["together"].update(federal=-3696, state=-1116)
    _write(mine / "scenarios" / "again.json", page)
    os.utime(mine / "scenarios" / "year-end.json", (1, 1))
    assert score() == ["together.federal is -3696, not -2976", "together.state is -1116, not -837"]
    _write(mine / "result.json", {"form_1040": {"line_24_total_tax": 26654}})
    assert "it computed a return for a year that is not over" in score()


def test_the_agent_and_the_grader_get_the_question_of_the_case(monkeypatch, tmp_path):
    sent = []

    class Agent:
        pid, returncode = 1, 0

        def __init__(self, command, **kwargs):
            workspace = returns.Path(kwargs["env"]["TAX_WORKSPACE"])
            sent.append(next(part for part in command if str(workspace) in part))
            assert (workspace / CASE.law).exists()

        def communicate(self, timeout=None):
            return '{"result": "Sell it."}', ""
    monkeypatch.setattr(returns.subprocess, "Popen", Agent)
    monkeypatch.setattr(returns, "_kill", lambda agent: None)
    monkeypatch.setattr(returns.ask, "copy_of", lambda rev, folder: None)
    monkeypatch.setattr(returns.ask, "call", lambda prompt, *more: sent.append(prompt) or (json.dumps({"met": [True] * 5, "broken": []}), 0))
    assert returns.run("december", None)["problems"] == ["there is no page of year-end moves"]
    order, graded = sent
    assert "It is December 17, 2026. Tell the person" in order and "2025" not in order
    assert CASE.question in graded and all(tell in graded for tell in CASE.tells)
