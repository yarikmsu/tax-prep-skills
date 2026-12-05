"""Advisory review findings follow the exact line and reviewed evidence."""

import hashlib
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib import review_findings
from agents.lib.secure_fs import redact, secure_path, write_secure
from agents.lib.workspace import workspace_lock

_CHARITY = "schedule_a.charitable_deductible"
_EXPENSES = "schedule_c.line_27a_other_expenses"
_RULE = "https://www.irs.gov/publications/p526"
_EVIDENCE = "reviews/contribution-acknowledgment.txt"


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path.resolve()
    secure_path(root)
    result = {
        "meta": {"tax_year": 2025},
        "form_1040": {"line_11_agi": 100_000, "line_1a_wages": 100_000},
        "schedule_a": {"charitable_deductible": 9_000},
        "schedule_c": {"line_27a_other_expenses": 1_000},
    }
    _save_result(root, result)
    reviews = root / "reviews"
    reviews.mkdir(mode=0o700)
    secure_path(reviews)
    write_secure(root / _EVIDENCE, "Synthetic contribution acknowledgment\n")
    return root


def _save_result(workspace, result):
    return write_secure(workspace / "result.json", json.dumps(result) + "\n")


def _result(workspace):
    return json.loads((workspace / "result.json").read_bytes())


def _store(workspace):
    return workspace / "reviews" / "2025-findings.json"


def _invoke(workspace, *args):
    return review_findings._main(["--workspace", str(workspace), *args])


def _record(workspace, *, finding_id="charity", line=_CHARITY, rule=_RULE,
            outcome="cleared", extra=("--evidence", _EVIDENCE)):
    return _invoke(workspace, "record", "--id", finding_id, "--line", line,
                   "--rule", rule, "--outcome", outcome, *extra)


def _report(workspace, capsys):
    assert _invoke(workspace, "status", "--json") == 0
    output = capsys.readouterr()
    assert not output.err
    return json.loads(output.out)


def test_record_refuses_a_concurrent_workspace_writer_and_can_be_retried(workspace):
    second_writer = [
        sys.executable, "-m", "agents.lib.review_findings", "--workspace", str(workspace),
        "record", "--id", "vehicle", "--line", _EXPENSES, "--rule", _RULE,
        "--outcome", "open", "--discrepancy", "no mileage log",
    ]
    with workspace_lock(workspace, "review_findings"):
        refused = subprocess.run(second_writer, capture_output=True, text=True, check=False)
        assert refused.returncode == 1
        assert "another run holds this workspace" in refused.stderr.lower()
        assert not _store(workspace).exists()
        assert _record(workspace) == 0

    subprocess.run(second_writer, capture_output=True, check=True)
    assert set(json.loads(_store(workspace).read_bytes())["findings"]) == {"charity", "vehicle"}


def test_substantiated_unusual_deduction_clears_and_missing_support_stays_open(workspace, capsys):
    # The acknowledged $9,000 is 9% of synthetic AGI. The Schedule C
    # item has an unanswered substantiation question and an assessed $0 effect.
    assert _record(workspace) == 0
    assert _record(workspace, finding_id="vehicle", line=_EXPENSES, outcome="open",
                   extra=("--discrepancy", "no mileage log", "--dollar-effect", "0")) == 0
    assert capsys.readouterr().out == ""
    result_digest = hashlib.sha256((workspace / "result.json").read_bytes()).hexdigest()
    evidence_digest = hashlib.sha256((workspace / _EVIDENCE).read_bytes()).hexdigest()
    stored = json.loads(_store(workspace).read_bytes())
    assert stored["findings"]["charity"]["recorded_line_value"] == 9_000
    assert stored["findings"]["charity"]["evidence_sha256"] == {_EVIDENCE: evidence_digest}
    assert stored["findings"]["charity"]["recorded_result_sha256"] == result_digest
    report = _report(workspace, capsys)
    assert report["tax_year"] == 2025
    assert report["result_sha256"] == result_digest
    assert [row["status"] for row in report["findings"]] == ["cleared", "open"]
    assert report["findings"][0]["evidence_sha256"] == [evidence_digest]
    assert report["findings"][0]["dollar_effect"] is None
    assert report["findings"][1]["dollar_effect"] == 0
    assert report["findings"][1]["discrepancy"] == "no mileage log"
    assert _invoke(workspace, "status") == 0
    output = capsys.readouterr().out
    assert "charity: cleared (schedule_a.charitable_deductible, not calculated)" in output
    assert "vehicle: open (schedule_c.line_27a_other_expenses, $0.00)" in output
    assert _EVIDENCE not in output
    assert "9,000" not in output


@pytest.mark.parametrize(("change", "expected"), [
    ("unrelated", "cleared"),
    ("changed amount", "reopened"),
    ("missing line", "reopened"),
    ("edited evidence", "reopened"),
    ("removed evidence", "reopened"),
    ("numeric representation", "cleared"),
])
def test_status_reopens_only_if_its_line_or_evidence_changed(workspace, capsys, change, expected):
    assert _record(workspace) == 0
    result = _result(workspace)
    if change == "unrelated":
        result["form_1040"]["line_1a_wages"] += 500
    elif change == "changed amount":
        result["schedule_a"]["charitable_deductible"] = 9_500
    elif change == "missing line":
        del result["schedule_a"]["charitable_deductible"]
    elif change == "edited evidence":
        write_secure(workspace / _EVIDENCE, "Changed synthetic evidence\n")
    elif change == "removed evidence":
        (workspace / _EVIDENCE).unlink()
    else:
        result["schedule_a"]["charitable_deductible"] = 9_000.0
    _save_result(workspace, result)
    stored_bytes = _store(workspace).read_bytes()
    report = _report(workspace, capsys)
    item = report["findings"][0]
    assert item["status"] == expected
    assert _store(workspace).read_bytes() == stored_bytes
    if change == "unrelated":
        assert item["recorded_result_sha256"] != report["result_sha256"]


def test_reopened_finding_can_be_recorded_again_after_evidence_review(workspace, capsys):
    assert _record(workspace) == 0
    write_secure(workspace / _EVIDENCE, "Changed synthetic evidence\n")
    assert _report(workspace, capsys)["findings"][0]["status"] == "reopened"
    assert _record(workspace) == 0
    assert [item["status"] for item in _report(workspace, capsys)["findings"]] == ["cleared"]


def test_list_index_is_a_line_and_type_changes_can_reopen(workspace, capsys):
    result = _result(workspace)
    result["schedule_a"]["items"] = [{"eligible": True}]
    _save_result(workspace, result)
    assert _record(workspace, line="schedule_a.items.0.eligible") == 0
    result["schedule_a"]["items"][0]["eligible"] = 1
    _save_result(workspace, result)
    assert _report(workspace, capsys)["findings"][0]["status"] == "reopened"


@pytest.mark.parametrize("kwargs", [
    {"extra": ()},
    {"outcome": "open"},
    {"rule": "http://www.irs.gov/publications/p526"},
    {"rule": "http://example.com"},
    {"rule": "https://www.irs.gov.example.com/publications/p526"},
    {"line": "schedule_a.missing"},
    {"line": "schedule_a"},
    {"extra": ("--evidence", "../x")},
    {"extra": ("--evidence", "reviews/missing")},
])
def test_bad_finding_exits_one_and_leaves_no_store(workspace, capsys, kwargs):
    assert _record(workspace, **kwargs) == 1
    output = capsys.readouterr()
    assert not output.out
    assert output.err.startswith("ERROR: ")
    assert not _store(workspace).exists()


@pytest.mark.parametrize("effect", ["NaN", "Infinity"])
def test_nonfinite_dollar_effect_is_refused_during_validation(workspace, capsys, effect):
    assert _record(workspace, extra=("--evidence", _EVIDENCE, "--dollar-effect", effect)) == 1
    assert "The dollar effect needs a finite number" in capsys.readouterr().err
    assert not _store(workspace).exists()


def test_evidence_cannot_escape_a_workspace_even_if_the_file_exists(workspace):
    child = workspace / "child"
    child.mkdir(mode=0o700)
    secure_path(child)
    _save_result(child, _result(workspace))
    # The acknowledgment exists and would appear valid if the parent traversal
    # were accepted. The findings store must stay absent.
    assert _record(child, extra=("--evidence", f"../{_EVIDENCE}")) == 1
    assert not _store(child).exists()


def test_findings_cannot_be_their_own_evidence(workspace):
    assert _record(workspace) == 0
    path = _store(workspace)
    original = path.read_bytes()
    assert _record(workspace, extra=("--evidence", path.relative_to(workspace).as_posix())) == 1
    assert path.read_bytes() == original


def test_corrupt_store_is_never_overwritten(workspace):
    write_secure(_store(workspace), "{")
    assert _record(workspace) == 1
    assert _store(workspace).read_text() == "{"


@pytest.mark.parametrize("field", ["label", "discrepancy"])
def test_sensitive_text_is_refused_without_echoing_it(workspace, capsys, field):
    identifier = "00" + "0-00-" + "0000"
    assert redact(identifier) != identifier
    if field == "label":
        args = {"finding_id": f"question {identifier}"}
    else:
        args = {"outcome": "open", "extra": ("--discrepancy", f"question {identifier}")}
    assert _record(workspace, **args) == 1
    output = capsys.readouterr()
    assert identifier not in output.out + output.err
    assert not _store(workspace).exists()


def test_hashes_with_redactable_digit_runs_are_reported_verbatim(workspace, capsys, monkeypatch):
    digest = "a" * 20 + "12345" + "6789" + "f" * 35
    assert redact(digest) != digest
    monkeypatch.setattr(review_findings.receipt, "_sha256", lambda _: digest)
    monkeypatch.setattr(review_findings.receipt, "_file_digest", lambda _: digest)
    assert _record(workspace) == 0
    assert _invoke(workspace, "status") == 0
    assert digest in capsys.readouterr().out
    report = _report(workspace, capsys)
    assert report["result_sha256"] == digest
    assert report["findings"][0]["recorded_result_sha256"] == digest
    assert report["findings"][0]["evidence_sha256"] == [digest]


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
def test_reviews_and_findings_are_owner_only(workspace):
    # An existing permissive reviews directory must be tightened as well.
    (workspace / "reviews").chmod(0o755)
    assert _record(workspace) == 0
    assert stat.S_IMODE((workspace / "reviews").stat().st_mode) == 0o700
    assert stat.S_IMODE(_store(workspace).stat().st_mode) == 0o600


def test_module_entrypoint_uses_the_workspace_environment(workspace):
    root = Path(__file__).resolve().parents[1]
    process = subprocess.run(
        [sys.executable, "-m", "agents.lib.review_findings", "status", "--json"],
        cwd=root, env={**os.environ, "TAX_WORKSPACE": str(workspace)},
        capture_output=True, text=True, check=False,
    )
    assert process.returncode == 0
    assert json.loads(process.stdout)["findings"] == []
    assert not process.stderr
    assert not _store(workspace).exists()


_REVIEW_SKILL = Path(__file__).resolve().parents[1] / ".agents" / "skills" / "tax-review"


@pytest.fixture
def review_text():
    return (
        (_REVIEW_SKILL / "SKILL.md").read_text(encoding="utf-8"),
        (_REVIEW_SKILL / "references" / "report-templates.md").read_text(encoding="utf-8"),
    )


@pytest.mark.parametrize("obsolete", [
    "Overall Risk Level",
    "Overall audit risk level",
    "Risk: {low",
    "DIF Score",
    "Audit Trigger Assessment",
    "IRS audit rate {year} by income level",
])
def test_review_procedure_and_template_omit_population_ratings(review_text, obsolete):
    assert obsolete.casefold() not in "\n".join(review_text).casefold()
    frontmatter = review_text[0].split("---", 2)[1]
    assert "audit risk" not in frontmatter.casefold().replace("-", " ")


def test_unusual_figure_prompts_ask_for_evidence_before_recording_a_finding(review_text):
    skill, _ = review_text
    step = skill.split("### 2. IRS Officer Review", 1)[1].split("### 3. EA", 1)[0]
    prompts = step.split("**Unusual-figure prompts**", 1)[1].split("**Information Return Matching", 1)[0]
    questions = [bullet.strip() for bullet in prompts.split("\n- ")[1:]]
    assert len(questions) == 8
    assert all("?" in question for question in questions)
    assert "only if the amount is material or the position remains unsupported" in " ".join(step.split())


def test_eic_remains_an_eligibility_check_and_8867_is_reserved_for_paid_preparers(review_text):
    skill, _ = review_text
    section = skill.split("**EIC eligibility checks.**", 1)[1].split("**International Compliance:", 1)[0]
    checks, scope = section.split("Form 8867 is for paid tax return preparers.", 1)
    assert "8867" not in checks
    assert "i8867" in scope
    assert "Qualifying child" in checks and "Investment income" in checks
    assert "flags.may_qualify_for_eic" in checks
    assert "8867-style" not in skill


def test_findings_table_uses_reported_status_digest_and_all_six_columns(review_text):
    skill, template = review_text
    flat = " ".join(skill.split())
    assert "agents.lib.review_findings status --json" in flat
    assert "result_sha256" in flat
    assert "If the result digest differs from Step 1, reload the return" in flat
    assert "agents.lib.review_findings record" in flat
    assert "Counts of open and reopened findings" in skill.split("### 5. Summary", 1)[1]
    table = template.split("### Findings\n", 1)[1].split("### Information Return Matching", 1)[0]
    header = next(row for row in table.splitlines() if row.startswith("|"))
    assert [cell.strip() for cell in header.strip("|").split("|")] == [
        "Return line", "Rule", "Evidence reviewed", "Open discrepancy", "Dollar effect", "Status",
    ]
    report = template.split("# Tax Return Review", 1)[1]
    assert report.index("Reviewed result SHA-256 `{result_sha256}`") < report.index("### Findings")
    assert "`evidence_sha256`" in template
    assert "not calculated" in table and "{open, cleared, or reopened}" in table


def test_review_prices_supported_income_corrections_with_a_read_only_scenario(review_text):
    skill, _ = review_text
    report_step = skill.split("### 4. Generate Review Report", 1)[1].split("### 4.5.", 1)[0]
    flat = " ".join(report_step.replace("\\", "").split())
    assert "difference that can be modeled as ordinary income" in flat
    assert ("sh agents/lib/run.sh -m agents.lib.scenario --result result.json --year {year} "
            "--no-save other_income={difference}" in flat)
    assert "reported federal tax change for `--dollar-effect`" in flat
    assert "Omit `--dollar-effect` in other cases" in flat
