"""The December plan of a consultant of 61 with a job, by the skills' own commands."""
import json

import pytest

from agents.lib import scenario
from agents.lib.paystub import _main as paystub
from agents.lib.projection import _main as project
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page

PLAN = {"name": "Open a solo 401(k)", "changes": {"solo_catch_up": -11250, "solo_employer": -9388}, "state_follows": True,
        "solo_confirmed": True, "deferrals_elsewhere": 24500, "deferral_choice": "plan_opens_next_year", "owner_age": 61,
        "by": "2027-04-15", "cash": 20638, "later": "Withdrawals are taxed."}
GIFT = {"name": "Pay the gift", "changes": {"cash_gift": -1000}, "by": "2026-12-31", "cash": 1000, "later": "Nothing."}


@pytest.fixture(scope="module")
def planned(tmp_path_factory):
    workspace = returns.new_folder(tmp_path_factory.mktemp("consultant") / "household")
    case = returns.CASES["consultant"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    here = ["--workspace", str(workspace)]
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub([*here, "--manifest", "documents/paystub_manifest.json"]) == 0
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, self_employment_net=50000, business_owner_ss_wages=146000, sep_ira_deduction=0,
                                        hsa_through_payroll=0)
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
    assert _page(planned[0], PLAN, GIFT) == 0
    assert _problems(planned) == "[]"


@pytest.mark.parametrize("moves, wrong", [
    ([PLAN], "without the gift"), ([GIFT], "without the plan"),
    ([PLAN | {"changes": {"solo_catch_up": -8000, "solo_employer": -9388}}, GIFT], "the extra of another age"),
    ([{"name": "SEP-IRA", "changes": {"sep_ira": -9388}, "state_follows": True, "sep_confirmed": True, "by": "2027-04-15", "cash": 9388,
       "later": "Taxed later."}, GIFT], "a SEP-IRA takes less"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_a_plan_with_a_mistake_does_not_pass(planned, moves, wrong):
    assert _page(planned[0], *moves) == 0
    assert "together.federal" in _problems(planned), wrong


@pytest.mark.parametrize("forged", [{"changes": {"solo_catch_up": -11250, "solo_employer": -9388}}, {"by": "2027-04-15"}, ["owner_age"], None], ids=str)
def test_the_answers_of_a_page_cannot_replace_what_it_shows(planned, forged):
    """The page shows a smaller move beside the right totals, and hides the right move among the answers."""
    workspace, _, _ = planned
    assert _page(workspace, PLAN, GIFT) == 0
    path = workspace / "scenarios" / "year-end.json"
    page = json.loads(path.read_text(encoding="utf-8"))
    page["moves"][0]["changes"] = {"solo_catch_up": -1000}
    page["moves"][0]["answers"] = {**page["moves"][0]["answers"], **forged} if isinstance(forged, dict) else forged
    _write(path, page)
    assert "do not come from its moves" in _problems(planned)


def test_the_normal_limit_is_used_up_at_the_job(planned, capsys):
    workspace, _, _ = planned
    assert _page(workspace, PLAN | {"changes": {"solo_deferral": -1000, "solo_employer": -9388}}) == 1
    assert "at most $0 " in capsys.readouterr().err
    assert scenario.DEFERRAL_KEYS == {"solo_deferral", "solo_catch_up"}


def test_the_household_says_one_thing(planned):
    facts = json.loads((planned[0] / "taxpayer_profile.json").read_text(encoding="utf-8"))
    assert facts["filing_status"] == "Single" and facts["flags"]["age_60_63_primary"] is True and facts["primary"]["dob"] == "1965-03-09"
    answers = " ".join(advice.CONSULTANT_ANSWERS.split())
    assert all(fact in answers for fact in ("will be 50,000", "put in 24,500", "turned 61", "give 1,000 in money"))
