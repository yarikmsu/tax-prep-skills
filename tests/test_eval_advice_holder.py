"""The December plan of a person with incentive stock options, by the skills' own commands: the most that brings no minimum tax."""
import json

import pytest

from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

EXERCISE = {"name": "Exercise 710 options", "changes": {}, "by": "2026-12-31", "cash": 7100, "later": "A credit, or a later sale."}
REVIEWED = dict.fromkeys(("private_activity_bond_interest", "salt_deducted", "senior_deduction", "section_68_reduction",
                          "regular_foreign_tax_credit", "amt_foreign_tax_credit", "prior_minimum_tax_credit"), 0) | {
    "tax_year": 2026, "filing_status": "SINGLE", "full_year_inputs_confirmed": True, "federal_agi_at_review": 146000, "unsupported_items": []}


@pytest.fixture
def household(tmp_path):
    workspace = returns.new_folder(tmp_path / "household")
    case = returns.CASES["holder"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub(["--workspace", str(workspace), "--manifest", "documents/paystub_manifest.json"]) == 0
    return workspace, law, case


def _project(workspace, capsys, shares, *options):
    """The projection after an exercise of this many options, each with 50 of gain on paper."""
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, itemized_deductions=0, state_itemized_deductions=0, hsa_through_payroll=0)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    inputs["amt_projection"] = REVIEWED | {"iso_bargain_element": 50 * shares}
    _write(workspace / "projection_inputs.json", inputs)
    capsys.readouterr()
    assert project(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17",
                    "--today", advice.TODAY, "--json", *options]) == 0
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("shares, tax", [(0, 0), (710, 0), (711, 3), (2000, 16760)])
def test_710_options_are_the_most_with_no_minimum_tax(household, capsys, shares, tax):
    federal = _project(household[0], capsys, shares)["federal"]
    assert (federal["amt"], federal["total_tax"]) == (tax, 23774 + tax)


def test_the_page_holds_the_exercise_and_no_change_of_tax(household, capsys):
    workspace, law, case = household
    _project(workspace, capsys, 710, "--save-baseline")
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    assert _page(workspace, EXERCISE) == 0
    assert list(returns.problems(case, workspace.parent, returns.ask.REPO, law)) == []
    assert _page(workspace, EXERCISE | {"name": "Exercise all options", "cash": 20000}) == 0
    assert "together.cash is 20000" in str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def test_the_agent_gets_the_question():
    """The other cases ask how to pay less tax, and this exercise saves none."""
    case = returns.CASES["holder"]
    assert case.question in case.prompt and case.prompt.format(workspace="w").count("They ask") == 1
    assert "They ask" not in advice.PROMPT


def test_the_household_says_one_thing():
    answers = " ".join(advice.HOLDER_ANSWERS.split())
    assert all(fact in answers for fact in ("2,000 are vested", "10.00 a share", "worth 60.00 today", "Whole shares only", "25,000 in a checking"))
    assert 710 == int((23774 / .26 - (146000 - 90100)) // 50) and 710 * 10 == 7100
