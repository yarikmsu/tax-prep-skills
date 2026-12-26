#!/usr/bin/env python3
"""Run the three validation gates and publish a paired summary and filing package."""

from __future__ import annotations

import argparse
from contextlib import nullcontext, redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))

from agents.lib import capabilities, filing_package, pdf_render, receipt  # noqa: E402
from agents.lib import return_builder, secure_fs, tie_out  # noqa: E402
from agents.lib.rollover import RolloverError  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError, add_workspace_argument, hold_workspace, resolve_under_workspace, resolve_workspace,
)


GATES = (
    (capabilities._main, ()),
    (return_builder._main, ("--check",)),
    (tie_out._main, ("--json",)),
)


class FinalizationRefused(Exception):
    """A gate or a change to the checked inputs prevented publishing."""


def _verified_return(workspace: Path, path: Path, raw: bytes) -> receipt.VerifyReport:
    checked = receipt.verify(workspace, for_filing=True, result_bytes=raw)
    mismatch = receipt.covers_result(workspace, path, contents=raw)
    if mismatch:
        return receipt.VerifyReport(
            False, [*checked.reasons, mismatch], checked.notes, checked.disclosures,
            filing_law=checked.filing_law,
        )
    return checked


def _file_version(stat: os.stat_result) -> tuple[int, ...]:
    return (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)


def _require_current_result(path: Path, original: os.stat_result) -> None:
    """Check for edits from outside the toolkit without re-reading the return."""
    try:
        current = path.stat()
    except FileNotFoundError:
        raise FinalizationRefused("result.json disappeared during finalization.") from None
    if _file_version(current) != _file_version(original):
        raise FinalizationRefused("result.json changed during finalization.")


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="agents.lib.finalize", description=__doc__)
    add_workspace_argument(parser)
    parser.add_argument("--draft", action="store_true", help="publish both PDFs marked NOT VALIDATED")
    args = parser.parse_args(argv)

    try:
        workspace = resolve_workspace(args.workspace).resolve()
        hold_workspace(workspace, "finalize")
        result_path = resolve_under_workspace("result.json", workspace)
        with result_path.open("rb") as result_file:
            original = os.fstat(result_file.fileno())
            raw = result_file.read()
        result = json.loads(raw)
        if not isinstance(result, dict) or not isinstance(result.get("meta"), dict):
            raise ValueError("result.json needs its computed return metadata")

        open_notes = to_check = 0
        for gate, flags in GATES:
            # The tie-out's full report already lives in the secured
            # workspace. The derived-lines check also prints amounts.
            # The capability report contains form names and rule IDs only.
            findings = io.StringIO() if gate is capabilities._main else None
            tied = io.StringIO()
            builder_said = io.StringIO()
            with open(os.devnull, "w", encoding="utf-8") as quiet:
                stderr = redirect_stderr(builder_said) if gate is return_builder._main else nullcontext()
                stdout = findings or (tied if gate is tie_out._main else quiet)
                with redirect_stdout(stdout), stderr:
                    status = gate(["--workspace", str(workspace), *flags])
            open_notes += sum(line.startswith("NOTE:") for line in builder_said.getvalue().splitlines())
            if status != 0:
                name = gate.__module__.rsplit(".", 1)[-1]
                print(f"The {name} gate stopped finalization.", file=sys.stderr)
                if findings is not None and findings.getvalue().strip():
                    print(secure_fs.redact(findings.getvalue()), file=sys.stderr)
                if gate is tie_out._main:
                    print("Review summaries/_tie_out.md for reconciliation findings.", file=sys.stderr)
                if gate is return_builder._main:
                    print("Re-run /tax-compute to check the derived lines and refresh the return.", file=sys.stderr)
                return status
            if gate is tie_out._main:
                report = json.loads(tied.getvalue())
                to_check = len(report["advisories"]) + len(report["unverifiable"])

        checked = _verified_return(workspace, result_path, raw)
        _require_current_result(result_path, original)
        if not checked.valid and not args.draft:
            raise FinalizationRefused(*checked.reasons)

        year = result["meta"].get("tax_year") or checked.filing_law.get("tax_year")
        if type(year) is not int or not 2000 <= year <= 2099:
            raise ValueError("result.json needs a covered tax year to name the PDFs")
        summary = workspace / f"Tax_Return_{year}_Summary.pdf"
        package = workspace / f"Tax_Return_{year}_Filing_Package.pdf"
        digest = receipt._sha256(raw)
        yoy, stale_yoy = pdf_render.saved_yoy_report(workspace, result)
        notes = checked.notes + checked.disclosures
        if stale_yoy:
            notes.append(stale_yoy)

        with secure_fs.atomic_paths(summary, package) as (summary_tmp, package_tmp):
            pdf_render.render(
                result, summary_tmp, result_sha256=digest, yoy=yoy, notes=notes,
                draft_reasons=checked.reasons if args.draft else None,
            )
            filing_package.render_pdf(
                result, package_tmp, checked=checked, result_sha256=digest, draft=args.draft,
            )
            latest = _verified_return(workspace, result_path, raw)
            _require_current_result(result_path, original)
            if latest.to_dict() != checked.to_dict() or latest.filing_law != checked.filing_law:
                raise FinalizationRefused("The filing verification changed during rendering.", *latest.reasons)

        print(f"wrote {summary.name} and {package.name}")
        if open_notes:  # they hold amounts, so only their number is printed here
            print(f"The last check of the return left {open_notes} note(s) to look at before filing. Read them with: "
                  "sh agents/lib/run.sh -m agents.lib.return_builder --check")
        if to_check:
            print(f"The tie-out left {to_check} point(s) to check by hand before filing. Read them in summaries/_tie_out.md")
        if not (workspace / "reviews" / f"{year}-second-reader.md").is_file():
            print("No second reader has worked this return out again from the documents. /tax-review starts with one.")
        return 0
    except FinalizationRefused as exc:
        print("REFUSED: the PDF pair was not published.", file=sys.stderr)
        for reason in dict.fromkeys(exc.args):
            print(f"  - {secure_fs.redact(reason)}", file=sys.stderr)
        return 2
    except (WorkspaceError, RolloverError, receipt.ReceiptError, pdf_render.PdfRenderError,
            filing_package.FilingPackageError, OSError, ValueError) as exc:
        print(f"ERROR: {secure_fs.redact(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
