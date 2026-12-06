"""One source inventory drives intake, tie-out and the receipt."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from agents.lib import parse_records, parse_utils, receipt, tie_out, workspace
from agents.lib.secure_fs import secure_path, write_secure
from evals.ca_filing_2025 import run


def _source(ws: Path, path: str) -> Path:
    path = ws / "documents" / path
    path.parent.mkdir(parents=True, exist_ok=True)
    secure_path(path.parent)
    write_secure(path, f"synthetic source {path.name}\n")
    return path


def _readers(ws: Path) -> list[set[str]]:
    return [
        {row["file"] for row in parse_utils.scan_workspace(str(ws / "documents"))},
        parse_records._documents(ws),
        set(tie_out.list_document_files(ws)),
        set(receipt._documents(ws)),
    ]


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires a Windows privilege")
def test_all_readers_share_supported_and_refused_paths(tmp_path, capsys):
    documents = ("Bank_1099.csv", "Broker.xlsx", "Fidelity_Tax_Summary.csv",
                 "Legacy.xls", "sub/Nested_1099.csv")
    for name in (*documents, "notes.txt", "photo_W2.jpg", ".hidden.csv"):
        _source(tmp_path, name)
    root = tmp_path / "documents"
    (root / "linked.csv").symlink_to(root / "Bank_1099.csv")
    expected = {"documents/" + name for name in documents}
    assert _readers(tmp_path) == [expected] * 4
    entries = workspace.source_inventory(tmp_path).entries
    assert {row.file for row in entries if row.disposition == "refused"} == {
        "documents/notes.txt", "documents/photo_W2.jpg", "documents/linked.csv",
    }
    assert {row.file for row in entries if row.disposition == "ignored"} == {"documents/.hidden.csv"}
    warnings = capsys.readouterr().err
    assert "notes.txt: Unsupported format" in warnings
    assert "photo_W2.jpg: Unsupported format" in warnings
    assert "linked.csv: Symlink or junction" in warnings
    assert "Ignored 1" in warnings


def test_a_dot_directory_is_ignored_by_all_readers(tmp_path, capsys):
    _source(tmp_path, ".cache/private.csv")
    _source(tmp_path, "Bank_1099.csv")
    assert _readers(tmp_path) == [{"documents/Bank_1099.csv"}] * 4
    assert "Ignored 1" in capsys.readouterr().err


def _record(file: str, *, digest=None, skip=None) -> dict:
    return {"doc_id": "source", "file": file, "form_type": "1099-INT", "payer": "Example Bank",
            "person": "primary", "key_boxes": {} if skip else {"taxable_interest": 25},
            **({"skipped": skip} if skip else {"source_sha256": digest})}


def test_nested_source_builds_a_ledger_and_ties_out(tmp_path):
    source = _source(tmp_path, "sub/Nested_1099.csv")
    row, = parse_utils.scan_workspace(str(tmp_path / "documents"))
    assert row["file"] == "documents/sub/Nested_1099.csv"
    parse_records.write_record(tmp_path, _record(row["file"], digest=hashlib.sha256(source.read_bytes()).hexdigest()))
    ledger = tie_out.load_ledger(parse_records.build_ledger(tmp_path))
    result = {"form_1040": {"line_2b_taxable_interest": 25}}
    report = tie_out.evaluate(ledger, result, tie_out.list_document_files(tmp_path))
    assert report.missing_records == report.phantom_files == ()
    assert not report.failed
    assert tie_out._source_outcomes(ledger, receipt.gate_inputs(tmp_path, "tie_out")) == ({}, ())


def test_scanned_paths_survive_ledger_tie_out_and_receipt_on_the_host(tmp_path):
    files = {"documents/W2_Acme.csv": ("W-2", {"wages": 123}),
             "documents/sub/1099.csv": ("1099-INT", {"taxable_interest": 25})}
    for name in files:
        _source(tmp_path, name.removeprefix("documents/"))
    for row in parse_utils.scan_workspace(str(tmp_path / "documents")):
        form_type, boxes = files[row["file"]]
        digest = hashlib.sha256(Path(row["path"]).read_bytes()).hexdigest()
        record = _record(row["file"], digest=digest)
        record.update(doc_id=Path(row["filename"]).stem, form_type=form_type, key_boxes=boxes)
        parse_records.write_record(tmp_path, record)

    ledger = tie_out.load_ledger(parse_records.build_ledger(tmp_path))
    result = {"form_1040": {"line_1a_wages": 123, "line_2b_taxable_interest": 25}}
    report = tie_out.evaluate(ledger, result, tie_out.list_document_files(tmp_path))
    assert report.missing_records == report.phantom_files == ()
    assert not report.failed
    captured = receipt.gate_inputs(tmp_path, "tie_out")
    assert receipt._entry_key("documents/sub/1099.csv") in captured
    assert tie_out._source_outcomes(ledger, captured) == ({}, ())

    if os.name == "nt":
        # The former native-path string conversion is the Windows regression.
        native_paths = [str(Path(name)) for name in files]
        legacy = tie_out.evaluate(ledger, result, native_paths)
        assert legacy.missing_records and legacy.phantom_files and legacy.failed


@pytest.mark.parametrize("skipped", [False, True])
def test_an_unsupported_file_blocks_build_and_actual_tie_out(tmp_path, skipped):
    secure_path(tmp_path)
    _source(tmp_path, "notes.txt")
    records = [_record("documents/notes.txt", skip="informational only")] if skipped else []
    for record in records:
        parse_records.write_record(tmp_path, record)
    with pytest.raises(parse_records.ParseRecordError, match="notes.txt: Unsupported format"):
        parse_records.build_ledger(tmp_path)
    ledger = {"records": records}
    inventory = workspace.source_inventory(tmp_path)
    diagnostics = tuple(entry.diagnostic() for entry in inventory.refused)
    assert tie_out.evaluate(tie_out.load_ledger(ledger), {}, inventory.documents, refused_documents=diagnostics).failed
    write_secure(tmp_path / "parse_ledger.json", json.dumps(ledger))
    write_secure(tmp_path / "result.json", "{}")
    output = run(tmp_path, "tie_out", "--json", expected=2)
    report = json.loads(output)
    assert report["failed"]
    assert len(report["refused_documents"]) == 1
    assert "notes.txt: Unsupported format" in report["refused_documents"][0]
    assert "notes.txt: Unsupported format" in (tmp_path / "summaries" / "_tie_out.md").read_text(encoding="utf-8")


def test_a_new_refused_source_invalidates_a_pass_receipt(tmp_path):
    receipt.record(tmp_path, "tie_out", receipt.PASS)
    assert receipt.verify(tmp_path, required=("tie_out",), material=False).valid
    _source(tmp_path, "notes.txt")
    report = receipt.verify(tmp_path, required=("tie_out",), material=False)
    assert not report.valid
    assert any("notes.txt appeared" in reason for reason in report.reasons)


def test_refused_directory_names_stay_out_of_diagnostics(tmp_path, monkeypatch, capsys):
    _source(tmp_path, "tracked-as-identifier/source.csv")
    monkeypatch.setattr(workspace, "names_an_identifier", lambda name: name == "tracked-as-identifier")
    assert _readers(tmp_path) == [set()] * 4
    message = capsys.readouterr().err
    assert "[REDACTED]" in message
    assert "tracked-as-identifier" not in message
