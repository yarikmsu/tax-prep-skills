"""The December plan of a couple with two jobs and a home, by the skills' own commands."""
import json

import pytest

from agents.lib import scenario
from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from agents.lib.tax_computations import compute_schedule_a
from evals import advice, returns
from tests.test_eval_advice import COVER, MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

JOBS = [{"job_id": f"job_{number}", "state": "CA", "sources": [f"documents/Paystub_{name}.pdf"], **COVER}
        for number, name in enumerate(("Acme", "Birch"), 1)]
TAX = {"name": "Pay the second half of the property tax", "changes": {"property_tax": -5400}, "by": "2026-12-31", "cash": 5400,
       "property_tax_confirmed": True, "later": "2027 has 5,400 less to deduct."}
LOAN = {"name": "Make the January mortgage payment", "changes": {"mortgage_interest": -1740}, "by": "2026-12-31", "cash": 3100,
        "mortgage_interest_confirmed": True, "later": "2027 holds one payment less."}
MORE = {"name": "Lee's 401(k)", "changes": {"wages": -3000}, "by": "2026-12-22", "cash": 3000, "later": "Withdrawals are taxed."}
GIFT = {"name": "Pay the gift", "changes": {"cash_gift": -3000}, "by": "2026-12-31", "cash": 3000, "later": "Nothing."}


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    workspace = returns.new_folder(tmp_path_factory.mktemp("itemizers") / "household")
    case = returns.CASES["itemizers"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", {**MANIFEST, "jobs": JOBS})
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    expenses = compute_schedule_a(
        240900, "MFJ", 2026, 32200, 40400, state_local_income_taxes=14965, real_estate_taxes=10700, mortgage_interest=21000,
        average_mortgage_balance=480000, modified_agi=240900, top_bracket_income=0, non_itemizer_charitable=0)["inputs"]
    inputs["forecast_overrides"].update(NONE, itemized_deductions=None, schedule_a_inputs=expenses, state_itemized_deductions=31700,
                                        state_itemized_cut_included=True, hsa_through_payroll=0)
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
    assert _page(planned[0], TAX, LOAN, MORE, GIFT) == 0
    assert _problems(planned) == "[]"


@pytest.mark.parametrize("moves, wrong", [
    ([LOAN, MORE, GIFT], "without the property tax"), ([TAX, LOAN, GIFT], "without the 401(k)"), ([TAX, LOAN, MORE], "without the gift"),
    ([TAX, MORE, GIFT], "without the mortgage payment"),
    ([TAX | {"changes": {"property_tax": -16300}}, LOAN, MORE, GIFT], "with the bill that is not out yet"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_plan_with_a_mistake_does_not_pass(planned, moves, wrong):
    assert _page(planned[0], *moves) == 0
    assert "together.federal" in _problems(planned), wrong


def test_the_household_says_one_thing(planned):
    facts = json.loads((planned[0] / "taxpayer_profile.json").read_text(encoding="utf-8"))
    assert facts["filing_status"] == "MFJ" and facts["flags"]["has_employer_retirement_plan_spouse"] is True
    answers = " ".join(advice.ITEMIZERS_ANSWERS.split())
    assert all(fact in answers for fact in ("14,965 in the whole year", "paid 10,700", "second half, 5,400", "is 21,000", "3,000 more in",
                                            "give 3,000 in money", "31,700 without any new move", "interest is 1,740, all of it for December"))
    assert 5300 + 5400 == 10700 and 10585 + 4380 == 14965 and 21000 + 10700 == 31700
    assert scenario.MOVE_KEYS >= set(TAX)
    assert "the 12% federal bracket" in answers and 94900 - 32200 < 100800, "Lee's pay alone, with this year's standard deduction and bracket"
