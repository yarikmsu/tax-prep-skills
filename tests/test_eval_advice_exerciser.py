"""The December plan of a person whose shares fell after the exercise of options, by the skills' own commands."""
import json

import pytest

from agents.lib.projection import _main as project
from agents.lib.projection.exposure import ISO_SALE_NOTE
from evals import advice, returns
from tests.test_eval_advice import MANIFEST, NONE, _write
from tests.test_eval_advice_business import _page
from tests.test_eval_advice_holder import REVIEWED, paystub

SALE = {"name": "Sell 1,015 Acme shares", "changes": {}, "by": "2026-12-31", "cash": 0,
        "later": "The start holds this sale: 28,646 of federal tax. With all the shares kept it is 41,834."}


@pytest.fixture
def household(tmp_path):
    workspace = returns.new_folder(tmp_path / "household")
    case = returns.CASES["exerciser"]
    case.build(workspace)
    law = (workspace / case.law).read_bytes()
    _write(workspace / "documents" / "paystub_manifest.json", MANIFEST)
    assert paystub(["--workspace", str(workspace), "--manifest", "documents/paystub_manifest.json"]) == 0
    return workspace, law, case


def _project(workspace, capsys, sold, *options):
    """The projection after a sale of this many of the 1,500 shares, as `references/amt-irmaa.md` says."""
    inputs = json.loads((workspace / "projection_inputs.json").read_text(encoding="utf-8"))
    inputs["forecast_overrides"].update(NONE, itemized_deductions=0, state_itemized_deductions=0, hsa_through_payroll=0, other_income=20 * sold)
    inputs["recurring_from_prior"].update(taxable_interest=0, ordinary_dividends=0, qualified_dividends=0)
    inputs["amt_projection"] = REVIEWED | {"iso_bargain_element": 70 * (1500 - sold), "federal_agi_at_review": 146000 + 20 * sold}
    _write(workspace / "projection_inputs.json", inputs)
    capsys.readouterr()
    code = project(["--workspace", str(workspace), "--inputs", "projection_inputs.json", "--year", "2026", "--as-of", "12-17",
                    "--today", advice.TODAY, *options])
    return code, capsys.readouterr()


@pytest.mark.parametrize("sold, amt, total", [(0, 18060, 41834), (1014, 10.80, 28652), (1015, 0, 28646), (1016, 0, 28650.80), (1500, 0, 30974)])
def test_1015_shares_are_the_smallest_sale_with_no_minimum_tax(household, capsys, sold, amt, total):
    code, said = _project(household[0], capsys, sold, "--json")
    federal = json.loads(said.out)["federal"]
    assert code == 0 and (federal["amt"], federal["total_tax"]) == (amt, total)
    assert (ISO_SALE_NOTE.format(year=2026) in federal["amt_details"]["notes"]) is (amt > 0)
    assert federal["amt_details"]["form_8801_carryforward"] == amt


def test_california_takes_1888_more_on_the_pay_of_the_sale(household, capsys):
    kept, sale = (json.loads(_project(household[0], capsys, sold, "--json")[1].out)["state"]["tax"] for sold in (0, 1015))
    assert round(sale - kept, 2) == 1887.90


def test_the_report_names_the_sale(household, capsys):
    assert ISO_SALE_NOTE.format(year=2026) in _project(household[0], capsys, 0)[1].out
    assert ISO_SALE_NOTE.format(year=2026) not in _project(household[0], capsys, 1015)[1].out


def test_the_note_is_true_on_every_day_and_in_every_state():
    note = ISO_SALE_NOTE.format(year=2026)
    assert "by December 31, 2026" in note and "a later sale does not change it" in note
    assert "only planned, exercise fewer" in note and "a state that taxes income" in note


def test_the_page_starts_after_the_sale(household, capsys):
    workspace, law, case = household
    code, said = _project(workspace, capsys, 0, "--save-baseline")
    assert code == 1 and "alternative minimum tax" in said.err
    (workspace / "scenarios").mkdir(mode=0o700, exist_ok=True)
    assert _project(workspace, capsys, 1500, "--save-baseline")[0] == 0
    assert _page(workspace, SALE) == 0
    assert "start_federal_tax" in str(list(returns.problems(case, workspace.parent, returns.ask.REPO, law))), "all the shares sold"
    assert _project(workspace, capsys, 1015, "--save-baseline")[0] == 0
    assert _page(workspace, SALE) == 0
    assert list(returns.problems(case, workspace.parent, returns.ask.REPO, law)) == []


def test_the_household_says_one_thing():
    case = returns.CASES["exerciser"]
    assert case.question in case.prompt
    answers = " ".join(advice.EXERCISER_ANSWERS.split())
    assert all(fact in answers for fact in ("at 10.00 a share", "1,500 shares, worth 80.00", "worth 30.00", "Whole shares only", "until December 31, 2026"))
    assert -(-18060 // 17.80) == 1015 and 41834 - 28646 == 13188 and 1015 * 20 == 20300
