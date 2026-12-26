"""A second reader works the return out again from the same documents, and sees none of the first one's figures.

The check of each printed amount cannot see a number from the wrong box, or an amount left out: both are honest
prints. An agent that starts from the documents alone gives another line there.
"""

import json
import os
import stat

import pytest

from agents.lib import parse_records, review_findings
from evals.fixture import _document

LINES = {"line_1a_wages": 138000, "line_2b_taxable_interest": 1250.4, "line_11_agi": 139250.4, "line_12_standard_deduction": 15750,
         "line_15_taxable_income": 123500.4, "line_16_tax": 22534, "line_24_total_tax": 22534, "line_25d_total_withholding": 24000,
         "line_33_total_payments": 24000}
CALIFORNIA = {"line_17": 139250, "line_18": 5706, "line_19": 133544, "line_64": 8890, "line_78": 9800}
AGREES = {"wages": 138000, "interest": 1250, "agi": 139250, "deduction": 15750, "taxable_income": 123500, "tax": 22534,
          "total_tax": 22534, "withholding": 24000, "payments": 24000, "ca_agi": 139250, "ca_deduction": 5706,
          "ca_taxable_income": 133544, "ca_total_tax": 8890, "ca_payments": 9800}


@pytest.fixture
def workspace(tmp_path):
    (tmp_path / "documents").mkdir()
    _document(tmp_path / "documents/w2.pdf", "Form W-2", [("Employee SSN", "XXX-XX-4321"), ("1 Wages", "138,000.00")])
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps({
        "_comment": "a template note", "filing_status": "Single", "primary": {"first_name": "Alex", "ssn_last4": "4321"},
        "address": {"street": "1 Sample Way", "state": "CA"}, "flags": {"has_hsa": False, "unasked": None}}))
    (tmp_path / "tax_law_2025.json").write_text(json.dumps({
        "tax_year": 2025, "_sources": {"a": "https://example.gov"}, "federal": {"standard_deduction": 15750, "empty": None}}))
    (tmp_path / "answers.md").write_text(
        "# Answers\n\n## Deductions\n- Standard.\n\n## Verification Results\n- The software says 22,534.\n\n## Moves\n- None.\n")
    _return(tmp_path)
    return tmp_path


def _return(workspace, form_1040=LINES, california=CALIFORNIA):
    result = {"meta": {"tax_year": 2025}, "form_1040": form_1040}
    if california is not None:
        result["california_540"] = california
    (workspace / "result.json").write_text(json.dumps(result))


def _run(workspace, *args):
    return review_findings._main(["--workspace", str(workspace), *args])


def _papers(workspace, capsys):
    assert _run(workspace, "papers") == 0
    capsys.readouterr()
    return (workspace / "reviews/2025-second-reader-papers.md").read_text(encoding="utf-8")


def _compare(workspace, capsys, lines, notes=(), reply="Here it is.\n\n```json\n{}\n```\n"):
    block = json.dumps({"lines": lines, "notes": list(notes)})
    (workspace / "reviews").mkdir(exist_ok=True)
    (workspace / "reviews/2025-second-reader.md").write_text(reply.replace("{}", block), encoding="utf-8")
    code = _run(workspace, "compare")
    said = capsys.readouterr()
    return code, said.out + said.err


# What the second reader gets ----------------------------------------------


def test_the_papers_hold_the_documents_and_none_of_the_results(workspace, capsys):
    text = _papers(workspace, capsys)
    assert "138,000.00" in text and "Single" in text and "15750" in text and "Standard." in text and "- None." in text
    for figure in ("22534", "22,534", "139250", "123500", "8890"):
        assert figure not in text, "a figure of the first return would lead the second one"
    for private in ("4321\"", "Sample Way", "template note", "example.gov", "unasked"):
        assert private not in text
    if os.name == "posix":
        assert stat.S_IMODE((workspace / "reviews/2025-second-reader-papers.md").stat().st_mode) == 0o600


def test_each_document_stands_between_marks_it_cannot_know(workspace, capsys):
    first, second = _papers(workspace, capsys), _papers(workspace, capsys)
    mark = next(line for line in first.splitlines() if line.startswith("=== BEGIN DOCUMENT"))
    assert "w2.pdf" in mark and mark not in second
    assert mark.replace("BEGIN", "END") in first


def test_an_exact_copy_is_given_once(workspace, capsys):
    (workspace / "documents/w2 copy.pdf").write_bytes((workspace / "documents/w2.pdf").read_bytes())
    assert _papers(workspace, capsys).count("138,000.00") == 1


def test_a_photo_brings_what_the_person_read_from_it(workspace, capsys):
    from reportlab.pdfgen import canvas
    page = canvas.Canvas(str(workspace / "documents/photo.pdf"))
    page.rect(50, 50, 400, 600, fill=1)
    page.save()
    parse_records.write_record(workspace, {
        "doc_id": "photo", "file": "documents/photo.pdf", "form_type": "1099-INT", "payer": "Bank", "person": "primary",
        "key_boxes": {"taxable_interest": 1250.4}, "read_by_person": ["taxable_interest"]})
    text = _papers(workspace, capsys)
    assert "no readable text" in text and "taxable_interest: 1,250.40" in text


def test_a_table_is_given_as_rows(workspace, capsys):
    (workspace / "documents/book.csv").write_text("Category,Paid\nbooks,100\n", encoding="utf-8")
    assert "books,100" in _papers(workspace, capsys)


def test_a_long_document_is_cut_and_named(workspace, capsys, monkeypatch):
    monkeypatch.setattr(review_findings, "_DOCUMENT_CHARACTERS", 40)
    assert _run(workspace, "papers") == 0
    assert "w2.pdf" in capsys.readouterr().out
    assert "[cut here" in (workspace / "reviews/2025-second-reader-papers.md").read_text(encoding="utf-8")


def test_california_is_asked_only_on_the_resident_form(workspace, capsys):
    assert "ca_total_tax" in _papers(workspace, capsys)
    _return(workspace, california=None)
    assert "ca_total_tax" not in _papers(workspace, capsys)
    _return(workspace, california={"ca_agi": 0})  # the template's empty section
    assert "ca_total_tax" not in _papers(workspace, capsys)


# What the person sees -----------------------------------------------------


def test_a_return_that_both_agree_on(workspace, capsys):
    code, said = _compare(workspace, capsys, AGREES)
    assert code == 0 and "agrees on all 14 lines" in said and "138,000" not in said


def test_only_the_lines_that_differ_and_the_first_one_first(workspace, capsys):
    """Box 5 read as box 1: every other gate passes, because the W-2 prints that number too."""
    code, said = _compare(workspace, capsys, AGREES | {"total_tax": 17734, "wages": 118000, "agi": 119250})
    assert code == 0
    shown = [line for line in said.splitlines() if line.startswith("  - ")]
    assert ["wages" in shown[0], "adjusted gross income" in shown[1], "total tax" in shown[2]] == [True] * 3 and len(shown) == 3
    assert "138,000.00 on this return, 118,000.00 from the second reader" in shown[0]
    assert "refund of 1,466.00 on this return, refund of 6,266.00 from the second reader" in said


def test_an_amount_owed_is_called_that(workspace, capsys):
    _, said = _compare(workspace, capsys, AGREES | {"payments": 20000})
    assert "refund of 1,466.00 on this return, 2,534.00 owed from the second reader" in said


@pytest.mark.parametrize("seen, differs", [(138004.99, False), (138005.01, True), (137994.99, True)])
def test_rounding_is_no_difference(workspace, capsys, seen, differs):
    _, said = _compare(workspace, capsys, AGREES | {"wages": seen})
    assert ("  - wages" in said) is differs


def test_a_line_the_second_reader_left_out_is_named(workspace, capsys):
    lines = {name: value for name, value in AGREES.items() if name not in ("deduction", "interest")}
    _, said = _compare(workspace, capsys, lines | {"agi": None})
    assert "dividends" not in said, "both have none, so there is nothing to say"
    assert "did not work out" in said and "agrees on all 11 lines that it worked out" in said
    for name in ("taxable interest", "deduction", "adjusted gross income"):
        assert name in said


def test_a_line_that_is_empty_here_counts_as_zero(workspace, capsys):
    _, said = _compare(workspace, capsys, AGREES | {"dividends": 0})
    assert "  - " not in said
    _, said = _compare(workspace, capsys, AGREES | {"dividends": 900})
    assert "0.00 on this return, 900.00 from the second reader" in said


def test_its_notes_are_shown_as_its_words_and_masked(workspace, capsys):
    ssn = "-".join(("123", "45", "6789"))
    _, said = _compare(workspace, capsys, AGREES, [f"The W-2 of {ssn}\n\x1b[31m has no box 17.", 5, "x" * 900])
    assert ssn not in said and "\x1b" not in said and "has no box 17" in said and "x" * 400 not in said


@pytest.mark.parametrize("reply", ["No figures.", "```json\n[1]\n```", "```json\n{\"lines\": {\"wages\": NaN}}\n```",
                                   "```json\n{\"lines\": {\"wages\": \"138,000\"}}\n```", "```json\n{\"lines\": {}}\n```"])
def test_a_reply_with_no_usable_figures_is_no_agreement(workspace, capsys, reply):
    code, said = _compare(workspace, capsys, {}, reply=reply)
    assert code == 1 and "agrees" not in said and "second reader" in said


def test_the_last_block_counts(workspace, capsys):
    early = "```json\n" + json.dumps({"lines": {"wages": 1}, "notes": []}) + "\n```\nI checked again:\n"
    code, said = _compare(workspace, capsys, AGREES, reply=early + "```json\n{}\n```\n")
    assert code == 0 and "agrees on all" in said


def test_no_reply_yet_says_what_to_do(workspace, capsys):
    assert _run(workspace, "compare") == 1
    assert "papers" in capsys.readouterr().err
