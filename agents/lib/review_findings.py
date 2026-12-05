#!/usr/bin/env python3
"""Keep advisory review findings bound to their return line and evidence."""

import argparse
import json
import math
import re
import stat
import sys
from pathlib import Path
from typing import Never
from urllib.parse import urlsplit

from agents.lib import material_evidence, receipt
from agents.lib.secure_fs import is_reparse_point, redact, secure_path, write_secure
from agents.lib.tax_law_fetcher import _source_host_authoritative
from agents.lib.workspace import (
    WorkspaceBusy,
    WorkspaceError,
    add_workspace_argument,
    resolve_under_workspace,
    resolve_workspace,
    workspace_lock,
)

_OUTCOMES = ("open", "cleared")
_DIGEST = re.compile(r"[a-f0-9]{64}")


class ReviewFindingError(ValueError):
    """The finding or its workspace inputs are invalid."""


def _snapshot(workspace: Path) -> tuple[dict, int, str]:
    result_path = resolve_under_workspace("result.json", workspace)
    if not stat.S_ISREG(result_path.stat().st_mode):
        raise ReviewFindingError("result.json must be a regular file")
    raw = result_path.read_bytes()
    result = json.loads(raw, object_pairs_hook=material_evidence._distinct_keys)
    meta = result.get("meta") if isinstance(result, dict) else None
    year = meta.get("tax_year") if isinstance(meta, dict) else None
    if type(year) is not int or not 2000 <= year <= 2099:
        raise ReviewFindingError("result.json needs a covered tax year in meta.tax_year")
    return result, year, receipt._sha256(raw)


def _safe_text(value: object) -> bool:
    return (
        isinstance(value, str)
        and value == value.strip()
        and value.isprintable()
        and redact(value) == value
    )


def _validate_line_value(value: object) -> None:
    if isinstance(value, (dict, list)):
        raise ReviewFindingError("The return line needs a single value")
    if isinstance(value, float) and not math.isfinite(value):
        raise ReviewFindingError("The return line needs a finite value")
    if isinstance(value, str) and redact(value) != value:
        raise ReviewFindingError("The return line contains a sensitive identifier")


def _line_value(result: dict, line: str) -> object:
    node: object = result
    for part in line.split("."):
        if isinstance(node, dict) and part and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isascii() and part.isdecimal() and int(part) < len(node):
            node = node[int(part)]
        else:
            raise ReviewFindingError("The recorded return line is missing from result.json")
    _validate_line_value(node)
    return node


def _store_path(workspace: Path, year: int) -> Path:
    reviews = workspace / "reviews"
    path = reviews / f"{year}-findings.json"
    if is_reparse_point(reviews) or is_reparse_point(path):
        raise ReviewFindingError("The reviews directory and findings store must be local paths")
    return path


def _evidence_digests(workspace: Path, names: list[str], store: Path) -> dict[str, str]:
    evidence = {}
    for name in names:
        path = material_evidence._dependency(workspace, name)
        canonical = path.relative_to(workspace).as_posix()
        material_evidence._source_path(canonical)
        if canonical.casefold() == store.relative_to(workspace).as_posix().casefold():
            raise ReviewFindingError("The findings store cannot be its own evidence")
        if not path.is_file():
            raise ReviewFindingError("Evidence must name an existing regular workspace file")
        evidence[canonical] = receipt._file_digest(path)
    return evidence


def _validate_finding(finding_id: str, finding: dict) -> None:
    if not (_safe_text(finding_id) and _safe_text(finding["line"])):
        raise ReviewFindingError("A finding needs a safe, nonempty ID and return line")
    rule = finding["rule"]
    if (
        not _safe_text(rule)
        or not _source_host_authoritative(rule)
        or urlsplit(rule).scheme != "https"
        or urlsplit(rule).username is not None
    ):
        raise ReviewFindingError("The rule needs an HTTPS primary source")
    discrepancy = finding["discrepancy"]
    if discrepancy is not None and not _safe_text(discrepancy):
        raise ReviewFindingError("The discrepancy needs safe, nonempty text")
    effect = finding["dollar_effect"]
    if effect is not None and (
        type(effect) not in (int, float) or not math.isfinite(effect)
    ):
        raise ReviewFindingError("The dollar effect needs a finite number")
    if finding["outcome"] not in _OUTCOMES:
        raise ReviewFindingError("The outcome must be open or cleared")
    if finding["outcome"] == "open" and discrepancy is None:
        raise ReviewFindingError("An open finding needs a discrepancy")
    evidence = finding["evidence_sha256"]
    if finding["outcome"] == "cleared" and not evidence:
        raise ReviewFindingError("A cleared finding needs evidence")
    if not isinstance(evidence, dict) or not all(
        _safe_text(name) and isinstance(digest, str) and _DIGEST.fullmatch(digest)
        for name, digest in evidence.items()
    ):
        raise ReviewFindingError("The finding needs valid evidence digests")
    digest = finding["recorded_result_sha256"]
    if not isinstance(digest, str) or not _DIGEST.fullmatch(digest):
        raise ReviewFindingError("The finding needs a valid result digest")
    _validate_line_value(finding["recorded_line_value"])


def _read_store(path: Path) -> dict[str, dict]:
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            raise ReviewFindingError("The findings store must be a regular file")
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}
    data = json.loads(raw, object_pairs_hook=material_evidence._distinct_keys)
    if (
        not isinstance(data, dict)
        or type(data.get("version")) is not int
        or data["version"] != 1
        or not isinstance(data.get("findings"), dict)
    ):
        raise ReviewFindingError("The findings store must be a version 1 record")
    findings = data["findings"]
    for finding_id, finding in findings.items():
        if not isinstance(finding, dict):
            raise ReviewFindingError("The findings store contains an invalid record")
        _validate_finding(finding_id, finding)
    return findings


def _record(workspace: Path, args: argparse.Namespace) -> None:
    result, year, digest = _snapshot(workspace)
    path = _store_path(workspace, year)
    finding = {
        "line": args.line,
        "rule": args.rule,
        "discrepancy": args.discrepancy,
        "outcome": args.outcome,
        "dollar_effect": args.dollar_effect,
        "recorded_line_value": _line_value(result, args.line),
        "recorded_result_sha256": digest,
        "evidence_sha256": _evidence_digests(workspace, args.evidence, path),
    }
    _validate_finding(args.id, finding)
    findings = _read_store(path)
    findings[args.id] = finding
    path.parent.mkdir(mode=0o700, exist_ok=True)
    secure_path(path.parent)
    write_secure(path, json.dumps({"version": 1, "findings": findings},
                                  indent=2, sort_keys=True, allow_nan=False) + "\n")


def _current_status(workspace: Path, path: Path, result: dict, finding: dict) -> str:
    try:
        current_value = _line_value(result, finding["line"])
        recorded_value = finding["recorded_line_value"]
        if current_value != recorded_value or isinstance(current_value, bool) != isinstance(recorded_value, bool):
            return "reopened"
        recorded_evidence = finding["evidence_sha256"]
        if _evidence_digests(workspace, list(recorded_evidence), path) != recorded_evidence:
            return "reopened"
    except (ReviewFindingError, material_evidence.MaterialEvidenceError, receipt.ReceiptError, OSError):
        return "reopened"
    return finding["outcome"]


def _status(workspace: Path) -> dict:
    result, year, digest = _snapshot(workspace)
    path = _store_path(workspace, year)
    entries = []
    for finding_id, finding in sorted(_read_store(path).items()):
        entries.append({
            "id": finding_id,
            "line": finding["line"],
            "rule": finding["rule"],
            "discrepancy": finding["discrepancy"],
            "dollar_effect": finding["dollar_effect"],
            "evidence_sha256": list(finding["evidence_sha256"].values()),
            "recorded_result_sha256": finding["recorded_result_sha256"],
            "status": _current_status(workspace, path, result, finding),
        })
    return {"tax_year": year, "result_sha256": digest, "findings": entries}


def _print_status(report: dict) -> None:
    print(f"Current result SHA-256: {report['result_sha256']}")
    for finding in report["findings"]:
        effect = finding["dollar_effect"]
        effect_text = "not calculated" if effect is None else f"${effect:,.2f}"
        print(f"{finding['id']}: {finding['status']} ({finding['line']}, {effect_text})")


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        # argparse's normal diagnostic quotes values and unknown arguments.
        self.exit(2, "Invalid review findings arguments. See --help.\n")


def _main(argv: list[str]) -> int:
    parser = _ArgumentParser(prog="agents.lib.review_findings")
    add_workspace_argument(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    record = commands.add_parser("record", help="save an open or cleared finding")
    record.add_argument("--id", required=True)
    record.add_argument("--line", required=True)
    record.add_argument("--rule", required=True)
    record.add_argument("--evidence", action="append", default=[])
    record.add_argument("--outcome", choices=_OUTCOMES, required=True)
    record.add_argument("--discrepancy")
    record.add_argument("--dollar-effect", type=float)
    status = commands.add_parser("status", help="check recorded findings against the current return")
    status.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        workspace = resolve_workspace(args.workspace).resolve()
        if args.command == "record":
            with workspace_lock(workspace, "review_findings"):
                _record(workspace, args)
        else:
            report = _status(workspace)
            if args.json:
                print(json.dumps(report, allow_nan=False))
            else:
                _print_status(report)
    except ReviewFindingError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except WorkspaceBusy:
        print("ERROR: Another run holds this workspace. Wait for it to finish and retry.", file=sys.stderr)
        return 1
    except (ValueError, KeyError, OSError, WorkspaceError,
            material_evidence.MaterialEvidenceError, receipt.ReceiptError):
        print("ERROR: Could not read or write the review findings or their workspace inputs.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
