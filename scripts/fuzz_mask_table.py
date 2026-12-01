"""Measure table masking with seeded synthetic data (AA116).

Run from a clone with the repository launcher:

    sh agents/lib/run.sh -m scripts.fuzz_mask_table

To compare against an unpacked `git archive <ref> agents`:

    sh agents/lib/run.sh -m scripts.fuzz_mask_table --baseline /path/to/archive

Only counts, digit shapes, and the imported source paths are printed. The
harness reads no taxpayer data and uses only the invalid identifier area 000.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import os
from pathlib import Path
import random
import re
import subprocess
import sys
from typing import NamedTuple

from agents.lib import secure_fs


_LABELS = ("SSN", "ITIN", "Taxpayer ID")
_FLAGS = ("Has SSN", "Has ITIN")
_FINANCE = ("Amount", "Wages", "Annual earnings")
_HEADINGS = (
    "Count", "Copies", "Units", *_FINANCE, "Year", "Date", "Note", "Name",
    "Relationship", "Document type", *_LABELS, *_FLAGS,
)
_SPACE = (" ", "\u00a0", "\u202f")
_GROUPED = re.compile(r"([0-9]{1,3}[ \u00a0\u202f])[0-9]{3}(?:[ \u00a0\u202f][0-9]{3})*")
_CLASSES = ("flag label alone", "identifier label in row", "heading or label above", "other")
_CORPORA = {"I": "identifier-free", "L": "labelled identifiers", "S": "stale header state"}
_ENGINE = Path("agents/lib/secure_fs.py")
_REPO = Path(__file__).resolve().parent.parent


class MeasurementError(Exception):
    """A comparison could not be verified."""


@dataclass
class Case:
    rows: list[list[str | int | None]]
    prefix: str = ""
    flag_cell: int | None = None


class Observation(NamedTuple):
    changed: bool
    leaking: bool
    grouped: list[str]
    inside_amount: bool
    shape: str
    changed_cells: list[int]
    flag_cell: int | None


def _grouped_amount(rng: random.Random) -> str:
    return f"{rng.randint(1, 99)}{rng.choice(_SPACE)}{rng.randint(100, 999)}"


def _free_value(rng: random.Random) -> str | int | None:
    match rng.randrange(11):
        case 0:
            return rng.randint(1, 999)
        case 1:
            return str(rng.randrange(10))
        case 2:
            return _grouped_amount(rng)
        case 3:
            return f"{rng.randint(1000, 99999):,}"
        case 4:
            return str(rng.randint(1990, 2030))
        case 5:
            return _date(rng)
        case 6:
            return str(rng.randint(10000, 99999))
        case 7:
            return rng.choice(("SSN", "ITIN", "Form W-2"))
        case 8:
            return rng.choice(("Child", "Spouse", "Example"))
        case 9:
            return ""
        case _:
            return None


def _date(rng: random.Random) -> str:
    return f"{rng.randint(1, 12)}/{rng.randint(1, 28)}/{rng.randint(1990, 2030)}"


def _free_rows(rng: random.Random) -> list[list[str | int | None]]:
    width = rng.randint(3, 6)
    rows: list[list[str | int | None]] = [rng.sample(_HEADINGS, width)]
    for _ in range(rng.randint(1, 4)):
        length = max(1, width + rng.choice((-1, 0, 0, 0, 1)))
        if rng.randrange(12) == 0:
            rows.append([None] * length if rng.randrange(2) else [])
        else:
            rows.append([_free_value(rng) for _ in range(length)])
    return rows


def _identifier_free(rng: random.Random) -> Case:
    rows = _free_rows(rng)
    # Give the documented ambiguous layouts explicit coverage in addition to
    # the ordinary random rows. Their content is generated as amounts/counts.
    layout = rng.randrange(30)
    if layout < 5:
        label = rng.choice(_LABELS)
        values = [str(rng.randint(100, 999)), _grouped_amount(rng), str(rng.randint(1, 9))]
        if layout == 0:
            rows.append([label, *values])
        elif layout == 1:
            rows.append([rng.choice(_FLAGS), *values])
        elif layout == 2:
            rows.extend([[label, None, None], values])
        elif layout == 3:
            rows.append([label, _grouped_amount(rng), *values[1:]])
        else:
            rows.extend([["Document type", "Count", rng.choice(_FINANCE), "Copies"], [label, *values]])
    elif layout == 5:
        rows.append([rng.choice(_LABELS), str(rng.randint(100, 999)), _date(rng), ""])
    elif layout == 6:
        flags = " ".join(str(rng.randrange(2)) for _ in range(9))
        rows.append(["SSN", "Note"])
        flag_cell = sum(map(len, rows)) + 1
        rows.append(["", flags])
        return Case(rows, flag_cell=flag_cell)
    return Case(rows)


def _identifier(rng: random.Random) -> str:
    return "".join(("000", f"{rng.randrange(100):02d}", f"{rng.randrange(10000):04d}"))


def _parts(rng: random.Random, digits: str, *, cut: bool = False) -> list[str]:
    groups = (digits[:3], digits[3:5], digits[5:])
    style = rng.randrange(3)
    space = rng.choice(_SPACE)
    if style == 0:
        printed = space.join(groups)
    elif style == 1:
        printed = space.join(digits)
    else:
        mark = rng.choice(("-", ".", "/"))
        printed = f" {mark} ".join(space.join(group) for group in groups)
    count = rng.randint(2 if cut else 1, 3)
    digit_ends = [i + 1 for i, char in enumerate(printed) if char.isdecimal()]
    bounds = [0, *sorted(rng.sample(digit_ends[:-1], count - 1)), len(printed)]
    return [printed[start:stop] for start, stop in zip(bounds[:-1], bounds[1:], strict=True)]


def _labelled(rng: random.Random) -> Case:
    rows = _free_rows(rng)
    digits = _identifier(rng)
    parts = _parts(rng, digits)
    label = rng.choice(_LABELS)
    start = rng.randrange(2)
    padding = [None] * start
    match rng.randrange(6):
        case 0:
            rows.append([*padding, label, *parts])
        case 1:
            rows[0][start] = label
            rows.insert(1, [*padding, *parts])
        case 2:
            rows.extend([[*padding, label], [*padding, *parts]])
        case 3:
            rows.append([*padding, rng.choice(_FLAGS), *parts])
        case 4:
            if rng.randrange(2):
                # A separate leading figure can share the first identifier
                # cell. The grouped-amount spelling alone misses this case.
                space = rng.choice(_SPACE)
                figure = str(rng.randint(1, 999))
                parts = [digits[:3], space.join((digits[3:5], digits[5:8])), digits[8:]]
            else:
                figure, space = _grouped_amount(rng), " "
            rows.append([*padding, label, f"{figure}{space}{parts[0]}", *parts[1:]])
        case _:
            space = rng.choice(_SPACE)
            comb = space.join(digits)
            if rng.randrange(2):
                comb = " - ".join(space.join(group) for group in (digits[:3], digits[3:5], digits[5:]))
            header = [rng.choice(("SSN", "ITIN")), rng.choice(("Date", "Note", "Amount", "Wages", "Spouse"))]
            record = [rng.choice(("", None, "N/A", "1")), comb]
            if rng.randrange(2):
                header.reverse()
                record.reverse()
            rows.extend([header, record])
    return Case(rows, digits[:5])


def _stale_header(rng: random.Random) -> Case:
    rows: list[list[str | int | None]] = [["Document type", "Count", rng.choice(_FINANCE), "Copies"]]
    for _ in range(rng.randint(1, 4)):
        rows.append([
            rng.choice(("SSN", "ITIN", "Form W-2", "Pay record")),
            str(rng.randint(10, 999)), _grouped_amount(rng), rng.randint(1, 9),
        ])
    digits = _identifier(rng)
    start = rng.randrange(3)
    header = rng.sample(("Name", "Relationship", "Note", "Units", "Copies", "Date"), rng.randint(3, 5))
    header[start] = rng.choice(_LABELS)
    if rng.randrange(2):
        rows.append([])
    rows.extend([header, [*[None] * start, *_parts(rng, digits, cut=True)]])
    return Case(rows, digits[:5])


def _prints(prefix: str, rows: list[list[str | int | None]]) -> bool:
    if not prefix:
        return False
    text = "\n".join(" ".join("" if cell is None else str(cell) for cell in row) for row in rows)
    pattern = r"\D{0,4}".join(prefix)
    return re.search(pattern, secure_fs.identifier_text(text).text) is not None


def _context(rows: list[list[str | int | None]], index: int) -> str:
    row = rows[index]
    if any(label in row for label in _LABELS):
        return _CLASSES[1]
    if any(flag in row for flag in _FLAGS):
        return _CLASSES[0]
    if any(label in earlier for earlier in rows[:index] for label in (*_LABELS, *_FLAGS)):
        return _CLASSES[2]
    return _CLASSES[3]


def _shape(value: str) -> str:
    # Emit shape alone, even if the masker changes a nonnumeric caption.
    return "".join("n" if char.isdecimal() else char if char in " ,./-" else
                   " " if char.isspace() else "x" for char in value)


def _observe(case: Case, masked: list[list[str | int | None]]) -> Observation:
    if case.rows == masked:
        return Observation(False, _prints(case.prefix, masked), [], False, "", [], case.flag_cell)
    # Loss is a property of I. Expected identifier masks must not contribute
    # to the grouped-amount count, even if their spelling resembles a figure.
    if case.prefix:
        return Observation(True, _prints(case.prefix, masked), [], False, "", [], None)
    categories = set()
    inside_amount = False
    shape = ""
    changed_cells = []
    offset = 0
    for index, (source, output) in enumerate(zip(case.rows, masked, strict=True)):
        for column, (cell, after) in enumerate(zip(source, output, strict=True)):
            if cell == after:
                continue
            changed_cells.append(offset + column)
            shape = shape or " | ".join(_shape(str(value)) for value in source)
            grouped = _GROUPED.fullmatch(str(cell))
            if grouped:
                categories.add(_context(case.rows, index))
                inside_amount |= isinstance(after, str) and after.startswith(grouped[1])
        offset += len(source)
    return Observation(True, False, sorted(categories), inside_amount, shape, changed_cells, case.flag_cell)


def _controls() -> None:
    digits = _identifier(random.Random(116))
    leak = Case([["SSN", " ".join(digits)]], digits[:5])
    image = [["SSN", "XXX-XX-" + digits[5:]]]
    if not _observe(leak, leak.rows).leaking or _observe(leak, image).leaking:
        raise MeasurementError("Identifier leak control failed")
    loss = Case([["Count", "Amount", "Copies"], ["850", "12 500", "1"]])
    masked = [loss.rows[0], ["XXX", "XX 500", "1"]]
    observed = _observe(loss, masked)
    if not observed.changed or not observed.grouped or _observe(loss, loss.rows).changed:
        raise MeasurementError("Grouped-amount loss control failed")


def _measure(seed: int, tables: int, stale_tables: int) -> dict[str, list[Observation]]:
    _controls()
    rng = random.Random(seed)
    results = {}
    for name, generate, count in (
        ("I", _identifier_free, tables),
        ("L", _labelled, tables),
        ("S", _stale_header, stale_tables),
    ):
        observations = []
        for _ in range(count):
            case = generate(rng)
            input_rows = [row.copy() for row in case.rows]
            observations.append(_observe(case, secure_fs.mask_table(input_rows)))
        results[name] = observations
    return results


def _engine(root: Path) -> Path:
    source = Path(secure_fs.__file__).resolve()
    if source != (root / _ENGINE).resolve():
        raise MeasurementError("Unexpected secure_fs import path")
    return source


def _baseline(directory: Path, seed: int, tables: int, stale_tables: int) -> tuple[Path, dict]:
    source = (directory / _ENGINE).resolve()
    if not source.is_file() or source.samefile(_engine(_REPO)):
        raise MeasurementError("Baseline needs a separate archived agents tree")
    # With -c, Python resolves imports relative to the baseline's CWD. run_path
    # executes this driver without adding the candidate tree to sys.path.
    command = (
        "import json, runpy, sys; from pathlib import Path; "
        "driver = runpy.run_path(sys.argv[1]); "
        "source = driver['_engine'](Path.cwd()); "
        "counts = driver['_measure'](*map(int, sys.argv[2:])); "
        "print(json.dumps({'source': str(source), 'counts': counts}))"
    )
    env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONSAFEPATH")}
    child = subprocess.run(
        [sys.executable, "-c", command, str(Path(__file__).resolve()), str(seed), str(tables), str(stale_tables)],
        cwd=directory, env=env, capture_output=True, text=True, check=False,
    )
    if child.returncode:
        raise MeasurementError("Baseline measurement or controls failed")
    output = json.loads(child.stdout)
    if Path(output["source"]).resolve() != source:
        raise MeasurementError("Baseline subprocess imported the wrong secure_fs")
    counts = {name: [Observation(*item) for item in output["counts"][name]] for name in _CORPORA}
    if [len(rows) for rows in counts.values()] != [tables, tables, stale_tables]:
        raise MeasurementError("Baseline returned different corpus sizes")
    return source, counts


def _report(name: str, side: str, observations: list[Observation]) -> None:
    changed = sum(item.changed for item in observations)
    leaking = sum(item.leaking for item in observations)
    print(f"{name} {side}: {len(observations)} tables, {changed} changed, {leaking} leaking")
    if name != "I":
        return
    groups = sum(bool(item.grouped) for item in observations)
    categories = Counter(category for item in observations for category in item.grouped)
    inside = sum(item.inside_amount for item in observations)
    breakdown = ", ".join(f"{category} {categories[category]}" for category in _CLASSES)
    print(f"I {side} grouped-amount losses: {groups} tables ({breakdown}), {inside} start inside an amount")
    for shape, count in Counter(item.shape for item in observations if item.grouped).most_common(5):
        print(f"I {side} grouped shape: {count} × {shape}")


def _compare(name: str, previous: list[Observation], current: list[Observation]) -> None:
    pairs = list(zip(previous, current, strict=True))
    new_leaks = sum(after.leaking and not before.leaking for before, after in pairs)
    recovered_leaks = sum(before.leaking and not after.leaking for before, after in pairs)
    print(f"{name} comparison: {new_leaks} newly leaking, {recovered_leaks} leaks recovered")
    if name == "I":
        new_losses = sum(after.changed and not before.changed for before, after in pairs)
        recovered_losses = sum(before.changed and not after.changed for before, after in pairs)
        print(f"I comparison: {new_losses} newly changed tables, {recovered_losses} unchanged again")
        new_cells = [set(after.changed_cells) - set(before.changed_cells) for before, after in pairs]
        newly_lost = sum(map(len, new_cells))
        recovered = sum(len(set(before.changed_cells) - set(after.changed_cells)) for before, after in pairs)
        flags = sum(item.flag_cell in cells for item, cells in zip(current, new_cells, strict=True))
        print(f"I comparison: {newly_lost} newly changed cells, {recovered} recovered cells")
        print(f"I comparison: {flags} newly changed Note flag cells, {newly_lost - flags} other newly changed cells")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=116)
    parser.add_argument("--tables", type=int, default=20000, help="table count for each of I and L")
    parser.add_argument("--stale-tables", type=int, default=5000, help="table count for corpus S")
    parser.add_argument("--baseline", type=Path, help="directory containing an archived agents tree")
    args = parser.parse_args(argv)
    if min(args.tables, args.stale_tables) <= 0:
        parser.error("table counts must be positive")
    try:
        candidate_path = _engine(_REPO)
        previous = None
        if args.baseline:
            baseline_path, previous = _baseline(args.baseline.resolve(), args.seed, args.tables, args.stale_tables)
        current = _measure(args.seed, args.tables, args.stale_tables)
    except MeasurementError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        print("ERROR: Could not complete a verified masking measurement", file=sys.stderr)
        return 1

    print(f"Seed {args.seed}. Positive controls passed.")
    print(f"Candidate secure_fs: {candidate_path}")
    if previous is not None:
        print(f"Baseline secure_fs: {baseline_path}")
    for name, description in _CORPORA.items():
        print(f"{name} {description}")
        _report(name, "candidate", current[name])
        if previous is not None:
            _report(name, "baseline", previous[name])
            _compare(name, previous[name], current[name])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
