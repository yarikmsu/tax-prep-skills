"""California takes back a part of the itemized deductions at high income. The projection holds the declared total, so it says how much.

The declared total can already hold the cut, and the person may not know that California has one. Limits here are made up."""
import dataclasses
import datetime
from types import SimpleNamespace

import pytest

from agents.lib import projection as P
from agents.lib.projection.exposure import price_california, projected_result
from tests.test_projected_california import SURCHARGE, _law
from tests.test_projection import _build_report

LIMITS = {"itemized_phaseout": {"single": 250000, "mfj": 500000, "hoh": 375000}}
NONE = {"itemized_phaseout": {"single": None, "mfj": None, "hoh": None}}
OLD = {"tax_year": 2025, "state": {"code": "CA", "type": "graduated_income", **LIMITS}}
COUPLE = {"filing_status": "MFJ", "dependents": [], "address": {"state": "CA"}}


def _cut(law=LIMITS, last=None, wages=600000, itemized=40000, profile=COUPLE, included=None):
    pay = {"wages": wages, "ss_wages": 184500, "medicare_wages": wages, "federal_withholding": 90000}
    report = _build_report({"pay_frequency": "biweekly", "ytd": pay, "forecast_overrides": {
        "state_itemized_deductions": itemized, "state_itemized_cut_included": included}},
                           profile, _law(**law), None, 2026, datetime.date(2026, 12, 31), prior_tax_law=last)
    notes = [note for note in report.left_out_notes if "CALIFORNIA" in note]
    assert len(notes) <= 1
    return report, notes[0] if notes else None


def test_the_cut_is_six_percent_of_the_income_over_the_limit():
    report, note = _cut()
    assert report.federal.agi == 600000 and report.state.deduction == 40000, "the declared total is not touched"
    assert "$6,000" in note and "$500,000" in note and "too low" in note
    assert note in P.render_markdown(report).split("## Assumptions")[0]


def test_the_cut_is_never_more_than_four_fifths():
    assert "$32,000" in _cut(wages=1200000)[1]  # 6% of 700,000 is 42,000; 80% of 40,000 is less


@pytest.mark.parametrize("wages, said", [(500000, False), (500100, True)])
def test_the_cut_starts_over_the_limit(wages, said):
    assert bool(_cut(wages=wages)[1]) is said


@pytest.mark.parametrize("status, limit", [("Single", "$250,000"), ("MFS", "$250,000"), ("QSS", "$500,000"), ("HoH", "$375,000")])
def test_each_status_has_its_limit(status, limit):
    state, answer = SimpleNamespace(code="CA", itemized=True, deduction=40000.0), SimpleNamespace(state_itemized_cut_included=None)
    assert limit in P._california_cut_note(SimpleNamespace(agi=600000.0), state, answer, status, LIMITS, {})


def test_the_standard_deduction_is_not_cut():
    assert _cut(itemized=0)[1] is None


def test_last_years_limit_serves_until_this_years_is_known():
    _, note = _cut(law=NONE, last=OLD)
    assert "$6,000" in note and "last year's" in note
    assert "last year's" not in _cut()[1]
    both = _cut(law={"itemized_phaseout": {"mfj": 550000}}, last=OLD)[1]
    assert "the limit of $550,000" in both and "$3,000" in both


def test_with_no_limit_known_it_still_says_that_there_is_a_cut():
    _, note = _cut(law=NONE)
    assert "itemized_phaseout" in note and "/tax-setup" in note and "too low" in note
    assert "$600,000" in note and "$32,000" in note  # 6% of all the income is 36,000
    assert _cut(law=NONE, wages=70000, itemized=15000)[1].count("$4,200") == 1  # 6% of 70,000


def test_a_total_that_has_the_cut_is_not_warned_about():
    report, note = _cut(itemized=34000, included=True)
    assert note is None and report.state.deduction == 34000 and report.state.itemized_cut == 0
    assert _cut(law=NONE, included=True)[1] is None


def test_the_projection_makes_the_cut_that_the_total_lacks():
    mine, note = _cut(included=False)
    theirs, _ = _cut(itemized=34000, included=True)
    assert note is None and (mine.state.deduction, mine.state.itemized_cut) == (34000, 6000)
    assert mine.state == dataclasses.replace(theirs.state, itemized_cut=6000)
    assert "$6,000 is off the state total" in mine.itemized_deduction_note
    assert "is off the state total" not in theirs.itemized_deduction_note
    assert _cut(law=NONE, last=OLD, included=False)[0].state.deduction == 34000
    assert _cut(wages=400000, included=False)[0].state.deduction == 40000


def test_a_cut_total_under_the_standard_deduction_gives_the_standard_one():
    """12,000 less 6,000 is under the 11,000 that everybody gets."""
    state = _cut(itemized=12000, included=False)[0].state
    assert (state.deduction, state.itemized, state.itemized_cut) == (11000, False, 0)


def test_no_limit_means_no_cut_and_a_warning():
    report, note = _cut(law=NONE, included=False)
    assert report.state.deduction == 40000 and "WAS NOT CHECKED" in note


@pytest.mark.parametrize("answer", ["false", 0, 1, []], ids=str)
def test_an_answer_that_is_not_yes_or_no_is_refused(answer):
    with pytest.raises(P.ProjectionError, match="state_itemized_cut_included must be true or false"):
        _cut(included=answer)


@pytest.mark.parametrize("last", [None, OLD], ids=["this year's limit", "last year's limit"])
def test_a_plan_makes_the_cut_again_at_its_own_income(last):
    """More income takes away more of the deduction; a total held as entered would hide that cost."""
    law = _law(**SURCHARGE, **(NONE if last else LIMITS))
    report, _ = _cut(law={**SURCHARGE, **(NONE if last else LIMITS)}, last=last, included=False)
    saved = projected_result(report, COUPLE, last)
    [after] = price_california(saved, COUPLE, law, [50000])
    assert after == _cut(law={**SURCHARGE, **(NONE if last else LIMITS)}, last=last, wages=650000, included=False)[0].state.tax
    assert not any("shrink as income grows" in note for note in saved["projected_state"]["notes"])


@pytest.mark.parametrize("block", [250000, [], "x"], ids=str)
def test_a_block_that_is_no_table_is_not_used(block):
    assert "itemized_phaseout" in _cut(law={"itemized_phaseout": block})[1]


@pytest.mark.parametrize("bad", ["x", float("nan"), float("inf"), -1, True, []], ids=str)
def test_a_limit_that_is_no_amount_is_not_used(bad):
    _, note = _cut(law={"itemized_phaseout": {"mfj": bad}})
    assert "itemized_phaseout" in note
