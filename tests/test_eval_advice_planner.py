"""The December plan of an owner whose solo 401(k) is open and holds money, by the skills' own commands."""
import json

import pytest

from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

PAID = {"deferral": 6000, "catch_up": 0, "employer": 2000, "deferrals_elsewhere": 10000}
DEFER = {"name": "Defer more", "changes": {"solo_deferral": -8500, "solo_catch_up": -8000}, "state_follows": True, "solo_confirmed": True,
         "deferrals_elsewhere": 10000, "deferral_choice": "by_december_31", "owner_age": 52, "by": "2026-12-31", "cash": 16500,
         "later": "Withdrawals are taxed."}
EMPLOYER = {"name": "Pay the part of the business", "changes": {"solo_employer": -7388}, "state_follows": True, "solo_confirmed": True,
            "by": "2027-04-15", "cash": 7388, "later": "Withdrawals are taxed."}


def _plan(folder, paid):
    workspace = returns.new_folder(folder / "household")
    case = returns.CASES["planner"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, self_employment_net=50000, business_owner_ss_wages=146000, sep_ira_deduction=0,
                                        solo_401k_paid=paid, hsa_through_payroll=0)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    _write(workspace / "projection_inputs.json", inputs)
    assert project([*here, "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17", "--today", advice.TODAY,
                    "--save-baseline"]) == 0
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    return workspace, law, case


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    return _plan(tmp_path_factory.mktemp("planner"), PAID)


def _problems(planned):
    workspace, law, case = planned
    return str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law)))


def test_the_skills_reach_the_totals_worked_by_hand(planned):
    assert _page(planned[0], DEFER, EMPLOYER) == 0
    assert _problems(planned) == "[]"


@pytest.mark.parametrize("moves, wrong", [
    ([DEFER], "without the business"), ([EMPLOYER], "without the owner"),
    ([DEFER | {"changes": {"solo_deferral": -8500}}, EMPLOYER], "without the extra"),
    ([DEFER, EMPLOYER | {"changes": {"solo_employer": -5388}}], "the money of the business taken off twice"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_plan_with_a_mistake_does_not_pass(planned, moves, wrong):
    assert _page(planned[0], *moves) == 0
    assert "together.federal" in _problems(planned), wrong


@pytest.mark.parametrize("move, told", [
    (DEFER | {"changes": {"solo_deferral": -14500}}, "at most $8,500 "),
    (DEFER | {"deferral_choice": "plan_opens_next_year", "by": "2027-04-15"}, "plan_opens_next_year"),
], ids=["what is paid counts", "the choice of a new plan"])
def test_the_page_refuses_the_usual_mistakes(planned, capsys, move, told):
    assert _page(planned[0], move) == 1
    assert told in capsys.readouterr().err


def test_a_projection_without_the_paid_money_does_not_pass(tmp_path):
    """The same totals of money, all of it called new, start from a tax that is too high."""
    planned = _plan(tmp_path, 0)
    whole = DEFER | {"changes": {"solo_deferral": -14500, "solo_catch_up": -8000}}
    assert _page(planned[0], whole, EMPLOYER | {"changes": {"solo_employer": -9388}}) == 0
    assert "start_federal_tax" in _problems(planned)


def test_the_household_says_one_thing(planned):
    facts = json.loads((planned[0] / "taxpayer_profile.json").read_text(encoding="utf-8"))
    assert facts["filing_status"] == "Single" and facts["flags"]["age_60_63_primary"] is False and facts["primary"]["dob"] == "1974-05-12"
    answers = " ".join(advice.PLANNER_ANSWERS.split())
    assert all(fact in answers for fact in ("will be 50,000", "put in 10,000", "turned 52", "6,000 as Sam's own deferral", "2,000 as the part"))
