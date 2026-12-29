"""Line 6b against its worksheet, and qualified dividends against the ordinary ones.

The household is invented: a joint return with 100,000 of interest and 20,000 of Social Security. Worksheet of the Form 1040 instructions: 10,000 (half of
the benefits) + 100,000 = 110,000, over 44,000, so the cap counts: 85% of 20,000 = 17,000.
"""

import json

import pytest

from agents.lib import material_evidence as ME
from agents.lib import return_builder as RB
from agents.lib import scenario
from agents.lib import tie_out as T
from tests.test_return_builder import _law, _workspace

BENEFITS = {"ss_benefits": 20000, "other_income": 100000, "tax_exempt_interest": 0, "adjustments": 0, "filing_status": "MFJ",
            "lived_apart_from_spouse_all_year": None, "lump_sum_prior_year_benefits": 0, "excluded_income_addbacks": 0}


def _worksheet(confirmed=True, year=2026, **inputs):
    return {"social_security_worksheet": {"tax_year": year, "regular_worksheet_confirmed": confirmed, "inputs": {**BENEFITS, **inputs}}}


APART = {"records": ({"taxable_interest": 10000}, {"ss_benefits": 20000}), "line_2b_taxable_interest": 10000}


@pytest.fixture
def checked(tmp_path, capsys):
    """Build the return, then the same command that comes before the final package. Gives its exit code and what it printed."""
    def run(taxable, extra=None, records=({"taxable_interest": 100000}, {"ss_benefits": 20000}), profile=None, **lines):
        law = _law()
        law["federal"]["filing_statuses"]["mfs"] = law["federal"]["filing_statuses"]["mfj"]
        ws = _workspace(tmp_path, {"line_2b_taxable_interest": 100000, "line_6a_social_security": 20000, "line_6b_taxable_ss": taxable,
                                   "line_12_standard_deduction": 30000, **lines}, records=records, extra=extra, law=law)
        if profile:
            whose = json.loads((ws / "taxpayer_profile.json").read_text())
            (ws / "taxpayer_profile.json").write_text(json.dumps({**whose, **profile}))
            result = json.loads((ws / "result.json").read_text())
            result["meta"]["filing_status"] = profile.get("filing_status", "MFJ")
            (ws / "result.json").write_text(json.dumps(result))
        RB._main(["--workspace", str(ws)])
        capsys.readouterr()
        code = RB._main(["--workspace", str(ws), "--check"])
        out = capsys.readouterr()
        return code, out.out + out.err
    return run


@pytest.mark.parametrize("taxable", [17000, 17000.4])
def test_the_worksheets_amount_passes_also_in_whole_dollars(checked, taxable):
    code, text = checked(taxable, _worksheet())
    assert code == 0, text


@pytest.mark.parametrize("taxable", [0, 8500, 16990])
def test_another_amount_stops_and_shows_both(checked, taxable):
    code, text = checked(taxable, _worksheet())
    assert code == 2 and "17,000.00" in text and f"{taxable:,.2f}" in text


@pytest.mark.parametrize("extra", [None, _worksheet(confirmed=False), _worksheet()])
def test_more_than_85_percent_is_never_right(checked, extra):
    code, text = checked(50000, extra)
    assert code == 2 and "85%" in text


def test_a_taxable_part_of_no_benefits_stops(checked):
    code, text = checked(5000, records=({"taxable_interest": 100000},), line_6a_social_security=0)
    assert code == 2 and "85%" in text


@pytest.mark.parametrize("change, said", [
    ({"other_income": 20000}, "other_income"), ({"ss_benefits": 10000}, "ss_benefits"), ({"tax_exempt_interest": 500}, "tax_exempt_interest"),
    ({"filing_status": "Single"}, "filing_status"), ({"year": 2025}, "tax_year"), ({"filing_status": None}, "filing_status")])
def test_a_worksheet_of_other_facts_stops(checked, change, said):
    code, text = checked(17000, _worksheet(**change))
    assert code == 2 and said in text


def test_a_worksheet_without_every_input_stops(checked):
    evidence = _worksheet()
    del evidence["social_security_worksheet"]["inputs"]["excluded_income_addbacks"]
    code, text = checked(17000, evidence)
    assert code == 2 and "excluded_income_addbacks" in text


def test_a_lump_sum_without_the_election_is_the_regular_worksheet(checked):
    code, text = checked(17000, _worksheet(lump_sum_prior_year_benefits=4000))
    assert code == 0, text


@pytest.mark.parametrize("answer", [False, None])
def test_a_spouse_who_lived_apart_is_the_answer_of_the_profile(checked, answer):
    """10,000 of interest: apart all year, 10,000 + 10,000 is under 25,000 and nothing is taxable. Together, 85% of 20,000 is taxable."""
    evidence = _worksheet(other_income=10000, filing_status="MFS", lived_apart_from_spouse_all_year=True)
    code, text = checked(0, evidence, profile={"filing_status": "MFS", "flags": {"lived_apart_from_spouse_all_year": answer}}, **APART)
    assert code == 2 and "flags.lived_apart_from_spouse_all_year" in text


@pytest.mark.parametrize("answer, apart, taxable", [(True, True, 0), (False, False, 17000)])
def test_the_same_answer_passes(checked, answer, apart, taxable):
    code, text = checked(taxable, _worksheet(other_income=10000, filing_status="MFS", lived_apart_from_spouse_all_year=apart),
                         profile={"filing_status": "MFS", "flags": {"lived_apart_from_spouse_all_year": answer}}, **APART)
    assert code == 0, text


def test_without_an_answer_the_higher_tax_is_no_answer_either(checked):
    code, text = checked(17000, _worksheet(other_income=10000, filing_status="MFS", lived_apart_from_spouse_all_year=False),
                         profile={"filing_status": "MFS"}, **APART)
    assert code == 2 and "Ask the person" in text


@pytest.mark.parametrize("flag", ["has_adoption_expenses", "lives_abroad", "bona_fide_territory_resident", "claims_foreign_earned_income_exclusion"])
def test_income_that_was_left_out_of_the_return_is_named(checked, flag):
    """The return does not show it, so nothing can be compared: 10,000 of adoption benefits made 4,000 of the benefits taxable."""
    said = "excluded_income_addbacks is 0"
    assert said in checked(17000, _worksheet(), profile={"flags": {flag: True}})[1]


def test_nothing_is_said_without_such_income(checked):
    assert "excluded_income_addbacks" not in checked(17000, _worksheet(), profile={"flags": {"lives_abroad": False}})[1]


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), -2500])
def test_an_unusable_amount_of_student_loan_interest_stops(checked, amount):
    """NaN compares as "no difference" with everything, so a worksheet with 30,000 of adjustments passed."""
    evidence = _loan(30000)
    evidence["schedule_1_support"]["rows"][1]["amount"] = amount
    code, text = checked(0, evidence, **LOAN)
    assert code == 2 and "line 21" in text and "amount" in text


# --- student loan interest is no adjustment of the worksheet

def _loan(adjustments):
    """20,000 of interest, an IRA deduction of 2,000 and 2,500 of student loan interest. The worksheet takes off Schedule 1 lines 11 to 20, 23 and 25,
    so only the 2,000: 10,000 + 20,000 + 8,000 - 2,000 = 36,000, and half of the 4,000 over 32,000 is taxable: 2,000."""
    rows = [{"line": "20", "amount": 2000, "source_ref": "reviews/ira.md"}, {"line": "Line 21", "amount": 2500, "source_ref": "reviews/loan.md"}]
    return {**_worksheet(other_income=28000, adjustments=adjustments), "schedule_1_support": {"rows": rows}}


LOAN = {"line_2b_taxable_interest": 28000, "line_10_adjustments": 4500, "records": ({"taxable_interest": 28000}, {"ss_benefits": 20000})}


def test_student_loan_interest_does_not_lower_the_taxable_benefits(checked):
    code, text = checked(2000, _loan(2000), **LOAN)
    assert code == 0, text


def test_a_worksheet_that_takes_off_student_loan_interest_stops(checked):
    # 38,000 - 4,500 = 33,500: only 750 would be taxable.
    code, text = checked(750, _loan(4500), **LOAN)
    assert code == 2 and "line 21" in text and "2,000.00" in text


def _return(taxable, adjustments):
    return {"meta": {"tax_year": 2026, "filing_status": "MFJ"}, **_loan(adjustments),
            "form_1040": {"line_2b_taxable_interest": 28000, "line_6a_social_security": 20000, "line_6b_taxable_ss": taxable, "line_10_adjustments": 4500}}


def test_the_planner_reads_the_worksheet_the_same_way():
    assert scenario.extract_baseline_inputs(_return(2000, 2000))["social_security"]
    with pytest.raises(scenario.ScenarioError, match="line 21"):
        scenario.extract_baseline_inputs(_return(750, 4500))


# --- another method needs a review

@pytest.mark.parametrize("extra", [None, _worksheet(confirmed=False), _worksheet(confirmed="true")])
@pytest.mark.parametrize("taxable", [0, 9000])
def test_another_method_is_said_here_and_reviewed_before_the_package(checked, extra, taxable):
    code, text = checked(taxable, extra)
    assert code == 0 and "no confirmed worksheet" in text and ME.BENEFITS_ITEM in text
    form = {"line_6a_social_security": 20000, "line_6b_taxable_ss": taxable}
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}, "form_1040": form, **(extra or {})}
    assert ME._required_filing_inputs(result, {"filing_status": "MFJ"})[ME.BENEFITS_ITEM] is True
    assert ME.BENEFITS_ITEM not in ME._required_filing_inputs({**result, **_worksheet()}, {"filing_status": "MFJ"})
    assert ME.BENEFITS_ITEM not in ME._required_filing_inputs({**result, "form_1040": {}}, {"filing_status": "MFJ"})


def test_a_computed_outcome_does_not_stand_for_the_review(tmp_path):
    ws = _workspace(tmp_path, {"line_6a_social_security": 20000, "line_6b_taxable_ss": 9000, "line_12_standard_deduction": 30000})
    (ws / "reviews").mkdir()
    (ws / "reviews/lump_sum.md").write_text("Pub. 915 worksheets 2 and 4: 9,000")
    inputs = ["result.json", "taxpayer_profile.json", "tax_law_2026.json", "reviews/lump_sum.md"]

    def issues(outcome, names):
        ME.record(ws, ME.BENEFITS_ITEM, "x", outcome, names)
        captured = {name: (ws / name).read_bytes() for name in (*inputs, ME.FILENAME)}
        return [issue for issue in ME.filing_input_issues(captured) if "line 6b" in issue]
    assert "reviewed" in issues("computed", inputs)[0]
    assert "Attach the reviewed worksheet" in issues("reviewed", inputs[:3])[0]
    assert issues("reviewed", inputs) == []


def test_a_return_that_the_builder_does_not_price_is_checked_too(checked, monkeypatch):
    """Such a return leaves the builder with a pass, so a check after the arithmetic would never see it."""
    def not_priced(*args, **kwargs):
        raise RB.OutOfScope("a form that is worked by hand")
    monkeypatch.setattr(RB, "_build_with_payment_workpaper", not_priced)
    code, text = checked(0, _worksheet())
    assert code == 2 and "17,000.00" in text
    assert "NOT CHECKED" not in text


# --- qualified dividends are a part of the ordinary ones

@pytest.mark.parametrize("qualified, code", [(65000, 0), (65000.6, 0), (65002, 2), (150000, 2)])
def test_line_3a_is_never_more_than_line_3b(checked, qualified, code):
    dividends = {"ordinary_dividends": 65000, "qualified_dividends": qualified}
    found, text = checked(0, records=(dividends,), line_2b_taxable_interest=0, line_6a_social_security=0,
                          line_3a_qualified_dividends=qualified, line_3b_ordinary_dividends=65000)
    assert found == code, text
    assert ("line 3a" in text and "box 1b" in text) == bool(code)


def _dividends(*papers):
    records = [{"doc_id": f"div{number}", "file": f"documents/div{number}.pdf", "form_type": "1099-DIV", "payer": f"Payer {number}", "person": "primary",
                "key_boxes": {"ordinary_dividends": ordinary, "qualified_dividends": qualified}, "skipped": None}
               for number, (ordinary, qualified) in enumerate(papers)]
    form = {"line_3b_ordinary_dividends": sum(paper[0] for paper in papers), "line_3a_qualified_dividends": sum(paper[1] for paper in papers)}
    return " ".join(T.evaluate(T.load_ledger({"records": records}), {"form_1040": form}, [record["file"] for record in records]).missing_result_targets)


def test_a_part_of_box_1a_that_was_taken_off_comes_off_box_1b_too():
    """Dividends on restricted stock are pay on Form W-2. Both boxes were read right, so "read again" would not help."""
    row = {"amount": 1000, "reason": "in_wages", "confirmed_by_person": True}
    record = {"doc_id": "rsu", "file": "documents/rsu.pdf", "form_type": "1099-DIV", "payer": "Payer", "person": "primary", "skipped": None,
              "key_boxes": {"ordinary_dividends": 0, "qualified_dividends": 1000}, "amount_parts": {"ordinary_dividends": [1000, -1000]},
              "taken_off": {"ordinary_dividends": [row]}}
    assert "what box 1b has of it" in T._qualified_above_ordinary(T.load_ledger({"records": [record]}))[0]
    record["key_boxes"]["qualified_dividends"] = 0
    record["amount_parts"]["qualified_dividends"] = [1000, -1000]
    record["taken_off"]["qualified_dividends"] = [row]
    assert T._qualified_above_ordinary(T.load_ledger({"records": [record]})) == []
    # Pay on Form W-2 that stays in box 1a is taxed twice.
    record["key_boxes"]["ordinary_dividends"] = 1000
    del record["amount_parts"]["ordinary_dividends"], record["taken_off"]["ordinary_dividends"]
    assert "taxed twice" in T._qualified_above_ordinary(T.load_ledger({"records": [record]}))[0]


def test_each_paper_is_checked_because_the_sum_can_hide_it():
    assert "box 1b" not in _dividends((5000, 5000), (9000, 0))
    found = _dividends((5000, 6000), (9000, 0))
    assert "div0" in found and "div1" not in found and "box 1b" in found
