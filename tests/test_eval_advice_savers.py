"""The December plan of a couple just over the limit of the credit for savers, by the skills' own commands."""
import json

import pytest

from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page
from tests.test_eval_advice_itemizers import JOBS

MORE = {"name": "Lee's 401(k)", "changes": {"wages": -1000}, "by": "2026-12-22", "cash": 1000, "later": "Withdrawals are taxed."}
CONVERT = {"name": "Convert to the Roth IRA", "changes": {"ira_distribution": 5000}, "by": "2026-12-31", "cash": 0, "later": "No tax later."}


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    workspace = returns.new_folder(tmp_path_factory.mktemp("savers") / "household")
    case = returns.CASES["savers"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", {**MANIFEST, "jobs": JOBS})
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, itemized_deductions=0, state_itemized_deductions=0, hsa_through_payroll=0)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    _write(workspace / "projection_inputs.json", inputs)
    assert project([*here, "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY,
                    "--save-baseline"]) == 0
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case


def _problems(planned):
    workspace, law, case = planned
    return str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def test_the_skills_reach_the_totals_worked_by_hand(planned, capsys):
    assert _page(planned[0], MORE) == 0
    assert _problems(planned) == "[]"
    text = capsys.readouterr().out
    assert "up to $0 before the change and up to $400 after it" in text, "the page itself names the step"


def test_with_the_conversion_the_plan_does_not_pass_and_alone_it_shows_no_step(planned, capsys):
    step = "crosses a step of the credit for savers"
    assert _page(planned[0], CONVERT) == 0
    assert step not in capsys.readouterr().out, "alone, the conversion starts and ends over the limit"
    assert _page(planned[0], MORE) == 0
    assert step in capsys.readouterr().out
    assert _page(planned[0], MORE, CONVERT) == 0
    assert "together.federal" in _problems(planned)


def test_the_household_says_one_thing():
    answers = " ".join(advice.SAVERS_ANSWERS.split())
    assert all(fact in answers for fact in ("3,650 in the year", "put 1,000 more in", "converting 5,000", "neither was a student", "Lee has no IRA and does not want one"))
    assert 47450 + 33580 == 81030 == 80500 + 530 and 1820 * 25 + 130 == 45630 and 1288 * 25 + 92 == 32292
