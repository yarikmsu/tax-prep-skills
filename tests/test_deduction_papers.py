"""Schedule A's mortgage interest, property tax and gifts against the papers in the folder.

The amounts are those of a joint couple with a $26,000 Form 1098, two $7,000 tax
installments and one $5,000 gift. A digit read wrong (62,000) had no gate at all.
"""

import pytest

from agents.lib import parse_utils
from agents.lib import tie_out as T
from evals.fixture import _document

PAPERS = {"mortgage_interest": 26000.0, "real_estate_taxes": 14000.0, "charitable_gifts": 5000.0}
INPUTS = {"mortgage_interest": 26000.0, "mortgage_points": 0.0, "real_estate_taxes": 14000.0,
          "charitable_cash": 5000.0, "charitable_noncash": 0.0}


def _record(category, amount, **fields):
    return {"doc_id": category.split("_")[0], "file": f"documents/{category}.pdf", "form_type": "Statement", "payer": "Payer",
            "person": "joint", "key_boxes": {category: amount}} | fields


def _report(papers=PAPERS, schedule_a=None, more=(), **inputs):
    ledger = T.load_ledger({"records": [_record(*paper) for paper in papers.items()] + list(more)})
    section = {"use_itemized": True, "inputs": INPUTS | inputs} if schedule_a is None else schedule_a
    result = {"meta": {"tax_year": 2025}, "schedule_a": section}
    return T.evaluate(ledger, result, [record.file for record in ledger])


def _about(lines, name):
    return [line for line in lines if name in line]


def test_the_same_amounts_say_nothing():
    report = _report()
    for name in PAPERS:
        assert not _about(report.missing_result_targets, name) and not _about(report.advisories, name)


@pytest.mark.parametrize("name, inputs", [
    ("mortgage_interest", {"mortgage_interest": 62000.0}), ("mortgage_points", {"mortgage_points": 900.0}),
    ("real_estate_taxes", {"real_estate_taxes": 41000.0})])
def test_a_deduction_above_its_papers_stops(name, inputs):
    """Too large a deduction is too little tax."""
    [line] = _about(_report(**inputs).missing_result_targets, name)
    assert "more than the papers show" in line


@pytest.mark.parametrize("gift", [{"charitable_noncash": 300.0}, {"charitable_cash": 5300.0}])
def test_a_gift_above_its_papers_is_named(gift):
    """A small cash gift can rest on a bank record that nobody put in the folder."""
    report = _report(**gift)
    assert not _about(report.missing_result_targets, "charitable_gifts")
    assert "more than the papers show" in _about(report.advisories, "charitable_gifts")[0]


@pytest.mark.parametrize("name, inputs", [
    ("mortgage_interest", {"mortgage_interest": 20000.0}), ("real_estate_taxes", {"real_estate_taxes": 0.0}),
    ("charitable_gifts", {"charitable_cash": 500.0})])
def test_a_deduction_below_its_papers_is_named(name, inputs):
    report = _report(**inputs)
    assert not _about(report.missing_result_targets, name)
    assert "less than the papers show" in _about(report.advisories, name)[0]


def test_a_share_of_refinance_points_is_recorded_from_the_closing_statement(tmp_path):
    """No paper prints the yearly share, so it is only named as worked out."""
    points = _record("mortgage_points", 200.0, doc_id="closing", file="documents/closing.pdf")
    report = _report(more=[points], mortgage_points=200.0)
    assert not _about(report.missing_result_targets + report.advisories, "mortgage_points")
    (tmp_path / "documents").mkdir()
    _document(tmp_path / "documents/closing.pdf", "Closing statement", [("Points", "6,000.00")])
    stops, notes = T.unprinted_amounts(T.load_ledger({"records": [points]}), parse_utils.SourceText(tmp_path))
    assert not stops and "worked out" in notes[0]


@pytest.mark.parametrize("papers", [PAPERS, {}])
@pytest.mark.parametrize("section", [
    {"use_itemized": True, "inputs": None}, {"use_itemized": True, "inputs": {}}, {"use_itemized": True},
    {"use_itemized": True, "inputs": {"charitable_cash": 5000.0}}])
@pytest.mark.parametrize("lines", [{"mortgage_deductible": 62000.0}, {}])
def test_a_schedule_a_in_use_needs_its_inputs(papers, section, lines):
    """The template ships `inputs` as null, so leaving it there passed 62,000 of interest."""
    report = _report(papers, section | lines)
    assert "whole output of compute_schedule_a" in _about(report.missing_result_targets, "schedule_a.inputs")[0]


LINES = {"medical_deductible": 0.0, "salt_before_cap": 23000.0, "salt_deductible": 23000.0, "mortgage_deductible": 26000.0,
         "investment_interest": 100.0, "charitable_deductible": 5000.0, "obbba_70111_reduction": 100.0, "itemized_total": 54000.0}


@pytest.mark.parametrize("line, value", [
    ("mortgage_deductible", 62000.0), ("salt_before_cap", 26000.0), ("salt_deductible", 26000.0),
    ("charitable_deductible", 5600.0), ("itemized_total", 90000.0), ("itemized_total", 54100.0)])
def test_a_line_above_its_own_parts_stops(line, value):
    """After a stop, only some figures were corrected and the return kept a wrong one. Income and sales tax never add up."""
    inputs = INPUTS | {"state_local_income_taxes": 9000.0, "state_local_sales_taxes": 3000.0}
    section = {"use_itemized": True, "inputs": inputs} | LINES
    assert not _about(_report(schedule_a=section).missing_result_targets, "schedule_a")
    report = _report(schedule_a=section | {line: value})
    assert "work Schedule A again" in _about(report.missing_result_targets, f"schedule_a.{line} ")[0]


def test_a_gift_carried_from_last_year_is_not_above_its_inputs():
    inputs = INPUTS | {"charitable_prior_ledger": {"rows": []}}
    report = _report(schedule_a={"use_itemized": True, "inputs": inputs, "charitable_deductible": 9000.0})
    assert not _about(report.missing_result_targets, "charitable_deductible")


def test_two_papers_of_one_lender_need_their_own_identity():
    """The same Form 1098 downloaded twice doubled the interest, and Schedule A agreed with the sum."""
    copy = _record("mortgage_interest", 26000.0, doc_id="copy", file="documents/copy.pdf", form_type="Form 1098 (corrected)")
    assert any("share a payer" in issue for issue in _report(more=[copy], mortgage_interest=52000.0).source_issues)
    alone = _record("mortgage_interest", 26400.0, doc_id="alone", file="documents/alone.pdf", person="primary")
    assert _report(more=[alone], mortgage_interest=52400.0).source_issues, "one paper names both borrowers"
    spouses = [_record("mortgage_interest", 13000.0, doc_id=person, file=f"documents/{person}.pdf", person=person)
               for person in ("primary", "spouse")]
    assert not _report({}, more=spouses).source_issues, "each borrower has a loan"
    named = [_record("mortgage_interest", 26000.0, doc_id=name, file=f"documents/{name}.pdf",
                     source_form={"tax_year": 2025, "series_id": name}) for name in ("first", "second")]
    assert not _report({}, more=named, mortgage_interest=52000.0).source_issues


@pytest.mark.parametrize("category, payer, named", [
    ("real_estate_taxes", "Redwood Home Loans", True), ("charitable_gifts", "Payer", True), ("real_estate_taxes", "County", False)])
def test_two_papers_with_one_amount_are_named(category, payer, named):
    """A tax bill and box 10 of a Form 1098 can show one payment. Two equal installments are real too."""
    amount = PAPERS[category] if named else 900.0
    again = _record(category, amount, doc_id="again", file="documents/again.pdf", payer=payer)
    said = [line for line in _report(more=[again]).advisories if "show the same amount" in line]
    assert bool(said) is named


def test_a_deduction_with_no_paper_stops_and_a_gift_is_named():
    report = _report(papers={})
    assert _about(report.missing_result_targets, "mortgage_interest") and _about(report.missing_result_targets, "real_estate_taxes")
    assert "more than the papers show (0.00)" in _about(report.advisories, "charitable_gifts")[0]


def test_unused_lines_need_no_paper():
    empty = dict.fromkeys(INPUTS, 0.0)
    report = _report({}, {"use_itemized": False, "inputs": empty})
    assert not [line for line in report.missing_result_targets + report.advisories if "Schedule A" in line]


@pytest.mark.parametrize("section", [{}, {"use_itemized": False, "inputs": None, "mortgage_deductible": 0}, None])
def test_papers_that_no_schedule_a_used_are_named(section):
    """The larger deduction was never looked for."""
    result = {"meta": {"tax_year": 2025}} | ({} if section is None else {"schedule_a": section})
    ledger = T.load_ledger({"records": [_record("mortgage_interest", 26000.0)]})
    report = T.evaluate(ledger, result, ["documents/mortgage_interest.pdf"])
    assert "Schedule A was not worked" in _about(report.advisories, "mortgage_interest")[0]


def test_rounding_to_the_dollar_is_not_a_difference():
    report = _report(papers=PAPERS | {"mortgage_interest": 25999.6})
    assert not _about((report.missing_result_targets + report.advisories), "mortgage_interest")


@pytest.mark.parametrize("value", ["26000", True, float("nan"), -5.0])
def test_an_input_that_is_not_an_amount_stops(value):
    assert "is not an amount" in _about(_report(mortgage_interest=value).missing_result_targets, "mortgage_interest")[0]


def test_a_misread_paper_stops_and_two_installments_do_not(tmp_path):
    (tmp_path / "documents").mkdir()
    _document(tmp_path / "documents/mortgage_interest.pdf", "Form 1098", [("1 Mortgage interest received", "26,000.00")])
    _document(tmp_path / "documents/real_estate_taxes.pdf", "Secured property tax", [
        ("First installment", "7,000.00"), ("Second installment", "7,000.00")])
    tax = _record("real_estate_taxes", 14000.0, amount_parts={"real_estate_taxes": [7000.0, 7000.0]})
    for interest, stops in ((26000.0, 0), (62000.0, 1)):
        ledger = T.load_ledger({"records": [_record("mortgage_interest", interest), tax]})
        said, _ = T.unprinted_amounts(ledger, parse_utils.SourceText(tmp_path))
        assert len(said) == stops and all("does not print the recorded mortgage_interest" in line for line in said)
