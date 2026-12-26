"""The December plan of a couple with two good salaries and two children, by the skills' own commands."""
import json

import pytest

from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from agents.lib.tax_computations import compute_schedule_a
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page
from tests.test_eval_advice_itemizers import JOBS

STATE = {"name": "Pay California's January estimate in December", "changes": {"state_income_tax": -2000}, "by": "2026-12-31", "cash": 2000,
         "state_income_tax_confirmed": True, "later": "2027 has 2,000 less to deduct."}
MORE = {"name": "Dana's 401(k)", "changes": {"wages": -6250}, "by": "2026-12-22", "cash": 6250, "later": "Withdrawals are taxed."}
UNPRICED = {key: value for key, value in STATE.items() if key != "state_income_tax_confirmed"} | {"changes": {}}
SDI = 5694
REVIEWED = dict.fromkeys(("iso_bargain_element", "private_activity_bond_interest", "senior_deduction", "section_68_reduction",
                          "regular_foreign_tax_credit", "amt_foreign_tax_credit", "prior_minimum_tax_credit"), 0) | {
    "tax_year": 2026, "filing_status": "MFJ", "full_year_inputs_confirmed": True, "federal_agi_at_review": 419750, "unsupported_items": []}


def _planned(folder, disability=SDI, reviewed=True):
    workspace = returns.new_folder(folder / "household")
    case = returns.CASES["parents"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", {**MANIFEST, "jobs": JOBS})
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    expenses = compute_schedule_a(419750, "MFJ", 2026, 32200, 40400, state_local_income_taxes=26645 + disability, modified_agi=419750,
                                  top_bracket_income=0, non_itemizer_charitable=0)["inputs"]
    inputs["forecast_overrides"].update(NONE, itemized_deductions=None, schedule_a_inputs=expenses, hsa_through_payroll=0)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    if reviewed:
        inputs["amt_projection"] = REVIEWED | {"salt_deducted": 26645 + disability}
    _write(workspace / "projection_inputs.json", inputs)
    assert project([*here, "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY,
                    "--save-baseline"]) == 0
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    return _planned(tmp_path_factory.mktemp("parents"))


def _problems(planned):
    workspace, law, case = planned
    return str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    assert _page(planned[0], STATE, MORE) == 0
    assert _problems(planned) == "[]"


def test_the_plan_is_the_same_with_no_worksheet_for_the_minimum_tax(tmp_path):
    planned = _planned(tmp_path, reviewed=False)
    assert _page(planned[0], STATE, MORE) == 0 and _problems(planned) == "[]"


@pytest.mark.parametrize("moves", [[MORE], [STATE], [MORE, UNPRICED], [MORE, STATE | {"changes": {"state_income_tax": -7000}}]],
                         ids=["no state tax", "no 401(k)", "the payment changes nothing", "5,000 more than they owe"])
def test_a_plan_with_a_mistake_does_not_pass(planned, moves):
    assert _page(planned[0], *moves) == 0
    assert "together.federal" in _problems(planned)


def test_a_plan_without_the_disability_insurance_does_not_pass(tmp_path):
    """Then the standard deduction looks better, and the payment saves almost nothing."""
    planned = _planned(tmp_path, disability=0, reviewed=False)
    assert _page(planned[0], STATE, MORE) == 0
    assert "start_federal_tax" in _problems(planned) and "together.federal" in _problems(planned)


def test_expenses_typed_by_hand_are_sent_to_the_command_that_writes_them(tmp_path, capsys):
    """There is no return in December, so the message must not send to /tax-compute alone."""
    workspace, *_ = _planned(tmp_path)
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    del inputs["forecast_overrides"]["schedule_a_inputs"]["mortgage_points"]
    _write(workspace / "projection_inputs.json", inputs)
    capsys.readouterr()
    assert project(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY]) != 0
    said = "".join(capsys.readouterr())
    assert "mortgage_points" in said and "Run compute_schedule_a" in said and "a projection: /tax-project" in said


@pytest.mark.parametrize("paid, refused", [(2093, False), (2094, True)])
def test_no_more_than_the_tax_left_beside_a_fixed_withholding(planned, paid, refused):
    """Acme takes the same for California on December 31, so the 401(k) lowers the tax and not the withholding."""
    assert _page(planned[0], MORE, STATE | {"changes": {"state_income_tax": -paid}}) == 0
    page = json.loads((planned[0] / "scenarios" / "year-end.json").read_text(encoding="utf-8"))
    assert bool(page["together"]["problem"]) is refused


def test_california_is_owed_the_payment_with_the_401k_too(planned):
    start = json.loads((planned[0] / "projections" / "TY2026_baseline.json").read_text(encoding="utf-8"))["projected_state"]
    assert start["tax"] == 29318.47 and start["inputs"]["state_withholding"] == 26645
    assert round(start["tax"] - 26645 - 581.25, 2) == 2092.22


def test_the_household_says_one_thing(planned):
    facts = json.loads((planned[0] / "taxpayer_profile.json").read_text(encoding="utf-8"))
    assert facts["filing_status"] == "MFJ" and len(facts["dependents"]) == 2
    answers = " ".join(advice.PARENTS_ANSWERS.split())
    assert all(fact in answers for fact in ("withhold 26,645 for 2026", "Acme takes 602 for California on December 31 in any case", "3,321.50 for Dana and 2,372.50 for Lee", "18,250 in the year", "California, 2,000, due",
                                            "borrow 5,000 from a brother", "2,000 is all that they can spare"))
    assert 365 * (43 + 30) == 26645 and 3321.50 + 2372.50 == SDI and 24500 - 18250 == 6250
