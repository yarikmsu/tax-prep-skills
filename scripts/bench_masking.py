"""Measure identifier masking on synthetic tables and pages (AA111).

    sh agents/lib/run.sh -m scripts.bench_masking [N] [REPEAT]

N is the number of data rows per table. The two PDFs each contain one page.
The untimed run counts engine work and hashes the masked output. The timed
runs exercise the same entry points without counters.
"""

import argparse
from collections.abc import Callable
from hashlib import sha256
from itertools import cycle, islice, product
import json
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
import time
from unittest.mock import patch

import pdfplumber

from agents.lib import parse_utils as pdf
from agents.lib import secure_fs as table
from tests.test_identifier_spellings import _cid_pdf


def ordinary_table(n: int) -> list[list[str]]:
    rows = [["Date", "Description", "Amount", "Balance", "Category", "Note"]]
    for i in range(n):
        rows.append([f"2030-01-{i % 28 + 1:02d}", "Monthly payment", f"{1200 + i:,.2f}",
                     f"{6000 + 2 * i:,.2f}", "Supplies", "Posted"])
    return rows


def register_table(n: int) -> list[list[str]]:
    documents = ("W-2", "1099-INT", "SSN", "1099-DIV")
    rows = [["Document", "Count", "Wages", "Year"]]
    for i in range(n):
        rows.append([documents[i % len(documents)], str(i % 6 + 1), f"{850 + i:,.2f}", "2030"])
    return rows


def dependents_table(n: int) -> list[list[str]]:
    headings = ["(1) First name", "Last name", "(2) Social security number", "(3) Relationship", "(4) Credits"]
    rows = [headings]
    for i in range(n):
        rows.append(["Example", "Dependent", f"XXX-XX-{i % 10000:04d}", "Child", "Yes"])
    return rows


def dense_page(path: Path) -> Path:
    # Three variants per role give 27 distinct sets. Each row uses only one
    # set in its three amounts. Repeating sets keeps the page within the
    # separator hypothesis budget while exercising its full-page probes.
    kinds = [tuple(chr(0xE000 + i) for i in range(start, start + 3)) for start in (0, 3, 6)]
    items = []
    for i, (currency, thousands, decimal) in enumerate(islice(cycle(product(*kinds)), 48)):
        amounts = " ".join(f"{currency}{lead}{thousands}{tail}{decimal}{cents}"
                           for lead, tail, cents in ((1, 234, 56), (7, 890, 12), (3, 456, 78)))
        y = 760 - i * 15
        items.extend(((36, y, "Interest"), (120, y, amounts)))
    return _cid_pdf(path, items=items, mapped=set("Interest 0123456789"))


def statement_page(path: Path) -> Path:
    amounts = "$1,234.56 $7,890.12 $3,456.78"
    items = []
    for i in range(40):
        y = 760 - i * 15
        items.extend(((36, y, "Interest"), (120, y, amounts)))
    return _cid_pdf(path, items=items, mapped=set("Interest" + amounts) - set("$,."))


def _digest(result: object) -> str:
    payload = json.dumps(result, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def _measure(run: Callable[[], object], warmup: object, repeat: int) -> str:
    digest = _digest(warmup)
    timings = []
    for _ in range(repeat):
        start = time.perf_counter()
        result = run()
        timings.append(time.perf_counter() - start)
        if _digest(result) != digest:
            raise RuntimeError("Masked output changed between benchmark runs")
    return f"sha256={digest} median={statistics.median(timings):.6f}s min={min(timings):.6f}s"


def _bench_table(name: str, rows: list[list[str]], repeat: int) -> None:
    def run():
        return table.mask_table(rows)

    with patch.object(table, "_is_id_label_cell", wraps=table._is_id_label_cell) as label:
        warmup = run()
    cells = sum(map(len, rows))
    print(f"{name}: {_measure(run, warmup, repeat)} label_calls={label.call_count} "
          f"cells={cells} label_calls_per_cell={label.call_count / cells:.3f}")


def _bench_pdf(name: str, path: Path, repeat: int) -> None:
    def run():
        return pdf.extract_pdf_text(str(path), workspace=str(path.parent))

    with pdfplumber.open(path) as source:
        page_glyphs = len(source.pages[0].chars)
    overlaid_digits = pdf._overlaid_digits
    calls = glyphs = 0

    def count(chars, *args, **kwargs):
        nonlocal calls, glyphs
        calls += 1
        glyphs += len(chars)
        return overlaid_digits(chars, *args, **kwargs)

    with patch.object(pdf, "_overlaid_digits", count):
        warmup = run()
    print(f"{name}: {_measure(run, warmup, repeat)} overlay_calls={calls} "
          f"page_glyphs={page_glyphs} overlay_glyphs={glyphs}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("n", type=int, nargs="?", default=1000)
    parser.add_argument("repeat", type=int, nargs="?", default=5)
    args = parser.parse_args()
    if min(args.n, args.repeat) < 1:
        parser.error("N and REPEAT must be positive")

    print(f"N={args.n} repeat={args.repeat}")
    _bench_table("ordinary", ordinary_table(args.n), args.repeat)
    _bench_table("register", register_table(args.n), args.repeat)
    _bench_table("dependents", dependents_table(args.n), args.repeat)
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        table.secure_path(directory)
        dense = dense_page(directory / "dense.pdf")
        table.secure_path(dense)
        _bench_pdf("dense", dense, args.repeat)
        statement = statement_page(directory / "statement.pdf")
        table.secure_path(statement)
        _bench_pdf("statement", statement, args.repeat)


if __name__ == "__main__":
    main()
