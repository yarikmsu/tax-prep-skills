"""/tax-verify's short check: a fresh agent gets the documents and the software's return, and needs no computed return."""

import json
import stat

import pytest

from agents.lib import capabilities, review_findings
from evals import ca_filing_2025 as filing
from evals import software_returns
from evals.fixture import _document
from evals.households import CASES
from tests.test_printed_amounts import _scan

RETURN = "return.pdf"
TOTALS = {"agi": 142500, "total_tax": 13933, "state_tax": 4949}


@pytest.fixture
def workspace(tmp_path):
    CASES["joint_employees"].build(tmp_path)
    software_returns.write_software_return(tmp_path / RETURN, "joint_employees", False)
    assert not (tmp_path / "result.json").exists()
    return tmp_path


def _run(workspace, capsys, command, name=RETURN):
    code = review_findings._main(["--workspace", str(workspace), command, "--software", name])
    said = capsys.readouterr()
    return code, said.out + said.err


def _check(workspace, capsys, wrong=(), totals=TOTALS, reply=None, **more):
    block = {"papers": review_findings.papers_mark(workspace, 2025, RETURN), "totals": totals, "wrong_lines": list(wrong)} | more
    (workspace / "reviews").mkdir(exist_ok=True)
    (workspace / "reviews/2025-software-check.md").write_text(reply or f"Checked.\n\n```json\n{json.dumps(block)}\n```\n", encoding="utf-8")
    return _run(workspace, capsys, "compare")


def _row(line, software, right, form="1040"):
    return {"form": form, "line": line, "software": software, "right": right}


# What the agent gets --------------------------------------------------------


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


# What the person is told ----------------------------------------------------


def test_a_right_return_is_called_right_with_its_totals(workspace, capsys):
    code, said = _check(workspace, capsys)
    assert code == 0 and "found no wrong line" in said and "13,933.00" in said
    assert "NOT CHECKED" not in said


def test_each_wrong_line_is_shown_with_its_cause(workspace, capsys):
    code, said = _check(workspace, capsys, [_row("1a", 138000, 140000), _row("64", 4949, 5100, "540")], causes=["A W-2 is left out."],
                        questions=["Was rent paid?"], totals=TOTALS | {"agi": 144500})
    assert code == 0 and "2 wrong lines" in said and "found no wrong line" not in said
    assert "Form 1040 line 1a: 138,000.00 on the software return, 140,000.00 from the check" in said
    assert "A W-2 is left out." in said and "It asks: Was rent paid?" in said


@pytest.mark.parametrize("wrong", [[], [_row("2b", 0, 10)]])
def test_a_total_that_was_not_worked_out_is_not_checked(workspace, capsys, wrong):
    said = _check(workspace, capsys, wrong, TOTALS | {"state_tax": None})[1]
    assert "NOT CHECKED, because it could not work this out: total state tax" in said
    assert "found no wrong line" not in said


def test_a_total_that_the_software_does_not_print_is_no_agreement(workspace, capsys):
    said = _check(workspace, capsys, totals=TOTALS | {"total_tax": 15000})[1]
    assert "NOT CHECKED" in said and "15,000.00" in said and "found no wrong line" not in said


@pytest.mark.parametrize("total, agrees", [(13938, True), (13939, False)])
def test_rounding_is_no_difference(workspace, capsys, total, agrees):
    assert ("found no wrong line" in _check(workspace, capsys, totals=TOTALS | {"total_tax": total})[1]) is agrees


def test_a_return_with_no_state_part_can_be_right(workspace, capsys):
    assert "found no wrong line" in _check(workspace, capsys, totals=TOTALS | {"state_tax": 0})[1]


@pytest.mark.parametrize("more", [{"totals": None}, {"totals": {"agi": 1, "total_tax": 2}}, {"totals": TOTALS | {"agi": "142,500"}},
                                  {"wrong_lines": None}, {"wrong_lines": ["2b"]}, {"wrong_lines": [_row("2b", None, 1)]},
                                  {"totals": TOTALS | {"agi": float("nan")}}])
def test_half_a_reply_is_no_check(workspace, capsys, more):
    code, said = _check(workspace, capsys, **more)
    assert code == 1 and "no block with usable lines" in said


def test_a_reply_without_a_block_is_no_check(workspace, capsys):
    assert _check(workspace, capsys, reply="Everything is right.")[0] == 1


@pytest.mark.parametrize("change", ["software", "answers", "document"])
def test_a_reply_about_other_papers_is_no_check(workspace, capsys, change):
    mark = review_findings.papers_mark(workspace, 2025, RETURN)
    if change == "software":
        software_returns.write_software_return(workspace / RETURN, "joint_employees", True)
    elif change == "answers":
        with (workspace / "answers.md").open("a") as answers:
            answers.write("\n- We paid rent.\n")
    else:
        _document(workspace / "documents/late.pdf", "Form 1099-INT", [("1 Interest income", "900.00")])
    code, said = _check(workspace, capsys, papers=mark)
    assert code == 1 and "other papers" in said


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

_LINES = {"line_1a_wages": "1a", "line_7_capital_gain": "7a", "line_11_agi": "11a", "line_12_standard_deduction": "12e",
          "line_15_taxable_income": "15", "line_16_tax": "16", "line_19_ctc": "19", "line_24_total_tax": "24",
          "line_25a_w2_withholding": "25a", "line_28_refundable_actc": "28", "line_35a_refund": "35a", "line_37_amount_owed": "37"}


@pytest.mark.parametrize("name", software_returns.RETURNS)
def test_a_right_software_return_has_the_lines_worked_by_hand(name):
    federal, california = software_returns.software_lines(**software_returns.RETURNS[name].typed)
    compared = 0
    for path, value in CASES[name].lines.items():
        section, line = path.split(".")
        got = (federal.get(_LINES.get(line, "")) if section == "form_1040" else
               california.get(line.removeprefix("line_")) if section == "california_540" else None)
        if got is not None:
            compared += 1
            assert got == pytest.approx(value, abs=1), path
    assert compared >= 7


@pytest.mark.parametrize("name", software_returns.RETURNS)
def test_the_planted_mistake_changes_its_line_and_a_result(name):
    case = software_returns.RETURNS[name]
    right = software_returns.software_lines(**case.typed)
    wrong = software_returns.software_lines(**case.typed | case.mistake)
    line, amount = case.line
    form = 1 if line in right[1] and line not in {"17"} or name == "job_changer" else 0
    assert right[form][line] == amount != wrong[form][line]
    assert any(abs(right[part][key] - wrong[part][key]) > 100 for part, keys in ((0, ("35a", "37")), (1, ("115", "111"))) for key in keys)


def test_the_eval_scores_a_found_and_a_missed_mistake():
    found = {"totals": TOTALS, "wrong_lines": [_row("4b", 7000, 0)]}
    assert software_returns.problems("investor", True, found) == []
    assert software_returns.problems("investor", False, found)
    assert "did not find" in software_returns.problems("investor", True, {"totals": TOTALS, "wrong_lines": []})[0]
    assert software_returns.problems("investor", False, {"totals": TOTALS | {"agi": None}, "wrong_lines": []})


def test_every_finished_household_has_a_software_return():
    others = {"corrected_w2", "hostile_text", "self_employed"}  # the first two are joint_employees with other papers
    assert set(software_returns.RETURNS) == {name for name, case in CASES.items() if not case.stops} - others


def test_the_eval_keeps_the_year_of_the_households():
    assert software_returns.YEAR == filing.YEAR
