"""The finalization CLI binds both PDFs to one checked return."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from agents.lib import capabilities, filing_package, finalize, material_evidence, receipt
from agents.lib import return_builder, secure_fs, tie_out, workspace as ws
from tests.filing_law import write_synthetic_filing_inputs, write_synthetic_filing_law
from tests.skill_text import skill_text
from tests.test_return_builder import _workspace


@pytest.fixture
def return_workspace(tmp_path, monkeypatch):
    secure_fs.write_secure(tmp_path / "parse_ledger.json", '{"records": []}')
    secure_fs.write_secure(tmp_path / "result.json", json.dumps({
        "meta": {"tax_year": 2025, "filing_status": "MFJ", "limitations": ["Synthetic scope."]},
        "form_1040": {"line_9_total_income": 800, "line_11_agi": 800},
    }))
    write_synthetic_filing_law(tmp_path)
    write_synthetic_filing_inputs(tmp_path)

    # Release the real lock when this test ends instead of holding it in
    # pytest's process after the stand-in CLI exits.
    exit_callbacks = []
    monkeypatch.setattr(ws, "atexit", SimpleNamespace(
        register=lambda callback, *args: exit_callbacks.append((callback, args)),
    ))
    yield tmp_path
    for callback, args in reversed(exit_callbacks):
        callback(*args)


def _run(workspace, *flags):
    return finalize._main(["--workspace", str(workspace), *flags])


def _pair(workspace):
    return (workspace / "Tax_Return_2025_Summary.pdf", workspace / "Tax_Return_2025_Filing_Package.pdf")


def _read_page_one(path):
    import pdfplumber

    with pdfplumber.open(path) as pdf:
        return " ".join((pdf.pages[0].extract_text() or "").split()), pdf.metadata["Keywords"]


def _stand_in_gates(monkeypatch, *, before_record=None, statuses=None):
    calls = []
    statuses = statuses or {}

    def stand_in(name):
        def main(args):
            assert args[0] == "--workspace"
            path = Path(args[1])
            calls.append((name, args[2:]))
            lock = ws.hold_workspace(path, name)
            assert ws._read_lock(lock)["command"] == "finalize"
            if before_record is not None:
                before_record(path, name)
            status = statuses.get(name, 0)
            if status == 0:
                receipt.record(path, name, receipt.PASS)
            return status

        return main

    monkeypatch.setattr(finalize, "GATES", (
        (stand_in("capabilities"), ()),
        (stand_in("return_builder"), ("--check",)),
        (stand_in("tie_out"), ()),
    ))
    return calls


def test_the_gate_order_and_check_only_mode_are_fixed():
    assert finalize.GATES == (
        (capabilities._main, ()),
        (return_builder._main, ("--check",)),
        (tie_out._main, ("--json",)),
    )


def test_cli_runs_the_real_gates_and_releases_the_lock(tmp_path):
    workspace = _workspace(tmp_path, {"line_12_standard_deduction": 30000})
    result_path = workspace / "result.json"
    profile_path = workspace / "taxpayer_profile.json"
    result = json.loads(result_path.read_bytes())
    result["meta"]["limitations"] = ["Synthetic scope."]
    secure_fs.write_secure(result_path, json.dumps(result))
    profile = json.loads(profile_path.read_bytes())
    profile["flags"] = dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
    secure_fs.write_secure(profile_path, json.dumps(profile))
    write_synthetic_filing_law(workspace)

    def cli(module):
        return subprocess.run(
            [sys.executable, "-m", f"agents.lib.{module}", "--workspace", str(workspace)],
            cwd=Path(__file__).resolve().parent.parent, capture_output=True, text=True,
        )

    computed = cli("return_builder")
    assert computed.returncode == 0, computed.stderr
    write_synthetic_filing_inputs(workspace)
    finalized = cli("finalize")
    assert finalized.returncode == 0, finalized.stderr
    assert (workspace / "summaries" / "_tie_out.md").is_file()
    assert not (workspace / ws._LOCK_NAME).exists()
    assert len(list(workspace.glob("*.pdf"))) == 2
    assert set(json.loads((workspace / receipt.RECEIPT_NAME).read_bytes())["gates"]) == set(
        receipt.REQUIRED_GATES
    )


def test_retry_publishes_the_same_two_pdfs_with_the_checked_digest(return_workspace, monkeypatch):
    monkeypatch.delenv("SOURCE_DATE_EPOCH", raising=False)
    calls = _stand_in_gates(monkeypatch)
    assert _run(return_workspace) == 0
    sequence = [("capabilities", []), ("return_builder", ["--check"]), ("tie_out", [])]
    assert calls == sequence
    originals = [path.read_bytes() for path in _pair(return_workspace)]
    digest = hashlib.sha256((return_workspace / "result.json").read_bytes()).hexdigest()
    for path in _pair(return_workspace):
        assert _read_page_one(path)[1] == f"result.json sha256 {digest}; validated"
        if os.name != "nt":
            assert path.stat().st_mode & 0o777 == 0o600
    time.sleep(1.1)
    assert _run(return_workspace) == 0
    assert calls == sequence * 2
    assert [path.read_bytes() for path in _pair(return_workspace)] == originals


@pytest.mark.parametrize("status", [1, 2])
def test_a_failed_gate_stops_the_later_gates_and_preserves_the_pdfs(
        return_workspace, monkeypatch, status):
    calls = _stand_in_gates(monkeypatch, statuses={"return_builder": status})
    for path in _pair(return_workspace):
        secure_fs.write_secure(path, "earlier PDF")
    assert _run(return_workspace, "--draft") == status
    assert calls == [("capabilities", []), ("return_builder", ["--check"])]
    assert [path.read_text() for path in _pair(return_workspace)] == ["earlier PDF", "earlier PDF"]


def test_a_rewritten_result_is_refused_even_when_all_gates_record_pass(
        return_workspace, monkeypatch, capsys):
    def update(path, name):
        if name == "return_builder":
            result_path = path / "result.json"
            data = json.loads(result_path.read_bytes())
            data["form_1040"]["line_9_total_income"] += 0.01
            secure_fs.write_secure(result_path, json.dumps(data))

    calls = _stand_in_gates(monkeypatch, before_record=update)
    assert _run(return_workspace) == 2
    assert len(calls) == 3
    assert "result.json changed" in capsys.readouterr().err
    assert not any(path.exists() for path in _pair(return_workspace))


@pytest.mark.parametrize("have_old_pair", [False, True])
def test_a_failed_second_rename_does_not_leave_half_a_new_pair(
        return_workspace, monkeypatch, have_old_pair):
    _stand_in_gates(monkeypatch)
    summary, package = _pair(return_workspace)
    if have_old_pair:
        secure_fs.write_secure(summary, "previous summary")
        secure_fs.write_secure(package, "previous package")
    replace = os.replace

    def fail_package(source, target):
        if Path(target) == package:
            assert summary.read_bytes().startswith(b"%PDF-")
            raise OSError("synthetic package rename failure")
        return replace(source, target)

    monkeypatch.setattr(secure_fs.os, "replace", fail_package)
    assert _run(return_workspace) == 1
    if have_old_pair:
        assert (summary.read_text(), package.read_text()) == ("previous summary", "previous package")
    else:
        assert not summary.exists() and not package.exists()
    assert not list(return_workspace.glob(".*.tmp*"))


def test_a_live_holder_blocks_finalization_before_any_gate_runs(return_workspace, monkeypatch, capsys):
    calls = _stand_in_gates(monkeypatch)
    command = (
        "import sys\n"
        "from agents.lib.workspace import workspace_lock\n"
        "with workspace_lock(sys.argv[1], 'other run'):\n"
        "    print('ready', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", command, str(return_workspace)],
        cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        assert _run(return_workspace) == 1
        assert "other run" in capsys.readouterr().err
        assert calls == []
        assert not any(path.exists() for path in _pair(return_workspace))
    finally:
        process.stdin.close()
        process.wait(timeout=10)
        process.stdout.close()


def test_after_reclaiming_a_stale_lock_all_gates_verify_before_publication(
        return_workspace, monkeypatch, capsys):
    pid = os.getpid() + 100000
    secure_fs.write_secure(return_workspace / ws._LOCK_NAME, json.dumps({
        "pid": pid, "started": "2025-02-01T12:00:00", "command": "old run",
    }))
    monkeypatch.setattr(ws, "_process_is_alive", lambda _: False)

    def check_abandoned(path, _gate_name):
        assert ws.abandoned_run(path)["pid"] == pid
        assert not any(pdf.exists() for pdf in _pair(path))

    _stand_in_gates(monkeypatch, before_record=check_abandoned)
    assert _run(return_workspace) == 0
    assert "reclaimed a stale workspace lock" in capsys.readouterr().err
    assert not (return_workspace / ws.ABANDONED_NAME).exists()
    assert all(path.is_file() for path in _pair(return_workspace))


def test_an_open_filing_item_refuses_final_but_publishes_explicit_drafts(
        return_workspace, monkeypatch, capsys):
    _stand_in_gates(monkeypatch)
    material_evidence.record(return_workspace, "synthetic_review", "Synthetic review pending", "open", [])
    assert _run(return_workspace) == 2
    assert "Synthetic review pending" in capsys.readouterr().err
    assert not any(path.exists() for path in _pair(return_workspace))
    assert _run(return_workspace, "--draft") == 0
    digest = hashlib.sha256((return_workspace / "result.json").read_bytes()).hexdigest()
    for path in _pair(return_workspace):
        page, keywords = _read_page_one(path)
        assert "NOT VALIDATED" in page and "Synthetic review pending" in page
        assert keywords == f"result.json sha256 {digest}; draft"


@pytest.mark.parametrize("changed", ["taxpayer_profile.json", "result.json"])
def test_changes_during_rendering_refuse_the_pair(return_workspace, monkeypatch, capsys, changed):
    _stand_in_gates(monkeypatch)
    render = filing_package.render_pdf

    def render_then_change(*args, **kwargs):
        path = render(*args, **kwargs)
        changed_file = return_workspace / changed
        secure_fs.write_secure(changed_file, changed_file.read_text() + "\n")
        return path

    monkeypatch.setattr(filing_package, "render_pdf", render_then_change)
    assert _run(return_workspace) == 2
    assert f"{changed} changed" in capsys.readouterr().err
    assert not any(path.exists() for path in _pair(return_workspace))


def test_the_skill_uses_the_pair_finalizer_in_both_export_steps():
    text = skill_text("tax-generate")
    command = "sh agents/lib/run.sh -m agents.lib.finalize"
    summary = text[text.index("### 2."):text.index("### 3.")]
    package = text[text.index("### 4.5."):text.index("### 5.")]
    assert command in summary and command in package


def test_a_return_that_no_second_reader_has_seen_is_named(return_workspace, monkeypatch, capsys):
    from agents.lib import review_findings
    _stand_in_gates(monkeypatch)
    (return_workspace / "reviews").mkdir(exist_ok=True)
    reply = return_workspace / "reviews/2025-second-reader.md"
    secure_fs.write_secure(reply, "")  # what a failed command leaves
    assert _run(return_workspace) == 0
    assert "second reader" in capsys.readouterr().out
    block = {"papers": review_findings.papers_mark(return_workspace, 2025), "lines": {"wages": 1}}
    secure_fs.write_secure(reply, f"```json\n{json.dumps(block)}\n```\n")
    assert _run(return_workspace) == 0
    assert "second reader" not in capsys.readouterr().out
