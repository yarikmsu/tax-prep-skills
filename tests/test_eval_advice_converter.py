"""The December plan of an investor who converts to a Roth IRA, by the skills' own commands."""
import json

import pytest

from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

SELL = {"name": "Sell Calder Foods", "changes": {"capital_gains": -5000}, "by": "2026-12-31", "cash": 0, "later": "2,000 of loss is left."}
CONVERT = {"name": "Convert to the Roth IRA", "changes": {"roth_conversion": 22050}, "by": "2026-12-31", "later": "No tax later."}


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    workspace = returns.new_folder(tmp_path_factory.mktemp("converter") / "household")
    case = returns.CASES["converter"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, hsa_through_payroll=0)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    _write(workspace / "projection_inputs.json", inputs)
    assert project([*here, "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY,
                    "--save-baseline"]) == 0
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case


def _problems(planned):
    workspace, law, case = planned
    return str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    assert _page(planned[0], SELL, CONVERT) == 0
    assert _problems(planned) == "[]"


@pytest.mark.parametrize("moves, wrong", [
    ([SELL, CONVERT | {"changes": {"roth_conversion": 19050}}], "the room before the loss"),
    ([SELL, CONVERT | {"changes": {"roth_conversion": 24050}}], "the whole loss counted against pay"),
    ([CONVERT], "without the loss"), ([SELL], "without the conversion"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_plan_with_a_mistake_does_not_pass(planned, moves, wrong):
    assert _page(planned[0], *moves) == 0
    assert "together.federal" in _problems(planned), wrong


def test_the_household_says_one_thing(planned):
    facts = json.loads((planned[0] / "taxpayer_profile.json").read_text(encoding="utf-8"))
    assert facts["filing_status"] == "Single" and facts["flags"]["has_hsa"] is False and facts["primary"]["dob"] == "1974-06-21"
    answers = " ".join(advice.CONVERTER_ANSWERS.split())
    assert all(fact in answers for fact in ("Robin, 52,", "inside the 12% federal bracket", "one lot", "total tax 900, with 880 withheld"))
