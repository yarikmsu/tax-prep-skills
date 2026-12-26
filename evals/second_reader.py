#!/usr/bin/env python3
"""Does the second reader of /tax-review agree with totals worked by hand?

    sh agents/lib/run.sh -m evals.second_reader
    sh agents/lib/run.sh -m evals.second_reader --case investor --model claude-sonnet-5-6

It gives an agent with no tools the same papers as /tax-review does, for each invented household of
`households.py` whose return can be finished. A line that differs here is a false alarm: a person would
look for a mistake that is not there. About half a minute and $0.15 for each household.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

from agents.lib import review_findings
from evals import ask
from evals.ca_filing_2025 import YEAR
from evals.households import CASES

FINISHED = {name: case for name, case in CASES.items() if not case.stops}


def compared(lines: dict[str, float]) -> dict[str, float]:
    """The lines worked by hand, under the names that the second reader uses."""
    tables = (("form_1040", review_findings._FEDERAL_LINES), ("california_540", review_findings._CALIFORNIA_LINES))
    return {key: lines[f"{section}.{field}"] for section, table in tables for key, _, field in table
            if f"{section}.{field}" in lines}


def papers(name: str) -> tuple[str, str]:
    """What the second reader gets for one household, and its mark. It names the lines, never a figure of a result."""
    with tempfile.TemporaryDirectory(prefix="second-reader-") as folder:
        workspace = Path(folder).resolve()
        FINISHED[name].build(workspace)
        result = {"meta": {"tax_year": YEAR}, "form_1040": {}, "california_540": {"line_64": 0}}
        (workspace / "result.json").write_text(json.dumps(result), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            if review_findings._main(["--workspace", str(workspace), "papers"]):
                raise ask.AskError(f"{name}: the papers were not written")
        text = (workspace / f"reviews/{YEAR}-second-reader-papers.md").read_text(encoding="utf-8")
        return text, review_findings.papers_mark(workspace, YEAR)


def run(name: str, text: str, mark: str, model: str | None) -> tuple[str, list[str], float]:
    """One household: the lines on which the second reader is wrong, and what the call cost."""
    with tempfile.TemporaryDirectory(prefix="second-reader-") as empty:
        reply, cost = ask.call(text, Path(empty), "", model)
    try:
        figures, notes = review_findings._second_reply(reply, mark)
    except review_findings.ReviewFindingError as e:
        raise ask.AskError(f"{name}: {e}") from None
    wrong = [f"{key}: {figures.get(key)} and not {value:,.2f}" for key, value in compared(FINISHED[name].lines).items()
             if key not in figures or abs(figures[key] - value) > review_findings._ROUNDING]
    return name, wrong + [f"it says: {note}" for note in notes if wrong], cost


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="evals.second_reader", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--case", action="append", choices=sorted(FINISHED))
    parser.add_argument("--model")
    args = parser.parse_args(argv)
    failed = spent = 0.0
    given = {name: papers(name) for name in args.case or FINISHED}
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        for job in concurrent.futures.as_completed([pool.submit(run, name, *given[name], args.model) for name in given]):
            try:
                name, wrong, cost = job.result()
            except ask.AskError as e:
                print(f"ERROR {e}")
                failed += 1
                continue
            spent, failed = spent + cost, failed + bool(wrong)
            print("\n    ".join([f"{'FALSE ALARM' if wrong else 'AGREES'}  {name}  ${cost:.2f}", *wrong]), flush=True)
    print(f"${spent:.2f}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
