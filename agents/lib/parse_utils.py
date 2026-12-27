#!/usr/bin/env python3
"""Shared PDF/Excel/CSV parsing utilities for tax document extraction.

Used by /tax-parse subagents to extract text and tables from source documents.
Wraps pdfplumber with error handling and provides consistent interfaces.
"""

import bisect
import csv
import functools
import io
import json
import math
import re
import sys
import time
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterable
from hashlib import sha256
from itertools import accumulate, combinations, product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib import preflight  # noqa: E402
from agents.lib.secure_fs import (  # noqa: E402
    _source_identifier_spans, _view_run_spans,
    identifier_spans, identifier_text, is_reparse_point, mask_row_runs, mask_runs, mask_ssn, mask_table,
    prepare_runs, redact, split_spans)
from agents.lib.workspace import SOURCE_DOCUMENT_EXTENSIONS, WorkspaceError, resolve_workspace, source_inventory  # noqa: E402

# Activate defusedxml to protect openpyxl against XXE attacks in crafted .xlsx files.
# Must be called before any XML parsing (including openpyxl imports).
#
# The OUTCOME is recorded, not just announced. A warning on stderr is not a
# guard: this module went on to open workbooks with the stdlib XML parser
# restored, on the one input class AGENTS.md §7 names defusedxml to defend —
# an untrusted `.xlsx` a taxpayer downloaded from a payer. Worse, it is the
# failure the preflight gate reasons FROM: that gate warns rather than blocks on
# a missing package because "it surfaces loudly at first use, as an ImportError
# inside /tax-parse", which was true of the other three and false of this one
# alone. `extract_excel` refuses instead, so the claim holds for all four.
#
# The refusal is at the Excel entry point rather than at import, because PDF and
# CSV extraction are unaffected and this module is what /tax-parse, /tax-verify
# and /tax-parse-crypto all import first.
try:
    import defusedxml
    defusedxml.defuse_stdlib()
    _XXE_GUARD_ACTIVE = True
except ImportError:
    _XXE_GUARD_ACTIVE = False
    print(
        "WARNING: defusedxml not installed — .xlsx parsing is vulnerable to XXE attacks. "
        "Install with: pip install defusedxml",
        file=sys.stderr,
    )


MAX_FILE_SIZE = 100 * 1024 * 1024  # 100 MB — prevents DoS via oversized files

# V11 — the budgets the on-disk cap above does NOT bound. Source documents are
# untrusted input (AGENTS.md §1), and 100 MB of `.xlsx` is 100 MB of ZIP: the
# XML inside it can be orders of magnitude larger, and neither the extracted
# text nor the time spent producing it is bounded by the file's size at all.
# Every one of these refuses rather than truncating — a partial extraction that
# looks like a complete one is what the tie-out gate cannot see.
#
# The numbers are deliberately far above any real return and are stated here
# rather than passed in: a budget a caller can raise is one the caller raises.
# A consolidated brokerage 1099 runs to a few hundred pages and a few hundred
# kilobytes of text; a workbook's XML is a handful of times its ZIP.
MAX_UNCOMPRESSED_BYTES = 1024 * 1024 * 1024      # 1 GB of XML behind a workbook
MAX_COMPRESSION_RATIO = 200                       # 100 KB expanding to 20 MB
MAX_EXTRACTED_CHARS = 20 * 1024 * 1024            # 20 MB of returned text
MAX_PAGES = 2000                                  # pages in one PDF
MAX_OVERLAY_INDEX_ENTRIES = 100_000              # per-page spatial-index memory budget
MAX_SEPARATOR_HYPOTHESES = 256                  # per-page unknown-glyph subset budget
PARSE_TIME_BUDGET_SECONDS = 300                   # wall clock inside one call


class ParseBudgetError(ValueError):
    """A document exceeded a parser budget. A `ValueError`, because every
    caller already handles the size cap's refusal that way and a new exception
    class here would slip past those handlers as a traceback."""


class _Budget:
    """The output and time budgets for ONE extraction call.

    Checked incrementally — between pages, sheets and rows — because the point
    is to stop a document that is still expanding, and a check that only runs
    at the end has already paid the cost it exists to avoid.
    """

    def __init__(self, what: str):
        self.what = what
        self.chars = 0
        self.started = time.monotonic()

    def charge_cell(self, value) -> None:
        """Charge one cell: its text as the result carries it, plus the
        punctuation the JSON around it costs. `None` and a number are cells
        too — they are in the returned rows and in the printed output."""
        text = value if isinstance(value, str) else str(value)
        self.charge(text + " " * _CELL_OVERHEAD)

    def tick(self) -> None:
        """The TIME half, checked at every row and page boundary whether or not
        anything was produced.

        Separate from `charge` because the two are bypassed differently: a
        numeric-only worksheet, a blank CSV row and a PDF page with no tables
        all produce no CHARACTERS, and a deadline checked only when a string
        arrives is a deadline those documents never reach.
        """
        if time.monotonic() - self.started > PARSE_TIME_BUDGET_SECONDS:
            raise ParseBudgetError(
                f"{self.what} is still running after "
                f"{PARSE_TIME_BUDGET_SECONDS}s. Refusing rather than returning "
                "a partial extraction: split the file and parse the part you "
                "need.")

    def charge(self, produced) -> None:
        """Charge a produced STRING — a page's text."""
        self.chars += len(produced) if isinstance(produced, str) else 0
        if self.chars > MAX_EXTRACTED_CHARS:
            raise ParseBudgetError(
                f"{self.what} produced more than "
                f"{MAX_EXTRACTED_CHARS // (1024 * 1024)} MB of text, which no "
                "tax document does. Refusing rather than returning a partial "
                "extraction: split the file and parse the part you need.")
        self.tick()


# What a cell costs beyond its own text: the quotes, the comma and the space
# the CLI's JSON puts around it. Small, and the point is that it is not ZERO —
# a numeric or empty cell costs no CHARACTERS and still occupies memory and
# prints, so charging strings alone let a 100x4 numeric sheet through a budget
# it was twenty-six times over.
_CELL_OVERHEAD = 2


def _charge_deep(budget: "_Budget", node) -> None:
    """Charge every CELL in a nested result, and every CONTAINER around them.

    A container costs its own brackets, which is not pedantry: an empty row is
    `[]`, it charged nothing while still being retained and returned, and a
    file of nothing but newlines allocated a list per line under a budget that
    never noticed.
    """
    if isinstance(node, dict):
        budget.charge_cell("")
        for value in node.values():
            _charge_deep(budget, value)
    elif isinstance(node, (list, tuple)):
        budget.charge_cell("")
        for value in node:
            _charge_deep(budget, value)
    else:
        budget.charge_cell(node)


def _refuse_a_zip_bomb(path: str, *, source: bytes | None = None) -> None:
    """Refuse a workbook whose XML is far larger than its ZIP.

    `.xlsx` is a ZIP, and the 100 MB cap above bounds the ZIP alone: a few
    hundred kilobytes of highly compressible XML expands to gigabytes, and
    openpyxl decompresses it into memory before this module sees a single cell.
    Both the absolute size and the RATIO are checked — a bomb is small on disk,
    which is the whole trick.

    RESIDUAL, stated rather than implied: the sizes come from the ZIP's own
    central directory, which a crafted file can understate. The output budget
    downstream is what catches that; this check is what stops the ordinary bomb
    before anything is decompressed at all.
    """
    try:
        with zipfile.ZipFile(path if source is None else io.BytesIO(source)) as archive:
            entries = archive.infolist()
    except (zipfile.BadZipFile, OSError) as e:
        raise ParseBudgetError(
            f"{redact(path)} is not a readable workbook: {redact(e)}") from e
    uncompressed = sum(entry.file_size for entry in entries)
    compressed = sum(entry.compress_size for entry in entries) or 1
    if uncompressed > MAX_UNCOMPRESSED_BYTES:
        raise ParseBudgetError(
            f"{redact(path)} declares {uncompressed // (1024 * 1024)} MB of "
            f"content behind a {compressed // 1024} KB archive, over the "
            f"{MAX_UNCOMPRESSED_BYTES // (1024 * 1024)} MB budget. Refusing to "
            "decompress it.")
    if uncompressed // compressed > MAX_COMPRESSION_RATIO:
        raise ParseBudgetError(
            f"{redact(path)} expands {uncompressed // compressed}x, over the "
            f"{MAX_COMPRESSION_RATIO}x budget — a real workbook does not. "
            "Refusing to decompress it.")


def _refuse_too_many_pages(requested: int, path: str) -> None:
    """Bound what THIS CALL will extract, not what the file holds.

    /tax-parse splits a long document into per-page sub-tasks (step 2.5's
    page-count probe is what decides), and a cap on the document would refuse
    every one of those slices for a file the workflow is already handling
    correctly. What has to be bounded is the work one call does.
    """
    if requested > MAX_PAGES:
        raise ParseBudgetError(
            f"{redact(path)}: this call would extract {requested} pages, over "
            f"the {MAX_PAGES}-page budget. Refusing rather than returning a "
            "partial extraction: ask for the pages you need (the `pages` "
            "argument) or split the file.")


# Every string this module returns — page text, a table or workbook cell, a
# CSV cell, a sheet name — passes through a masker before it leaves the
# function that read it; see `secure_fs.mask_ssn` for the shape and why it is
# not `redact`. The CLI below is a plain printer of those returns.
#
# TABLES go through `secure_fs.mask_table` rather than through `mask_ssn` cell
# by cell, because the label that makes a bare nine-digit run an identifier
# sits in a NEIGHBOURING cell — a column header, or the cell to its left — and
# a per-cell masker cannot see it. A `_mask_deep` that walked the rows
# individually is what this replaced, and a CSV with an `SSN` column came
# straight back out of it.


# Every distribution `requirements.txt` pins that a document parse actually runs
# on — pdfplumber and the stack under it, openpyxl and the stack under it. The
# lock exists for exactly this set: pdfplumber 0.11.10 shipped no pdfplumber
# code at all, only a `pdfminer.six` bump (AGENTS.md §7), so the package whose
# republication changes what a W-2 parses to is not one anybody names directly.
#
# Split rather than "the whole lock", because a gate that fires on a package the
# parse never reaches is the cry-wolf shape this repository has been bitten by:
# refusing to read a 1099 because the PDF *generator* was upgraded teaches an
# agent that these refusals are noise. The two sets are pinned as a PARTITION of
# the lock by `test_every_locked_distribution_is_classified`, so a bump that
# pulls in a new transitive package fails there — the alternative is that it
# lands in neither set and silently escapes the check.
_PARSING_TREE = frozenset({
    "pdfplumber", "pdfminer-six", "pypdfium2", "pillow", "charset-normalizer",
    "cryptography", "cffi", "pycparser",
    "openpyxl", "et-xmlfile", "defusedxml",
})
# Pinned, and reached by no parse: `reportlab` writes the summary PDF in
# /tax-generate, downstream of every figure this module produces.
_GENERATION_TREE = frozenset({"reportlab"})


@functools.lru_cache(maxsize=1)
def _off_lock_parsers() -> str:
    """Why the parsing stack is not the locked one, or "" when it is.

    Cached: this is read at every PDF and workbook entry point, and it walks the
    installed distributions and re-reads the lock. A parse splits into per-
    document sub-tasks, so the walk would otherwise repeat once per file, and
    within one process the answer cannot change. Tests that fake an environment
    call `cache_clear()`.
    """
    drift, lock_error = preflight._drifted_dependencies()
    named = [record for record in drift if record[0] in _PARSING_TREE]
    if named:
        # `installed is None` is the ABSENT case, carried as a state rather than
        # as prose — printing the sentinel would put "pdfminer-six None" in
        # front of the reader instead of the finding.
        detail = ", ".join(
            f"{pkg} is NOT INSTALLED (lock pins {pinned})" if installed is None
            else f"{pkg} {installed} (lock pins {pinned})"
            for pkg, installed, pinned in named)
        return ("the installed parsing packages are not the ones the lock "
                f"pins: {detail}")
    if lock_error:
        # Unverifiable, not verified-clean. `requirements.txt` is tracked and
        # sits two levels above this file, so a workspace that cannot read it is
        # one where `agents/lib/` was moved away from the clone it belongs to —
        # the state AGENTS.md §4 says must not compute a return, arrived at from
        # the other side.
        return ("the installed parsing packages could not be compared against "
                f"requirements.txt at all: {lock_error}")
    return ""


def _require_locked_parsers() -> None:
    """Refuse to open a document while the parsing stack is off the lock.

    The preflight gate WARNS about the same records, and the two are not in
    conflict — they are the two halves of one decision. Blocking the gate would
    refuse /tax-calendar and every other skill that opens no document, on a
    signal parsed out of a text file. Refusing HERE costs those skills nothing
    and covers the case the lock is actually for: a parser the suite never ran
    against, reading a taxpayer's document, producing a figure that is wrong in
    a direction nobody can predict and that no downstream check can catch —
    `tax-review` audits the aggregated result, and the tie-out compares the
    ledger to the result, so a misparsed box ties out perfectly.
    """
    off_lock = _off_lock_parsers()
    if off_lock:
        raise RuntimeError(
            f"{off_lock}. A parser version the lock does not name is one the "
            "test suite never ran against, and a republished parser changes "
            "what a document parses to — which is why requirements.txt pins "
            "the whole transitive tree by hash (AGENTS.md §7). Source "
            "documents are untrusted input and the return's figures come off "
            "this parse, so this is a refusal, not a warning. Restore the "
            "pinned tree: "
            "sh agents/lib/run.sh -m pip install -r requirements.txt")


def _assert_within(candidate, workspace: str | None, *,
                   subject: str, verb: str) -> Path:
    """`candidate` resolved, or `ValueError` if it lands outside `workspace`.

    ONE containment predicate. The question — does this resolved path sit under
    this resolved base — was answered at three sites in this file, and the third
    copy had already drifted: it resolved and compared without the fail-closed
    reparse pre-check the other two sit behind. A containment fix that has to
    land three times lands twice.

    The subject and verb are the caller's, because "path" and "symlink" are
    different findings to whoever reads the refusal — a link POINTS outside,
    which says the file was reached through one, and that distinction is what
    the existing assertions match on. Both sides are redacted: a workspace named
    after a taxpayer discloses one.
    """
    resolved = Path(candidate).resolve()
    if workspace is None:
        return resolved
    if not resolved.is_relative_to(Path(workspace).resolve()):
        raise ValueError(
            f"{subject} '{redact(candidate)}' {verb} outside workspace "
            f"'{redact(workspace)}'")
    return resolved


def _validate_file_path(
    path: str,
    expected_suffixes: set[str] | None = None,
    workspace: str | None = None,
) -> Path:
    """Validate that a file path exists, check extension, and enforce containment.

    Checks reparse points on the original (unresolved) path before resolving,
    then verifies the resolved path stays within the workspace.

    **Callers open the RETURNED path, never the string they passed in.** All five
    used to re-open the raw argument, so the containment and suffix checks ran on
    the resolved path while the read ran on the unresolved one — a link swapped
    between the two was read unchecked. The race needs local write access to the
    directory and is not reachable from a document or from the parse worker, but
    closing it costs one assignment.

    RESOLVE DOES NOT SEE A HARD LINK, and that is a deliberate residual: a hard
    link planted in `documents/` points at another file's inode with no path to
    resolve, so it reads as an ordinary file inside the workspace. Creating one
    needs local write access to `documents/` AND read access to the target, which
    is strictly more than an injected document or the worker can reach.

    Raises:
        FileNotFoundError: If file does not exist.
        OSError: If the path cannot be inspected (see is_reparse_point).
        ValueError: If extension doesn't match, path escapes workspace,
                    symlink points outside workspace, or file is too large.
    """
    raw = Path(path)
    # Check BEFORE resolving — resolve() follows the link, making the check False.
    # is_reparse_point() rather than is_symlink(): it also catches an NTFS junction
    # (which is_symlink() reports False for), and it fails CLOSED, where
    # Path.is_symlink() turns every OSError into "not a link" on Python 3.14 — one
    # of the two interpreters CI runs.
    if is_reparse_point(raw):
        _assert_within(raw, workspace, subject="Symlink", verb="points")
    p = _assert_within(raw, workspace, subject="Path", verb="is")
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {redact(path)}")
    if expected_suffixes and p.suffix.lower() not in expected_suffixes:
        raise ValueError(
            f"Unexpected file type '{p.suffix}' for {redact(path)}. "
            f"Expected: {expected_suffixes}")
    file_size = p.stat().st_size
    if file_size > MAX_FILE_SIZE:
        raise ValueError(
            f"File too large: {redact(path)} is {file_size / 1024 / 1024:.1f} MB "
            f"(limit: {MAX_FILE_SIZE / 1024 / 1024:.0f} MB)"
        )
    return p


# Every document type the tie-out hashes (tie_out._DOCUMENT_EXTENSIONS, which a
# test holds equal). `digest` binds a document no extractor reads, such as a
# legacy .xls or a page transcribed by hand, so its record is not open forever.
DIGEST_EXTENSIONS = SOURCE_DOCUMENT_EXTENSIONS


def read_source_snapshot(path: str, suffixes: set[str], workspace: str | None = None) -> bytes:
    """Keep an exact, bounded extraction input in memory for the source digest."""
    checked = _validate_file_path(path, suffixes, workspace)
    with checked.open("rb") as stream:
        source = stream.read(MAX_FILE_SIZE + 1)
    if len(source) > MAX_FILE_SIZE:
        raise ParseBudgetError("Source grew past the extraction size limit. Re-run intake.")
    return source


_WORD_GAP = 3   # pdfplumber's default x_tolerance: glyphs further apart than this begin a new word


_LEVEL = 0.01      # degrees off level at most for a glyph to keep the page's geometry
_FRAME_GAP = 1.0   # degrees apart at most for two rotated glyphs' baselines to read as one run


def _angle(char: dict) -> float:
    """The glyph's baseline direction in degrees, from -180 to 180; level
    for a matrix with no direction or one whose scale is not finite, which
    an entry's own overflow makes it."""
    a, b = char.get("matrix", (1, 0))[:2]
    scale = math.hypot(a, b)
    if not scale or not math.isfinite(scale):
        return 0.0
    return math.degrees(math.atan2(b, a))


def _project(char: dict, angle: float) -> dict:
    """The glyph read along a baseline at `angle`, the source kept for
    overlap checks on the page. Recover the font height from the matrix's
    vertical vector along its better-conditioned axis, then remove shear
    from the box used to read neighbouring glyphs."""
    a, b, c, d, e, f = char["matrix"]
    scale = math.hypot(a, b)
    advance = abs(char["adv"] * scale)
    # The vertical matrix vector can shear as well as rotate. Its component
    # along the baseline widens the page box but is not the glyph's advance.
    font_height = ((char["bottom"] - char["top"] - abs(b * char["adv"])) / abs(d)
                   if abs(d) >= abs(c) and d else
                   (char["x1"] - char["x0"] - abs(a * char["adv"])) / abs(c) if c else 0)
    height = font_height * abs(a * d - b * c) / scale
    u, v = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    x, bottom = u * e + v * f, v * e - u * f
    return {**char, "x0": x, "x1": x + advance, "top": bottom - height,
            "bottom": bottom, "doctop": bottom - height, "upright": True,
            "size": height, "_overlay_source": char.get("_overlay_source", char)}


def _baseline(char: dict) -> float:
    """Where the glyph's baseline lies across its own direction: one value
    for every glyph of a run drawn along one matrix, whatever frame it is
    read in, and a point apart for a label's punctuation a point off it."""
    a, b, _, _, e, f = char["matrix"]
    return (b * e - a * f) / math.hypot(a, b)


def _overlay_frames(chars: list[dict], tick) -> list[list[dict]]:
    """The page's level glyphs, with oblique advances restored, then frames whose
    baselines run within `_FRAME_GAP` degrees of the next, joined across the
    turn from 180 to -180: a glyph elsewhere on the page cannot move where a
    frame ends. A rotated frame's glyphs are read along its first baseline,
    from their PDF matrices, so a rotated SSN is one run rather than nine
    unrelated page rows. A run alternating level and slightly tilted glyphs
    stays together too. Only a float's noise counts as level: a tilted
    overlay's delimiters share no baseline with its digits on the page, and
    would split its label."""
    page: list[dict] = []
    frames: list[list[tuple[float, dict]]] = []
    for angle, char in sorted(((_angle(c), c) for c in chars), key=lambda item: item[0]):
        tick()
        if frames and angle - frames[-1][-1][0] <= _FRAME_GAP:
            frames[-1].append((angle, char))
        else:
            frames.append([(angle, char)])
    if len(frames) > 1 and frames[0][0][0] + 360 - frames[-1][-1][0] <= _FRAME_GAP:
        frames[0] = frames.pop() + frames[0]
    turned = []
    for frame in frames:
        if all(abs(angle) <= _LEVEL for angle, _ in frame):
            for _, char in frame:
                # Level oblique text also needs its actual advance, rather
                # than its widened ink box, to find the delimiters between digits.
                a, b, c, d, e, f = char.get("matrix", (1, 0, 0, 1, 0, 0))
                page.append({**char, "x0": e, "x1": e + abs(char["adv"] * a),
                             "_overlay_source": char.get("_overlay_source", char)} if c and not b else char)
        else:
            turned.append([_project(char, frame[0][0]) for _, char in frame])
    return [page] + turned


def _overlay_rows(chars: list[dict], tick) -> list[list[dict]]:
    return [row for frame in _overlay_frames(chars, tick) for row in _word_rows(frame)]


def _spelled_with(digits: list[dict], chars: list[dict], tick) -> tuple[set[int], set[int]]:
    """The ids of the glyphs an identifier spelled "000-00-0000" prints
    between its own digits, then of those at a row's edge. Between: any one
    glyph but a letter, digit or space, in the digits' size, on their
    baseline, between them rather than over either, and no further from
    either than half that size or its own width. At a row's edge, a
    separator instead abuts its digit in the PDF stream, as a caption's "("
    and ")" also abut its "1", so only the first are surely no label's.
    Left with the letters, an overlay's hyphens, dashes or slashes split its
    label's words. A space stays there, since a label's own spaces share an
    overlay's baseline whenever it is drawn in the label's size; so does a
    label's own slash or apostrophe, which lands on an overlay's digit
    rather than between two."""
    marks = [c for c in chars if len(c["text"]) == 1 and not c["text"].isalnum() and not c["text"].isspace()]
    numerals = {id(d) for d in digits}
    lines: dict[tuple, list[dict]] = {}
    between: list[tuple[tuple, dict]] = []
    projected: dict[int, tuple[int, dict]] = {}
    for n, frame in enumerate(_overlay_frames(digits + marks, tick)):
        for glyph in frame:
            tick()
            projected[id(glyph.get("_overlay_source", glyph))] = (n, glyph)
            # A run tilted off its frame's first baseline drifts across it;
            # along its own matrix, it lies on one.
            bottom = _baseline(glyph["_overlay_source"]) if n else glyph["bottom"]
            key = (n, round(glyph["size"], 1), round(bottom, 1))
            if id(glyph.get("_overlay_source", glyph)) in numerals:
                lines.setdefault(key, []).append(glyph)
            else:
                between.append((key, glyph))
    for line in lines.values():
        line.sort(key=lambda d: d["x0"])
    starts = {key: [d["x0"] for d in line] for key, line in lines.items()}
    positions = {id(c): i for i, c in enumerate(chars)}
    out: set[int] = set()
    for key, glyph in between:
        tick()
        line = lines.get(key, [])
        k = bisect.bisect_left(starts.get(key, []), glyph["x0"])
        reach = max(glyph["x1"] - glyph["x0"], glyph["size"] / 2)
        if (0 < k < len(line) and -0.5 <= glyph["x0"] - line[k - 1]["x1"] <= reach
                and -0.5 <= line[k]["x0"] - glyph["x1"] <= reach):
            out.add(id(glyph.get("_overlay_source", glyph)))
    edges: set[int] = set()
    # Row-edge separators have only one neighbour. Glyphs drawn at slightly
    # different angles also have different own-matrix baselines. For these,
    # require adjacency in the source stream as well as in the shared frame.
    for mark in marks:
        tick()
        at = positions[id(mark)]
        n, glyph = projected[id(mark)]
        reach = max(glyph["x1"] - glyph["x0"], glyph["size"] / 2)
        for j in (at - 1, at + 1):
            if not 0 <= j < len(chars) or id(chars[j]) not in numerals:
                continue
            digit_frame, digit = projected[id(chars[j])]
            jitter = abs(_angle(mark) - _angle(chars[j])) > _LEVEL
            aligned = (abs(glyph["top"] - digit["top"]) <= _ROW_TOLERANCE if jitter else
                       abs(_baseline(mark) - _baseline(chars[j])) <= 0.1)
            gap = glyph["x0"] - digit["x1"] if j < at else digit["x0"] - glyph["x1"]
            if digit_frame == n and abs(glyph["size"] - digit["size"]) <= 0.1 and aligned and -0.5 <= gap <= reach:
                edges.add(id(mark))
    return out, edges - out


def _overlaid_digits(chars: list[dict], tick, protected=frozenset()) -> set[int]:
    """The ids of the digits, and the delimiters between them, of an SSN
    drawn over its label's letters, which pdfplumber interleaves into words
    no label pattern reads ("Y0ou0r so0cial"). Labels are read from the
    letters alone; the digits and delimiters are read as words of their own,
    split where pdfplumber splits them, and an SSN is what `identifier_spans`
    finds there, as in any page's text. A word whose glyphs cross a label's
    letters takes every SSN it holds, whole: its end can hang outside the
    label. Any other digits interleaved with a label on its line go too, so
    that it reads whole again: pdfplumber garbles them into its words
    already. So do the words running on from them past it, when together
    they hold nine digits no SSN accounts for, however spaced: the label's
    SSN. Digits that only graze a label from the next line print apart from
    it, read as any page's text is. A word in `protected` (its rounded box)
    is one the positional rules already mask, keeping its last four. The
    source page's characters are never modified. Labels are read as printed
    and in their baseline frames, digits in their frames, with crossings
    checked against original page glyphs. A delimited SSN off level that
    page text cannot read, across its rows, stacked, right to left or
    crossed by its row's other glyphs, goes without a label: page text
    would print it a digit a line, reversed or garbled, where no mask
    finds it. One page text reads whole, however tilted, is its to mask,
    the last four kept.
    A row-edge separator never decides a crossing: a value's own "$" or a
    label's own ":" abuts it, and would carry an amount onto the label."""
    from pdfplumber.utils import extract_words

    digits = [c for c in chars if c["text"] in "0123456789" and len(c["text"]) == 1]
    if not digits:
        return set()
    between, edges = _spelled_with(digits, chars, tick)
    delimiters = between | edges
    # Labels are read from two label-only views, and a label in either
    # indexes its letters. As printed, rows are the page's own: a caption's
    # parentheses hold its phrase together, "#" ends "Social security #",
    # and no tilted glyph elsewhere can carry a level heading off its row;
    # only separators between two digits leave it, as a caption's "(1)"
    # abuts its digit as a row-edge separator would.
    # Spaced, punctuation but the possessive apostrophe is spacing and rows
    # are read in baseline frames: a rotated heading, or one whose ")" an
    # overlay borrows as a separator, leaving "(" a phrase of its own.
    printed = [c for c in chars if not any(d in "0123456789" for d in c["text"]) and id(c) not in between]
    spaced = [{**c, "text": c["text"] if c["text"].isalpha() or c["text"] in "'\u2019" else " ",
               "_overlay_source": c}
              for c in chars if not any(d in "0123456789" for d in c["text"])]
    index: dict[tuple[int, int], list[tuple[dict, int]]] = {}   # each label letter, with its label's number
    indexed: set[int] = set()
    indexed_words: set[int] = set()
    entries = 0
    covers = []
    rows_by_frame = [_word_rows(extract_words(frame, return_chars=True))
                     for frame in [printed] + _overlay_frames(spaced, tick) if frame]
    for row in [row for rows in rows_by_frame for row in rows]:
        tick()
        text, starts = _row_text(row)
        phrase_of: dict[int, tuple[list[dict], int]] = {}   # a word's phrase and where it ends in the row's text
        read = 0
        for phrase in _phrases(row):
            read += len(phrase)
            phrase_of.update((id(w), (phrase, starts[read - 1] + len(row[read - 1]["text"]))) for w in phrase)
        for low, high, _ in identifier_spans(text)[0]:
            tick()
            cover = _covered(row, starts, low, high)
            phrase, phrase_end = phrase_of[id(cover[0])]
            if _LABEL_TAIL.fullmatch(text, high, phrase_end):
                cover = phrase
            covers.append(cover)
    for rows in rows_by_frame:
        covers.extend(phrase + tail for _, tail, phrase, by_split in _wrapped_label_words(rows, tick) if not by_split)
    for label, cover in enumerate(covers):
        tick()
        for word in cover:
            if id(word) in indexed_words:
                continue
            indexed_words.add(id(word))
            for char in word["chars"]:
                char = char.get("_overlay_source", char)
                tick()
                if id(char) in indexed or not char["text"].isalpha():
                    continue
                indexed.add(id(char))
                for x in _strip_span(char["x0"], char["x1"]):
                    for y in _strip_span(char["top"], char["bottom"]):
                        tick()
                        entries += 1
                        if entries > MAX_OVERLAY_INDEX_ENTRIES:
                            raise ParseBudgetError("Identifier overlap index exceeds its per-page budget; split or repair the PDF.")
                        index.setdefault((x, y), []).append((char, label))
    lines = {id(c): n for n, line in enumerate(_word_rows(chars)) for c in line}
    positions = {id(c): i for i, c in enumerate(chars)}
    hidden: set[int] = set()
    for row in _overlay_rows(digits + [c for c in chars if id(c) in delimiters], tick):
        tick()
        groups: list[list[dict]] = []   # the row's glyphs in pdfplumber's words
        for glyph in row:
            tick()
            if groups and glyph["x0"] - groups[-1][-1]["x1"] <= _WORD_GAP:
                groups[-1].append(glyph)
            else:
                groups.append([glyph])
        spelled: list[str] = []   # the words' text, delimiters as "-"
        owners: list[dict | None] = []   # the glyph behind each character
        for group in groups:
            if owners:
                spelled.append(" ")
                owners.append(None)
            spelled += [glyph["text"] if glyph["text"].isdigit() else "-" for glyph in group]
            owners += group
        text = "".join(spelled)
        _, values, delimited, _ = identifier_spans(text)
        ssns = [[glyph for glyph in owners[low:high] if glyph is not None]
                for low, high in values + [(low, high) for low, high, _ in delimited if text[low + 3:low + 4] == "-"]]
        for low, high, _ in delimited:
            run = [g.get("_overlay_source", g) for g in owners[low:high] if g is not None]
            if (text[low + 3:low + 4] == "-" and any(abs(_angle(g)) > _LEVEL for g in run)
                    and _unreadable(run, chars, positions, lines)):
                hidden.update(id(g) for g in run)
        accounted = {id(glyph): n for n, run in enumerate(ssns) for glyph in run}   # each glyph's SSN
        unread: dict[int, list[int]] = {}   # the words interleaved with each label's letters, by position
        turned: dict[int, list[int]] = {}   # rotated words crossing them over several of the page's lines
        for at, group in enumerate(groups):
            tick()
            numerals = [glyph for glyph in group if glyph["text"].isdigit()]
            sources = [g.get("_overlay_source", g) for g in group]
            bounds = _box([g.get("_overlay_source", g) for g in numerals or group])
            crossed = _labels_crossed([g for g in sources if id(g) not in edges], index, lines, tick)
            if not crossed or tuple(round(bounds[k], 3) for k in ("x0", "x1", "top", "bottom")) in protected:
                continue
            for n in {accounted[id(glyph)] for glyph in group if id(glyph) in accounted}:
                hidden.update(id(glyph.get("_overlay_source", glyph)) for glyph in ssns[n])
            across = any(abs(_angle(g)) > _LEVEL for g in sources) and len({lines[id(g)] for g in sources}) > 1
            for label, interleaved in crossed.items():
                if across:
                    turned.setdefault(label, []).append(at)
                elif interleaved:
                    unread.setdefault(label, []).append(at)
            if across:   # of a word set across the page's lines, only a glyph on a label's own garbles it
                hidden.update(id(g) for g in sources if any(_labels_crossed([g], index, lines, tick).values()))
        # A rotated word goes whole only as part of nine digits running on
        # together, an SSN split, never as a date or code that touches a label.
        for label in sorted(unread.keys() | turned.keys()):
            tick()
            crossing = unread.get(label, [])
            reach = crossing + turned.get(label, [])
            low, high = min(reach), max(reach)   # and the words run on from them, off the label too
            while low and _run_on(groups[low - 1], groups[low]):
                low -= 1
            while high + 1 < len(groups) and _run_on(groups[high], groups[high + 1]):
                high += 1
            numerals = [glyph for group in groups[low:high + 1] for glyph in group
                         if glyph["text"].isdigit() and id(glyph) not in accounted]
            if len(numerals) == 9:   # one label's nine digits, however spaced: its SSN
                crossing = list(range(low, high + 1))
            hidden.update(id(glyph.get("_overlay_source", glyph)) for at in crossing for glyph in groups[at])
    return hidden


def _unreadable(run: list[dict], chars: list[dict], positions: dict[int, int], lines: dict[int, int]) -> bool:
    """Whether page text cannot read `run`, in its reading order, as one
    SSN its masks find: its glyphs fall on several of the page's rows, the
    row would order them otherwise (stacked, or right to left), another
    glyph of the row lies across them, or the PDF stream spaces them, as a
    letter-spaced or OCR-split SSN prints. A space between some of its
    digits but not others makes it two words instead, as "1 04/15/2026"."""
    spaced = [any(chars[k]["text"].isspace() for k in range(min(i, j) + 1, max(i, j)))
              for a, b in zip(run, run[1:]) for i, j in [(positions[id(a)], positions[id(b)])]]
    split = [gap for a, b, gap in zip(run, run[1:], spaced) if a["text"].isdigit() and b["text"].isdigit()]
    if any(split) and not all(split):
        return False
    rows = {lines[id(g)] for g in run}
    if any(spaced) or len(rows) > 1 or any((b["x0"] + b["x1"]) / 2 <= a["x1"] for a, b in zip(run, run[1:])):
        return True
    own, x0, x1 = {id(g) for g in run}, min(g["x0"] for g in run), max(g["x1"] for g in run)
    return any(id(c) not in own and lines.get(id(c)) in rows and not c["text"].isspace()
               and c["x0"] < x1 and c["x1"] > x0 for c in chars)


def _run_on(left: list[dict], right: list[dict]) -> bool:
    """Whether the right word runs on from the left: no further apart than
    twice its glyphs are tall, as a misplaced SSN's groups print."""
    return right[0]["x0"] - left[-1]["x1"] <= 2 * (right[0]["bottom"] - right[0]["top"])


def _labels_crossed(glyphs: list[dict], index: dict, lines: dict[int, int], tick) -> dict[int, bool]:
    """The numbers of the indexed labels whose letters the glyphs' boxes
    cross, each with whether a crossing glyph shares that letter's line in
    `lines` (the page's characters clustered as pdfplumber clusters them),
    where pdfplumber interleaves the two into one word."""
    out: dict[int, bool] = {}
    for glyph in glyphs:
        tick()
        for x in _strip_span(glyph["x0"], glyph["x1"]):
            for y in _strip_span(glyph["top"], glyph["bottom"]):
                tick()
                for char, label in index.get((x, y), ()):
                    if (glyph["x0"] < char["x1"] and glyph["x1"] > char["x0"]
                            and glyph["top"] < char["bottom"] and glyph["bottom"] > char["top"]):
                        out[label] = out.get(label, False) or lines[id(glyph)] == lines[id(char)]
    return out


_UNMAPPED_GLYPH = re.compile(r"\(cid:[0-9]+\)")
_IDENTIFIER_DIGITS = 9
_BOTTOM_MARGIN = 72   # points: the inch where a form prints its number and a page its footer


def _refuse_unreadable_identifier(chars: list[dict], tick, page_end: float = 0) -> set[tuple]:
    """Refuse a row printing nine unreadable glyphs in a row, of at least two
    kinds: whole digits a mask cannot find, since a `(cid:N)` number names a
    glyph and not a character. Only a letter or digit it can read ends the run,
    so a mapped dash or space between groups does not. Fewer glyphs cannot hold
    a whole identifier and one glyph repeated is a leader or a rule, so a stray
    checkbox, bullet or symbol on a readable page still parses: the refusal stops
    the read, and an unmapped symbol is ordinary. Nine unreadable glyphs of two
    kinds cannot be told from digits, so a heading in such a font, or a row of
    mixed checkboxes, refuses too. Also probe partially readable identifier
    fields, without interpreting glyph numbers as character values.

    One line does not refuse: the last of the page and in its bottom inch,
    with ten or more glyphs in groups further apart than `_run_on` allows. Each
    page of a FreeTaxUSA Form 540 ends with a form number and a code printed so.
    Their places are returned, and the caller prints "?" there, so that no glyph
    number leaves the page. Higher on a page, such groups can be a statement's
    amounts, and still refuse. `page_end` is where the page ends, 0 for no margin."""
    unknown = {id(c) for c in chars if _UNMAPPED_GLYPH.fullmatch(c["text"])}
    if not unknown:
        return set()
    apart: set[tuple] = set()
    lowest = max(char["top"] for char in chars if any(c.isalnum() for c in char["text"]))
    for row in _overlay_rows(chars, tick) if len(unknown) >= _IDENTIFIER_DIGITS else ():
        for groups in _unreadable_runs(row, tick):
            run = [char for group in groups for char in group]
            if not _identifier_size(run):
                continue
            if any(map(_identifier_size, groups)) or len(run) == _IDENTIFIER_DIGITS or not _foot(run, lowest, page_end):
                raise ValueError("PDF prints a run of unreadable glyphs the size of an identifier (an unmapped "
                                 "font). Refusing extraction: re-export with searchable text or use a local "
                                 "OCR copy.")
            apart.update(_place(char.get("_overlay_source", char)) for char in run)
    _refuse_unreadable_field(chars, unknown, tick)
    return apart


def _unreadable_runs(row: list[dict], tick) -> list[list[list[dict]]]:
    """The unreadable glyphs of a row: a run ends at a letter or digit it can
    read, and a gap that `_run_on` does not allow splits the run into groups."""
    runs: list[list[list[dict]]] = [[[]]]
    last = None
    for char in row:
        tick()
        if last and not _run_on([last], [char]):
            runs[-1].append([])
        last = char
        if _UNMAPPED_GLYPH.fullmatch(char["text"]):
            runs[-1][-1].append(char)
        elif any(c.isalnum() for c in char["text"]):
            runs.append([[]])
    return runs


def _identifier_size(run: list[dict]) -> bool:
    return len(run) >= _IDENTIFIER_DIGITS and len({c["text"] for c in run}) > 1


def _foot(run: list[dict], lowest: float, page_end: float) -> bool:
    """Is this a line in the page's bottom margin? `lowest` is the top of the last glyph that is
    a letter, a digit or unreadable: half a glyph further down, it stands on a line of its own."""
    return all(char["top"] >= page_end - _BOTTOM_MARGIN
               and lowest - char["top"] < (char["bottom"] - char["top"]) / 2
               for char in (glyph.get("_overlay_source", glyph) for glyph in run))


def _place(char: dict) -> tuple:
    """One glyph of the page, also where it was read a second time with its font."""
    return round(char["x0"], 3), round(char["top"], 3), char["text"]


def _readable_identifier_glyphs(words: list[dict], tick, *, positional=True) -> set[int]:
    """Glyphs already covered by the original masks, separators included.

    A missing space or dash inside nine readable digits is already safe. It
    must not become a tenth digit in the field probe. Ownership stays with
    source glyphs; a font-local CID number is never a character value.
    """
    from pdfplumber.utils.text import LIGATURES

    parts: list[str] = []
    owners: list[int | None] = []
    for row in _word_rows(words):
        tick()
        for word in row:
            if parts:
                parts.append(" ")
                owners.append(None)
            for char in word["chars"]:
                text = LIGATURES.get(char["text"], char["text"])
                parts.append(text)
                owners.extend([id(char)] * len(text))
        parts.append("\n")
        owners.append(None)
    view = identifier_text("".join(parts))
    runs = prepare_runs(_governed_runs(words, tick) if positional else ())
    protected: set[int] = set()
    for a, b, _ in _view_run_spans(view, runs, _source_identifier_spans(view), tick=tick):
        start, end = view.span(a, b)
        protected.update(owner for owner in owners[start:end] if owner is not None)
    return protected


def _field_targets_owned(words: list[dict], targets: list, tick) -> bool:
    """The original label readings own a classification-only field target."""
    markers = {target[0] for target in targets}
    owned = _governed_reading(words, tick, split=True, measured=True, extra_targets=targets)
    for carries in (True, False):
        owned |= _governed_reading(words, tick, split=True, measured=True,
                                   variant_labels=True, values_carry=carries, extra_targets=targets)
    return bool(owned & markers)


def _printed_omb_glyphs(chars: list[dict], words: list[dict], tick) -> set[int]:
    """An explicitly captioned IRS OMB control number is form metadata.

    PDF streams need not contain spaces between printed words, but joining a
    row cannot give OMB ownership of another field. Only the IRS agency prefix
    1545 qualifies. An identifier heading sharing the OMB caption's phrase
    defeats the exemption, as does a separately placed identifier heading that
    owns the value. A field with its fifth digit unmapped has the same shape
    as an OMB control number with an unmapped hyphen.
    """
    found: set[int] = set()
    for row in _overlay_rows(chars, tick):
        text = "".join(c["text"] for c in row)
        ends = list(accumulate(len(c["text"]) for c in row))
        for match in re.finditer(r"(?P<caption>OMB\s*No(?:\.|\(cid:[0-9]{1,5}\))?)\s*"
                                 r"(?P<value>1545\s*\(cid:[0-9]{1,5}\)\s*[0-9]{4})(?![0-9])",
                                 text, re.I):
            tick()
            def glyphs(group):
                return row[bisect.bisect_right(ends, match.start(group)):
                           bisect.bisect_left(ends, match.end(group)) + 1]

            caption = {id(c.get("_overlay_source", c)) for c in glyphs("caption")}
            shared: set[int] = set()
            has_identifier_heading = False
            for line in _word_rows(words):
                for phrase in _phrases(line):
                    tick()
                    if any(id(c) in caption for w in phrase for c in w["chars"]):
                        shared.update(id(w) for w in phrase)
                        has_identifier_heading |= bool(identifier_spans(_row_text(phrase)[0], variant_labels=True)[0])
            if has_identifier_heading:
                continue
            independent = [w for w in words if id(w) not in shared]
            value = glyphs("value")
            value_ids = {id(c.get("_overlay_source", c)) for c in value}
            targets = [("\x00omb-field", _box([c.get("_overlay_source", c) for c in value]),
                        {id(w) for w in words if any(id(c) in value_ids for c in w["chars"])})]
            if _field_targets_owned(independent, targets, tick):
                continue
            found.update(id(c.get("_overlay_source", c)) for c in
                         row[bisect.bisect_right(ends, match.start()):bisect.bisect_left(ends, match.end()) + 1])
    return found


def _unreadable_field_candidates(chars: list[dict], unknown: set[int], protected: set[int],
                                  tick) -> tuple[list, set[frozenset[int]]]:
    """Identifier shapes containing an unknown glyph, in rows or a stack.

    Unknowns stand for possible digits only during classification. Readable
    letters between groups do not prove the field readable; printed decimal
    points and other punctuation retain their meaning, so a checkbox beside
    an eight-digit amount is not nine identifier digits. Also returns the
    separator hypotheses needed to read a candidate. Each is additive: an
    unknown glyph is always also read as a possible digit, whatever its width.
    """
    found: dict[frozenset[int], list[dict]] = {}
    markings: set[frozenset[int]] = {frozenset()}
    remaining = MAX_SEPARATOR_HYPOTHESES
    # Subsets of kinds already paid for, by kind set and size limit. A statement
    # repeats the same unmapped "$", "," and "." on every row.
    hypotheses: dict[tuple, list[tuple]] = {}
    source_ids = {id(c) for c in chars}

    def source(c):
        return c.get("_overlay_source", c)

    @functools.lru_cache(maxsize=256)
    def normalized(text):
        return identifier_text(text).text

    def numeral(c):
        text = normalized(c["text"])
        return len(text) == 1 and text in "0123456789"

    def consider(group):
        nonlocal remaining
        kinds: dict[tuple, set[int]] = {}
        for c in group:
            tick()
            if id(source(c)) in unknown:
                key = (c.get("_font_resource", c.get("fontname", "")), c["text"])
                kinds.setdefault(key, set()).add(id(source(c)))
        if not kinds:
            return
        read(group)
        extra = sum(id(source(c)) in unknown or numeral(c) for c in group) - _IDENTIFIER_DIGITS
        # Several unknown punctuation kinds can surround one field, such as
        # dashes plus a final period. Probe their combinations as well as each
        # kind alone, keeping the possible-digit reading additive. A choice
        # leaving fewer than nine atoms cannot expose an identifier.
        sizes = range(1, min(len(kinds), extra) + 1)
        signature = (frozenset(kinds), len(sizes))
        choices = hypotheses.get(signature)
        if choices is None:
            # Bound work BEFORE enumeration and candidate/marking accumulation.
            # Count even weight-ineligible subsets: they still cost enumeration.
            # Rows and columns share the budget across the whole page; a group
            # repeating kinds already enumerated reuses them without a charge.
            count = 0
            for size in sizes:
                tick()
                count += math.comb(len(kinds), size)
                if count > remaining:
                    _unmapped_field_error()
            remaining -= count
            choices = hypotheses[signature] = []
            for size in sizes:
                for choice in combinations(list(kinds), size):
                    tick()
                    choices.append(choice)
        for choice in choices:
            tick()
            separated = [kinds[key] for key in choice]
            # Glyph counts per kind differ between groups sharing kinds.
            if sum(map(len, separated)) <= extra:
                read(group, frozenset().union(*separated))

    def read(group, separated=frozenset()):
        tick()
        # A proportional digit or a separately scaled box need not have the
        # width of any readable digit. Geometry cannot certify punctuation.

        def possible(c):
            key = id(source(c))
            return key in unknown and key not in separated

        atoms = [c for c in group if possible(c) or numeral(c)]
        if len(atoms) < _IDENTIFIER_DIGITS or not any(possible(c) for c in atoms):
            return
        missing_atoms = [source(c) for c in atoms if possible(c)]
        if len(missing_atoms) >= _IDENTIFIER_DIGITS and len({c["text"] for c in missing_atoms}) > 1:
            glyphs = {id(source(c)): source(c) for c in atoms}
            found[frozenset(glyphs)] = list(glyphs.values())
            markings.add(separated)
        parts, owners, missing = [], [], set()
        length = 0
        for c in group:
            tick()
            # A glyph that is not a digit still bounds the digits beside it.
            piece = ("0" if possible(c) else " " if id(source(c)) in unknown else
                     "" if c["text"].isalpha() else normalized(c["text"]))
            if possible(c):
                missing.add(length)
            parts.append(piece)
            owners.extend([source(c)] * len(piece))
            length += len(piece)
        shape = "".join(parts)
        for a, b in _source_identifier_spans(identifier_text(shape), governed=True):
            if any(a <= at < b for at in missing):
                glyphs = {id(c): c for c in owners[a:b] if id(c) in source_ids}
                absent = [c for c in glyphs.values() if possible(c)]
                plain_symbols = (len({c["text"] for c in absent}) == 1
                                 and all(c in "0123456789" or c.isspace() for c in shape[a:b]))
                whole_field = len(atoms) == len(absent) == _IDENTIFIER_DIGITS
                if (plain_symbols and not whole_field
                        and (len(absent) >= _IDENTIFIER_DIGITS or not any(numeral(c) for c in glyphs.values()))):
                    continue  # a leader alone cannot borrow the next amount's digits
                found[frozenset(glyphs)] = list(glyphs.values())
                markings.add(separated)

    for row in _overlay_rows(chars, tick):
        group: list[dict] = []
        last = None
        for c in row:
            tick()
            if id(source(c)) in protected:
                consider(group)
                group, last = [], None
                continue
            if id(source(c)) in unknown or numeral(c):
                if last is not None and c["x0"] - last["x1"] > 2 * max(c["size"], last["size"]):
                    consider(group)
                    group = []
                last = c
            group.append(c)
        consider(group)
    # Transpose the positions to use the same row clustering for a column of
    # single boxes. Do not pool glyphs merely because they share a font.
    atoms = [c for c in chars if id(c) not in protected and (id(c) in unknown or numeral(c))]
    transposed = [{**c, "top": c["x0"], "bottom": c["x1"], "x0": c["top"], "x1": c["bottom"],
                   "_overlay_source": c} for c in atoms]
    for column in _word_rows(transposed):
        group, last = [], None
        for c in column:
            tick()
            actual = source(c)
            if last is not None and (actual["top"] < last["bottom"] - 1
                                      or actual["top"] - last["bottom"] > 2 * max(actual["size"], last["size"])):
                consider(group)
                group = []
            group.extend([actual, {**actual, "text": " "}])
            last = actual
        consider(group)
    return list(found.values()), markings


def _needs_overlay_probe(chars: list[dict], tick) -> bool:
    """Can any reading of the level glyphs cross a label's letters?

    Markings change text only. An overlay can hide a rotated run on its own;
    on level pages it needs a digit or delimiter to cross a label letter.
    Index every nonletter as a possible digit or delimiter. Disjoint strips
    rule out a crossing in every marking. Retain full probes if even an index
    of all possible label letters could exhaust the normal overlap budget.
    """
    letters: set[tuple[int, int]] = set()
    nonletters: set[tuple[int, int]] = set()
    entries = 0
    for char in chars:
        tick()
        if abs(_angle(char)) > _LEVEL or not all(
                math.isfinite(char[key]) for key in ("x0", "x1", "top", "bottom")):
            return True
        own, opposite = (letters, nonletters) if char["text"].isalpha() else (nonletters, letters)
        horizontal = _strip_span(char["x0"], char["x1"])
        vertical = _strip_span(char["top"], char["bottom"])
        entries += len(horizontal) * len(vertical)
        if entries > MAX_OVERLAY_INDEX_ENTRIES:
            return True
        for cell in product(horizontal, vertical):
            tick()
            if cell in opposite:
                return True
            own.add(cell)
    return False


def _refuse_unreadable_field(chars: list[dict], unknown: set[int], tick) -> None:
    from pdfplumber.utils import extract_words

    words = extract_words(chars, return_chars=True)
    protected = _readable_identifier_glyphs(words, tick) | _printed_omb_glyphs(chars, words, tick)
    candidates, markings = _unreadable_field_candidates(chars, unknown, protected, tick)
    if not candidates:
        return
    candidate_unknown = {id(c) for group in candidates for c in group} & unknown
    positions = [i for i, c in enumerate(chars) if id(c) in candidate_unknown]
    probe_overlay = len(markings) == 1 or _needs_overlay_probe(chars, tick)
    # A mark stands in as a space, as the candidates were read: a digit in its
    # place would join a readable neighbour to the field and hide its shape.
    for marks in markings:
        probe = [{**c, "text": c["text"] if id(c) not in unknown or id(c) in protected
                  else " " if id(c) in marks else "0"} for c in chars]
        # Stand-ins classify only; they never become known positional runs.
        textual = _readable_identifier_glyphs(extract_words(probe, return_chars=True), tick, positional=False)
        if any(id(probe[i]) in textual for i in positions):
            _unmapped_field_error()
        if probe_overlay:
            hidden = _overlaid_digits(probe, tick)
            if any(id(probe[i]) in hidden for i in positions):
                _unmapped_field_error()
    # The original positional rules decide ownership. Extra targets cannot
    # fill a label or change its meaning, and carry opaque markers rather
    # than guessed digits. Their source words cease to be column barriers.
    by_glyph = {id(c): id(w) for w in words for c in w["chars"]}
    targets = [(f"\x00unreadable-field:{n}", _box(group), {by_glyph[id(c)] for c in group if id(c) in by_glyph})
               for n, group in enumerate(candidates)]
    # CID gaps can be part of a readable label, and a filled label remains
    # open to variant targets as in the ordinary AA108 positional reading.
    if _field_targets_owned(words, targets, tick):
        _unmapped_field_error()


def _unmapped_field_error():
    raise ValueError("PDF contains an unreadable identifier field (an unmapped font). Refusing extraction: "
                     "re-export with searchable text or use a local OCR copy.")


def _pdf_font_names_unique(page, chars: list[dict], tick) -> bool:
    """Prove that printed font names give the decoder's resource partition."""
    from pdfminer.pdfinterp import LITERAL_FORM
    from pdfminer.pdftypes import PDFObjRef, PDFStream
    from pdfplumber.page import fix_fontname_bytes

    def loaded(value):
        # Layout has resolved resources it used. Leave unresolved resources to
        # the normal interpreter instead of opening extra objects to optimize.
        if isinstance(value, PDFObjRef):
            entry = value.doc._cached_objs.get(value.objid) if value.doc else None
            return entry[0] if entry is not None else None
        return value

    cached_fonts = page.pdf.rsrcmgr._cached_fonts
    pending = [page.page_obj.resources]
    seen: set[int] = set()
    named: dict[str, object] = {}
    direct_fonts = 0
    has_form = False
    while pending:
        tick()
        resources = loaded(pending.pop())
        if not isinstance(resources, dict):
            return False
        if id(resources) in seen:
            continue
        seen.add(id(resources))
        fonts = loaded(resources.get("Font", {}))
        objects = loaded(resources.get("XObject", {}))
        if not isinstance(fonts, dict) or not isinstance(objects, dict):
            return False
        for spec in fonts.values():
            tick()
            if not isinstance(spec, PDFObjRef):
                direct_fonts += 1
                continue
            font = cached_fonts.get(spec.objid)
            if font is None:
                return False
            name = font.fontname
            if isinstance(name, bytes):
                name = fix_fontname_bytes(name)
            if not isinstance(name, str) or named.setdefault(name, font) is not font:
                return False
        for spec in objects.values():
            tick()
            stream = loaded(spec)
            if not isinstance(stream, PDFStream):
                return False
            if stream.get("Subtype") is LITERAL_FORM and "BBox" in stream:
                has_form = True
                if form_resources := stream.get("Resources"):
                    pending.append(form_resources)
    if has_form and direct_fonts:
        # A form can instantiate the same direct definition on each use,
        # including when it inherits an outer resource dictionary.
        return False

    observed_direct: set[str] = set()
    for char in chars:
        tick()
        name = char.get("fontname")
        if not isinstance(name, str) or name == "unknown":
            return False
        if name not in named:
            observed_direct.add(name)
    # Without forms each direct definition creates one font. Require a
    # distinct observed name for each, apart from all cached font names.
    return len(observed_direct) == direct_fonts


def _font_resource_chars(page, tick):
    """Classification copies retaining the decoder's actual font identity.

    pdfplumber exposes a font name, which multiple resources can share. Replay
    ambiguous pages with unknowns through its own device, tagging LTChars while the
    font object is available. Source page objects and returned words stay intact.
    Keep fonts alive during replay, including uncached inline form resources,
    so object identities cannot be recycled between forms.
    """
    from pdfminer.layout import LTChar, LTContainer
    from pdfminer.pdfinterp import PDFPageInterpreter
    from pdfplumber.page import PDFPageAggregatorWithMarkedContent

    fonts: dict[int, object] = {}

    class ResourceDevice(PDFPageAggregatorWithMarkedContent):
        def render_char(self, matrix, font, *args, **kwargs):
            tick()
            advance = super().render_char(matrix, font, *args, **kwargs)
            fonts[id(font)] = font
            self.cur_item._objs[-1]._identifier_font_resource = id(font)
            return advance

    device = ResourceDevice(page.pdf.rsrcmgr, pageno=page.page_number, laparams=page.pdf.laparams)
    PDFPageInterpreter(page.pdf.rsrcmgr, device).process_page(page.page_obj)

    def collect(obj):
        tick()
        if isinstance(obj, LTChar):
            yield {**page.process_object(obj), "_font_resource": obj._identifier_font_resource}
        elif isinstance(obj, LTContainer):
            for child in obj:
                yield from collect(child)

    return list(collect(device.get_result()))


def _safe_pdf_page(page, tick):
    """The page to read, and runs its labels govern before cleanup that every
    route also masks. With no identifier drawn over its label, or each one
    kept, that is the source page. Otherwise it is a fresh derived page
    without that identifier's digits, nor the delimiters between them, so
    the label reads whole again and governs its own box. FilteredPage owns
    its objects mapping; the source page and every non-character object
    (table rules) stay intact. Cleanup can change which label governs a
    value kept on the page, so the runs are those the protection was decided
    from and those the original page's labels govern in full.
    """
    tick()
    chars = page.chars
    if any(_UNMAPPED_GLYPH.fullmatch(c["text"]) for c in chars) and not _pdf_font_names_unique(page, chars, tick):
        chars = _font_resource_chars(page, tick)
    apart = _refuse_unreadable_identifier(chars, tick, page.height)
    for char in page.chars if apart else ():
        if _place(char) in apart:
            char["text"] = "?"
    hidden = _overlaid_digits(page.chars, tick)
    if not hidden:
        return page, set()
    words = page.extract_words()
    # Kept on the page, a run can read as a label's value in its text, so
    # only what the reader governs without split runs is kept (AA96). A kept
    # run printed under a label also leaves that label no value on its row
    # (`_beside`), so labels are read here as their row's text reads them:
    # one measured empty past a far value (AA98) keeps no more either. The
    # printed labels alone decide it: keeping a run moves which label governs
    # what else is there, so a label only a variant reading sees may add masks
    # below and may not keep what the printed page would have removed.
    governed = _governed_reading(words, tick, split=False, measured=False)
    spelling = prepare_runs(governed).spelling
    protected = {tuple(round(box[k], 3) for k in ("x0", "x1", "top", "bottom"))
                 for raw, box in _page_identifiers(words, tick)[1]
                 if "".join(re.findall(r"[0-9]", raw)) in spelling}
    if protected:
        hidden = _overlaid_digits(page.chars, tick, protected=protected)
    if not hidden:
        return page, governed
    safe = page.filter(lambda obj: True)
    safe.objects["char"] = [c for c in page.chars if id(c) not in hidden]
    tick()
    # Read in full before cleanup: a removed copy no longer shows the
    # cleaned page's reader that a label governs its digits, and the
    # protection's own reading leaves out split runs and what a label
    # measured empty past a far value governs.
    return safe, governed | _governed_runs(words, tick)


def extract_pdf_text(path: str, pages: list[int] | None = None, workspace: str | None = None, *,
                     _source: bytes | None = None) -> dict[int, str]:
    """Extract text from PDF, page by page.

    Args:
        path: Path to PDF file.
        pages: Optional list of 0-indexed page numbers. None = all pages.
        workspace: If provided, path must resolve within this directory.

    Returns:
        Dict mapping page number (0-indexed) to extracted text.

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If path escapes workspace or file is too large.
        IndexError: If a requested page number is out of range.
        RuntimeError: If the installed parsing stack is not the locked one.
    """
    # BEFORE the import, for the reason `extract_excel` refuses before its own:
    # a document that is going to be refused must not be opened, and the refusal
    # is about the library that would open it.
    _require_locked_parsers()

    import pdfplumber

    checked = _validate_file_path(path, {".pdf"}, workspace=workspace)

    budget = _Budget(f"Reading {redact(path)}")
    result = {}
    with pdfplumber.open(checked if _source is None else io.BytesIO(_source)) as pdf:
        num_pages = len(pdf.pages)
        target_pages = pages if pages is not None else range(num_pages)
        _refuse_too_many_pages(len(target_pages), path)
        for i in target_pages:
            if i < 0 or i >= num_pages:
                raise IndexError(
                    f"Page {i} out of range for {redact(path)} "
                    f"({num_pages} pages)")
            budget.tick()
            page, preserved_runs = _safe_pdf_page(pdf.pages[i], budget.tick)
            text = page.extract_text() or ""
            budget.tick()   # the page itself may have crossed the deadline
            budget.charge(text)
            runs = _governed_runs(page.extract_words(), budget.tick) | preserved_runs
            result[i] = mask_ssn(text, runs, tick=budget.tick)
    budget.tick()
    return result


# pdfplumber's own line tolerance: words whose tops differ by this much share a row.
_ROW_TOLERANCE = 3


def _word_rows(words: list[dict]) -> list[list[dict]]:
    """Rows as pdfplumber's text forms them: each word joins the row of the
    word above it in reading order when their tops are within the tolerance,
    so a row can step down in small changes of font size."""
    rows: list[list[dict]] = []
    previous = None
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if rows and word["top"] - previous <= _ROW_TOLERANCE:
            rows[-1].append(word)
        else:
            rows.append([word])
        previous = word["top"]
    return [sorted(row, key=lambda w: w["x0"]) for row in rows]


# A label governs the value printed beside it on its row or just under it in
# its column: the box a form prints. Page text loses that. A rotated sidebar,
# a form-code row or a margin glyph can land between the label's line and the
# value's (Form 540's header SSN, W-2 and 1099 copies), so every PDF route also
# masks by position. Distances are in the label's own height; the filled
# official forms put a value at most 9.1 heights right of its label, the next
# dependent 14.4 beyond the last (Form 540), 1.8 to one side below it, and a
# Form 2441 provider 12.3 down its column. A dot leader printed right after a
# label carries it across the row (FTB 3532's line 3: 42 heights of dots), so
# its first value is measured from the leader's end. Past its heading's reach
# a column runs from entry to entry, as far as a filer leaves rows without a
# number (Form 1095-C's date-of-birth rows), with no word at all printed
# across it between: a statement's own headings print larger than its labels.
_BESIDE = 12.0   # how far right of its label, on its row, its first value may start
_CHAIN = 20.0    # how far beyond one value on that row the next may start
_UNDER = 2.5     # how far below its label a boxed value may print
_ASIDE = 2.0     # how far outside the label's span that value may start
_COLUMN = 14.0   # how far below its heading label a column's first entry may print
_LINED = 0.35    # how far off its first entry's edges or centre a column's entry may print (IT-201's dependents: 0.02)
_RUN = 64.0      # how far below a column's last entry its next may print (a 1095-C page's 13 rows: 60.4)
_DOTS = 2.0      # how far from its label, and from each other, a leader's dots may print (Schedule 1's first: 1.5)
_BIN = 20.0      # the width of the strips a page's words are indexed in
_STRIPS = int(14400 // _BIN)   # a PDF page is at most 14,400 points wide
_LEADER = re.compile(r"[.\u2026]+")   # a word printed as dots alone
_WRAP = 64       # characters of a heading phrase's end read ("individual taxpayer identification": 34)
_CAPTION = re.compile(r"^(?:\((?:[a-z]|[0-9]+[a-z]?)\)|[a-z]\.|[0-9]+[a-z]?)(?:\s|$)", re.I)
_NUMBERED = re.compile(r"^(?:\([0-9]+[a-z]?\)|[0-9]+[a-z]?)(?:\s|$)", re.I)
_EMPTY_ENTRY = re.compile(r"^(?:N/?A|Applied for|Tax[- ]Exempt|Died)$", re.I)   # Schedule EIC line 2: "Died"
_LABEL_TAIL = re.compile(r"[\s.:)]*(?:or\s+other\s+TIN[\s.:)]*)?", re.I)   # what may end a label's phrase after it (1095-B/C)
_ID_COLUMN = re.compile(r"SSN\s+or\s+ITIN", re.I)   # IT-213's unnumbered child identifier column
_ABUT = 0.05     # points apart at most for words a hidden glyph split (TY2024 1040's "num b e r")


def _row_text(row: list[dict]) -> tuple[str, list[int]]:
    """The row's words joined by a space unless they abut, and where each
    starts: the TY2024 Form 1040 draws spaces over "number" in its
    dependents' heading, splitting it into words that touch."""
    starts, parts, offset = [], [], 0
    for i, word in enumerate(row):
        if i:
            gap = "" if word["x0"] - row[i - 1]["x1"] <= _ABUT else " "
            parts.append(gap)
            offset += len(gap)
        starts.append(offset)
        parts.append(word["text"])
        offset += len(word["text"])
    return "".join(parts), starts


def _phrases(row: list[dict]) -> list[list[dict]]:
    """A row's words in groups no further apart than a word is tall: the
    cells of a heading row."""
    out: list[list[dict]] = []
    for word in row:
        if out and word["x0"] - out[-1][-1]["x1"] <= word["bottom"] - word["top"]:
            out[-1].append(word)
        else:
            out.append([word])
    return out


def _wrapped_label_words(rows: list[list[dict]], tick) -> list:
    """Identifier headings printed on two rows: "(2) Social security" over
    "number" (the TY2024 Form 1040's dependents) and "(2) Identifying" over
    "number" (Form 1040-NR's). A label starts in the upper phrase and ends
    the lower one, optionally followed by its value, and starts no further below the
    upper than it is tall. Return its matched upper words, lower words,
    complete upper phrase, and whether only a split value after it ends its
    lower phrase: overlap detection includes "Your" before the match, while
    the positional reader keeps the match's own box.
    Only an upper phrase's last `_WRAP` characters are read, where such a
    label starts."""
    labels = []
    for upper, lower in zip(rows, rows[1:]):
        tick()
        heads = _phrases(upper)
        ends = [head[-1]["x1"] for head in heads]
        read: dict[int, tuple] = {}
        for tail in _phrases(lower):
            tick()
            j = bisect.bisect_right(ends, tail[0]["x0"])
            if j == len(heads) or heads[j][0]["x0"] >= tail[-1]["x1"]:
                continue
            if j not in read:
                read[j] = (*_row_text(heads[j]), max(w["bottom"] for w in heads[j]))
            head_text, starts, head_bottom = read[j]
            top, bottom = tail[0]["top"], max(w["bottom"] for w in tail)
            if top - head_bottom > bottom - top:
                continue
            cut = max(len(head_text) - _WRAP, 0)
            joined = f"{head_text[cut:]} {_row_text(tail)[0]}"
            found, values, spelled, _ = identifier_spans(joined)
            limit = min([start for start, _ in values] + [start for start, _, _ in spelled],
                        default=len(joined))
            match = next(((cut + start, end) for start, end, _ in found
                          if start < len(head_text) - cut < end
                          and _LABEL_TAIL.fullmatch(joined, end, limit)), None)
            by_split = False
            if match is None:
                # A split value after the label ends its phrase as the other
                # spellings do. Only after it: a split-shaped figure before
                # the label must not stop it reading as one.
                splits = [start for start, _ in split_spans(joined)]
                match = next(((cut + start, end) for start, end, _ in found
                              if start < len(head_text) - cut < end
                              and _LABEL_TAIL.fullmatch(joined, end, min([limit, *(s for s in splits if s >= end)]))),
                             None)
                by_split = match is not None
            if match is not None:
                low, end = match
                _, tail_starts = _row_text(tail)
                label_tail = _covered(tail, tail_starts, 0, end - (len(head_text) - cut + 1))
                labels.append((_covered(heads[j], starts, low, len(head_text)), label_tail, heads[j], by_split))
    return labels


def _wrapped_labels(rows: list[list[dict]], tick) -> list:
    labels = []
    for head, tail, _, by_split in _wrapped_label_words(rows, tick):
        box = {**_box(head + tail), "top": tail[0]["top"], "bottom": max(w["bottom"] for w in tail)}
        box["row_x1"] = max(w["x1"] for w in tail)
        box["split_tail"] = by_split
        labels.append((box, False, box["row_x1"]))
    return labels


def _covered(row: list[dict], starts: list[int], start: int, end: int) -> list[dict]:
    return row[max(bisect.bisect_right(starts, start) - 1, 0):bisect.bisect_left(starts, end)]


def _box(words: list[dict]) -> dict:
    return {"x0": min(w["x0"] for w in words), "x1": max(w["x1"] for w in words),
            "top": min(w["top"] for w in words), "bottom": max(w["bottom"] for w in words)}


def _leader_end(label: dict, row: list[dict], k: int) -> float:
    """Where the dot leader starting at `row[k]`, right after `label`, ends;
    the label's own end if there is none."""
    end = label["x1"]
    while (k < len(row) and _LEADER.fullmatch(row[k]["text"])
           and row[k]["x0"] - end <= _DOTS * (label["bottom"] - label["top"])):
        end = row[k]["x1"]
        k += 1
    return end


def _in_reach(row: list[dict], starts: list[int], value_starts: list[int], end: int, reach: float,
              height: float) -> bool:
    """The first value page text puts after `end`, a label's, starts within
    `_BESIDE` heights of `reach`, where `_beside` measures that label's
    first value from."""
    at = bisect.bisect_left(value_starts, end)
    return (at < len(value_starts)
            and row[bisect.bisect_right(starts, value_starts[at]) - 1]["x0"] - reach <= _BESIDE * height)


def _page_identifiers(words: list[dict], tick, *, variant_labels=False,
                      values_carry=True) -> tuple[list, list, list, set, list]:
    """The page's identifier labels (box, carries, where its row's reach
    starts), runs still to mask (text, box), identifiers spelled another way
    (box, masked by the page itself), the ids of every word an identifier
    or a label's note covers: none of them ends a column, and split runs
    (text, box, the ids of the words they cover), masked where a label
    governs them (`split_spans`)."""
    labels: list[tuple[dict, bool, float]] = []
    values: list[tuple[str, dict]] = []
    splits: list[tuple[str, dict, set[int]]] = []
    spelled: list[tuple[dict, bool]] = []
    covered: set[int] = set()
    rows = _word_rows(words)
    for row in rows:
        tick()
        text, starts = _row_text(row)
        found_labels, found_values, found_spelled, notes = identifier_spans(
            text, variant_labels=variant_labels, values_carry=values_carry)
        value_starts = sorted({low for low, _ in found_values} | {low for low, _, _ in found_spelled})
        row_top = min(w["top"] for w in row)
        phrases = _phrases(row)
        phrase_of: dict[int, tuple[list[dict], str, int]] = {}   # a word's phrase, its text, and where it ends in the row's
        read = 0
        for phrase in phrases:
            tick()
            read += len(phrase)
            phrase_end = starts[read - 1] + len(row[read - 1]["text"])
            phrase_of.update((id(w), (phrase, _row_text(phrase)[0], phrase_end)) for w in phrase)
        leaders: dict[tuple, float] = {}   # labels in one word ("SSN/ITIN") share its leader
        for low, high, carries in found_labels:
            tick()
            cover = _covered(row, starts, low, high)
            box = _box(cover)
            phrase, phrase_text, phrase_end = phrase_of[id(cover[0])]
            ends_phrase = bool(_LABEL_TAIL.fullmatch(text, high, phrase_end))
            box["row_top"] = row_top
            box["phrase_end"] = ends_phrase
            box["phrase_x0"] = phrase[0]["x0"]
            box["numbered"] = bool(_NUMBERED.match(phrase_text)) and phrase is phrases[0] and ends_phrase
            box["caption"] = (bool(_CAPTION.match(phrase_text)) or bool(_ID_COLUMN.fullmatch(phrase_text))) and ends_phrase and box["x0"] - phrase[0]["x0"] <= _BESIDE * (box["bottom"] - box["top"])
            if box["caption"]:
                box["x0"] = phrase[0]["x0"]
            k = bisect.bisect_left(starts, high)
            key = (k, box["x1"], box["bottom"] - box["top"])
            if key not in leaders:
                leaders[key] = _leader_end(box, row, k)
            # Page text joins distant columns with one space. A value only
            # fills this label's box when it also prints within its beside
            # reach; otherwise the label still governs the SSN below it, and
            # is marked `far_value`: page text alone reads it as carrying.
            if carries:
                carries = _in_reach(row, starts, value_starts, high, leaders[key], box["bottom"] - box["top"])
                box["far_value"] = not carries
            labels.append((box, carries, leaders[key]))
        for low, high in found_values:
            cover = _covered(row, starts, low, high)
            covered.update(id(w) for w in cover)
            values.append((text[low:high], _box(cover)))
        for low, high, masked in found_spelled:
            cover = _covered(row, starts, low, high)
            covered.update(id(w) for w in cover)
            spelled.append((_box(cover), masked))
        for low, high in notes:
            covered.update(id(w) for w in _covered(row, starts, low, high))
        for low, high in split_spans(text):
            cover = _covered(row, starts, low, high)
            splits.append((text[low:high], _box(cover), {id(w) for w in cover}))
    return labels + _wrapped_labels(rows, tick), values, spelled, covered, splits


def _is_under(box: dict, label: dict, height: float) -> bool:
    """`box` prints just under `label`, in the box the label heads."""
    return (box["x1"] >= label["x0"] - _ASIDE * height and box["x0"] <= label["x1"] + _ASIDE * height
            and -1 <= box["top"] - label["bottom"] <= _UNDER * height)


def _just_under(labels: list, items: list, tick) -> list:
    """For each label, the identifiers (box, run text or None if spelled
    otherwise, masked by the page) printed just under it."""
    items = sorted(items, key=lambda item: item[0]["top"])
    tops = [item[0]["top"] for item in items]
    out = []
    for label, *_ in labels:
        tick()
        height = label["bottom"] - label["top"]
        window = items[bisect.bisect_left(tops, label["bottom"] - 1):bisect.bisect_right(tops, label["bottom"] + _UNDER * height)]
        out.append([item for item in window if _is_under(item[0], label, height)])
    return out


def _beside(labels: list, items: list, under: list, tick) -> set[str]:
    """Each label's values on its row: the first identifier to its right
    within reach, then each one within reach of the one before (Form 540's
    dependents, "Spouse" or a glyph between). A label whose value prints
    under it has none on its row; one whose first value the page masked
    itself shows last fours only, and governs nothing after it (a broker's
    account number further along). A filer's hyphens say nothing about the
    next value."""
    items = sorted(items, key=lambda item: item[0]["top"])
    tops = [item[0]["top"] for item in items]
    tallest = max((item[0]["bottom"] - item[0]["top"] for item in items), default=0.0)
    runs: set[str] = set()
    for (label, _, start), below in zip(labels, under):
        tick()
        height = label["bottom"] - label["top"]
        window = items[bisect.bisect_left(tops, label["top"] - tallest):bisect.bisect_left(tops, label["bottom"])]
        row = sorted((item for item in window if item[0]["bottom"] > label["top"] and item[0]["x0"] >= label.get("row_x1", label["x1"]) - 1),
                     key=lambda item: item[0]["x0"])
        if below or not row or row[0][2]:
            continue
        reach, limit = start, _BESIDE
        for box, raw, _ in row:
            if box["x0"] - reach > limit * height:
                break
            if raw is not None:
                runs.add(raw)
            reach, limit = box["x1"], _CHAIN
    return runs


def _strip(x: float) -> int:
    """The vertical strip of the page `x` falls in, the page's first or last
    for an `x` off it."""
    return min(max(int(x // _BIN), 0), _STRIPS)


def _strip_span(x0: float, x1: float) -> range:
    """The vertical strips of the page from `x0` to `x1`."""
    return range(_strip(x0), _strip(x1) + 1)


def _strips(words: list[dict]) -> dict[int, list]:
    """The words indexed by the vertical strips of the page they cross."""
    index: dict[int, list] = {}
    for w in words:
        for strip in _strip_span(w["x0"], w["x1"]):
            index.setdefault(strip, []).append(w)
    return index


def _over(index: dict, box: dict) -> list[dict]:
    """The indexed words printed above `box` and overlapping its span."""
    seen: dict[int, dict] = {}
    for strip in _strip_span(box["x0"], box["x1"]):
        for w in index.get(strip, ()):
            if w["x1"] > box["x0"] and w["x0"] < box["x1"] and w["bottom"] <= box["top"] + 1:
                seen[id(w)] = w
    return list(seen.values())


def _by_height(labels: list) -> list:
    """Labels in classes of height within a factor of two, each sorted by
    bottom, so one tall label widens only its own class's reach."""
    classes: dict[int, list] = {}
    for k, (label, *_) in enumerate(labels):
        height = label["bottom"] - label["top"]
        classes.setdefault(int(math.log2(max(height, 1.0))), []).append((label["bottom"], k, height))
    return [(sorted(members), max(h for _, _, h in members)) for members in classes.values()]


def _in_column(box: dict, above: list[dict], label: dict, height: float, strict: bool = False) -> bool:
    """`box` is in the column `label` heads: below it, in its span, and no
    word printed between, across `box`, as short as the label's own text,
    or when `strict` no word at all."""
    ceiling = next((w["bottom"] for w in above if strict or w["bottom"] - w["top"] <= height + 1), float("-inf"))
    return (box["top"] > label["bottom"] >= ceiling - 1
            and box["x1"] > label["x0"] - height and box["x0"] < label["x1"] + height)


def _edges(box: dict) -> tuple[float, float, float]:
    """The x of `box`'s left edge, right edge and centre: a column's entries
    line up on one, by how the form's boxes align what is typed in them."""
    return box["x0"], box["x1"], (box["x0"] + box["x1"]) / 2


def _lines_up(box: dict, column: tuple) -> bool:
    """`box` prints with an edge or its centre where `column`'s first entry does."""
    _, height, *first = column
    return any(abs(x - at) <= _LINED * height for x, at in zip(_edges(box), first))


def _edge_strips(column: tuple) -> set[int]:
    """The strips an entry's edge or centre falls in when it lines up with
    `column`'s first entry."""
    _, height, *first = column
    reach = _LINED * height
    return {strip for x in first for strip in _strip_span(x - reach, x + reach)}


def _lined_columns(columns: dict, lined: dict, box: dict) -> list:
    """The columns `box` may line up with, as (label index, height, column):
    those filed under the strips its edges and centre fall in, within reach
    of their last entry. Entries come top to bottom, so a column out of
    reach of one is out of reach of every later one, and is dropped."""
    live = []
    for k in sorted(set().union(*(lined.get(_strip(x), ()) for x in _edges(box)))):
        last, height = columns[k][:2]
        if box["top"] - last <= _RUN * height:
            live.append((k, height, columns[k]))
        else:
            _drop_column(columns, lined, k)
    return live


def _drop_column(columns: dict, lined: dict, k: int) -> None:
    for strip in _edge_strips(columns.pop(k)):
        lined[strip].discard(k)


def _start_column(columns: dict, lined: dict, k: int, box: dict, height: float) -> None:
    """`box` is the first entry of label `k`'s column: file the column under
    the strips a lined-up entry's edges fall in, taking over each column the
    entry lines up with. A heading lower down starts a table of its own, and
    a strip holds no more columns than it has places to line up."""
    for j, _, column in _lined_columns(columns, lined, box):
        if _lines_up(box, column):
            _drop_column(columns, lined, j)
    columns[k] = (box["bottom"], height, *_edges(box))
    for strip in _edge_strips(columns[k]):
        lined.setdefault(strip, set()).add(k)


def _under(labels: list, items: list, under: list, printed: list[dict], tick) -> set[str]:
    """Runs under a label with no value on its row: just below it, or down
    its column with nothing printed between but other identifiers, notes on
    the label, and the entries typed in the column's boxes, which print
    larger than the form's own labels (Form 2441's providers, one of them
    "Tax-Exempt"). Past the label's own reach a column runs on from entry
    to entry, each lined up with its first by an edge or the centre, within
    `_RUN` heights of the last, and with no word at all printed across it
    between: past as many rows as a filer leaves without a number (Form
    1095-C's date-of-birth rows), whatever the filer's hyphens do to an
    entry's width in a centred box (Form 1095-B's), but never past a
    statement's own heading, printed larger than its labels. An entry the
    page masked itself neither starts a column nor ends one, and a label whose own value just
    under it the page masked is a box's label on a statement, heading no
    column; a filer's hyphens in the first entry do not end it (Form 2441's
    qualifying persons). A header SSN typed in a comb box spans it, so its
    right edge can line up with the amounts down the margin under it (Form
    5695's page 2), and the column masks those that are identifier-shaped;
    IT-201's page 3 header is 3 points off its amounts."""
    free = [k for k, (_, carries, _) in enumerate(labels) if not carries]
    heads = {k for k in free if not any(masked for _, _, masked in under[k])}
    classes = [(reach, members, tallest, group) for caption, reach in ((False, _COLUMN), (True, _RUN))
               for group in [[k for k in free if bool(labels[k][0].get("caption")) == caption]]
               for members, tallest in _by_height([labels[k] for k in group])]
    index = _strips(printed)
    columns: dict[int, tuple] = {}     # a column's last entry's bottom, label height, first entry's edges and centre
    lined: dict[int, set[int]] = {}    # the columns an entry with an edge or centre in each strip may line up with
    runs = set()
    for box, raw, masked in sorted(items, key=lambda item: item[0]["top"]):
        tick()
        if masked:
            continue
        above = sorted(_over(index, box), key=lambda w: -w["bottom"])
        window = [(group[j], height, None) for reach, members, tallest, group in classes
                  for _, j, height in members[bisect.bisect_left(members, (box["top"] - reach * tallest,)):
                                              bisect.bisect_right(members, (box["top"] + 1, float("inf")))]]
        for k, height, column in window + _lined_columns(columns, lined, box):
            tick()
            label = labels[k][0]
            if column is not None:
                governed = _lines_up(box, column) and _in_column(box, above, label, height, strict=True)
            else:   # a spelled entry is masked already, and counts only toward a column it starts
                governed = ((raw is not None and _is_under(box, label, height))
                            or (k in heads and box["top"] - label["bottom"] <= (_RUN if label.get("caption") else _COLUMN) * height
                                and _in_column(box, above, label, height, strict=box["top"] - label["bottom"] > _COLUMN * height)))
            if governed:
                if raw is not None:
                    runs.add(raw)
                if k in columns:
                    columns[k] = (box["bottom"], *columns[k][1:])
                elif k in heads:
                    _start_column(columns, lined, k, box, height)
                break
    return runs


def _lone_labels(labels: list, items: list, under: list, tick) -> list:
    """Free labels with no identifier below or beside, including raised values."""
    out = []
    ordered = sorted(items, key=lambda item: item[0]["top"])
    tops = [item[0]["top"] for item in ordered]
    tallest = max((b["bottom"] - b["top"] for b, *_ in items), default=0.0)
    for entry, below in zip(labels, under):
        tick()
        label, carries, _ = entry
        near = ordered[bisect.bisect_left(tops, label["top"] - tallest):bisect.bisect_left(tops, label["bottom"])]
        if not carries and not below and not any(b["bottom"] > label["top"] and b["x0"] >= label["x1"] - 1 for b, *_ in near):
            out.append(entry)
    return out


def _above(labels: list, items: list, tick) -> set[str]:
    """A signature line's number just above its otherwise empty label, typed
    anywhere in the line's field (Form 8332's is 12 points tall, its label's
    7). Whatever else ends there is masked too, the safe direction: a ZIP+4
    over a 1099's empty TIN, a FEIN typed without its hyphen over FTB 593's
    empty individual row."""
    out = set()
    ordered = sorted(items, key=lambda item: item[0]["bottom"])
    bottoms = [item[0]["bottom"] for item in ordered]
    for label, *_ in labels:
        tick()
        if not label.get("phrase_end"):
            continue
        height = label["bottom"] - label["top"]
        for box, raw, _ in ordered[bisect.bisect_left(bottoms, label["top"] - 1.5 * height):bisect.bisect_right(bottoms, label["top"])]:
            tick()
            if raw is not None and box["x1"] > label.get("phrase_x0", label["x0"]) and box["x0"] < label["x1"]:
                out.add(raw)
    return out


def _paragraph_labels(words: list[dict], labels: list, tick, boundaries: list | None = None) -> list:
    """A numbered identifier question lends only its beside reach to the
    indented, flush instruction lines below it, stopping at the next item."""
    rows = _word_rows(words)
    tops = [min(w["top"] for w in row) for row in rows]
    out = []
    numbered_rows = {label.get("row_top", label["top"]) for label, *_ in (labels if boundaries is None else boundaries) if label.get("numbered")}
    for label, *_ in labels:
        tick()
        if not label.get("numbered"):
            continue
        height = label["bottom"] - label["top"]
        last, left = label["bottom"], None
        for j in range(bisect.bisect_right(tops, label["top"]), len(rows)):
            tick()
            if tops[j] in numbered_rows:
                break
            phrase = _phrases(rows[j])[0]
            box = _box(phrase)
            x = box["x0"]
            if box["top"] - last > height or (left is None and not 0 <= x - label["phrase_x0"] <= 2 * height) or (left is not None and abs(x - left) > 1):
                break
            text = _row_text(phrase)[0]
            _, values, spelled, _ = identifier_spans(text)
            if values or spelled:
                break
            out.append((box, False, box["x1"]))
            left, last = x, box["bottom"]
    return out


def _far_values_carry(labels: list) -> list:
    """`labels` with each `far_value` one carrying, as its row's text reads it."""
    return [(label, carries or label.get("far_value", False), start) for label, carries, start in labels]


def _governed_runs(words: list[dict], tick=lambda: None, *, split: bool = True, measured: bool = True) -> set[str]:
    """The text of each identifier-shaped run the page prints in an
    identifier label's box, whatever order the page's text puts them in.
    `tick` is the caller's time budget, checked as the page is read.
    Without `split`, neither split runs nor a label only a split value ends.
    Without `measured`, a `far_value` label carries that value."""
    runs = _governed_reading(words, tick, split=split, measured=measured)
    if any(identifier_text(w["text"]).text != w["text"] for w in words):
        runs |= _governed_reading(words, tick, split=split, measured=measured, variant_labels=True)
        if split:
            # A filled value on the label row must not close its column to
            # variant targets. Keep this reading additive and limited to
            # variant targets, preserving ordinary figures below a
            # label whose original spelling already fills its box.
            runs |= _governed_reading(words, tick, split=split, measured=measured,
                                      variant_labels=True, values_carry=False)
    return runs


def _governed_reading(words: list[dict], tick, *, split: bool, measured: bool,
                      variant_labels=False, values_carry=True, extra_targets=()) -> set[str]:
    """One positional reading; added labels cannot withdraw an original mask."""
    labels, values, spelled, covered, splits = _page_identifiers(
        words, tick, variant_labels=variant_labels, values_carry=values_carry)
    splits.extend(extra_targets)
    if extra_targets:
        # A stack can sit under "Your" in "Your social security number".
        # The refusal's field includes the complete heading phrase; original
        # masks retain their original label geometry on every other call.
        labels = [({**box, "x0": min(box["x0"], box.get("phrase_x0", box["x0"]))}, carries, start)
                  if box.get("phrase_end") else (box, carries, start) for box, carries, start in labels]
    if not split:
        labels, splits = [entry for entry in labels if not entry[0].get("split_tail")], []
    if not measured:
        labels = _far_values_carry(labels)
    if not labels or not (values or splits):
        return set()
    items = [(box, raw, False) for raw, box in values] + [(box, None, masked) for box, masked in spelled]
    under = _just_under(labels, items, tick)
    placeholders = []   # typed in an empty box: no column ends at one, and a row's reach steps over it
    for row in _word_rows(words):
        tick()
        for phrase in _phrases(row):
            tick()
            if _EMPTY_ENTRY.fullmatch(_row_text(phrase)[0]):
                covered.update(id(w) for w in phrase)
                placeholders.append((_box(phrase), None, False))
    printed = [w for w in words if id(w) not in covered]
    lone = _lone_labels(labels, items, under, tick)
    extra = _paragraph_labels(words, lone, tick, boundaries=labels)
    # A split run is masked where a label governs it, and decides nothing
    # else: not that a label's value prints under it (`under`), nor that a
    # label is lone. `_beside` and `_above` only mask more with more runs
    # and labels; `_under` starts a column at its first entry, so it reads
    # the page both as main does, without split runs or a label only a split
    # value ends, and with them, split runs as entries whose words are no
    # longer printed across the column.
    targets = items + [(box, raw, False) for raw, box, _ in splits]
    plain = [k for k, (label, *_) in enumerate(labels) if not label.get("split_tail")]
    runs = (_beside(labels + extra, targets + placeholders, under + [[] for _ in extra], tick)
            | _above(lone, targets, tick))
    # A `far_value` label, empty because its value prints out of reach, is
    # free in `_under`, and lone where no item prints beside it, which only
    # adds to `_beside` and `_above`. `_under` hands a column to its first
    # label, so there it can be the first to govern an entry of another
    # heading's column and take that column over, lined up with that entry
    # and measured in its own height, leaving later entries the heading's
    # column would have reached. So `_under` also reads the page with those
    # labels carrying, as their row's text does.
    views = [labels]
    if measured and any(label.get("far_value") for label, *_ in labels):
        views.append(_far_values_carry(labels))
    split_words = set().union(*(ids for *_, ids in splits))
    unsplit = [w for w in printed if id(w) not in split_words]
    for view in views:
        runs |= _under([view[k] for k in plain], items, [under[k] for k in plain], printed, tick)
        if splits:
            runs |= _under(view, targets, under, unsplit, tick)
    if not values_carry:
        unreadable = {raw for raw, *_ in extra_targets}
        runs &= {raw for raw, _, _ in splits if raw in unreadable or identifier_text(raw).text != raw}
    return runs


def _mask_table_runs(table: list, runs, tick) -> list:
    """The runs a page's labels govern, masked in each cell of a table and
    across each row's cells."""
    out = []
    for row in table:
        tick()
        if isinstance(row, list):
            row = mask_row_runs([mask_runs(cell, runs, tick=tick) if isinstance(cell, str) else cell for cell in row],
                                runs, tick=tick)
        out.append(row)
    return out


def _identity_identifiers(row: list[dict], safe: str) -> list[dict]:
    """Positions of identifiers already masked in this row; never raw digits."""
    text = ' '.join(w['text'] for w in row)
    starts, offset = [], 0
    for word in row:
        starts.append(offset)
        offset += len(word['text']) + 1
    _, values, spelled, _ = identifier_spans(text)
    values += split_spans(text)
    view = identifier_text(text)
    allowed = set(re.findall(r'(?<![A-Za-z0-9])XXX-XX-[0-9]{4}(?![A-Za-z0-9])', safe))
    out = {}
    for low, high in values + [(a, b) for a, b, _ in spelled]:
        digits = [(view.source(m.start()), m[0]) for m in re.compile(r'[0-9]').finditer(
            view.text, view.canonical(low), view.canonical(high))]
        positions = [position for position, _ in digits]
        if len(positions) == 4 and text[low:high] in allowed:
            chunks = [(low, high, text[low:high])]
        elif positions and len(positions) % 9 == 0:
            chunks = [(positions[i], positions[i + 8] + 1,
                       'XXX-XX-' + ''.join(digit for _, digit in digits[i + 5:i + 9]))
                      for i in range(0, len(positions), 9)]
        else:
            continue
        for left, right, masked in chunks:
            if masked not in allowed:
                continue
            bounds = _box(_covered(row, starts, left, right))
            key = (masked, *(round(float(bounds[k]), 1) for k in ('x0', 'x1', 'top', 'bottom')))
            out[key] = dict(zip(('text', 'x0', 'x1', 'top', 'bottom'), key))
    return list(out.values())


def _masked_words(words: list[dict], tick=lambda: None, *, identity_layout: bool = False,
                  preserved_runs: set[str] | None = None) -> list[dict]:
    """`mask_ssn` over the page's rows, top to bottom, so a label governs the
    row printed under it whatever order the content stream drew them in, then
    the runs a label governs by position, and `preserved_runs`, those
    `_safe_pdf_page` read before cleanup. A row the masker changes comes back
    as ONE word spanning it, holding the masked row: no position inside it
    can come back without the identifier."""
    rows = _word_rows(words)
    if not rows:   # every glyph left the page as an overlay
        return []
    texts = [" ".join(word["text"] for word in row) for row in rows]
    runs = _governed_runs(words, tick) | (preserved_runs or set())
    masked = mask_ssn("\n".join(texts), runs, tick=tick).split("\n")
    if len(masked) != len(rows):
        raise RuntimeError("masking changed the page's row count")
    out = []
    for row, text, safe in zip(rows, texts, masked):
        if safe == text:
            out += [{"text": w["text"], **{k: round(float(w[k]), 1) for k in ("x0", "x1", "top", "bottom")}}
                    for w in row]
        else:
            box = {"text": safe, "x0": round(float(min(w["x0"] for w in row)), 1),
                   "x1": round(float(max(w["x1"] for w in row)), 1),
                   "top": round(float(min(w["top"] for w in row)), 1),
                   "bottom": round(float(max(w["bottom"] for w in row)), 1)}
            if identity_layout:
                # A consumer may locate names, but gets no original numeric
                # token from a changed row. Masked identifiers remain together
                # in the aggregate row; no component can reconstruct a full ID.
                box["masked_row"] = True
                box["identity_identifiers"] = _identity_identifiers(row, safe)
                out += [{"text": w["text"], **{k: round(float(w[k]), 1) for k in ("x0", "x1", "top", "bottom")}}
                        for w in row if not any(c.isdigit() for c in w["text"])]
            # A wrapped value masks on its first row and leaves the rest empty.
            if safe:
                out.append(box)
    return out


def extract_pdf_words(path: str, pages: list[int] | None = None, workspace: str | None = None, *,
                      identity_layout: bool = False) -> dict[int, list[dict]]:
    """Extract each page's words with their positions, for a reader that finds
    a value by where the form prints it: the row of a line number and the
    column under a heading, which text order does not record.

    Returns a dict mapping page number (0-indexed) to words, each
    `{"text", "x0", "x1", "top", "bottom"}` in points from the page's top left.
    With `identity_layout=True`, changed rows also carry safe nonnumeric word
    positions and masked identifier boxes; original numeric tokens stay hidden.
    Raises as `extract_pdf_text` does.
    """
    _require_locked_parsers()

    import pdfplumber

    checked = _validate_file_path(path, {".pdf"}, workspace=workspace)

    budget = _Budget(f"Reading the words in {redact(path)}")
    result = {}
    with pdfplumber.open(checked) as pdf:
        num_pages = len(pdf.pages)
        target_pages = pages if pages is not None else range(num_pages)
        _refuse_too_many_pages(len(target_pages), path)
        for i in target_pages:
            if i < 0 or i >= num_pages:
                raise IndexError(
                    f"Page {i} out of range for {redact(path)} "
                    f"({num_pages} pages)")
            budget.tick()
            page, preserved_runs = _safe_pdf_page(pdf.pages[i], budget.tick)
            words = page.extract_words()
            budget.tick()
            for word in words:
                budget.charge_cell(word["text"])
            result[i] = _masked_words(words, budget.tick, identity_layout=identity_layout,
                                      preserved_runs=preserved_runs)
            if identity_layout:
                for word in result[i]:
                    budget.charge_cell(word["text"])
                    for identifier in word.get("identity_identifiers", []):
                        budget.charge_cell(identifier["text"])
    budget.tick()
    return result


def extract_tables(path: str, pages: list[int] | None = None, workspace: str | None = None, *,
                   _source: bytes | None = None) -> dict[int, list[list]]:
    """Extract tables from PDF, page by page.

    Args:
        path: Path to PDF file.
        pages: Optional list of 0-indexed page numbers. None = all pages.
        workspace: If provided, path must resolve within this directory.

    Returns:
        Dict mapping page number to list of tables (each table is list of rows).

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If path escapes workspace or file is too large.
        IndexError: If a requested page number is out of range.
        RuntimeError: If the installed parsing stack is not the locked one.
    """
    _require_locked_parsers()

    import pdfplumber

    checked = _validate_file_path(path, {".pdf"}, workspace=workspace)

    budget = _Budget(f"Reading the tables in {redact(path)}")
    result = {}
    with pdfplumber.open(checked if _source is None else io.BytesIO(_source)) as pdf:
        num_pages = len(pdf.pages)
        target_pages = pages if pages is not None else range(num_pages)
        _refuse_too_many_pages(len(target_pages), path)
        for i in target_pages:
            if i < 0 or i >= num_pages:
                raise IndexError(
                    f"Page {i} out of range for {redact(path)} "
                    f"({num_pages} pages)")
            budget.tick()
            page, preserved_runs = _safe_pdf_page(pdf.pages[i], budget.tick)
            tables = page.extract_tables() or []
            # AFTER the extraction, and outside the `if`: a page that yields no
            # table is the one that charges nothing, and the last such page had
            # no check left after it at all.
            budget.tick()
            if tables:
                _charge_deep(budget, tables)
                runs = prepare_runs(_governed_runs(page.extract_words(), budget.tick) | preserved_runs)
                result[i] = [_mask_table_runs(mask_table(table, runs, tick=budget.tick), runs, budget.tick)
                             for table in tables]
    budget.tick()
    return result


def extract_excel(path: str, sheet_names: list[str] | None = None, workspace: str | None = None, *,
                  _source: bytes | None = None) -> dict[str, list[list]]:
    """Extract data from Excel workbook.

    Args:
        path: Path to .xlsx file.
        sheet_names: Optional list of sheet names. None = all sheets.
        workspace: If provided, path must resolve within this directory.

    Returns:
        Dict mapping sheet name to list of rows (each row is list of cell values).

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If path escapes workspace or file is too large.
        RuntimeError: If defusedxml is absent, so there is no XXE guard, or if
            the installed parsing stack is not the locked one.
    """
    # BEFORE the path validation and before openpyxl is imported: a workbook
    # that is going to be refused must not be opened, and `load_workbook` reads
    # XML the moment it is called. See the import guard at the top of this file
    # for why this is a refusal and not a warning.
    if not _XXE_GUARD_ACTIVE:
        raise RuntimeError(
            "defusedxml is not installed, so openpyxl would parse this "
            "workbook with the stdlib XML parser and no XXE guard. Source "
            "documents are untrusted input, so this is a refusal, not a "
            "warning. Install the pinned tree: "
            "sh agents/lib/run.sh -m pip install -r requirements.txt")

    # AFTER the guard check, which is about this same tree and says the sharper
    # thing: an absent `defusedxml` is drift too — the lock pins it — and the
    # message naming the XXE hole is the one worth printing over the message
    # naming a version mismatch.
    _require_locked_parsers()

    import openpyxl

    checked = _validate_file_path(path, {".xlsx"}, workspace=workspace)
    # BEFORE `load_workbook`, which decompresses the whole archive into memory:
    # the 100 MB cap bounds the ZIP, not the XML behind it.
    _refuse_a_zip_bomb(str(checked), source=_source)

    budget = _Budget(f"Reading {redact(path)}")
    wb = openpyxl.load_workbook(checked if _source is None else io.BytesIO(_source), data_only=True)
    try:
        targets = sheet_names if sheet_names is not None else wb.sheetnames
        # A sheet that is not there is a refusal naming the ones that are. It
        # used to be skipped, and `{}` with exit 0 is the one answer that reads
        # as "nothing in this workbook" for a misspelled or wrong-case name —
        # the worker records no figures and the tie-out gate cannot see the
        # balances it never learned about.
        for name in targets:
            if name not in wb.sheetnames:
                raise ValueError(
                    f"No sheet named {redact(name)!r} in {redact(path)}. "
                    f"Sheets: {[redact(n) for n in wb.sheetnames]}")
        # The sheet NAME is a string this module returns, and it was the one
        # that left unmasked: `excel` prints it as a JSON key, so a workbook
        # with a sheet named after an identifier disclosed it on the success
        # path while the refusal above redacted the very same name. The masked
        # key is not a name this CLI can be handed back — no more than the
        # redacted ones in that refusal are — and renaming the sheet is the
        # answer to that; two sheets whose names differ only in the digits
        # being masked would collide into one key, which would drop a sheet of
        # a return, so that is a refusal rather than a silently shorter dict.
        extracted = {}
        for name in targets:
            # Names, like filenames, have no surrounding label to decide an
            # ambiguous spelling. Treat their identifier shapes as governed;
            # a Unicode dash must not print in the JSON key while the same
            # name is redacted in an unknown-sheet refusal.
            safe = mask_ssn(name, (), _governed=True)
            if safe in extracted:
                raise ValueError(
                    f"Two sheets in {redact(path)} mask to the same name "
                    f"{safe!r}, so one would be dropped. Rename them.")
            rows = []
            for row in wb[name].iter_rows(values_only=True):
                budget.tick()
                _charge_deep(budget, row)
                rows.append(row)
            extracted[safe] = mask_table(rows)
        budget.tick()
        return extracted
    finally:
        wb.close()


def extract_csv(path: str, encoding: str = "utf-8-sig", workspace: str | None = None, *,
                _source: bytes | None = None) -> list[list[str]]:
    """Extract data from CSV file.

    Args:
        path: Path to CSV file.
        encoding: File encoding (default utf-8-sig handles BOM).
        workspace: If provided, path must resolve within this directory.

    Returns:
        List of rows (each row is list of string values).

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If path escapes workspace or file is too large.
    """
    checked = _validate_file_path(path, {".csv"}, workspace=workspace)

    budget = _Budget(f"Reading {redact(path)}")
    stream = (open(checked, newline="", encoding=encoding) if _source is None
              else io.TextIOWrapper(io.BytesIO(_source), encoding=encoding, newline=""))
    with stream as f:
        rows = []
        for row in csv.reader(f):
            budget.tick()
            _charge_deep(budget, row)
            rows.append(row)
        # Masked BEFORE the last check, not after it: masking is the other
        # substantial pass over the file, and a route that ticks and then does
        # work has left that work outside its own budget. The PDF and workbook
        # routes mask per page and per sheet, inside the loop, so their trailing
        # tick already covers it.
        masked = mask_table(rows)
        budget.tick()
        return masked


def pdf_page_count(path: str, workspace: str | None = None) -> int:
    """Return number of pages in a PDF.

    Raises:
        FileNotFoundError: If file does not exist.
        ValueError: If path escapes workspace or file is too large.
        RuntimeError: If the installed parsing stack is not the locked one.
    """
    # Refused like the two extractors, not exempted as a "mere" count. It is
    # /tax-parse step 2.5's page-count probe, the one that decides whether a
    # document splits into sub-tasks, and it opens the PDF with the same
    # pdfminer stack — so a wrong answer here silently drops pages from the
    # parse that follows.
    _require_locked_parsers()

    import pdfplumber

    checked = _validate_file_path(path, {".pdf"}, workspace=workspace)

    with pdfplumber.open(checked) as pdf:
        return len(pdf.pages)


def classify_document(text: str) -> str:
    """Classify a tax document based on its text content.

    Args:
        text: Extracted text from document (typically first page).
              If None or empty, returns "unknown".

    Returns one of: w2, 1099-int, 1099-div, 1099-b, 1099-r, 1099-sa,
    1099-nec, 1099-misc, 1099-k, 1099-q, ca-592b, ca-593, 3921, 3922, brokerage_statement, foreign_bank,
    tax_return, unknown.
    """
    if not text:
        return "unknown"

    text_upper = text.upper()

    # These statements can refer to one another. Prefer the statement's own
    # title over a form number appearing in its instructions or attachments.
    ca_statement_titles = {
        "ca-592b": "RESIDENT AND NONRESIDENT WITHHOLDING TAX STATEMENT",
        "ca-593": "REAL ESTATE WITHHOLDING STATEMENT",
    }
    for doc_type, title in ca_statement_titles.items():
        if title in text_upper:
            return doc_type

    patterns = {
        # Forms 3921/3922 FIRST: their keywords are maximally specific, while
        # broker-issued 3921/3922 packets routinely mention generic phrases like
        # "cost basis" (1099-b) or "Form 1040" (tax_return) in their cover
        # text — insertion order is the tiebreak.
        "3921": ["EXERCISE OF AN INCENTIVE STOCK OPTION", "FORM 3921"],
        # Form 3922 = ESPP purchase-info (§423). Same shadowing risk as 3921:
        # broker packets say "COST BASIS", so 3922 must precede 1099-b.
        "3922": ["EMPLOYEE STOCK PURCHASE PLAN UNDER SECTION 423",
                 "TRANSFER OF STOCK ACQUIRED THROUGH AN EMPLOYEE STOCK PURCHASE",
                 "FORM 3922"],
        "w2": ["WAGE AND TAX STATEMENT", "FORM W-2"],
        "ca-592b": ["FORM 592-B"],
        "ca-593": ["FORM 593"],
        # The official form splits its title across lines, so its footer is
        # what matches. A bare "FORM 1099-Q" would also match "FORM 1099-QA",
        # the ABLE-account form, and any statement that only mentions one.
        "1099-q": ["PAYMENTS FROM QUALIFIED EDUCATION PROGRAMS", "FORM 1099-Q (REV"],
        "1099-int": ["INTEREST INCOME", "FORM 1099-INT"],
        "1099-div": ["DIVIDENDS AND DISTRIBUTIONS", "FORM 1099-DIV"],
        "1099-b": ["PROCEEDS FROM BROKER", "FORM 1099-B", "COST BASIS"],
        "1099-r": ["DISTRIBUTIONS FROM PENSIONS", "FORM 1099-R"],
        "1099-sa": ["DISTRIBUTIONS FROM AN HSA", "FORM 1099-SA"],
        "1099-nec": ["NONEMPLOYEE COMPENSATION", "FORM 1099-NEC"],
        "1099-misc": ["MISCELLANEOUS INFORMATION", "FORM 1099-MISC"],
        "1099-k": ["PAYMENT CARD", "FORM 1099-K"],
        "tax_return": ["FORM 1040", "U.S. INDIVIDUAL INCOME TAX RETURN"],
    }

    for doc_type, keywords in patterns.items():
        if any(kw in text_upper for kw in keywords):
            return doc_type

    # Check for brokerage statement patterns
    brokerage_kw = ["BROKERAGE", "CONSOLIDATED", "TAX REPORTING", "YEAR-END"]
    if any(kw in text_upper for kw in brokerage_kw):
        return "brokerage_statement"

    # Check for non-English (likely foreign bank document)
    ascii_ratio = sum(1 for c in text if ord(c) < 128) / max(len(text), 1)
    if ascii_ratio < 0.7:
        return "foreign_bank"

    return "unknown"


def scan_workspace(workspace_dir: str) -> list[dict]:
    """Scan source documents recursively and report each refused entry.

    Raises:
        NotADirectoryError: If workspace_dir is not a valid directory.
        RuntimeError: If the workspace holds a PDF and the installed parsing
            stack is not the locked one.
    """
    workspace = Path(workspace_dir).absolute()
    if not is_reparse_point(workspace) and not workspace.is_dir():
        raise NotADirectoryError(f"Not a directory: {redact(workspace_dir)}")

    inventory = source_inventory(workspace.parent, directory=workspace.name)
    for entry in inventory.refused:
        print(f"WARNING: {entry.diagnostic()}", file=sys.stderr)
    ignored = sum(entry.disposition == "ignored" for entry in inventory.entries)
    if ignored:
        print(f"Ignored {ignored} dot-prefixed entries or subdirectories.", file=sys.stderr)
    documents = []
    for file in inventory.documents:
        f = workspace.parent / file
        doc = {
            "file": file,
            "path": str(f),
            "filename": f.name,
            "extension": f.suffix.lower(),
            "size_kb": round(f.stat().st_size / 1024, 1),
        }

        # Classify by extension
        if f.suffix.lower() == ".pdf":
            # OUTSIDE the try, and per-PDF rather than at the top of the scan.
            # Outside, because that handler turns every exception into a
            # `doc_type: "error"` entry and a stderr line — a refusal routed
            # through it degrades into a warning, which is the exact shape the
            # defusedxml guard above was rewritten to stop being. Per-PDF,
            # because a workspace holding only CSVs opens no locked parser and
            # /tax-parse-crypto works on exactly that.
            #
            # This is the entry point most easily missed: `scan documents/` is
            # the FIRST command /tax-parse runs, it opens every PDF to classify
            # it, and its output is the routing table for everything after — a
            # document classified by an untested parser is one parsed as the
            # wrong form, or dropped.
            _require_locked_parsers()
            try:
                import pdfplumber
                with pdfplumber.open(str(f)) as pdf:
                    first_page_text = pdf.pages[0].extract_text() or "" if pdf.pages else ""
                    doc["doc_type"] = classify_document(first_page_text)
                    doc["page_count"] = len(pdf.pages)
            except ImportError:
                doc["doc_type"] = "error"
                doc["error"] = "pdfplumber not installed"
            except Exception as e:
                doc["doc_type"] = "error"
                # Sanitize error message — avoid leaking document content
                # that may contain SSNs or account numbers. Truncation was the
                # only sanitizing here, and a 200-character prefix of a parser
                # error is where an SSN would sit: redacted at ASSIGNMENT so
                # both consumers are covered, the stderr warning below and the
                # `error` field that rides out in the document list.
                err_msg = redact(e)
                if len(err_msg) > 200:
                    err_msg = err_msg[:200] + "..."
                doc["error"] = f"{type(e).__name__}: {err_msg}"
                print(f"WARNING: Failed to classify {redact(f.name)}: "
                      f"{type(e).__name__}: {redact(err_msg)}",
                      file=sys.stderr)
        elif f.suffix.lower() in (".xlsx", ".xls"):
            doc["doc_type"] = "excel" if f.suffix.lower() == ".xlsx" else "legacy_excel"
        elif f.suffix.lower() == ".csv":
            doc["doc_type"] = "csv"

        documents.append(doc)

    return documents


# "138,000.00", "138000", and the cents in a column of their own: "138,000 37".
_PRINTED_NUMBER = re.compile(r"(\d[\d,]*(?:\.\d+)?|(?<![.\d])\.\d+)(?:(?= +(\d\d)(?![\d.,])))?")
_PRINTED_CELL = re.compile(r"([-(]?)\s*\$?\s*(-?(?:\d[\d,]*(?:\.\d+)?|\.\d+))\s*\)?")
# Longer than any amount: a hostile file must not crash the gate or keep it busy.
_AMOUNT_CHARACTERS = 24
_LABELLED_COLUMNS = 60
_LABEL_TOTALS = 200_000
_TOTAL_LABEL = re.compile(r"\b(?:sub-?)?totals?\b", re.IGNORECASE)
_HEADING_YEARS = re.compile(r"20[1-4]\d")
PAGES_AT_ONCE = 200
_FEW_WORDS = 10
_PICTURE_SHARE = 0.25


def printed_cents(value: float) -> int:
    """An amount as a document prints it: to the cent, whatever marks its sign."""
    return round(abs(value) * 100)


def _with_whole_dollars(amounts: set[int]) -> set[int]:
    """A record may hold the whole dollar a printed amount rounds to, half either way."""
    down = {cents // 100 * 100 for cents in amounts if cents % 100 <= 50}
    return amounts | down | {-(-cents // 100) * 100 for cents in amounts if cents % 100 >= 50}


def _printed_numbers(text: str) -> set[int]:
    found = set()
    for match in _PRINTED_NUMBER.finditer(text):
        whole, cents = match[1].replace(",", ""), match[2]
        if len(whole) > _AMOUNT_CHARACTERS:
            continue
        found.add(printed_cents(float(whole)))
        if cents and "." not in whole:
            found.add(printed_cents(float(f"{whole}.{cents}")))
    return found


def _cell_value(cell: object) -> float | None:
    if isinstance(cell, (int, float)) and not isinstance(cell, bool) and math.isfinite(cell):
        return float(cell)
    text = cell.strip() if isinstance(cell, str) else ""
    match = _PRINTED_CELL.fullmatch(text) if len(text) <= _AMOUNT_CHARACTERS else None
    if match is None:
        return None
    value = float(match[2].replace(",", ""))
    return -abs(value) if match[1] else value


class _ColumnSum:
    """One column added up without the total rows that the table itself prints."""

    def __init__(self) -> None:
        self.total = self.group = 0.0
        self.count = 0
        self.all_named = True

    def add(self, value: float, named: bool, called_total: bool) -> bool:
        """False for a row that repeats the sum above it, which is not one more amount: a row called a
        total, or one with no name under two or more that have one."""
        may_be_total = self.count >= 1 if called_total else self.count >= 2 and self.all_named and not named
        if may_be_total and printed_cents(value) in (printed_cents(self.total), printed_cents(self.group)):
            self.group = 0.0
            return False
        self.total, self.group, self.count = self.total + value, self.group + value, self.count + 1
        self.all_named = self.all_named and named
        return True


def _row_labels(row) -> dict[int, str]:
    """The words of a row by column."""
    return {beside: cell.strip().casefold() for beside, cell in enumerate(row[:_LABELLED_COLUMNS])
            if isinstance(cell, str) and cell.strip() and _cell_value(cell) is None}


def _table_amounts(rows: Iterable) -> set[int]:
    """The cells of a table, each column's total, and its total for each label beside it."""
    rows = list(rows)
    # A label that stands once has no sum of its own, and an export has thousands of them.
    seen = Counter((beside, name) for row in rows for beside, name in _row_labels(row).items())
    found: set[int] = set()
    sums: dict[int, _ColumnSum] = defaultdict(_ColumnSum)
    totals: dict[tuple, float] = defaultdict(float)
    for number, row in enumerate(rows):
        values = [_cell_value(cell) for cell in row]
        named = any(value is None and str(cell or "").strip() for cell, value in zip(row, values))
        called_total = any(isinstance(cell, str) and _TOTAL_LABEL.search(cell) for cell in row)
        repeated = [key for key in _row_labels(row).items() if seen[key] > 1]
        for cell in row:
            found |= _printed_numbers(cell) if isinstance(cell, str) else set()
        for column, value in enumerate(values):
            if value is None:
                continue
            found.add(printed_cents(value))
            heading = number == 0 and _HEADING_YEARS.fullmatch(str(row[column]).strip())
            if heading or not sums[column].add(value, named, called_total):
                continue
            for key in repeated:
                if (column, *key) in totals or len(totals) < _LABEL_TOTALS:
                    totals[(column, *key)] += value
    return found | {printed_cents(total) for total in (*totals.values(), *(one.total for one in sums.values()))}


def _is_picture(page) -> bool:
    """Pictures over a good part of the page: with next to no text on it, a photo or a scan."""
    covered = sum(abs(image["width"] * image["height"]) for image in page.images)
    return covered >= _PICTURE_SHARE * float(page.width * page.height)


_FIELD_AMOUNT = r"[-(]?\$?(?:\d{1,3}(?:,\d{3})+|\d{1,8})(?:\.\d{0,2})?\)?"


def _field_text(field: object) -> str:
    """What a PDF form holds in one field. A field with several boxes keeps it one level up."""
    from pdfminer.pdftypes import resolve1
    from pdfminer.utils import decode_text
    for _ in range(8):
        if not isinstance(field, dict):
            break
        value = resolve1(field.get("V"))
        if value is not None:
            return decode_text(value) if isinstance(value, bytes) else value if isinstance(value, str) else ""
        field = resolve1(field.get("Parent"))
    return ""


class SourceText:
    """What each source document prints, read once for every check of a run."""

    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        self._pages: dict[str, dict[int, str]] = {}
        self._pictures: dict[str, list[int]] = {}
        self._amounts: dict[str, set[int] | None] = {}

    def pages(self, name: str) -> dict[int, str]:
        """A PDF's masked text by page, {} when it cannot be read."""
        if name not in self._pages:
            path, workspace = str(self.workspace / name), str(self.workspace)
            try:
                # In slices, as the parse reads it: one call has one time limit, and a statement can be long.
                count = pdf_page_count(path, workspace=workspace)
                _refuse_too_many_pages(count, path)
                self._pages[name] = {
                    number: text for start in range(0, count, PAGES_AT_ONCE)
                    for number, text in extract_pdf_text(
                        path, pages=list(range(start, min(start + PAGES_AT_ONCE, count))), workspace=workspace).items()}
            except Exception:
                # Never pass a parser's message on: it can quote the document.
                self._pages[name] = {}
        return self._pages[name]

    def pictures(self, name: str) -> list[int]:
        """The pages of a PDF that are a photo or a scan, counted from 1. Its other pages may have text."""
        if name not in self._pictures:
            short = [number for number, text in self.pages(name).items()
                     if len(text.split()) < _FEW_WORDS or not _printed_numbers(text)]
            self._pictures[name] = self._find_pictures(name, short) if short else []
        return self._pictures[name]

    def _find_pictures(self, name: str, short: list[int]) -> list[int]:
        import pdfplumber
        try:
            with pdfplumber.open(_validate_file_path(str(self.workspace / name), {".pdf"}, str(self.workspace))) as pdf:
                return [number + 1 for number in short if _is_picture(pdf.pages[number])]
        except Exception:
            return [number + 1 for number in short]

    def unprinted_fields(self, name: str) -> bool:
        """True for a PDF form with an amount in a field that its text does not hold: a reader sees that line empty."""
        import pdfplumber
        printed, text = _printed_numbers("\n".join(self.pages(name).values())), []
        try:
            with pdfplumber.open(_validate_file_path(str(self.workspace / name), {".pdf"}, str(self.workspace))) as pdf:
                text = [_field_text(annotation["data"]) for page in pdf.pages for annotation in page.annots]
        except Exception:
            return True  # What cannot be read is not known to be empty.
        # Only a field that is an amount and nothing else: a date, a phone or an ID number has another shape.
        return any(_printed_numbers(value) - printed for value in text if re.fullmatch(_FIELD_AMOUNT, value.strip()))

    def beside(self, name: str, page: int, number: str) -> list[str]:
        """The amounts that a form shows to the right of the number of a line, by their place on the page.

        Tax software draws its amounts over the form, and the text of a page can hold them far from their lines.
        On a Form 540 an amount stands 5 points above its number and the next row is 24 away; on a Form 1040 they are level and 12 away.
        """
        import pdfplumber
        try:
            with pdfplumber.open(_validate_file_path(str(self.workspace / name), {".pdf"}, str(self.workspace))) as pdf:
                words = [word for word in pdf.pages[page].extract_words() if re.search(r"[\w(-]", word["text"])]
        except Exception:
            return []
        found = []
        for label in words:
            if not re.fullmatch(number, label["text"]):
                continue
            level = label["top"] + label["bottom"]
            near = [word for word in words if abs(word["top"] + word["bottom"] - level) <= 12]
            before = max((word for word in near if word["x1"] <= label["x0"]), key=lambda word: word["x1"], default=None)
            if before and re.fullmatch("lines?|and|through", before["text"], re.IGNORECASE):
                continue  # "Subtract line 64 from line 78" names another line
            row = [word["text"] for word in sorted(near, key=lambda word: word["x0"]) if word["x0"] >= label["x1"]]
            first = "".join(row[:2 if row and row[0] in "(-" else 1])  # the sign can stand apart
            if re.fullmatch(_FIELD_AMOUNT, first) and first != "00":  # the form itself prints the cents of an empty line
                found.append(first)
        return found

    def readable(self, name: str) -> bool:
        """False for a file no parser opens and for a PDF with next to no text: a photo or a scan."""
        if name not in self._amounts:
            self._amounts[name] = self._read_amounts(name)
        return self._amounts[name] is not None

    def amounts(self, name: str) -> set[int]:
        """Every number a document prints, in cents without its sign, and the whole dollar it rounds to."""
        return (self._amounts[name] if self.readable(name) else None) or set()

    def _read_amounts(self, name: str) -> set[int] | None:
        path, workspace = str(self.workspace / name), str(self.workspace)
        kind = Path(name).suffix.lower()
        if kind == ".pdf":
            pages = self.pages(name).values()
            found = _with_whole_dollars(set().union(*map(_printed_numbers, pages)))
            return found if found or any(len(text.split()) >= _FEW_WORDS for text in pages) else None
        try:
            if kind == ".csv":
                return _with_whole_dollars(_table_amounts(extract_csv(path, workspace=workspace)))
            sheets = extract_excel(path, workspace=workspace)
            return _with_whole_dollars(set().union(*map(_table_amounts, sheets.values())))
        except Exception:
            return None


if __name__ == "__main__":
    # CLI: python parse_utils.py scan <dir>
    # CLI: python parse_utils.py classify <pdf>
    # CLI: python parse_utils.py extract <pdf> [page_num]
    # CLI: python parse_utils.py tables <pdf> [page_num]
    # CLI: python parse_utils.py csv <csv>
    # CLI: python parse_utils.py excel <xlsx> [sheet_name]
    #
    # `csv` and `excel` exist so that a workbook or a CSV has a masked route
    # into the worker's transcript at all. Without them the parse-task template
    # named `extract` for every file, which refuses anything but a PDF, and the
    # worker's only way to read the Excel/CSV group was its own file-read tool
    # or an ad-hoc interpreter call — both of which bypass `mask_ssn` and one of
    # which rule 5 of that template forbids.
    #
    # EVERY READ IS CONFINED TO A WORKSPACE, and the CLI is where that was
    # missing. The library functions have taken a `workspace=` since they were
    # written and refuse a path — or a symlink target — outside it; the CLI
    # passed None to all of them, so the confinement was off for the only caller
    # that matters. That made this command an ARBITRARY FILE READER for anything
    # with a .pdf/.csv/.xlsx suffix: `csv ~/other-return/documents/bank.csv`
    # printed another taxpayer's statement, and a worker allowed to run "only
    # parse_utils" was allowed to read the whole disk one suffix at a time.
    #
    # The default is the CURRENT DIRECTORY, which is the workspace root every
    # skill invokes this from (`run.sh` computes its own root but does not `cd`,
    # so the caller's cwd survives). That makes every documented call confined
    # without changing it. It is deliberately NOT `run.sh`'s derived root: the
    # workspace is where the return lives and the clone is where the code lives,
    # and Y4 is the open item to stop assuming those are the same directory.
    #
    # THE PRECISE CLAIM, because the loose one was written here first and was
    # false: there is no way to run this command with no confinement at all —
    # every route resolves against a workspace. What the flag does is CHOOSE
    # that workspace, so a caller who passes `/` has chosen a wide one. That is
    # a decision available to whoever composes the command line, and in ENFORCED
    # mode the parse worker composes nothing, holding no shell. In SEQUENTIAL
    # mode it is available to a parser that already has a shell, so this is not
    # the layer that stops it — the prompt rules and the banner are.
    # The flag is accepted FIRST or not at all, and a later one is a REFUSAL
    # rather than a wider workspace. Scanning the whole argv for it meant
    # `csv doc.csv --workspace /` read the file: the confinement was still on,
    # applied to `/`, which is the off switch this block says it does not have.
    # Position is what makes that unwritable — a trailing flag now errors, and a
    # caller who meant it is told rather than silently confined to the cwd.
    argv = sys.argv[1:]
    # `$TAX_WORKSPACE` when the flag is absent, and the current directory when
    # neither is set — the same precedence every other CLI here follows, spelled
    # differently only because this one parses its own argv (the command word
    # comes first and argparse cannot express that).
    workspace = None
    if argv and argv[0].startswith("--workspace="):
        workspace = argv[0].split("=", 1)[1]
        del argv[0]
        if not workspace:
            print("Error: --workspace needs a directory", file=sys.stderr)
            sys.exit(1)
    elif argv and argv[0] == "--workspace":
        if len(argv) < 2:
            print("Error: --workspace needs a directory", file=sys.stderr)
            sys.exit(1)
        workspace = argv[1]
        del argv[0:2]
    if any(a == "--workspace" or a.startswith("--workspace=") for a in argv):
        print("Error: --workspace must come first, before the command",
              file=sys.stderr)
        sys.exit(1)
    try:
        workspace = str(resolve_workspace(workspace))
    except WorkspaceError as e:
        print(f"Error: {redact(e)}", file=sys.stderr)
        sys.exit(1)

    expected_digest = None
    if len(argv) >= 2 and argv[-2] == "--expected-source-digest":
        expected_digest = argv[-1]
        del argv[-2:]
    bind_source = bool(argv and argv[-1] == "--with-source-digest")
    if bind_source:
        argv.pop()
    if (any(arg in ("--expected-source-digest", "--with-source-digest")
            or arg.startswith("--expected-source-digest=") for arg in argv)
            or (expected_digest is not None and
                (not bind_source or not re.fullmatch(r"[0-9a-f]{64}", expected_digest)))):
        print("Error: use --with-source-digest followed by --expected-source-digest and a SHA-256 digest",
              file=sys.stderr)
        sys.exit(1)
    if len(argv) < 2:
        print("Usage: python parse_utils.py [--workspace DIR] "
              "<scan|classify|extract|tables|csv|excel|digest> <path> [page|sheet] "
              "[--with-source-digest [--expected-source-digest SHA256]]")
        sys.exit(1)

    cmd, path = argv[0], argv[1]
    # A misspelled flag reads as a stray argument, and a stray argument was
    # ignored, so `--expected-source-digst` extracted with no digest check.
    if len(argv) > (3 if cmd in ("extract", "tables", "excel") else 2):
        print("Error: unexpected arguments after the path; check the spelling of each flag",
              file=sys.stderr)
        sys.exit(1)
    # A RELATIVE path means a file in the WORKSPACE. `documents/w2.pdf` is how
    # every skill spells it, and that used to be the same directory the command
    # ran from — which under $TAX_WORKSPACE is the checkout (Y4). Resolving the
    # workspace above and leaving this alone was worse than doing neither: the
    # containment check below then refused the checkout's own `documents/` for
    # being outside the workspace, so `scan documents/` failed rather than
    # scanning the taxpayer's. An ABSOLUTE path is left as given and the
    # containment below is what judges it, exactly as before.
    if not Path(path).is_absolute():
        path = str(Path(workspace) / path)
    arg3 = argv[2] if len(argv) > 2 else None

    def _confined_dir(candidate: str, base: str) -> str:
        """`scan`'s directory, held to the same containment as every file read.

        `scan_workspace` takes a DIRECTORY and lists what is parseable in it, so
        `_validate_file_path` never sees it — and an unconfined `scan /` is a
        map of every tax document on the machine, which is the reconnaissance
        step before the reads this confinement exists to stop.
        """
        if is_reparse_point(Path(candidate)):
            _assert_within(candidate, base, subject="Symlink", verb="points")
        _assert_within(candidate, base, subject="Path", verb="is")
        return str(Path(candidate).absolute())

    def _print_json(obj):
        # `ensure_ascii=False` because the worker reads this: a Cyrillic
        # column header as `\u0414\u0430...` is a decode-by-hand exercise per
        # cell, and the stdout run.sh hands us is UTF-8.
        print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))

    try:
        source = None
        source_digest = None
        if bind_source:
            suffix = {"extract": ".pdf", "tables": ".pdf", "csv": ".csv", "excel": ".xlsx"}.get(cmd)
            if suffix is None:
                raise ValueError("--with-source-digest requires extract, tables, csv or excel")
            source = read_source_snapshot(path, {suffix}, workspace)
            source_digest = sha256(source).hexdigest()
            if expected_digest is not None and source_digest != expected_digest:
                raise ValueError("Source changed during extraction. Discard its partial output and restart intake.")

        def emit(data):
            _print_json(data if source_digest is None else {"source_sha256": source_digest, "data": data})

        if cmd == "digest":
            _print_json({"source_sha256": sha256(read_source_snapshot(
                path, set(DIGEST_EXTENSIONS), workspace)).hexdigest()})
        elif cmd == "scan":
            _print_json(scan_workspace(_confined_dir(path, workspace)))
        elif cmd == "classify":
            text = extract_pdf_text(path, pages=[0], workspace=workspace)
            doc_type = classify_document(text.get(0, ""))
            print(f"Document type: {doc_type}")
        elif cmd == "extract":
            pages = [int(arg3)] if arg3 is not None else None
            text = extract_pdf_text(path, pages=pages, workspace=workspace, _source=source)
            if empty := [str(number) for number, content in sorted(text.items()) if not content.strip()]:
                print(f"NOTE: no readable text on page(s) {', '.join(empty)}: a photo or a scan. Do not skip the document "
                      "and do not open the image. Ask the person for the PDF from the payroll, bank or broker site, or "
                      "ask them to read its amounts to you.", file=sys.stderr)
            if bind_source:
                emit(text)
            else:
                for pg, content in sorted(text.items()):
                    print(f"=== Page {pg} ===")
                    print(content)
                    print()
        elif cmd == "tables":
            pages = [int(arg3)] if arg3 is not None else None
            emit(extract_tables(path, pages=pages, workspace=workspace, _source=source))
        elif cmd == "csv":
            emit(extract_csv(path, workspace=workspace, _source=source))
        elif cmd == "excel":
            sheets = [arg3] if arg3 is not None else None
            emit(extract_excel(path, sheet_names=sheets, workspace=workspace, _source=source))
        else:
            print(f"Error: Unknown command '{redact(cmd)}'. "
                  f"Valid commands: scan, classify, extract, tables, csv, excel, digest",
                  file=sys.stderr)
            sys.exit(1)
    except (FileNotFoundError, ValueError, NotADirectoryError) as e:
        print(f"Error: {redact(e)}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:  # noqa: BLE001 — the boundary, not a handler
        # Everything else — a page out of range, an off-lock refusal, a parser
        # exception quoting the bytes it choked on — propagated as a full
        # traceback, into the same transcript the masking above exists to keep
        # clean. One redacted line, class named so the failure is still
        # diagnosable, and the traceback stays out of the worker's context.
        print(f"Error: {type(e).__name__}: {redact(e)}", file=sys.stderr)
        sys.exit(1)
