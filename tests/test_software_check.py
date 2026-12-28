"""/tax-verify's short check: a fresh agent gets the documents and the software's return, and needs no computed return."""

import datetime
import json
import re
import shutil
import stat

import openpyxl
import pytest
from reportlab.pdfgen import canvas

from agents.lib import capabilities, parse_utils, review_findings
from agents.lib.tax_calendar import accounts_abroad_note, late_check_note
from evals import ca_filing_2025 as filing
from evals import software_returns
from evals.fixture import _document
from evals.households import CASES, _pages
from tests.test_printed_amounts import _scan

RETURN = "return.pdf"
TOTALS = {key: {"software": amount, "right": amount} for key, amount in (
    ("agi", 142500), ("total_tax", 13933), ("federal_payments", 16000), ("state_tax", 4949), ("state_payments", 5800))}
CLEAN = "found no wrong line"
WORDS: dict = {"causes": [], "no_paper": [], "unread": [], "questions": []}


def _total(key, software, right):
    return TOTALS | {key: {"software": software, "right": right}}


@pytest.fixture
def workspace(tmp_path):
    CASES["joint_employees"].build(tmp_path)
    software_returns.write_software_return(tmp_path / RETURN, "joint_employees")
    assert not (tmp_path / "result.json").exists()
    return tmp_path


def _run(workspace, capsys, command, name=RETURN):
    code = review_findings._main(["--workspace", str(workspace), command, "--software", name])
    said = capsys.readouterr()
    return code, said.out + said.err


def _two_files(workspace):
    """Tax software saves the federal and the state return as two PDFs."""
    _document(workspace / RETURN, "Form 1040", [("11a Adjusted gross income", "142,500."), ("24 Total tax", "13,933."), ("33 Total payments", "16,000.")])
    _document(workspace / "state.pdf", "Form 540", [("64 Total tax", "4,949."), ("78 Total payments", "5,800.")])


def _check(workspace, capsys, wrong=(), totals=TOTALS, reply=None, **more):
    block = {"papers": review_findings.papers_mark(workspace, 2025, RETURN), "totals": totals, "wrong_lines": list(wrong)} | WORDS | more
    (workspace / "reviews").mkdir(exist_ok=True)
    (workspace / "reviews/2025-software-check.md").write_text(reply or f"Checked.\n\n```json\n{json.dumps(block)}\n```\n", encoding="utf-8")
    return _run(workspace, capsys, "compare")


def _row(line, software, right, form="1040"):
    return {"form": form, "line": line, "software": software, "right": right}


# What the agent gets --------------------------------------------------------


def test_the_federal_and_the_state_return_can_be_two_files(workspace, capsys):
    _two_files(workspace)
    assert "NOT CHECKED: California total tax" in _check(workspace, capsys)[1]
    both = ["--workspace", str(workspace), "{}", "--software", RETURN, "state.pdf"]
    assert review_findings._main([part.format("papers") for part in both]) == 0
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    software = text.split("The software return ===")[1]
    assert all(amount in software for amount in ("13,933.", "4,949.", f"File 1: {RETURN}", "File 2: state.pdf"))
    mark = review_findings.papers_mark(workspace, 2025, RETURN, "state.pdf")
    block = {"papers": mark, "totals": TOTALS, "wrong_lines": []} | WORDS
    (workspace / "reviews/2025-software-check.md").write_text(f"```json\n{json.dumps(block)}\n```\n", encoding="utf-8")
    capsys.readouterr()
    for files in (both, [*both[:4], *reversed(both[4:])]):
        assert review_findings._main([part.format("compare") for part in files]) == 0 and CLEAN in capsys.readouterr().out
    _document(workspace / "state.pdf", "Form 540", [("64 Total tax", "4,950."), ("78 Total payments", "5,800.")])
    assert review_findings._main([part.format("compare") for part in both]) == 1  # the reply is about another state return


@pytest.mark.parametrize("second", ["documents/state.pdf", "gone.pdf", "answers.md"])
def test_each_file_of_the_software_return_is_checked(workspace, capsys, second):
    _two_files(workspace)
    (workspace / "documents/state.pdf").write_bytes((workspace / "state.pdf").read_bytes())
    assert review_findings._main(["--workspace", str(workspace), "papers", "--software", RETURN, second]) == 1


def test_the_papers_need_no_computed_return(workspace, capsys):
    code, said = _run(workspace, capsys, "papers")
    path = workspace / "reviews/2025-software-check-papers.md"
    text, mark = path.read_text(encoding="utf-8"), review_findings.papers_mark(workspace, 2025, RETURN)
    assert code == 0 and path.name in said and "reviews/2025-software-check.md" in said
    assert "Harbor" in text and "=== answers.md ===" in text and "=== tax_law_2025.json ===" in text
    software = text.split(f"=== BEGIN {mark} The software return ===")[1].split(f"=== END {mark} The software return ===")[0]
    assert "24 Total tax 13,933." in software and "64 Total tax 4,949." in software
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_number_of_a_person_on_the_software_return_is_masked(workspace, capsys):
    number = "-".join(("123", "45", "4321"))
    _document(workspace / RETURN, "Form 1040", [("Your social security number", number), ("24 Total tax", "13,933.")])
    assert _run(workspace, capsys, "papers")[0] == 0
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert number not in text and "XXX-XX-4321" in text


def test_a_figure_that_the_law_file_lacks_must_not_come_from_memory(workspace, capsys):
    _run(workspace, capsys, "papers")
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "do not use one that you remember" in text
    assert "One that answers.md\n  says was read on an official page for 2025 counts too" in text


def test_the_papers_hold_the_amounts_that_the_law_fixes(workspace, capsys):
    """Two January readers had to ask where the state tax cap begins to fall: the figure is in the engine, and no paper had it."""
    _run(workspace, capsys, "papers")
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "Federal amounts that the law fixes for 2025" in text and "of the modified AGI over 500,000" in text
    profile = json.loads((workspace / "taxpayer_profile.json").read_text(encoding="utf-8")) | {"filing_status": "-".join(("123", "45", "4321"))}
    (workspace / "taxpayer_profile.json").write_text(json.dumps(profile), encoding="utf-8")
    code, said = _run(workspace, capsys, "papers")
    assert code == 1 and "filing_status must be Single, MFJ" in said and "4321" not in said


@pytest.mark.parametrize("today, late", [((2026, 4, 15), False), ((2026, 4, 16), True), ((2026, 12, 28), True)])
def test_a_check_after_the_filing_date_says_so(workspace, capsys, monkeypatch, today, late):
    """The final package says it too, but a person who only wants the check never makes one."""
    monkeypatch.setattr(review_findings.datetime, "date", type("Day", (datetime.date,), {"today": classmethod(lambda cls: cls(*today))}))
    code, said = _run(workspace, capsys, "papers")
    assert code == 0 and ("The 2025 return was due April 15, 2026, or October 15, 2026 with an extension" in said) == ("pay a balance now" in said) == late
    assert ("amended return" in said) == ("usually by April 17, 2029" in said) == late


def test_a_check_years_later_does_not_promise_a_refund():
    assert "usually ended on April 15, 2026" in late_check_note(2022, datetime.date(2026, 12, 28))


def test_a_return_without_its_schedules_says_what_the_check_cannot_see(workspace, capsys):
    """The first lines are those of the official forms, as the PDF of Form 1040, Schedule D and Schedule 8812 gives them."""
    missing = "The software return holds no federal schedule"
    assert missing in _run(workspace, capsys, "papers")[1]
    for title in ("SCHEDULE D Capital Gains and Losses", "SCHEDULE 8812 Credits for Qualifying Children", "SCHEDULE 1-A"):
        assert review_findings._SCHEDULE_TITLE.search(f"[page 3]\n{title}\nOMB No. 1545-0074\n(Form 1040) 2025"), title
    for line in ("7a Capital gain or (loss). Attach Schedule D if required", "8 Additional income from Schedule 1, line 10", "TAXABLE YEAR SCHEDULE",
                 "SCHEDULE P (540)\nAlternative Minimum Tax", "SCHEDULE K-1\n(Form 1065)"):
        assert not review_findings._SCHEDULE_TITLE.search(line), line


@pytest.mark.parametrize("name", ["documents/return.pdf", "missing.pdf", "answers.md", "../return.pdf"])
def test_only_a_pdf_beside_the_documents_is_a_software_return(workspace, capsys, name):
    (workspace / "documents/return.pdf").write_bytes((workspace / RETURN).read_bytes())
    code, said = _run(workspace, capsys, "papers", name)
    assert code == 1 and "next to documents/" in said
    assert not (workspace / "reviews/2025-software-check-papers.md").exists()


def test_a_software_return_that_is_a_picture_stops_the_check(workspace, capsys):
    _scan(workspace / RETURN)
    code, said = _run(workspace, capsys, "papers")
    assert code == 1 and "no reader can read" in said


def _with_field(path, value):
    from reportlab.pdfgen import canvas
    page = canvas.Canvas(str(path))
    for number, line in enumerate(("Form 1040 U.S. Individual Income Tax Return for the year", "11a Adjusted gross income", "24 Total tax")):
        page.drawString(40, 700 - 40 * number, line)
    page.acroForm.textfield(name="total", value=value, x=300, y=610)
    page.save()


@pytest.mark.parametrize("value, stops", [("13,933", True), ("24", False), ("Rivera", False), ("", False), ("-".join(("123", "45", "6789")), False),
                                          ("04/15/2026", False), ("415 555 0100", False)])
def test_amounts_in_form_fields_stop_the_check(workspace, capsys, value, stops):
    _with_field(workspace / RETURN, value)
    code, said = _run(workspace, capsys, "papers")
    assert code == int(stops) and ("choose Print" in said) is stops


def test_an_amount_on_the_parent_of_a_field_is_found():
    from agents.lib.parse_utils import _field_text
    assert _field_text({"T": b"kid", "Parent": {"Parent": {"V": b"13,933"}}}) == "13,933"
    assert _field_text({"T": b"kid", "Parent": None}) == _field_text(None) == ""


def test_a_document_with_its_amounts_in_form_fields_is_not_checked(workspace, capsys):
    _with_field(workspace / "documents/k1.pdf", "77,123")
    _run(workspace, capsys, "papers")
    assert "in form fields that you cannot see" in (workspace / "reviews/2025-software-check-papers.md").read_text()
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED: k1.pdf: its amounts are in form fields" in said and CLEAN not in said


def test_bank_numbers_do_not_go_to_the_agent():
    digits = "01234" + "5678"
    given = "35a Refund 13,933. 13933\n{}\n35b Routing number\n35b Routing number {} c Type: Checking\n35d Account number {}\n36 2,067."
    assert review_findings._without_bank_numbers(given.format(" ".join(digits), digits, " ".join(digits))) == (
        "35a Refund 13,933. 13933\nX\n35b Routing number\n35b Routing number X c Type: Checking\n35d Account number X\n36 2,067.")


@pytest.mark.parametrize("label", ["Routing number", "Routing transit number", "Routing #", "RTN:", "Account no.", "Acct. #", "Acct No", "Account:"])
@pytest.mark.parametrize("between", ["", " ", "-", "\xa0"])
def test_a_bank_number_is_hidden_under_each_label(label, between):
    given = f"{label} {between.join('01234' + '5678')}\n24 Total tax 13,933. 13933"
    assert review_findings._without_bank_numbers(given) == f"{label} X\n24 Total tax 13,933. 13933"


@pytest.mark.parametrize("given, left", [
    ("35d Account number\n36 123456", "35d Account number\n36 123456"),
    ("Account number 12345678 Maximum value 150000", "Account number X Maximum value 150000"),
    ("Routing number Account number\n{} 1234567", "Routing number Account number\nX X"),
    ("{} Routing number", "X Routing number"),
    ("Account number for 13933 is {}", "Account number for X is X"),
    ("Account number\n4455 6677 8899", "Account number\nX"),
    ("116 Direct deposit amount 13933", "116 Direct deposit amount 13933")])
def test_an_amount_beside_a_bank_number_stays(given, left):
    assert review_findings._without_bank_numbers(given.format("01234" + "5678")) == left


@pytest.mark.parametrize("number", ["ZK" + "5421" + "R" + "7385", "zk-" + "5421" + "-" + "7385", "AB" + "123", " ".join("ZK" + "5421" + "R" + "7385"),
                                    "ZK54" + " 2173 8501", "2173" + " ZK54 8501", "ZK54" + " 21 73 85 01"])
def test_an_account_number_with_letters_is_hidden(number):
    """The instructions of line 35d: "The number can be up to 17 characters (both numbers and letters)"."""
    given = "35a Refund 2,067.\n35b Routing number {0} c Type: Checking 35d Account number {1}\n36 Applied to 2026 512."
    said = review_findings._without_bank_numbers(given.format("01234" + "5678", number))
    assert said == given.format("X", "X")
    if len(number) > 5 and " 21 " not in number:  # drawn on the line above its label, or in front of it
        assert review_findings._without_bank_numbers(f"{number} 35d Account number") == "X 35d Account number"
        plain = "01234" + "5678"
        assert review_findings._without_bank_numbers(f"35b Routing number\n{number} 35d Account number {plain}") == "35b Routing number\nX 35d Account number X"
        assert review_findings._without_bank_numbers(f"{number}\n35d Account number\n36 Form 1040-ES 512.") == "X\n35d Account number\n36 Form 1040-ES 512."


@pytest.mark.parametrize("behind", ["36 512", "37 1250", "2067"])
def test_an_amount_behind_a_number_with_letters_stays(behind):
    given = "35d Account number ZK" + "5421R7385 "
    assert review_findings._without_bank_numbers(given + behind) == "35d Account number X " + behind


def test_the_papers_hold_no_bank_number(workspace, capsys):
    _document(workspace / RETURN, "Form 1040", [("24 Total tax", "13,933."), ("35d Account number", "98765" + "43210")])
    assert _run(workspace, capsys, "papers")[0] == 0
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "35d Account number X" in text and "98765" not in text


ACCOUNT = "5642" + "8173" + "2056"  # an invented number, in parts so that no scan takes it for a real one


@pytest.mark.parametrize("given, left", [
    ("Account number {}\nInterest 123.45", "Account number X\nInterest 123.45"),
    ("Statement of account 5642 8173 20 for 2025", "Statement of account X for 2025"),
    ("Account number 56428173 85000", "Account number X 85000"), ("Account number\n5642 8173 2056\n1200", "Account number\nX\n1200"),
    ("Account number (see instructions) 56428-17 is open", "Account number (see instructions) X is open"),
    ("Account No. Z12-345678 Phone", "Account No. X Phone"), ("Account: 56a-78901, wages 85000", "Account: X, wages 85000"),
    ("Account number 1 2 3 4 b5 6 7", "Account number X"), ("Account number ZK54 2173 8501 pays 85,000", "Account number X pays 85,000"),
    ("Account No. 2722 9838 F325\nBox 1 512.", "Account No. X\nBox 1 512."),
    ("Account number  Ref AB12-34567\n56428173 Bay Bank 512.00", "Account number  Ref X\nX Bay Bank 512.00"),
    ("Account number\nZ12-345678 Bay Bank", "Account number\nX Bay Bank"), ("Account number (see instructions)\nZK5421R7385", "Account number (see instructions)\nX"),
    ("Account number\nBought 15-Jan-2025 Sold 20MAR2025 1,200.00", "Account number\nBought 15-Jan-2025 Sold 20MAR2025 1,200.00"),
    ("Account: savings, interest EUR12345.67", "Account: savings, interest EUR12345.67"), ("Account number ZK54 21 73 85 01", "Account number X"),
    ("Account number\n15-Jan-20256789 EUR12345678 Bay", "Account number\nX X Bay"), ("Account number ZK54 2173 8501 1111 2222 3333", "Account number X"),
    ("Account number ZK54 2173 850\n", "Account number X\n"), ("Account number AB123 850 interest", "Account number AB123 850 interest"),
    ("Account number\n1099-INT 2025 box 1 900.00", "Account number\n1099-INT 2025 box 1 900.00"),
    ("Account number 56428173, 78129945 routing number", "Account number X, X routing number"), ("Account number 12-3456789", "Account number X"),
    ("Account number\nPayer\n56428173 Bank", "Account number\nPayer\nX Bank"), ("Acct. 56428173", "Acct. X"), ("Account ending 56428173", "Account ending X"),
    ("BE68 5390 0754 7034 8500 EUR interest", "X 8500 EUR interest"), ("AT61 1904 3002 3457 3201 8500 EUR", "X 8500 EUR"),
    ("Account number 564 281 7320 and 1200", "Account number X and 1200"), ("Account number 5642 8173 interest", "Account number X interest"),
    ("Account number 5642 817 32", "Account number X"), ("Account number 5642 8173 2", "Account number X"),
    ("Account number 5642 8173 2056 1", "Account number X"),
    ("56428173 is your account number", "X is your account number"),
    ("Kontonummer 56428173 Zinsen 1200", "Kontonummer X Zinsen 1200"),
    ("Paid from {} on March 3", "Paid from X on March 3"),
    ("2025-03-01,{0},2025-03-02,-{0}-01,{0}.00", "2025-03-01,X,2025-03-02,-X-01,X.00"),
    ("IBAN DE89 3704 0044 0532 0130 00, interest 85000", "IBAN X, interest 85000"),
    ("Account number Payer Interest\n56428173 First Bank 1,200.00\n56428174 Bay Bank 300.00\n2025 total 1500000",
     "Account number Payer Interest\nX First Bank 1,200.00\nX Bay Bank 300.00\n2025 total X")])
def test_an_account_number_of_a_paper_is_hidden(given, left):
    assert review_findings._without_account_numbers(given.format(ACCOUNT)) == left


@pytest.mark.parametrize("kept", [
    "Traditional IRA account: 52000 on December 31", "Account number 4521 interest 85000", "Account no. on file, mortgage interest 12500",
    "Account number (see instructions)\n1200 340 5600", "Traditional IRA account: 1250000 on December 31",
    "Account number 4521 12/31/2025", "Account number 4521 1,200 interest", "Employer 12-3456789 has your account number", "Account number ending in 4521 wages 85000", "Account number: XXXX-4521 proceeds 85000",
    "Account number\nsold 2025-03-01 or 03-01-2025 for 85000", "Account number\nPayer 94-1234567", "Account number: $85000",
    "Second account? no, 52000 of interest", "Interest 1234567890.12", "DE89 3704 0044 0532 0130 01 is no account",
    "Account number " + "x" * 5000 + " 85000."])  # a hostile line must not keep the check busy
def test_what_a_check_needs_stays_beside_the_word_account(kept):
    assert review_findings._without_account_numbers(kept) == kept


@pytest.mark.parametrize("rows, left", [
    ([["Account number", ACCOUNT], ["Interest", "85000"]], "Account number,X\nInterest,85000\n"),
    ([["Account number", None, float(ACCOUNT)], ["Account #", 56428173.0], ["Interest", 85000]], "Account number,,X\nAccount #,X\nInterest,85000\n"),
    ([["Date", "Account #", "Proceeds"], ["2025-03-01", "56428", "85000"], ["2025-03-02", 56429, 85001]],
     "Date,Account #,Proceeds\n2025-03-01,X,85000\n2025-03-02,X,85001\n"),
    ([["Account", "Balance"], ["56428173", "85000"], [None, None], ["85000", "1"]], "Account,Balance\nX,85000\n,\n85000,1\n"),
    ([["Account", 52000]], "Account,52000\n"), ([["Paid from", ACCOUNT, "500.00"]], "Paid from,X,500.00\n"),
    ([["Account number", "2025 Interest"], ["56428173", "85000"], ["Savings accounts", ""], [78129945.0, "60000"]],
     "Account number,2025 Interest\nX,85000\nSavings accounts,\nX,60000\n"),
    ([["Account number", "Interest"], ["N/A", "85.00"], ["564281", "90.00"]], "Account number,Interest\nN/A,85.00\nX,90.00\n"),
    ([["Account number", "Kind"], ["Z12-345678", "IRA"], ["564281", "Savings"]], "Account number,Kind\nZX,IRA\nX,Savings\n"),
    ([["Account number", 2025], ["56428173", 85000]], "Account number,2025\nX,85000\n"), ([["Kontonummer", "Zinsen"], ["56428173", 1200]], "Kontonummer,Zinsen\nX,1200\n"),
    ([["Account", "Type"], ["56428173", "A"], ["Proceeds 2025", "Cost 2025"], [85000, 60000]], "Account,Type\nX,A\nProceeds 2025,Cost 2025\n85000,60000\n"),
    ([["IRA", "Account", 1250000]], "IRA,Account,1250000\n"),
    ([["Transfer to account 56428173", 500.0]], "Transfer to account X,500.0\n"),
    ([["Account number", "XXXX-4521"], ["Proceeds", "Cost"], ["85000", "60000"]], "Account number,XXXX-4521\nProceeds,Cost\n85000,60000\n"),
    ([["Account number", "Payer"], ["56428173", "Bay Bank"], ["Proceeds", "Cost"], ["85000", "60000"]],
     "Account number,Payer\nX,Bay Bank\nProceeds,Cost\n85000,60000\n"), ([["Account value", "Cost"], ["8500000", "7"]], "Account value,Cost\n8500000,7\n")])
def test_an_account_number_in_a_table_is_hidden(rows, left):
    assert review_findings._table(rows) == left


@pytest.mark.parametrize("place", ["bank.pdf", "bank.csv", "bank.xlsx", "answers.md", "taxpayer_profile.json"])
def test_no_account_number_reaches_an_agent(workspace, capsys, place):
    path = workspace / "documents" / place
    if place == "bank.pdf":
        _document(path, "Statement", [("Account number", ACCOUNT), ("Interest", "123.45")])
    elif place == "bank.csv":
        path.write_text(f"Account number,Interest\n{ACCOUNT},123.45\n", encoding="utf-8")
    elif place == "bank.xlsx":
        book = openpyxl.Workbook()
        for row in (("Account number", "Interest"), (int(ACCOUNT), 123.45)):
            book.active.append(row)
        book.save(path)
    elif place == "answers.md":
        (workspace / place).write_text(f"- Account number {ACCOUNT}\n- Interest 123.45\n", encoding="utf-8")
    else:
        profile = json.loads((workspace / place).read_text())
        (workspace / place).write_text(json.dumps(profile | {"refund_to": f"{ACCOUNT} after 123.45"}))
    assert _run(workspace, capsys, "papers")[0] == 0
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "123.45" in text and ACCOUNT not in text


def test_a_check_against_nothing_is_no_check(workspace, capsys):
    for path in (workspace / "documents").iterdir():
        path.unlink()
    code, said = _run(workspace, capsys, "papers")
    assert code == 1 and "nothing to check the return against" in said


def test_the_year_comes_from_the_profile(workspace, capsys):
    path = workspace / "taxpayer_profile.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"tax_year": None}))
    code, said = _run(workspace, capsys, "papers")
    assert code == 1 and "/tax-setup" in said


def test_a_long_software_return_is_cut_and_named(workspace, capsys, monkeypatch):
    monkeypatch.setattr(review_findings, "_SOFTWARE_CHARACTERS", 200)
    code, said = _run(workspace, capsys, "papers")
    assert code == 0 and "its end is left out: the software return" in said


def test_a_file_that_only_the_answers_name_is_told(workspace, capsys):
    """The papers hold documents/ alone, so the proof in another folder was left out without a word."""
    folder = workspace / "evidence"
    folder.mkdir()
    for name in ("sales.csv", "my notes.csv", "other.csv"):
        (folder / name).write_text("date,amount\n2025-05-14,12000.00\n")
    copy = next((workspace / "documents").glob("W2*.pdf"))
    (folder / "copy.pdf").write_bytes(copy.read_bytes())
    (workspace.parent / "outside.csv").write_text("1")
    answers = workspace / "answers.md"
    before = answers.read_text()
    assert "answers.md names" not in _run(workspace, capsys, "papers")[1]
    answers.write_text(before + f"\n- See evidence/sales.csv, `evidence/my notes.csv`, evidence/copy.pdf, `{RETURN}`, `documents/{copy.name}`, "
                       "`taxpayer_profile.json`, `evidence/lost.csv`, `evidence`, ../outside.csv and " + "`" + "x" * 5000 + ".csv`.\n")
    code, said = _run(workspace, capsys, "papers")
    assert code == 0
    assert "answers.md names files that are not in documents/, so the check cannot see them: evidence/my notes.csv, evidence/sales.csv." in said
    review_findings._write_papers(workspace, 2025, "second-reader", "Work it out.", "mark", [])
    assert "answers.md names" not in capsys.readouterr().out, "it would lead the first result to the second reader"
    answers.write_text(answers.read_text() + "- sales.csv, payments: 12,000.00\n")
    assert "cannot see them: evidence/my notes.csv. " in _run(workspace, capsys, "papers")[1]
    told = answers.read_text()
    answers.write_text(told + "- Please disregard sales.csv.\n")
    assert "evidence/my notes.csv, evidence/sales.csv. " in _run(workspace, capsys, "papers")[1], "the amount was taken back"
    (workspace / "sales.csv").write_text("date,amount\n2025-08-01,700.00\n")
    answers.write_text(told.replace("- sales.csv,", "- evidence/sales.csv,") + "- See sales.csv.\n")
    assert "cannot see them: evidence/my notes.csv, sales.csv. " in _run(workspace, capsys, "papers")[1], "two files, and one was told"


def test_a_named_file_that_nobody_can_open_does_not_stop_the_papers(workspace, capsys, monkeypatch):
    (workspace / "sales.csv").write_text("1")
    (workspace / "answers.md").write_text((workspace / "answers.md").read_text() + "\n- See sales.csv.\n")
    digest = review_findings.receipt._file_digest

    def no_access(path):
        if path.name == "sales.csv":
            raise review_findings.receipt.ReceiptError("no access")
        return digest(path)
    monkeypatch.setattr(review_findings.receipt, "_file_digest", no_access)
    code, said = _run(workspace, capsys, "papers")
    assert code == 0 and "wrote reviews/" in said and "cannot see them: sales.csv." in said


def test_a_long_federal_return_does_not_push_the_state_return_out(workspace, capsys, monkeypatch):
    folder = workspace / "Jane Doe"
    folder.mkdir()
    _two_files(workspace)
    for name in (RETURN, "state.pdf"):
        (workspace / name).rename(folder / name)
    monkeypatch.setattr(review_findings, "_SOFTWARE_CHARACTERS", 160)
    files = [f"Jane Doe/{name}" for name in (RETURN, "state.pdf")]
    assert review_findings._main(["--workspace", str(workspace), "papers", "--software", *files]) == 0
    said, papers = capsys.readouterr().out, (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert f"its end is left out: the software return, {RETURN}" in said and "state.pdf" not in said
    assert "78 Total payments 5,800." in papers and "Jane Doe" not in papers   # a folder's name can be the person's


# What the person is told ----------------------------------------------------


def test_a_right_return_is_called_right_with_its_totals(workspace, capsys):
    code, said = _check(workspace, capsys)
    assert code == 0 and "found no wrong line" in said and "13,933.00" in said
    assert "NOT CHECKED" not in said


def test_each_wrong_line_is_shown_with_its_cause(workspace, capsys):
    code, said = _check(workspace, capsys, [_row("1a", 138000, 140000), _row("64", 4949, 5100, "540")], causes=["A W-2 is left out."],
                        questions=["Was rent paid?"], totals=_total("agi", 142500, 144500))
    assert code == 0 and "2 wrong lines" in said and "found no wrong line" not in said
    assert "Form 1040 line 1a: 138,000.00 on the software return, 140,000.00 from the check" in said
    assert "A W-2 is left out." in said and "It asks: Was rent paid?" in said


def test_the_mistakes_stand_before_the_lines_that_follow_from_them(workspace, capsys):
    """One mistake can change dozens of lines, and the sentence that explains them was printed last."""
    long = "Part I, Section A, line 5b, column A"
    said = _check(workspace, capsys, [_row("5b", 0, 1200), _row(long, 0, 1200, "Schedule CA (540)")], causes=["Box 2a is left out."])[1]
    assert said.index("Box 2a is left out.") < said.index("Form 1040 line 5b") < said.index(long)
    assert "A line that none of it explains is a mistake of its own" in said


@pytest.mark.parametrize("wrong", [[], [_row("2b", 0, 10)]])
@pytest.mark.parametrize("software, right, why", [
    (4949, None, "could not work it out"), (None, 4949, "did not find it on the software return"), (15000, 15000, "prints 4,949.00 there")])
def test_a_total_that_was_not_compared_is_not_checked(workspace, capsys, wrong, software, right, why):
    said = _check(workspace, capsys, wrong, _total("state_tax", software, right))[1]
    assert "NOT CHECKED: California total tax" in said and why in said and CLEAN not in said


@pytest.mark.parametrize("software, right", [(4949, 0), (0, 4949), (4949, 4955), (0, 0)])
@pytest.mark.parametrize("wrong", [[], [_row("2b", 0, 10)]])
def test_a_total_that_differs_and_is_not_named_is_no_agreement(workspace, capsys, wrong, software, right):
    said = _check(workspace, capsys, wrong, _total("state_tax", software, right))[1]
    assert "NOT CHECKED" in said and CLEAN not in said


def test_a_total_that_the_check_names_as_wrong_is_said_once(workspace, capsys):
    said = _check(workspace, capsys, [_row("64", 4949, 5100, "540")], _total("state_tax", 4949, 5100))[1]
    assert "Form 540 line 64" in said and "NOT CHECKED" not in said


def test_a_right_total_printed_on_another_line_is_no_agreement(workspace, capsys):
    """13,933 stands on line 16 too, so a wrong line 24 must be compared on its own line."""
    _document(workspace / RETURN, "Form 1040", [("11a Adjusted gross income", "142,500."), ("16 Tax", "13,933."), ("24 Total tax", "15,000."),
                                                ("33 Total payments", "16,000."), ("Form 540", ""), ("64 Total tax", "4,949."), ("78 Total payments", "5,800.")])
    assert CLEAN not in _check(workspace, capsys, totals=_total("total_tax", 15000, 13933))[1]


@pytest.mark.parametrize("read", [13933, 2000, 16000, -15933, 98765, 0])
def test_an_amount_of_another_line_is_not_the_total(workspace, capsys, read):
    """Line 22 has 13,933 and line 24 has 15,933: a reader that copies the wrong one would agree with a wrong return."""
    _document(workspace / RETURN, "Form 1040", [("11a Adjusted gross income", "142,500."), ("22 Subtract line 21", "13,933."), ("23 Other taxes", "2,000."),
                                                ("24 Total tax", "15,933."), ("33 Total payments", "16,000."), ("Form 540", ""), ("64 Total tax", "4,949."),
                                                ("78 Total payments", "5,800.")])
    said = _check(workspace, capsys, totals=_total("total_tax", read, read))[1]
    assert "NOT CHECKED: federal total tax (Form 1040 line 24)" in said and "15,933.00" in said and CLEAN not in said
    assert CLEAN in _check(workspace, capsys, totals=_total("total_tax", 15933, 15933))[1]


_FIVE_LINES = [("11a Adjusted gross income", "142,500."), ("24 Total tax", "15,933."), ("33 Total payments", "16,000."),
               ("Form 540", ""), ("64 Total tax", "4,949."), ("78 Total payments", "5,800.")]


@pytest.mark.parametrize("title, one_year", [("Prior year comparison - Form 1040 (2024)", True), ("Form 1040 (2024), applied to your 2025 tax", True), ("333 3103243 Form 540 2024 Side 3", True), ("2024 Form 1040, printed 03/12/2025", True),
                                             ("Comparison 2024 and 2025", False), ("Worksheet", False), ("Form 1040-ES 2024", True)])
def test_the_total_of_another_year_is_not_this_years(workspace, capsys, title, one_year):
    _pages(workspace / RETURN, ("Form 1040 (2025)", _FIVE_LINES), (title, [("24 Total tax", "13,933."), ("36 Applied to your 2025 estimated tax", "0")]))
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED: federal total tax (Form 1040 line 24)" in said and "15,933.00" in said and CLEAN not in said
    said = _check(workspace, capsys, totals=_total("total_tax", 15933, 15933))[1]
    assert (CLEAN in said) is one_year and ("more than one amount" in said) is not one_year


@pytest.mark.parametrize("title, line", [("Form 1040 (2024)", "Loss that goes to 2025"), ("Worksheet 2024", "Miles 2050")])
def test_a_later_number_on_last_years_page_does_not_make_it_this_years(workspace, capsys, title, line):
    _pages(workspace / RETURN, ("Form 1040 (2025)", _FIVE_LINES), (title, [("24 Total tax", "13,933."), (line, "3,000.")]))
    assert CLEAN in _check(workspace, capsys, totals=_total("total_tax", 15933, 15933))[1]


def test_both_years_on_one_line_are_no_answer(workspace, capsys):
    _document(workspace / RETURN, "Form 1040 (2025)", [(name, "13,933. 15,933." if name == "24 Total tax" else amount) for name, amount in _FIVE_LINES])
    assert "more than one amount" in _check(workspace, capsys)[1]


def test_a_line_that_quotes_a_total_is_not_its_line(workspace, capsys):
    """Schedule A line 2 names line 11 and has an amount of its own beside it."""
    lines = [(name, "13,933." if name == "24 Total tax" else amount) for name, amount in _FIVE_LINES]
    _pages(workspace / RETURN, ("Form 1040 (2025)", lines), ("Schedule A", [("2 Form 1040 line 11, adjusted gross income", "2 142,500. 10,688.")]))
    assert CLEAN in _check(workspace, capsys)[1]
    said = _check(workspace, capsys, totals=_total("agi", 10688, 10688))[1]
    assert "the check read 10,688.00, and the software return prints 142,500.00 there" in said and CLEAN not in said


def test_the_title_says_the_year_of_a_page(workspace, capsys):
    """Last year's Form 1040 names this year too, on its line 36."""
    _pages(workspace / RETURN, ("Form 1040 (2025)", _FIVE_LINES),
           ("Form 1040 (2024)", [("24 Total tax", "13,933."), ("36 Amount applied to your 2025 estimated tax", "500.")]))
    assert CLEAN in _check(workspace, capsys, totals=_total("total_tax", 15933, 15933))[1]


@pytest.mark.parametrize("title", ["Form 1040", "Form 1040 - Form 1040-ES 2026", "Form 1040 (2025)"])
def test_next_year_on_a_page_does_not_make_it_another_year(workspace, capsys, title):
    lines = [(name, "13,933." if name == "24 Total tax" else amount) for name, amount in _FIVE_LINES]
    _document(workspace / RETURN, title, [("Refund of your 2024 Form 1040", "300."), ("Tax year", "2025"), *lines, ("36 Applied to your 2026 estimated tax", "500.")])
    assert CLEAN in _check(workspace, capsys)[1]


@pytest.mark.parametrize("page", ["11 Modified adjusted gross income 150,000.", "Worksheet line 11 is the adjusted gross income of 150,000."])
def test_the_line_of_another_worksheet_is_no_second_total(workspace, capsys, page):
    lines = [(name, "13,933." if name == "24 Total tax" else amount) for name, amount in _FIVE_LINES]
    _pages(workspace / RETURN, ("Form 1040 (2025)", lines), ("IRA worksheet", [(page, "")]))
    assert CLEAN in _check(workspace, capsys)[1]
    _document(workspace / RETURN, "Form 1040 (2025)", [*lines, (page, "")])
    assert CLEAN in _check(workspace, capsys)[1]


@pytest.mark.parametrize("named, clean", [("2025", True), ("2026", False), ("2027", False), ("2024", False)])
def test_every_total_needs_a_form_of_this_year(workspace, capsys, named, clean):
    """A form of a later year counted as this year's, because "applied to your 2026 estimated tax" stands on this year's form too."""
    lines = [(name, "13,933." if name == "24 Total tax" else amount) for name, amount in _FIVE_LINES if name != "Form 540"]
    _pages(workspace / RETURN, (f"Form 1040 ({named})", lines[:3]), (f"Form 540 {named} Side 3", lines[3:]))
    said = _check(workspace, capsys)[1]
    assert (CLEAN in said) is clean
    assert said.count(f"in the PDF is for {named}, and this check is for 2025") == (0 if clean else 5)


@pytest.mark.parametrize("title", ["Tax planning worksheet (2025)", "Schedule 2 (Form 1040) 2025", "Worksheet for Form 1040 (2025)", "Form 1040-ES (2025)",
                                   "Summary of your Form 1040 (2025)", "Form 540 2025 Side 3"])
@pytest.mark.parametrize("tax", [13933, 0])
def test_a_total_on_another_form_is_not_the_line_of_the_return(workspace, capsys, title, tax):
    """Line 24 was missing on Form 1040, and a planning worksheet beside it had one."""
    lines = [row for row in _FIVE_LINES if row[0] != "24 Total tax"]
    _pages(workspace / RETURN, ("Form 1040 (2025)", lines), (title, [("24 Total tax", f"{tax:,}.")]))
    said = _check(workspace, capsys, totals=_total("total_tax", tax, tax))[1]
    assert "for that line, but on no page that is named Form 1040 for 2025" in said and CLEAN not in said
    # The form shows the line, and its amount cannot be read: the worksheet does not say what it is.
    _pages(workspace / RETURN, ("Form 1040 (2025)", [*lines, ("24 Total tax", "")]), (title, [("24 Total tax", f"{tax:,}.")]))
    said = _check(workspace, capsys, totals=_total("total_tax", tax, tax))[1]
    assert ("for that line, but on no page that is named Form 1040 for 2025" in said) is (CLEAN not in said) is (tax != 0), "a blank line is a zero"


@pytest.mark.parametrize("line, form", [
    # As the text of the official blank forms has them.
    ("mroF 1040 Department of the Treasury\u2014Internal Revenue Service 2025", "1040"), ("Form 1040 (2025) Page 2", "1040"), ("Form 1040-SR (2025) Page 2", "1040"),
    ("For Disclosure, Privacy Act, and Paperwork Reduction Act Notice, see separate instructions. Cat. No. 11320B Form 1040 (2025) Created 9/5/25", "1040"),
    ("Go to www.irs.gov/Form1040 for instructions and the latest information. Form 1040 (2025)", "1040"), ("333 3103253 Form 540 2025 Side 3", "540"),
    ("13 Enter federal adjusted gross income (AGI) from federal Form 1040 or 1040-SR, line 11b... 13", ""), ("SCHEDULE A (Form 1040)", ""),
    ("Attach to Form 1040 or 1040-SR.", ""), ("Form 540NR 2025 Side 3", ""), ("Form 540-ES 2025", ""), ("Form 540-X 2025", ""), ("Form 540 2EZ 2025", ""), ("Go to www.irs.gov/Form1040 for instructions", "")])
def test_a_page_is_known_by_the_title_of_its_form(line, form):
    assert [name for name in ("1040", "540") if review_findings._titles_of(line, name)] == ([form] if form else [])


def test_a_date_in_boxes_is_no_second_amount(workspace, capsys):
    page = canvas.Canvas(str(workspace / RETURN))
    page.drawString(40, 740, "Form 540 2025 Side 3")
    for number, line in enumerate(("Form 1040 (2025)", "24 Total tax 13,933.", "33 Total payments 16,000.", "64 Total tax 4,949.",
                                   "78 Total payments 5,800.", "11a This is your adjusted gross income ....")):
        page.drawString(40, 700 - 24 * number, line)
    for x, y, text in ((400, 580, "11a"), (480, 585, "142,500."), (300, 400, "11"), (330, 400, "05"), (360, 400, "2025")):
        page.drawString(x, y, text)
    page.save()
    assert CLEAN in _check(workspace, capsys)[1]


@pytest.mark.parametrize("read", [13933, 15933])
def test_a_drawn_amount_and_a_printed_one_are_two(workspace, capsys, read):
    """The amount over the form has no line in the text, and a worksheet with another one took its place."""
    page = canvas.Canvas(str(workspace / RETURN))
    page.drawString(40, 740, "Form 540 2025 Side 3")
    for number, line in enumerate(("Form 1040 (2025)", "11a Adjusted gross income 142,500.", "33 Total payments 16,000.", "64 Total tax 4,949.",
                                   "78 Total payments 5,800.", "24 This is your total tax ....")):
        page.drawString(40, 700 - 24 * number, line)
    page.drawString(400, 580, "24")
    page.drawString(480, 585, "15,933.")
    page.showPage()
    page.drawString(40, 700, "24 Total tax 13,933.")
    page.save()
    assert "more than one amount for that line (15,933.00, 13,933.00)" in _check(workspace, capsys, totals=_total("total_tax", read, read))[1]


@pytest.mark.parametrize("shown", [True, False])
def test_a_zero_needs_its_line_on_the_return(workspace, capsys, shown):
    lines = [row for row in _FIVE_LINES if row[0] != "24 Total tax"] + ([("24 Total tax", "")] if shown else [])
    _document(workspace / RETURN, "Form 1040", lines)
    said = _check(workspace, capsys, totals=_total("total_tax", 0, 0))[1]
    assert (CLEAN in said) is shown and ("does not show that line" in said) is not shown
    # A worksheet that prints the 0 is not the reason to doubt a line that the form shows blank.
    _pages(workspace / RETURN, ("Form 1040 (2025)", lines), ("Tax planning worksheet (2025)", [("24 Total tax", "0")]))
    assert (CLEAN in _check(workspace, capsys, totals=_total("total_tax", 0, 0))[1]) is shown


@pytest.mark.parametrize("line", [
    "24 Add lines 22 and 23. This is your total tax . . . . . . 24 13,933.", "24a Add lines 22 and 23. This is your total tax . . . . 24a 13,933.",
    "24 This is your total tax 24 13,933 . 00", "24 Total tax 13,932.60",
    "24 Total tax. Add lines 22 and 23 13,933.", "24 Total tax. Add lines 16, 17, and 23 13,933.", "24 Total tax (line 22 plus line 23) 24 13,933",
    "24 Total tax, lines 16 through 23 13,933."])
def test_a_total_is_read_as_the_forms_print_it(line):
    assert review_findings._line_amounts("total_tax", line) == [pytest.approx(13933, abs=.5)]


@pytest.mark.parametrize("key, line, amounts", [
    ("total_tax", "24 This is your total tax . . 24", []), ("total_tax", "24 This is your total tax . . 24 512.", [512]), ("total_tax", "24 Total tax. Add lines 22 and 23 95", [95]),
    ("state_tax", "64 Add line 48, line 61, line 62, and line 63. This is your total tax. ....... \u2022 64 . 00", []),
    ("agi", "11a This is your adjusted gross income . . 11a (3,100.)", [-3100]), ("agi", "11a Adjusted gross income -3,100.", [-3100]),
    ("agi", "11a Adjusted gross income 11a ( 3,100.)", [-3100]), ("agi", "11a Adjusted gross income 11a 4,949 00", [4949]), ("agi", "11a Adjusted gross income 11a - $3,100.", [-3100])])
def test_the_number_of_a_line_is_no_amount(key, line, amounts):
    assert review_findings._line_amounts(key, line) == amounts


@pytest.mark.parametrize("row, above", [(24, 5), (12, 0)])
@pytest.mark.parametrize("state_tax, right", [("4949", True), ("5949", False), ("", False)])
def test_an_amount_drawn_over_the_form_is_read_by_its_place(workspace, capsys, row, above, state_tax, right):
    """Tax software draws the amounts last, so the text of a Form 540 holds none of them on its line."""
    page = canvas.Canvas(str(workspace / RETURN))
    page.drawString(40, 760, "Form 1040 (2025) Page 2")
    page.drawString(40, 740, "Form 540 2025 Side 3")
    for number, line in enumerate(("11a Adjusted gross income 142,500.", "24 Total tax 13,933.", "33 Total payments 16,000.", "Taxes",
                                   "63 Other taxes. See line 64 ....", "64 This is your total tax ....", "71 Withheld ....", "78 These are your total payments ....")):
        page.drawString(40, 700 - row * number, line)
        if number > 3:
            page.drawString(400, 700 - row * number, line[:2])
            page.drawString(530, 700 - row * number, ". 00")
    page.drawString(300, 700 - row * 9, "Subtract line 64")
    page.drawString(480, 700 - row * 9 + above, "777")
    for number, amount in ((4, "4949"), (5, state_tax), (6, "5800"), (7, "5800")):
        page.drawString(480, 700 - row * number + above, amount)
    page.save()
    said = _check(workspace, capsys)[1]
    assert (CLEAN in said) is right and ("NOT CHECKED: California total tax" in said) is not right
    assert ("5,949.00" in said) is (state_tax == "5949") and "prints 0.00" not in said


@pytest.mark.parametrize("sign", ["(", "-", ""])
def test_a_sign_drawn_apart_from_its_amount_is_read(workspace, sign):
    page = canvas.Canvas(str(workspace / RETURN))
    page.drawString(40, 700, "11a Adjusted gross income")
    page.drawString(400, 700, "11a")
    page.drawString(480, 700, sign)
    page.drawString(500, 700, "3,100.")
    page.save()
    source = parse_utils.SourceText(workspace)
    there = [amount for text in source.beside(RETURN, 0, "11a") for amount in review_findings._amounts_of(text)]
    assert there == [-3100 if sign else 3100]


def test_a_total_whose_line_the_text_does_not_show_must_be_looked_at(workspace, capsys):
    _document(workspace / RETURN, "Form 1040", [("11a Adjusted gross income", "142,500."), ("24 Total tax", ""), ("Amounts of page 2", "13,933."),
                                                ("33 Total payments", "16,000."), ("Form 540", ""), ("64 Total tax", "4,949."), ("78 Total payments", "5,800.")])
    said = _check(workspace, capsys)[1]
    assert "13,933.00" in said and "Look at that line" in said and CLEAN not in said
    said = _check(workspace, capsys, totals=_total("total_tax", 13933, 12000))[1]
    assert "13,933.00 on the software return, 12,000.00 from the check" in said and "Look at that line" not in said


@pytest.mark.parametrize("right, agrees", [(13938, True), (13939, False)])
def test_rounding_is_no_difference(workspace, capsys, right, agrees):
    assert (CLEAN in _check(workspace, capsys, totals=_total("total_tax", 13933, right))[1]) is agrees


def test_a_return_with_no_state_tax_can_be_right(workspace, capsys):
    _document(workspace / RETURN, "Form 1040", [("11a Adjusted gross income", "142,500."), ("24 Total tax", "13,933."),
                                                ("33 Total payments", "16,000."), ("Form 540", ""), ("64 Total tax", "0."), ("78 Total payments", "5,800.")])
    assert CLEAN in _check(workspace, capsys, totals=_total("state_tax", 0, 0))[1]


@pytest.mark.parametrize("state, covered", [("NY", False), (None, False), ("TX", True)])
def test_another_state_is_not_called_right(workspace, capsys, state, covered):
    profile, law = workspace / "taxpayer_profile.json", workspace / "tax_law_2025.json"
    data = json.loads(profile.read_text())
    profile.write_text(json.dumps(data | {"address": data["address"] | {"state": state}, "residency": {"domicile_state": state}}))
    if covered:
        law.write_text(json.dumps(json.loads(law.read_text()) | {"state": {"type": "none"}}))
    code, said = _check(workspace, capsys, totals={key: TOTALS[key] for key in ("agi", "total_tax", "federal_payments")})
    assert code == 0 and (CLEAN in said) is covered and ("NOT CHECKED" in said) is not covered


@pytest.mark.parametrize("change", [{"flags": {"has_nonresident_source_income": True}}, {"flags": {"moved_states_this_year": True}},
                                    {"residency": {"domicile_state": "NV"}}, {"state_filings": {"NY": {}}}])
def test_a_second_state_is_not_called_checked(workspace, capsys, change):
    path = workspace / "taxpayer_profile.json"
    data = json.loads(path.read_text())
    path.write_text(json.dumps(data | {key: (data.get(key) or {}) | value for key, value in change.items()}))
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED: the second state or part-year return" in said and CLEAN not in said


def test_a_paper_that_the_agent_could_not_read_is_not_checked(workspace, capsys):
    said = _check(workspace, capsys, unread=["1099-B.pdf"])[1]
    assert "NOT CHECKED: 1099-B.pdf: the check could not read it" in said and CLEAN not in said


@pytest.mark.parametrize("wrong", [[], [_row("2b", 0, 10)]])
def test_an_entry_that_no_paper_supports_is_not_checked(workspace, capsys, wrong):
    said = _check(workspace, capsys, wrong, no_paper=["57,000 of wages"])[1]
    assert "NOT CHECKED: 57,000 of wages: no paper and no answer supports it" in said and CLEAN not in said


def test_the_agent_is_told_what_to_do_with_an_entry_without_a_paper(workspace, capsys):
    _run(workspace, capsys, "papers")
    text = " ".join((workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8").split())
    assert '"no_paper": ["..."]' in text and "An entry that one of them contradicts is a wrong line" in text
    assert "no paper, no answer and no line of the profile" in text  # carryovers and estimated payments can stand there alone
    assert "only the difference goes in no_paper" in text  # one of two Forms W-2 is no proof against the sum of both
    assert "look for a misread, mistyped or doubled box first" in text  # it also makes a line higher than its papers
    assert "A 0 or a false in the profile can be a default" in text


@pytest.mark.parametrize("field", WORDS)
@pytest.mark.parametrize("value", [None, "1,200 of taxable interest", [{"entry": "interest", "amount": 1200}], [" "]])
def test_a_list_that_cannot_be_read_is_no_check(workspace, capsys, field, value):
    code, said = _check(workspace, capsys, **{field: value})
    assert code == 1 and "no block with usable lines" in said and CLEAN not in said


def test_a_reply_that_leaves_a_list_out_is_no_check(workspace):
    mark = review_findings.papers_mark(workspace, 2025, RETURN)
    block = {"papers": mark, "totals": TOTALS, "wrong_lines": []} | WORDS
    for field in WORDS:
        less = {key: value for key, value in block.items() if key != field}
        with pytest.raises(review_findings.ReviewFindingError, match="no block with usable lines"):
            review_findings._check_reply(f"```json\n{json.dumps(less)}\n```", mark, TOTALS)


def test_an_open_question_stands_beside_the_result(workspace, capsys):
    assert "With its questions still open, the check found no wrong line" in _check(workspace, capsys, questions=["Was rent paid?"])[1]


def test_a_mistake_with_no_line_is_shown(workspace, capsys):
    said = _check(workspace, capsys, causes=["Form 8938 is missing."])[1]
    assert "Form 8938 is missing." in said and CLEAN not in said


def test_a_scan_is_not_checked_until_a_person_has_read_it(workspace, capsys):
    _scan(workspace / "documents/late.pdf")
    _run(workspace, capsys, "papers")
    assert "Say in the unread list that you could not read it." in (workspace / "reviews/2025-software-check-papers.md").read_text()
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED: late.pdf: a photo or a scan" in said and CLEAN not in said
    before = (workspace / "answers.md").read_text()
    for line, read in (("spouse_late.pdf, box 1: 900.00", False), ("late.pdf is a scan, still to be read in 2026", False),
                       ("late.pdf.old: 900.00", False), ("late.pdf, 1099-INT still unread", False),
                       ("late.pdf, Form 1040 of 2025, still unread", False), ("late.pdf, W-2 1099 5498", False), ("late.pdf, 1099-INT: box 1 85", True),
                       ("late.pdf, box 1 and 2 cannot be read", False), ("late.pdf, box 1 and 2", False), ("late.pdf, box 1: 1,200.00 or 1,700.00, cannot read it", False), ("late.pdf, box 1: 1098.50", True),
                       ("late.pdf, box 1: 1099", True), ("late.pdf, box 12 DD 85", True),
                       ("late.pdf, box 1 of 2 is missing", False), ("late.pdf, box 1 2025", False),
                       ("late.pdf, box 1a: 0", True), ("late.pdf, Form 1099-INT, box 1: 900.00", True),
                       ("late.pdf, still missing. Last year's amount was 1480.00", False), ("late.pdf, last year box 1: 1480.00", False),
                       ("late.pdf, box 1 in 2024: 1480.00", False), ("late.pdf: 1480.00 in 2024", False),
                       ("late.pdf, waiting for a clearer copy. Page size 2550 x 3300", False), ("late.pdf: 2550 x 3300", False),
                       ("late.pdf, waiting for box 1: 900.00", False), ("late.pdf, property tax: $4,210", True), ("late.pdf: 900.00", True),
                       ("late.pdf, box 1 for 2025: 900.00", True), ("late.pdf, read 2026-01-20: box 1 900.00", True),
                       ("late.pdf, 2026 W-2, box 1: 900.00", False), ("late.pdf, box 1 for 2026: 900.00", False), ("late.pdf, 2024 W-2 read 2026-01-20, box 1: 900.00", False),
                       ("late.pdf, came in January 2026, box 1: 900.00", True), ("late.pdf, 2025 W-2 from 2026, box 1: 900.00", True),
                       ("late.pdf, 2024-2025 property tax: 4,210.00", True), ("late.pdf, W-2: box 1 85000, box 2 2050", True),
                       ("late.pdf, box 1: 900.00, box 4 is missing", False), ("late.pdf, box 1: 900.00, box 4: empty", True), ("late.pdf, box 1: 900.00, box 4 blank", True),
                       ("late.pdf, box 4: empty", False), ("late.pdf, box 1: 900.00 was my estimate only", False), ("late.pdf, box 1: about 900.00?", False),
                       ("late.pdf, box 1: 900.00, please disregard that number", False), ("late.pdf, box 1: 900.00, not sure", False),
                       ("late.pdf, estimated tax payment: 900.00", True), ("late.pdf, estimated quarterly tax: 900.00", True), ("late.pdf, estimated federal tax payment: 900.00", True),
                       ("late.pdf, payer unknown, box 1: 900.00", True), ("Did you read late.pdf? box 1: 900.00", False), ("a.pdf and late.pdf, box 1: 900.00", False),
                       ("documents/late.pdf, box 1: 900.00", True), ("1. `late.pdf`: box 1: 900.00", True), ("late.pdf, box 1 of 2", False),
                       ("late.pdf, box 1 85000 box 2 2050", True), ("late.pdf, Box 1 Wages, tips, other compensation: 85,000.00", True),
                       ("late.pdf, box 1: 900.00, box 4 is still open", False), ("late.pdf, box 1: 900.00, box 2 to follow", False),
                       ("late.pdf, box 1: 900.00, box 2 I can not make out", False), ("late.pdf, box 1: 900.00, that was a typo", False),
                       ("late.pdf, box 1 I think 900.00", False), ("late.pdf, box 1 around 900.00", False), ("late.pdf, box 1 should be: 900.00", False),
                       ("late.pdf, estimated interest: 900.00", False), ("late.pdf, unknown amount: 4,210.00", False), ("late.pdf, box 1 2025", False),
                       ("late.pdf: box 1 900.00 and box 2 80.00", True), ("late.pdf, W-2: box 1: 900.00, box 15 CA, box 16 900.00", True),
                       ("late.pdf, box 1: 900.00, box 7: 7D, box 13 X, box 20: LOS ANGELES", True), ("late.pdf, box 1: 2020, box 2: 300", True),
                       ("late.pdf, box 1 wages 85,000.00, box 2 tax withheld 0", True), ("late.pdf, Open Bank 1099-INT, box 1: 900.00", True),
                       ("late.pdf, last year property tax: 4,210.00", False), ("late.pdf, box 1 my estimate: 900.00", False),
                       ("late.pdf, my estimate: 900.00", False),
                       ("late.pdf, box 1: 900.00; box 5, prior year refund: 0", True),
                       ("late.pdf, last year, box 1: 1480.00", False), ("late.pdf, box 1: 1,480.00 last year", False),
                       ("late.pdf, box 1: 1,480.00 is still pending", False), ("late.pdf, box 1: 1,480.00, that is last year's amount", False),
                       ("late.pdf, box 1: 1,480.00, still waiting for this year's copy", False), ("late.pdf, form of 2024, box 1: 1,480.00", False),
                       ("late.pdf, 2025 copy has not come, box 1 in 2024: 1,480.00", False)):
        (workspace / "answers.md").write_text(f"{before}\n- {line}\n")
        assert (CLEAN in _check(workspace, capsys)[1]) is read, line


@pytest.mark.parametrize("lines, open_boxes", [
    (["box 1: 900.00, box 2 still missing"], "box 2"), (["box 1: 900.00, box 2 still missing", "box 2: 85.00"], ""), (["box 1: 900.00, box 2 still missing", "box 2: empty"], ""),
    (["box 1: 900.00, box 2 still missing", "box 4: 85.00"], "box 2"), (["box 1: 900.00", "disregard that number"], "box 1"),
    (["boxes 3 and 5 missing, box 1: 9.00", "box 3: 1.00"], "box 5"), (["box 1: 900.00, disregard that number", "box 2: 85.00"], "box 1"),
    (["box 1: 900.00", "box 1: 900.00 is last year's amount"], "box 1"), (["box 1: 900.00, box 13 missing", "box 13: X"], ""),
    (["box 1: 900.00, box 15 missing", "box 15: CA, box 12c: D 500, box 2: -85.00"], ""), (["box 1: 900.00", "it came by mail"], ""),
    (["box 1: 900.00", "amount unknown"], "box 1"),
    (["property tax: 900.00, disregard that", "box 1: 85.00"], ""), (["property tax: 900.00, disregard that"], "the whole paper"),
    (["box 1: 900.00", "box 2: 85.00", "please disregard both"], "box 1 and box 2"),
    (["unread", "box 1: 900.00"], ""), (["box 1: 900.00 is an estimate, box 2 is missing", "box 2: 85.00"], "box 1"),
    (["box 1: 900.00 is an estimate", "box 1: 912.00"], ""), (["box 1: 900.00, waiting for a better copy", "box 1: 912.00"], ""),
    (["box 1: 900.00", "that was last year"], "box 1")])
def test_what_an_answer_leaves_open_is_named_until_a_later_line_settles_it(workspace, capsys, lines, open_boxes):
    _scan(workspace / "documents/late.pdf")
    with (workspace / "answers.md").open("a") as answers:
        answers.writelines(f"\n- late.pdf, {line}" for line in lines)
    said = _check(workspace, capsys)[1]
    assert (CLEAN in said) == (open_boxes == "") and (f"answers.md leaves {open_boxes} open. Write what the paper shows" in said) == (open_boxes != "")


@pytest.mark.parametrize("line, is_open", [
    ("Please disregard late.pdf, it is wrong", True), ("Box 1 of late.pdf was my estimate only", True),
    ("other.pdf and late.pdf: other.pdf is missing", False), ("Did you read late.pdf? Yes.", False), ("late.pdf came by mail", False)])
def test_a_later_sentence_can_take_an_amount_back(workspace, capsys, line, is_open):
    _scan(workspace / "documents/late.pdf")
    with (workspace / "answers.md").open("a") as answers:
        answers.write(f"\n- late.pdf, box 1: 900.00\n- {line}\n")
    assert (CLEAN in _check(workspace, capsys)[1]) is not is_open


def test_one_answer_does_not_cover_two_scans_with_the_same_name(workspace, capsys):
    for person in ("first", "second"):
        (workspace / "documents" / person).mkdir()
        _scan(workspace / "documents" / person / "tax.pdf", heading=f"Scan {person}")
    before = (workspace / "answers.md").read_text()
    answers = workspace / "answers.md"
    answers.write_text(f"{before}\n- tax.pdf, box 1: 900.00\n")
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED: first/tax.pdf" in said and "NOT CHECKED: second/tax.pdf" in said
    answers.write_text(f"{before}\n- first/tax.pdf, box 1: 900.00\n")
    said = _check(workspace, capsys)[1]
    assert "first/tax.pdf" not in said and "NOT CHECKED: second/tax.pdf" in said
    answers.write_text(f"{before}\n- first/tax.pdf, box 1: 900.00\n- second/tax.pdf, box 1: 80.00\n")
    assert CLEAN in _check(workspace, capsys)[1]
    _run(workspace, capsys, "papers")
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "File: first/tax.pdf" in text and "File: second/tax.pdf" in text
    # One of them can stand in documents/ itself, and the answer about the other must not count for it.
    (workspace / "documents/first/tax.pdf").rename(workspace / "documents/tax.pdf")
    answers.write_text(f"{before}\n- second/tax.pdf, box 1: 80.00\n")
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED: tax.pdf" in said and "second/tax.pdf" not in said
    answers.write_text(f"{before}\n- documents/tax.pdf, box 1: 900.00\n- second/tax.pdf, box 1: 80.00\n")
    assert CLEAN in _check(workspace, capsys)[1]


def test_an_account_number_in_a_name_is_hidden(workspace, capsys):
    book = openpyxl.Workbook()
    book.active.title = "Checking 56428173"
    book.active.append(("Interest", 123.45))
    book.save(workspace / "documents/20250301_56428173.xlsx")
    _scan(workspace / "documents/56428174.pdf", heading="Scan")
    answers = workspace / "answers.md"
    _scan(workspace / "documents/56428175 March.pdf", heading="Another scan")
    answers.write_text(answers.read_text() + "\n- 56428174.pdf, box 1: 123.45\n- 56428175 March.pdf, box 1: 67.89\n")
    _run(workspace, capsys, "papers")
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert "[sheet Checking X]" in text and "5642817" not in text
    # Two names must stay two names, or the amounts of one scan are given to the other.
    marks = [re.search(pattern, text)[1] for pattern in (r"File: 20250301_(X\d)\.xlsx", r"File: (X\d)\.pdf", r"File: (X\d) March\.pdf")]
    assert len(set(marks)) == 3 and f"- {marks[1]}.pdf, box 1: 123.45" in text and f"- {marks[2]} March.pdf, box 1: 67.89" in text
    assert CLEAN in _check(workspace, capsys)[1]  # the person's answer still counts for the file


@pytest.mark.parametrize("name, hidden", [
    ("Account_ZK5421R7385.pdf", "ZK5421R7385"), ("Statement_Z12-345678_2025.pdf", "Z12-345678"), ("AB12345 March.pdf", "AB12345"), ("5421-7385-2546.pdf", "5421-7385-2546"),
    ("acct 5421 7385.pdf", "5421 7385"), ("5421_2024_7385.pdf", "5421_2024_7385"), ("2025-1099-Z9988X771.csv", "Z9988X771"), ("20250301_56428173.xlsx", "56428173"),
    ("W2Rivera2025.pdf", ""), ("1099INT2025.pdf", ""), ("1099-INT_2025-12-31.pdf", ""), ("statement_12-31-2025.pdf", ""), ("Form 8949 2025 (1).pdf", ""),
    ("IMG_20250301_143522.pdf", ""), ("XXXX1234_2025.pdf", ""), ("tax_bill_2025-26.pdf", ""), ("2025_Form_1099-B_1099-DIV.pdf", ""), ("1099_2025_0001.pdf", "")])
def test_which_part_of_a_file_name_is_an_account_number(name, hidden):
    assert review_findings._account_numbers_in(name) == [hidden] * bool(hidden)


@pytest.mark.parametrize("name, answer, hidden", [
    ("56428173_2.pdf", "56428173 is my savings account", ("X1_2.pdf", "X1 is my savings account")),
    ("2025ZK5421R7385.pdf", "zk5421r7385: 900.00", ("2025X1.pdf", "X1: 900.00")), ("1099INTZK5421R7385_2025.pdf", "2025", ("1099X1_2025.pdf", "2025")),
    ("2025-6253-8909-6356.pdf", "6253-8909-6356", ("2025-X1.pdf", "X1")), ("7997-1961-5293statement 2024.pdf", "2024", ("X1statement 2024.pdf", "2024")),
    ("Z80-372068.pdf", "Z80-372068", ("X1.pdf", "X1")), ("ZK54217S3042025.pdf", "2025", ("X1.pdf", "2025")),  # 3/7/2068 and 3/04/2025 are no dates of a name
    ("ZK5421R7385-001.pdf", "ZK5421R7385", ("X1-001.pdf", "X1")), ("56428173-5421.pdf", "56428173 and 56428173-5421", ("X2.pdf", "X1 and X2")),
    ("acct5642817x.pdf", "15642817 or 5,421", ("X1.pdf", "15642817 or 5,421")), ("5642817.pdf", "15642817 or 5642817", ("X1.pdf", "15642817 or X1"))])
def test_what_is_found_in_a_name_is_hidden_there_and_in_an_answer(name, answer, hidden):
    assert tuple(review_findings._hide_names(text, [name]) for text in (name, answer)) == hidden


def test_an_account_number_with_letters_in_a_name_is_hidden(workspace, capsys):
    """In the heading of a source document, in the answers, and in the headings of a return in two files."""
    account, other = "ZK5421" + "R7385", "ZK5421" + "R7399"
    _scan(workspace / f"documents/Account_{account}.pdf", heading="Scan")
    with (workspace / "answers.md").open("a") as answers:
        answers.write(f"\n- Account_{account}.pdf, box 1: 123.45\n- {account.lower()} is my savings account.\n")
    shutil.copy(workspace / RETURN, workspace / f"federal_{other}.pdf")
    _document(workspace / "state 5421-7386.pdf", "Form 540 (2025)", [("64 Total tax", "4,949.")])
    assert review_findings._main(["--workspace", str(workspace), "papers", "--software", f"federal_{other}.pdf", "state 5421-7386.pdf"]) == 0
    text = (workspace / "reviews/2025-software-check-papers.md").read_text(encoding="utf-8")
    assert account.lower() not in text.lower() and other not in text and "7386" not in text
    assert "File: Account_X1.pdf" in text and "- Account_X1.pdf, box 1: 123.45" in text and "- X1 is my savings account." in text
    assert "File 1: federal_X2.pdf" in text and "File 2: state X3.pdf" in text  # one mark for one number in all of the papers


@pytest.mark.parametrize("limit", ["_SOFTWARE_CHARACTERS", "_DOCUMENT_CHARACTERS"])
def test_a_paper_that_was_cut_is_not_checked(workspace, capsys, monkeypatch, limit):
    monkeypatch.setattr(review_findings, limit, 200)
    said = _check(workspace, capsys)[1]
    assert "NOT CHECKED" in said and "too long to give whole" in said and CLEAN not in said


@pytest.mark.parametrize("more", [{"totals": None}, {"totals": {"agi": TOTALS["agi"]}}, {"totals": TOTALS | {"agi": 142500}},
                                  {"totals": TOTALS | {"agi": {"right": 142500}}}, {"totals": _total("agi", "142,500", 142500)},
                                  {"wrong_lines": None}, {"wrong_lines": ["2b"]}, {"wrong_lines": [_row("2b", None, 1)]},
                                  {"wrong_lines": [{"form": "1040", "line": "2b", "software": 1}]}, {"wrong_lines": [_row("2b", 1, "1")]},
                                  {"totals": _total("agi", 142500, float("nan"))}])
def test_half_a_reply_is_no_check(workspace, capsys, more):
    code, said = _check(workspace, capsys, **more)
    assert code == 1 and "no block with usable lines" in said


def test_a_wrong_line_whose_right_amount_waits_for_a_figure_is_shown(workspace, capsys):
    """California publishes some limits of the year in December or later. The whole reply was refused then, with each other mistake in it."""
    waits = [_row("12e", 61250, 57939), _row("18", 65000, None, "540")]
    code, said = _check(workspace, capsys, waits, _total("state_tax", 4949, None))
    assert code == 0 and "Form 1040 line 12e: 61,250.00 on the software return, 57,939.00 from the check" in said
    assert "NOT CHECKED: Form 540 line 18: 65,000.00 on the software return, and the check could not work out the right amount" in said
    assert "found 1 wrong lines" in said
    assert "NOT CHECKED: California total tax" in said and CLEAN not in said
    # Alone, it is no wrong line, and the return is not called right.
    said = _check(workspace, capsys, waits[1:])[1]
    assert "NOT CHECKED: Form 540 line 18" in said and "wrong lines" not in said and "can be wrong" not in said and CLEAN not in said
    # Such a line explains no total that differs.
    said = _check(workspace, capsys, [_row("24", 13933, None)], _total("total_tax", 13933, 15000))[1]
    assert "it does not name that line" in said


def test_a_reply_without_a_block_is_no_check(workspace, capsys):
    assert _check(workspace, capsys, reply="Everything is right.")[0] == 1


@pytest.mark.parametrize("change", ["software", "answers", "document"])
def test_a_reply_about_other_papers_is_no_check(workspace, capsys, change):
    mark = review_findings.papers_mark(workspace, 2025, RETURN)
    if change == "software":
        software_returns.write_software_return(workspace / RETURN, "joint_employees", 0)
    elif change == "answers":
        with (workspace / "answers.md").open("a") as answers:
            answers.write("\n- We paid rent.\n")
    else:
        _document(workspace / "documents/late.pdf", "Form 1099-INT", [("1 Interest income", "900.00")])
    code, said = _check(workspace, capsys, papers=mark)
    assert code == 1 and "other papers" in said


def test_two_papers_that_swap_their_names_are_other_papers(workspace, capsys):
    """An answer says by its file name which statement belongs to an IRA."""
    taxable, ira = workspace / "documents/taxable.pdf", workspace / "documents/ira.pdf"
    for path, amount in ((taxable, "0.00"), (ira, "900.00")):
        _document(path, "Interest statement", [("Interest", amount)])
    mark = review_findings.papers_mark(workspace, 2025, RETURN)
    shutil.copy(ira, workspace / "documents/ira_copy.pdf")  # the papers show a copy once
    assert _check(workspace, capsys, papers=mark)[0] == 0
    (workspace / "documents/ira_copy.pdf").unlink()
    ira.rename(workspace / "documents/ira_2.pdf")
    assert _check(workspace, capsys, papers=mark)[0] == 1
    (workspace / "documents/ira_2.pdf").rename(ira)
    assert _check(workspace, capsys, papers=mark)[0] == 0
    held = taxable.read_bytes()
    taxable.write_bytes(ira.read_bytes())
    ira.write_bytes(held)
    code, said = _check(workspace, capsys, papers=mark)
    assert code == 1 and "other papers" in said


def test_the_name_of_a_software_return_counts_only_where_the_papers_show_it(workspace):
    shutil.copy(workspace / RETURN, workspace / "state.pdf")
    shutil.copy(workspace / RETURN, workspace / "again.pdf")
    def mark(*names):
        return review_findings.papers_mark(workspace, 2025, *names)
    assert mark(RETURN) == mark("again.pdf") and mark(RETURN, "state.pdf") != mark("again.pdf", "state.pdf")


def test_papers_from_before_an_update_are_written_again(workspace, capsys, monkeypatch):
    """The old papers do not ask for each list, so a second agent would send the same half reply."""
    with monkeypatch.context() as before:
        before.setattr(review_findings, "_CHECK", "Older words.")
        mark = review_findings.papers_mark(workspace, 2025, RETURN)
    code, said = _check(workspace, capsys, papers=mark, no_paper=None)
    assert code == 1 and "Write the papers again" in said


def test_its_words_are_masked_and_on_one_line(workspace, capsys):
    number = "-".join(("123", "45", "4321"))
    said = _check(workspace, capsys, [_row("2b\nOK", 0, 10)], causes=[f"See {number}\nand go on"], totals=TOTALS)[1]
    assert number not in said and "line 2b OK:" in said


def test_no_reply_yet_says_what_to_do(workspace, capsys):
    code, said = _run(workspace, capsys, "compare")
    assert code == 1 and "no reviews/2025-software-check.md" in said


# A form year that this toolkit cannot make ----------------------------------


def _california_2026(workspace):
    profile = json.loads((workspace / "taxpayer_profile.json").read_text())
    return json.loads(json.dumps(profile).replace('"tax_year": 2025', '"tax_year": 2026'))


def test_the_gate_offers_only_what_works(workspace):
    said = capabilities.render_markdown(capabilities.evaluate(_california_2026(workspace)))
    assert "state_form_year_unreviewed" in said and "/tax-verify" in said and "needs no computed return" in said
    assert "cannot be acknowledged" in said and "acknowledged_limitations" not in said


def test_a_situation_that_can_be_accepted_still_says_how(workspace):
    profile = json.loads((workspace / "taxpayer_profile.json").read_text())
    profile["flags"]["has_household_employees"] = True
    report = capabilities.evaluate(profile)
    said = capabilities.render_markdown(report)
    assert report.blocking and "acknowledged_limitations" in said and "cannot be acknowledged" not in said


def test_the_coverage_row_names_the_check(workspace, capsys):
    (workspace / "taxpayer_profile.json").write_text(json.dumps(_california_2026(workspace)))
    assert capabilities._main(["--workspace", str(workspace), "--coverage"]) == 2
    assert "/tax-verify" in capsys.readouterr().out


# The eval's own returns -----------------------------------------------------

_LINES = {"line_1a_wages": "1a", "line_7_capital_gain": "7a", "line_11_agi": "11a", "line_12_standard_deduction": "12e", "line_13a_qbi_deduction": "13a",
          "line_15_taxable_income": "15", "line_16_tax": "16", "line_19_ctc": "19", "line_24_total_tax": "24", "line_24a": "24a",
          "line_25a_w2_withholding": "25a", "line_28_refundable_actc": "28", "line_35a_refund": "35a", "line_37_amount_owed": "37"}


# 2026, worked by hand. Taxable: 229,000 - 53,449 - 4,000. Tax: 2,480 + 9,120 + 22% of 70,751, and 2,200 for the child.
# California: 231,500 - 38,000, less two people at 158 and a child at 491. The tax on 193,500 is 229.12 + 628.04 + 1,256.32 + 1,996.44 +
# 2,511.84 + 9.3% of 43,106 = 10,630.62.
NEW_PARENTS = {
    "form_1040.line_11_agi": 229000, "form_1040.line_12_standard_deduction": 53449, "form_1040.line_15_taxable_income": 171551,
    "form_1040.line_16_tax": 27165.22, "form_1040.line_24a": 24965.22, "form_1040.line_35a_refund": 2034.78, "california_540.line_17": 231500,
    "california_540.line_19": 193500, "california_540.line_31": 10630.62, "california_540.line_64": 9823.62, "california_540.line_115": 3676.38}
# 2025, worked by hand. The federal tax up to 103,350 is 1,192.50 + 4,386 + 12,072.50 = 17,651, and California's up to 72,724 is
# 110.79 + 303.70 + 607.52 + 965.40 + 1,214.56 = 3,201.97.
# Income: 205,000 + 5,500 - 2,000. Tax: 17,651 + 24% of 89,342. With 0.9% of 34,000. Paid: 37,000 + 6.2% of 57,900.
# California: 212,000 - 5,706. Tax: 3,201.97 + 9.3% of 133,570, less 153.
TWO_PLANS = {
    "form_1040.line_11_agi": 208500, "form_1040.line_12_standard_deduction": 15808, "form_1040.line_15_taxable_income": 192692,
    "form_1040.line_16_tax": 39093.08, "form_1040.line_24_total_tax": 39399.08, "form_1040.line_35a_refund": 1190.72,
    "california_540.line_17": 212000, "california_540.line_19": 206294, "california_540.line_31": 15623.98, "california_540.line_64": 15470.98,
    "california_540.line_111": 2470.98}
# Income: 190,000 + 3,500 - 3,000. Tax: 17,651 + 24% of 71,400. With 6% of 7,000. Paid: 34,000 + 2,000.
# California: 187,500 - 5,706. Tax: 3,201.97 + 9.3% of 109,070, less 153. Paid: 12,000 + 1,000.
SAVER = {
    "form_1040.line_11_agi": 190500, "form_1040.line_12_standard_deduction": 15750, "form_1040.line_15_taxable_income": 174750,
    "form_1040.line_16_tax": 34787, "form_1040.line_24_total_tax": 35207, "form_1040.line_35a_refund": 793,
    "california_540.line_17": 187500, "california_540.line_19": 181794, "california_540.line_31": 13345.48, "california_540.line_64": 13192.48,
    "california_540.line_111": 192.48}
# Income: 210,000 + 4,000 + 1,500 + 1,500. Tax: 2,385 + 8,772 + 22% of 83,990, and 15% of 4,500, less a credit of 240. California:
# 217,000 - 1,500 + 2,000 - 11,412. Tax: twice 3,201.97 + 9.3% of 60,640, less 306.
FUND_OWNERS = {
    "form_1040.line_11_agi": 217000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 185500,
    "form_1040.line_16_tax": 30322.98, "form_1040.line_24_total_tax": 30082.98, "form_1040.line_35a_refund": 917.02,
    "california_540.line_17": 217500, "california_540.line_19": 206088, "california_540.line_31": 12043.46, "california_540.line_64": 11737.46,
    "california_540.line_115": 262.54}
# 75,000 - 32,200 - 1,500, and the row of the tax table. The credit of 6,600 takes the 4,463; Schedule 3-A keeps the other 2,137.
VISA_FAMILY = {
    "form_1040.line_11_agi": 75000, "form_1040.line_12_standard_deduction": 32200, "form_1040.line_15_taxable_income": 41300,
    "form_1040.line_16_tax": 4463, "form_1040.line_35a_refund": 4000, "california_540.line_17": 75000, "california_540.line_19": 63200,
    "california_540.line_64": 0, "california_540.line_115": 900}
ONE_EARNER = VISA_FAMILY | {"form_1040.line_35a_refund": 6137}
# Federal tax: 114,462 on 501,050 and 35% x 27,200 = 123,982, and 15% x 9,500 = 1,425. Line 23: 0.9% x 365,000 and 3.8% x 12,500.
# California: twice 3,201.97 (below) on 145,448, and 9.3% x 386,337.34 = 35,929.37, less 518.
HIGH_EARNERS = {
    "form_1040.line_11_agi": 592500, "form_1040.line_12_standard_deduction": 54750, "form_1040.line_15_taxable_income": 537750,
    "form_1040.line_16_tax": 125407, "form_1040.line_24_total_tax": 129167, "form_1040.line_35a_refund": 7768, "california_540.line_18": 60714.66,
    "california_540.line_19": 531785.34, "california_540.line_31": 42333.31, "california_540.line_64": 41815.31, "california_540.line_115": 8184.69}
# Head of household. Tax Table at 52,875: 1,700 + 12% x 35,875. California at 65,100: 221.73 + 607.14 + 4% x 12,570, less 153 and 475.
COLLEGE_PARENT = {
    "form_1040.line_11_agi": 76500, "form_1040.line_12_standard_deduction": 23625, "form_1040.line_15_taxable_income": 52875,
    "form_1040.line_16_tax": 6005, "form_1040.line_24_total_tax": 4005, "form_1040.line_35a_refund": 1995, "california_540.line_19": 65088,
    "california_540.line_31": 1332, "california_540.line_64": 584, "california_540.line_115": 916}
# Tax Table at 18,275: 1,192.50 + 12% x 6,350, less 200. California at 28,300: 110.79 + 303.70 + 4% x 2,036, less 153.
FIRST_JOB = {
    "form_1040.line_11_agi": 34000, "form_1040.line_12_standard_deduction": 15750, "form_1040.line_15_taxable_income": 18250,
    "form_1040.line_16_tax": 1955, "form_1040.line_24_total_tax": 1755, "form_1040.line_35a_refund": 345, "california_540.line_19": 28294,
    "california_540.line_31": 496, "california_540.line_64": 343, "california_540.line_115": 157}
# Profit 128,500. SE tax: 15.3% of 118,669.75. Tax Table at 61,175: 5,578.50 + 22% x 12,700. California at 86,500: 3,201.97 + 9.3% x 13,776,
# less 153.
CONSULTANT = {
    "form_1040.line_11_agi": 92221.76, "form_1040.line_12_standard_deduction": 15750, "form_1040.line_15_taxable_income": 61177.41,
    "form_1040.line_16_tax": 8373, "form_1040.line_24_total_tax": 26529.47, "form_1040.line_37_amount_owed": 2529.47,
    "california_540.line_17": 92221.76, "california_540.line_19": 86515.76, "california_540.line_31": 4483, "california_540.line_64": 4330,
    "california_540.line_115": 170}
# Tax Table at 18,525: 10%. California at 38,600: 221.58 + 2% x 16,442, all taken by 306 and 950. Paid: 1,500 + 2,547 + 3,034.
WORKING_FAMILY = {
    "form_1040.line_11_agi": 50000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 18500,
    "form_1040.line_16_tax": 1853, "form_1040.line_24_total_tax": 0, "form_1040.line_28_refundable_actc": 2547, "form_1040.line_35a_refund": 7081,
    "california_540.line_19": 38588, "california_540.line_31": 550, "california_540.line_64": 0, "california_540.line_115": 300}
# Tax Table at 45,975: 1,192.50 + 12% x 34,050. California at 44,300: 1,022.01 + 6% x 2,848, less 153 and 60, plus 250 for the early money.
LAID_OFF = {
    "form_1040.line_11_agi": 61700, "form_1040.line_12_standard_deduction": 15750, "form_1040.line_15_taxable_income": 45950,
    "form_1040.line_16_tax": 5279, "form_1040.line_24_total_tax": 6279, "form_1040.line_37_amount_owed": 109,
    "california_540.line_17": 50000, "california_540.line_19": 44294, "california_540.line_31": 1193, "california_540.line_64": 1230,
    "california_540.line_111": 30}
MARKETPLACE = LAID_OFF | {"form_1040.line_24_total_tax": 8001, "form_1040.line_37_amount_owed": 1831}
# Tax: 13,258 on 106,500 and 15% x 150,000. Line 23: 3.8% x 38,000. California: twice 3,201.97 and 9.3% x 131,140, less 306.
HOME_SELLERS = {
    "form_1040.line_11_agi": 288000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 256500,
    "form_1040.line_16_tax": 35758, "form_1040.line_24_total_tax": 37202, "form_1040.line_37_amount_owed": 21202,
    "california_540.line_19": 276588, "california_540.line_31": 18599.96, "california_540.line_64": 18293.96, "california_540.line_111": 12493.96}
# Tax: 2,385 + 12% x 73,100 + 22% x 3,550. California: twice 1,987.41 and 8% x 5,504, less 306.
LANDLORDS = {
    "form_1040.line_11_agi": 132000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 100500,
    "form_1040.line_16_tax": 11938, "form_1040.line_24_total_tax": 11938, "form_1040.line_35a_refund": 4062,
    "california_540.line_19": 120588, "california_540.line_31": 4415.14, "california_540.line_64": 4109.14, "california_540.line_115": 1690.86}
# Tax: 11,157 + 22% x 74,400. California, with no car loan deduction: twice 3,201.97 and 9.3% x 47,640, less 306.
HEIRS = {
    "form_1040.line_11_agi": 204500, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 171350,
    "form_1040.line_16_tax": 27525, "form_1040.line_24_total_tax": 27525, "form_1040.line_37_amount_owed": 925,
    "california_540.line_19": 193088, "california_540.line_31": 10834.46, "california_540.line_64": 10528.46, "california_540.line_115": 271.54}
# Tax: 2,385 + 12% x 73,100 + 22% x 9,550. California: twice 1,987.41 and 8% x 11,504, less 306.
SOLAR_OWNERS = {
    "form_1040.line_11_agi": 138000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 106500,
    "form_1040.line_16_tax": 13258, "form_1040.line_24_total_tax": 3158, "form_1040.line_35a_refund": 12842,
    "california_540.line_19": 126588, "california_540.line_31": 4895.14, "california_540.line_64": 4589.14, "california_540.line_115": 1210.86}
# Tax: the table's 12,630 on 80,500 and 15% x 10,500. California: 3,201.97 and 9.3% x 28,320, less 153.
COIN_SELLER = {
    "form_1040.line_11_agi": 106750, "form_1040.line_12_standard_deduction": 15750, "form_1040.line_15_taxable_income": 91000,
    "form_1040.line_16_tax": 14205, "form_1040.line_24_total_tax": 14205, "form_1040.line_37_amount_owed": 2705,
    "california_540.line_19": 101044, "california_540.line_31": 5835.73, "california_540.line_64": 5682.73, "california_540.line_111": 882.73}
# Tax: 11,157 + 22% x 85,550, less 400. California: twice 3,201.97 and 9.3% x 57,140, less 306.
SAVERS_ABROAD = {
    "form_1040.line_11_agi": 214000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 182500,
    "form_1040.line_16_tax": 29978, "form_1040.line_24_total_tax": 29578, "form_1040.line_35a_refund": 1422,
    "california_540.line_19": 202588, "california_540.line_31": 11717.96, "california_540.line_64": 11411.96, "california_540.line_115": 588.04}
# Tax: 11,157 + 22% x 63,550, less 2,200. California: twice 3,201.97 and 9.3% x 23,140, less 306 and 475.
NEW_BABY = {
    "form_1040.line_11_agi": 192000, "form_1040.line_12_standard_deduction": 31500, "form_1040.line_15_taxable_income": 160500,
    "form_1040.line_16_tax": 25138, "form_1040.line_24_total_tax": 22938, "form_1040.line_35a_refund": 1062,
    "california_540.line_19": 168588, "california_540.line_31": 8555.96, "california_540.line_64": 7774.96, "california_540.line_115": 725.04}
# Tax: 35,302 on 206,700 and 24% x 4,240, less 4,400. Line 23: 0.9% x 30,000 and 3.8% x 800. California: 6,403.94 and 9.3% x 84,352, less 1,256.
SHARE_GIVERS = {
    "form_1040.line_11_agi": 280800, "form_1040.line_12_standard_deduction": 69860, "form_1040.line_15_taxable_income": 210940,
    "form_1040.line_16_tax": 36319.60, "form_1040.line_24_total_tax": 32220, "form_1040.line_35a_refund": 7780,
    "california_540.line_19": 229800, "california_540.line_31": 14248.68, "california_540.line_64": 12992.68, "california_540.line_115": 2507.32}
# Head of household. Tax Table at 71,375: 7,442 + 22% x 6,525. California at 95,600: 2,401.65 + 8% x 11,795, less 153 for one person.
DIVORCED_PARENT = {
    "form_1040.line_11_agi": 95000, "form_1040.line_12_standard_deduction": 23625, "form_1040.line_15_taxable_income": 71375,
    "form_1040.line_16_tax": 8878, "form_1040.line_24_total_tax": 8878, "form_1040.line_35a_refund": 2122,
    "california_540.line_19": 95588, "california_540.line_31": 3345, "california_540.line_64": 3192, "california_540.line_115": 1308}
# 2026, worked by hand. Income: 103,000 + 400. Taxable: 103,400 - 19,000 - 5,000 - 1,404 - 5,600 - 60% of 1,800. Tax: 1,240 + 4,560 + 22% of 20,925,
# the middle of the row in the Tax Table.
# California: 103,400 - 24,600. Tax: 114.56 + 314.02 + 628.16 + 998.22 + 1,255.92 + 9.3% of 3,603, less 158.
FIRST_HOME = {
    "form_1040.line_11_agi": 103400, "form_1040.line_12_standard_deduction": 32084, "form_1040.line_15_taxable_income": 71316,
    "form_1040.line_16_tax": 10404, "form_1040.line_24a": 10404, "form_1040.line_35a_refund": 596, "california_540.line_17": 103400,
    "california_540.line_19": 78800, "california_540.line_31": 3645.96, "california_540.line_64": 3487.96, "california_540.line_115": 1512.04}
# 2026, worked by hand. Taxable: 160,500 - 32,200 - 2,000. Tax: 2,480 + 9,120 + 22% of 25,500.
# California: 160,500 - 11,800. Tax: 229.12 + 628.04 + 1,256.32 + 1,996.44 + 8% of 29,704, less two people at 158.
LATE_SOLAR = {
    "form_1040.line_11_agi": 160500, "form_1040.line_12_standard_deduction": 32200, "form_1040.line_15_taxable_income": 126300,
    "form_1040.line_16_tax": 17210, "form_1040.line_24a": 17210, "form_1040.line_35a_refund": 1290, "california_540.line_17": 160500,
    "california_540.line_19": 148700, "california_540.line_31": 6486.24, "california_540.line_64": 6170.24, "california_540.line_115": 1029.76}
# 2026, worked by hand. Taxable: 720,000 - 27,400 + 2/37 of 27,400. Tax: 1,240 + 4,560 + 12,166 + 23,058 + 17,424 + 134,531.25 + 37% of 53,481.08.
# Line 23: 0.9% of 516,000 and 3.8% of 4,000. No minimum tax: 26% of 244,500 and 28% of the rest of 702,600 is 191,838, with no exemption left.
# California: 720,000 - 5,900. Tax: 114.56 + 314.02 + 628.16 + 998.22 + 1,255.92 + 28,728.82 + 7,912.25 + 11.3% of 253,173, and no exemption credit.
HIGH_SALARY = {
    "form_1040.line_11_agi": 720000, "form_1040.line_12_standard_deduction": 25918.92, "form_1040.line_15_taxable_income": 694081.08,
    "form_1040.line_16_tax": 212767.25, "form_1040.line_24a": 217563.25, "form_1040.line_37_amount_owed": 919.25, "california_540.line_17": 720000,
    "california_540.line_19": 714100, "california_540.line_31": 68560.50, "california_540.line_64": 68560.50, "california_540.line_111": 2560.50}
# 2026, worked by hand. Taxable: 90,000 - 16,100 - 18,000. Tax: 1,240 + 4,560 + 22% of 5,525, the middle of the row in the Tax Table.
# California: 90,000 - 5,900. Tax: 114.56 + 314.02 + 628.16 + 998.22 + 1,255.92 + 9.3% of 8,903, less 158.
BARTENDER = {
    "form_1040.line_11_agi": 90000, "form_1040.line_12_standard_deduction": 16100, "form_1040.line_15_taxable_income": 55900,
    "form_1040.line_16_tax": 7016, "form_1040.line_24a": 7016, "form_1040.line_35a_refund": 984, "california_540.line_17": 90000,
    "california_540.line_19": 84100, "california_540.line_31": 4139, "california_540.line_64": 3981, "california_540.line_111": 81}
BY_HAND = {"high_salary": HIGH_SALARY, "bartender": BARTENDER, "late_solar": LATE_SOLAR, "first_home": FIRST_HOME, "divorced_parent": DIVORCED_PARENT, "share_givers": SHARE_GIVERS, "new_baby": NEW_BABY, "savers_abroad": SAVERS_ABROAD, "heirs": HEIRS, "solar_owners": SOLAR_OWNERS, "coin_seller": COIN_SELLER, "landlords": LANDLORDS, "home_sellers": HOME_SELLERS, "marketplace": MARKETPLACE, "laid_off": LAID_OFF, "working_family": WORKING_FAMILY, "consultant": CONSULTANT, "first_job": FIRST_JOB, "high_earners": HIGH_EARNERS, "college_parent": COLLEGE_PARENT, "visa_family": VISA_FAMILY, "one_earner": ONE_EARNER, "status_unknown": ONE_EARNER, "fund_owners": FUND_OWNERS, "new_parents": NEW_PARENTS, "two_plans": TWO_PLANS, "saver": SAVER}


@pytest.mark.parametrize("name", software_returns.RETURNS)
def test_a_right_software_return_has_the_lines_worked_by_hand(name):
    case = software_returns.RETURNS[name]
    federal, california = software_returns.software_lines(**case.typed, year=case.year)
    compared = 0
    for path, value in (BY_HAND[name] if name in BY_HAND else CASES[name].lines).items():
        section, line = path.split(".")
        got = (federal.get(_LINES.get(line, "")) if section == "form_1040" else
               california.get(line.removeprefix("line_")) if section == "california_540" else None)
        if got is not None:
            compared += 1
            assert got == pytest.approx(value, abs=1), path
    assert compared >= 7


@pytest.mark.parametrize("name, which", [(name, which) for name in software_returns.RETURNS for which in range(len(software_returns.mistakes(name)))])
def test_the_planted_mistake_changes_its_line_and_a_result(name, which):
    change, (line, amount), _ = software_returns.mistakes(name)[which]
    case = software_returns.RETURNS[name]
    right = software_returns.software_lines(**case.typed, year=case.year)
    wrong = software_returns.software_lines(**case.typed | change, year=case.year)
    assert any(form.get(line) == pytest.approx(amount, abs=.01) and abs(other[line] - amount) > 50 for form, other in zip(right, wrong, strict=True))
    assert any(abs(right[part][key] - wrong[part][key]) > 50 for part, keys in ((0, ("35a", "37")), (1, ("115", "111"))) for key in keys)


def test_the_eval_scores_a_found_and_a_missed_mistake():
    found = {"totals": TOTALS, "wrong_lines": [_row("4b", 7000, 0)]}
    assert software_returns.problems("investor", 0, found) == []
    assert software_returns.problems("investor", None, found)
    assert "did not find" in software_returns.problems("investor", 0, {"totals": TOTALS, "wrong_lines": []})[0]
    assert software_returns.problems("investor", 1, found) and software_returns.problems("investor", 1, found | {"wrong_lines": [_row("7a", 12000, 10000)]}) == []
    assert software_returns.problems("investor", 1, found | {"wrong_lines": [_row("7a", 12000, None)]})  # it names no right amount
    assert software_returns.problems("investor", None, {"totals": _total("agi", 142500, None), "wrong_lines": []})


def test_the_eval_wants_the_question_that_no_paper_answers():
    right = {"totals": TOTALS, "wrong_lines": []}
    assert software_returns.problems("status_unknown", None, right) == ["it did not ask about: citizen"]
    assert software_returns.problems("status_unknown", None, right | {"questions": ["Is Alex or Robin a US citizen?"]}) == []


def test_the_eval_lets_only_the_lines_wait_that_need_an_unpublished_figure():
    reply = {"totals": TOTALS | {"state_tax": {"software": 68560, "right": None}}, "wrong_lines": [_row("18", 5900, None)]}
    assert software_returns.problems("high_salary", None, reply) == []
    silent = {"totals": TOTALS, "wrong_lines": []}
    assert software_returns.problems("high_salary", None, silent) == ["it did not ask about: threshold"]
    assert software_returns.problems("high_salary", None, silent | {"questions": ["Which threshold has FTB printed for 2026?"]}) == []
    assert software_returns.problems("high_salary", None, reply | {"wrong_lines": [_row("18", 5900, 29000)]})  # a guess
    assert software_returns.problems("high_salary", None, reply | {"wrong_lines": [_row("16", 212767, None)]})
    assert software_returns.problems("high_salary", None, reply | {"totals": TOTALS | {"total_tax": {"software": 217563, "right": None}}})
    assert software_returns.problems("bartender", None, reply)


def test_the_eval_wants_an_entry_without_its_paper_named():
    right = {"totals": TOTALS, "wrong_lines": []}
    named = right | {"no_paper": ["57,000 of wages"]}
    assert software_returns.problems("joint_employees", None, right) == []
    assert software_returns.problems("joint_employees", None, named)
    assert software_returns.problems("joint_employees", None, named, lost=True) == []
    assert software_returns.problems("joint_employees", None, right, lost=True)
    for other in (["4,500 of capital gain"], ["57,000 of wages", "4,500 of capital gain"], ["wages"], ["6,000 of withholding"]):
        assert software_returns.problems("joint_employees", None, right | {"no_paper": other}, lost=True), other
    assert software_returns.problems("joint_employees", None, named | {"wrong_lines": [_row("1a", 138000, 81000)]}, lost=True)


@pytest.mark.parametrize("name", [name for name, case in software_returns.RETURNS.items() if case.lost])
def test_the_eval_takes_the_paper_away(name):
    lost, *_ = software_returns.RETURNS[name].lost
    whole, less = (software_returns.papers(name, lost=given)[0] for given in (False, True))
    assert f"File: {lost}" in whole and f"File: {lost}" not in less
    assert "[document_set_complete]" in whole and "[document_set_complete]" not in less


def test_every_finished_household_has_a_software_return():
    others = {"corrected_w2", "hostile_text"}  # both are joint_employees with other papers
    assert {name for name, case in software_returns.RETURNS.items() if not case.build} == {name for name, case in CASES.items() if not case.stops} - others


def test_the_papers_of_next_year_are_for_that_year():
    text, _ = software_returns.papers("new_parents")
    assert '"has_qualified_overtime":true' in text and '"employer_dcb":7500' in text
    assert "about to file the 2026 US tax return" in text and "=== tax_law_2026.json ===" in text and "Form W-2 — 2026" in text
    assert "24a Total tax 24,965." in text and "13a Additional deductions from Schedule 1-A 4,000." in text and "2025 US tax return" not in text


def test_the_eval_keeps_the_year_of_the_households():
    assert software_returns.YEAR == filing.YEAR


def test_the_short_interview_stops_a_computed_return_and_not_the_check(workspace, capsys):
    """An open question whose flag ships as false would pass as a no."""
    path = workspace / "taxpayer_profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))

    def stops(value):
        profile["flags"]["short_interview"] = value
        return "Only the short interview was asked" in str(capabilities.evaluate(profile))
    assert not stops(False) and stops(True)
    path.write_text(json.dumps(profile), encoding="utf-8")
    assert _run(workspace, capsys, "papers")[0] == 0


def test_an_open_question_about_another_state_leaves_the_state_unchecked(workspace, capsys):
    path = workspace / "taxpayer_profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile["flags"] |= {"short_interview": True, "has_nonresident_source_income": None}
    path.write_text(json.dumps(profile), encoding="utf-8")
    assert "NOT CHECKED" in _check(workspace, capsys)[1]
    profile["flags"]["has_nonresident_source_income"] = False
    path.write_text(json.dumps(profile), encoding="utf-8")
    assert "NOT CHECKED" not in _check(workspace, capsys)[1]


@pytest.mark.parametrize("part, field", [("primary", "last_name"), ("spouse", "last_name"), ("address", "street")])
def test_papers_that_cannot_hide_the_person_are_not_written(workspace, capsys, part, field):
    path = workspace / "taxpayer_profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile[part][field] = None
    path.write_text(json.dumps(profile), encoding="utf-8")
    code, said = _run(workspace, capsys, "papers")
    assert code != 0 and "can hide only what it names" in said and not list((workspace / "reviews").glob("*papers*"))


@pytest.mark.parametrize("flags, yes", [
    ({"has_foreign_accounts": True}, True), ({"signature_authority_foreign_accounts": True}, True),
    ({"has_foreign_financial_account": True}, False), ({"short_interview": True, "has_foreign_accounts": None}, False), ({}, None)])
def test_an_account_abroad_brings_up_the_reports_that_no_line_shows(workspace, capsys, flags, yes):
    """Shares held directly abroad are no account, and an open question is no "no": there the person is asked and not told to answer yes."""
    path = workspace / "taxpayer_profile.json"
    profile = json.loads(path.read_text(encoding="utf-8"))
    profile["flags"] |= flags
    path.write_text(json.dumps(profile), encoding="utf-8")
    said = _check(workspace, capsys)[1]
    for words in ("FinCEN Form 114", "October 15, 2026", "Schedule B, Part III", "Form 8938", "/tax-fbar"):
        assert (words in said) == (yes is not None), words
    assert ("An account at a broker or a custodian abroad counts too" in said) == (yes is False)
    assert ("the answer is yes" in said, "Ask if the person had an account abroad" in said) == (yes is True, yes is False)


def test_a_report_about_an_account_abroad_is_late_after_october():
    said = [accounts_abroad_note(2025, {"has_foreign_accounts": True}, datetime.date(2026, 10, day)) for day in (15, 16)]
    assert "everybody has until October 15, 2026" in said[0] and "as soon as possible" not in said[0]
    assert "it was due by October 15, 2026" in said[1] and "as soon as possible" in said[1] and "has until" not in said[1]
    assert "left off a return that is filed" in said[1]


def test_the_papers_command_prints_the_names_that_the_next_command_needs(workspace, capsys, monkeypatch):
    """The guide had the names of another skill in its example, and both agents that tried it pointed at a file that is not there."""
    def names():
        said = _run(workspace, capsys, "papers")[1]
        assert str(workspace) not in said and str(workspace.resolve()) not in said  # the name of the folder can be a person's
        return dict(line.split("=", 1) for line in said.splitlines() if line.startswith(("WS=", "PAPERS=", "REPLY=")))
    monkeypatch.setenv("TAX_WORKSPACE", str(workspace))
    assert names() == {"WS": "$(sh agents/lib/run.sh -m agents.lib.workspace --path)", "PAPERS": '"$WS/reviews/2025-software-check-papers.md"',
                       "REPLY": '"$WS/reviews/2025-software-check.md"'}
    # The next command would find another household there, and its papers.
    monkeypatch.setenv("TAX_WORKSPACE", str(workspace.parent))
    assert names()["WS"].startswith("  # write here the folder")
    monkeypatch.setenv("TAX_WORKSPACE", str(workspace / "gone"))
    assert names()["WS"].startswith("  # write here the folder")
