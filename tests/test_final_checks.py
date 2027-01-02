"""The last check of a return, from the command line: a wrong input gives no PDF.

Each case builds a whole invented workspace, runs the same commands as `/tax-compute` and `/tax-generate`, and asks one
question: does `finalize` publish the two PDFs? A check that only `parse_records` or only one gate makes is not enough here.
"""
import copy
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from agents.lib import capabilities, parse_records, receipt, secure_fs
from agents.lib import return_builder as RB
from tests.filing_law import pin_synthetic_law, write_synthetic_filing_inputs, write_synthetic_filing_law
from tests.skill_text import skill_text
from tests.test_return_builder import _workspace

REPO = Path(__file__).resolve().parent.parent


def read(path):
    return json.loads(path.read_bytes())


def save(path, values):
    secure_fs.write_secure(path, json.dumps(values))


def cli(workspace, module, *args):
    return subprocess.run(["sh", "agents/lib/run.sh", "-m", f"agents.lib.{module}", "--workspace", str(workspace), *args],
                          capture_output=True, text=True, cwd=REPO)


def make(root, *, amounts=None, boxes=None, rows=None, form=None, section=None, flags=None, law_changes=None, profile_changes=None,
         state=None, state_law=None):
    """A joint 2025 return of one paper, built and ready for the final check."""
    workspace = _workspace(root, {"line_12_standard_deduction": 30000, **(form or {})}, extra=section)
    secure_fs.secure_path(workspace)
    result = read(workspace / "result.json")
    result["meta"].update(tax_year=2025, limitations=["Synthetic test"])
    save(workspace / "result.json", result)
    profile, law = read(workspace / "taxpayer_profile.json"), read(workspace / "tax_law_2026.json")
    screening = dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
    profile.update(tax_year=2025, flags=screening, **(profile_changes or {}))
    if state:
        profile["address"] = {"state": state}
        screening.update({rule.flag: False for rule in capabilities._RULES_BY_ID.values() if rule.state == state})
        law["state"] = state_law
    screening.update(flags or {})
    save(workspace / "taxpayer_profile.json", profile)
    save(workspace / "tax_law_2025.json", law)
    law = write_synthetic_filing_law(workspace)
    if law_changes:
        law_changes(law)
        save(workspace / "tax_law_2025.json", pin_synthetic_law(law))

    amounts = amounts or {"taxable_interest": 110000}
    document = workspace / "documents" / "synthetic.csv"
    rows = rows or [*amounts.items()]
    secure_fs.write_secure(document, "Category,Amount\n" + "".join(f"{label},{amount:.2f}\n" for label, amount in rows))
    digest = hashlib.sha256(document.read_bytes()).hexdigest()
    record = {"doc_id": "d0", "file": "documents/synthetic.csv", "payer": "synthetic", "person": "primary", "key_boxes": amounts,
              "source_sha256": digest, "form_type": "synthetic information return", "second_read": {"source_sha256": digest, "amounts": amounts}}
    if boxes:
        record.update(form_type="1099-INT", boxes=boxes)
    parse_records.write_record(workspace, record)
    for command in (("parse_records", "--build-ledger"), ("return_builder",)):
        done = cli(workspace, *command)
        assert done.returncode == 0, done.stderr
    write_synthetic_filing_inputs(workspace)
    return workspace


def published(workspace):
    """Whether the final package came out, and why not: `finalize` names the gate, and the gate names the reason."""
    done = cli(workspace, "finalize")
    assert done.returncode in (0, 2), done.stderr
    pdfs = list(workspace.glob("*.pdf"))
    assert len(pdfs) == (0 if done.returncode else 2)
    if not done.returncode:
        assert receipt.verify(workspace, for_filing=True).valid
        return True, ""
    return False, done.stderr + cli(workspace, "return_builder", "--check").stderr


OVERTIME = {"overtime_cap": {"mfj": 16000}, "tips_overtime_phaseout_start": {"mfj": 150000}}
SENIOR = {"senior_amount_per_person": 6000, "senior_phaseout_start": {"mfj": 150000}}


@pytest.mark.parametrize("line_13b, good", [(0, False), (8000, True)])
def test_the_overtime_deduction_reaches_line_13b(tmp_path, line_13b, good):
    workspace = make(
        tmp_path, law_changes=lambda law: law["federal"].update(schedule_1a=OVERTIME), flags={"has_qualified_overtime": True},
        amounts={"wages": 115000, "federal_withholding_w2": 13000, "qualified_overtime_premium": 8000},
        form={"line_13b_schedule_1a_deductions": line_13b},
        section={"schedule_1a": {"overtime": {"raw": 8000, "allowed": 8000}, "senior": {"allowed": 0}, "total": 8000}})
    done, said = published(workspace)
    assert done is good, said
    assert good or "line_13b_schedule_1a_deductions holds 0.00" in said and "add up to 8,000.00" in said


@pytest.mark.parametrize("line_13b, good", [(0, False), (6000, True)])
def test_the_deduction_for_age_65_reaches_line_13b(tmp_path, line_13b, good):
    """No paper shows it, so the tie-out has nothing to ask about."""
    workspace = make(
        tmp_path, law_changes=lambda law: law["federal"].update(schedule_1a=SENIOR, additional_standard_deduction={"married": 1600}),
        flags={"age_65_plus_primary": True}, form={"line_12_standard_deduction": 31600, "line_13b_schedule_1a_deductions": line_13b}, section={"schedule_1a": {"senior": {"allowed": 6000}, "total": 6000}})
    done, said = published(workspace)
    assert done is good, said
    assert good or "add up to 6,000.00" in said


@pytest.mark.parametrize("claimed, raw, itemizes, year, good", [
    (0, 1000, False, 2026, False), (1000, 1000, False, 2026, True), (0, 5000, False, 2026, False), (2000, 5000, False, 2026, True),
    (400, 1000, False, 2026, False), (0, 0, False, 2026, True), (0, 1000, True, 2026, True), (0, 1000, False, 2025, True)])
def test_the_gifts_beside_the_standard_deduction_reach_line_13c(claimed, raw, itemizes, year, good):
    result = {"form_1040": {"line_13c_charitable_non_itemizer": claimed}, "charitable_non_itemizer": {"raw": raw}, "schedule_a": {"use_itemized": itemizes}}
    law = {"federal": {"charitable_non_itemizer": {"amount": 1000, "joint_amount": 2000}}}
    if good:
        RB._check_line_13c(result, "MFJ", law, year)
    else:
        with pytest.raises(RB.Blocked, match="line_13c_charitable_non_itemizer holds"):
            RB._check_line_13c(result, "MFJ", law, year)


def test_gifts_that_were_worked_out_without_their_input_are_not_passed_over():
    """The function returns `allowed` and not `raw`, so an agent that copies only its answer leaves `raw` at 0."""
    result = {"form_1040": {}, "charitable_non_itemizer": {"allowed": 1000, "raw": 0}}
    with pytest.raises(RB.Blocked, match="copy `allowed` to the line"):
        RB._check_line_13c(result, "MFJ", {"federal": {}}, 2026)


def test_a_schedule_1a_total_without_its_parts_is_not_passed_over():
    result = {"form_1040": {"line_13b_schedule_1a_deductions": 0}, "schedule_1a": {"total": 8000, "overtime": {"allowed": 0, "raw": 0}}}
    with pytest.raises(RB.Blocked, match="its `total` is 8,000.00"):
        RB._check_schedule_1a(result, {"line_11_agi": 90000}, {"flags": {}}, {"federal": {}}, "MFJ", 2025)


def test_gifts_without_the_limit_of_the_year_are_not_passed_over():
    result = {"form_1040": {}, "charitable_non_itemizer": {"raw": 1000}}
    with pytest.raises(RB.Blocked, match="unfetched"):
        RB._check_line_13c(result, "MFJ", {"federal": {}}, 2026)


@pytest.mark.parametrize("corrected, good", [({}, True), ({"Box 3": 5300}, False), ({"Box 1": 9400}, False)], ids=["as read", "a box was missed", "a box was misread"])
def test_a_box_corrected_after_the_ledger_stops_the_final_package(tmp_path, corrected, good):
    """Box 3 is interest too. The ledger does not hold the boxes, so it still agrees with the amounts of the record."""
    workspace = make(tmp_path, amounts={"taxable_interest": 8400}, boxes={"Box 1": 8400}, rows=[("Box 1", 8400), ("Box 3", 5300)],
                     form={"line_8_schedule1_other": 65000})
    _, record = parse_records.read_records(workspace)[0]
    record["boxes"].update(corrected)
    parse_records.write_record(workspace, record)
    assert cli(workspace, "parse_records", "--check").returncode == (0 if good else 2)
    done, said = published(workspace)
    assert done is good, said
    assert good or "the box of taxable_interest" in said and "--build-ledger" in said


def test_the_receipt_sees_the_corrected_box_without_a_new_run_of_the_gates(tmp_path):
    workspace = make(tmp_path, amounts={"taxable_interest": 8400}, boxes={"Box 1": 8400}, rows=[("Box 1", 8400), ("Box 3", 5300)],
                     form={"line_8_schedule1_other": 65000})
    assert published(workspace)[0]
    _, record = parse_records.read_records(workspace)[0]
    later = copy.deepcopy(record)
    later["boxes"]["Box 3"] = 5300
    parse_records.write_record(workspace, later)
    report = receipt.verify(workspace, for_filing=True)
    assert not report.valid and any("the box of taxable_interest" in reason for reason in report.reasons)


@pytest.mark.parametrize("box", ["nan", "inf", float("nan")])
def test_a_box_that_is_no_number_agrees_with_nothing(box):
    assert parse_records._number_of(box) is None


@pytest.mark.parametrize("year, good", [(2025, True), (2026, False), (None, False)], ids=["the return's own", "another year", "no return yet"])
def test_the_year_of_a_form_is_held_to_the_computed_return(tmp_path, year, good):
    """In January the profile is already for the new year, and the finished return of last year is still here."""
    (tmp_path / "documents").mkdir()
    (tmp_path / "documents/w2.csv").write_text("Box 1,5\n", encoding="utf-8")
    parse_records.write_record(tmp_path, {"doc_id": "w2", "file": "documents/w2.csv", "payer": "synthetic", "person": "primary", "form_type": "W-2",
                                          "key_boxes": {"wages": 5}, "boxes": {"Tax year": 2025, "1": 5}})
    save(tmp_path / "taxpayer_profile.json", {"tax_year": 2026})
    if year:
        save(tmp_path / "result.json", {"meta": {"tax_year": year}})
    ledger = parse_records.load_ledger(parse_records.build_ledger(tmp_path))
    assert ("it is a form for 2025" in parse_records.ledger_drift(tmp_path, ledger)) is not good


def test_the_bond_rates_say_that_they_go_the_other_way():
    for file in (".agents/skills/tax-compute/references/income-and-agi.md", ".agents/skills/tax-setup/references/interview-income.md",
                 "agents/templates/taxpayer_profile_template.json"):
        assert "DOLLARS FOR ONE UNIT of the currency" in " ".join((REPO / file).read_text(encoding="utf-8").split()), file


def test_every_guide_says_to_divide_by_the_exchange_rate():
    """The IRS table prints units of the currency for one dollar. An example of dollars for one euro made 1,000 euro $886 and not $1,129."""
    parse, fetch = (" ".join(text.split()) for text in (
        skill_text("tax-parse"), (REPO / ".agents/skills/tax-setup/references/tax-law-fetch.md").read_text(encoding="utf-8")))
    template = json.loads((REPO / "agents/templates/result_template.json").read_text(encoding="utf-8"))["meta"]["_note_exchange_rates"]
    assert "DIVIDE each by the exchange rate" in parse and "Never multiply by it" in parse
    assert "units of the currency for ONE dollar" in fetch and "DIVIDED" in fetch
    assert "units of the currency for one US dollar" in template and "divided" in template
    for text in (parse, fetch, template):
        assert "1.08" not in text
