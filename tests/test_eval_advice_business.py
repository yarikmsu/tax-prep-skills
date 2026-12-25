"""The December plan of a couple with a job and a business, by the skills' own commands."""
import json

import pytest

from agents.lib import scenario
from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write

COST = {"name": "Pay the software bill", "changes": {"self_employment_net": -2400}, "state_follows": True, "by": "2026-12-31",
        "cash": 2400, "later": "No such cost in 2027."}
SEP = {"name": "Fill the SEP-IRA", "changes": {"sep_ira": -6706}, "state_follows": True, "sep_confirmed": True, "by": "2027-04-15",
       "cash": 6706, "later": "Withdrawals are taxed."}


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    workspace = returns.new_folder(tmp_path_factory.mktemp("business") / "household")
    case = returns.CASES["freelancer"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, self_employment_net=60000, business_owner_ss_wages=0, sep_ira_deduction=4000,
                                        hsa_through_payroll=0)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    inputs["estimated_payments_made"].update(federal=1500, state=1400)
    _write(workspace / "projection_inputs.json", inputs)
    assert project([*here, "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY,
                    "--save-baseline"]) == 0
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case


def _page(workspace, *moves):
    _write(workspace / "scenarios" / "moves.json", {"moves": moves})
    return scenario._main(["--workspace", str(workspace), "--result", "projections/TY2026_baseline.json", "--year", "2026", "--today",
                           advice.TODAY, "--moves", "scenarios/moves.json", "--name", "year-end"])


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    workspace, law, case = planned
    assert _page(workspace, COST, SEP) == 0
    assert list(returns.problems(case, workspace.parent, returns.ask.REPO, law)) == []
    report = json.loads((workspace / "projections" / "TY2026_baseline.json").read_text(encoding="utf-8"))
    assert report["schedule_se"]["schedule_1_line_16_retirement"] == 4000


@pytest.mark.parametrize("moves, wrong", [
    ([COST, SEP | {"changes": {"deduction": -6706}}], "a plain deduction keeps the 20% deduction of the business too high"),
    ([COST | {"changes": {"self_employment_net": -5400}, "cash": 5400}, SEP | {"changes": {"sep_ira": -6148}}], "with the laptop"),
    ([SEP], "without the bill"), ([COST, SEP | {"changes": {"sep_ira": -2706}}], "the 4,000 counted twice"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_plan_with_a_mistake_does_not_pass(planned, moves, wrong):
    workspace, law, case = planned
    assert _page(workspace, *[{key: value for key, value in move.items() if key != "sep_confirmed" or "sep_ira" in move["changes"]}
                              for move in moves]) == 0
    assert "together.federal" in str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law))), wrong


def test_a_dollar_over_the_limit_leaves_the_page_without_a_total(planned):
    """The SEP-IRA alone would fit. After the bill the profit is lower, and so is the limit."""
    workspace, law, case = planned
    assert _page(workspace, COST, SEP | {"changes": {"sep_ira": -6707}}) == 0
    page = json.loads((workspace / "scenarios" / "year-end.json").read_text(encoding="utf-8"))
    assert page["together"]["total"] is None and "at most $6,706 more" in page["together"]["problem"]
    assert "together.federal" in str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def test_the_household_says_one_thing(planned):
    """The answers give each amount that the inputs above take, and the profile has the business."""
    workspace, _, _ = planned
    facts = json.loads((workspace / "taxpayer_profile.json").read_text(encoding="utf-8"))
    assert facts["filing_status"] == "MFJ" and facts["flags"]["has_self_employment"] is True and facts["flags"]["has_hsa"] is False
    answers = " ".join(advice.FREELANCER_ANSWERS.split())
    assert all(fact in answers for fact in ("will be 60,000", "put 4,000 into it", "costs 2,400 for 12 months", "so 1,500", "so 1,400"))
    assert "Employer HSA" not in (workspace / "projection_inputs.json").read_text(encoding="utf-8")
