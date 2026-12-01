"""Measure PDF extraction refusals under controlled decoder failures (AA110).

    sh agents/lib/run.sh -m scripts.sweep_pdf_decoding --list-sources
    sh agents/lib/run.sh -m scripts.sweep_pdf_decoding PDF_DIR
    sh agents/lib/run.sh -m scripts.sweep_pdf_decoding PDF_DIR --baseline ARCHIVE_DIR

Use the listed blank forms and teaching examples in a local directory. A
baseline archive must include agents/ and requirements.txt from the same
revision. The harness never fetches sources and prints no extracted text.
"""

import argparse
from contextlib import ExitStack, contextmanager
from functools import wraps
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import runpy
import subprocess
import sys
import unicodedata
from unittest.mock import patch

import pdfplumber
from pdfminer import pdffont

from agents.lib import parse_utils


_ROOT = Path(__file__).resolve().parent.parent
_LAYOUTS = _ROOT / "tests/fixtures/prior_return/build_identifier_layouts.py"
_ENGINE = Path("agents/lib/parse_utils.py")
_EXTRA_SOURCES = {
    "f1040--2025.pdf": "https://www.irs.gov/pub/irs-prior/f1040--2025.pdf",
    "fw2--2025.pdf": "https://www.irs.gov/pub/irs-prior/fw2--2025.pdf",
    "i1040gi--2025.pdf": "https://www.irs.gov/pub/irs-prior/i1040gi--2025.pdf",
    "joe-farmer-1040-2021.pdf": "https://extension.usu.edu/ruraltax/files/joe-farmer-1040-2021.pdf",
    "formsMG.pdf": "https://extension.usu.edu/ruraltax/files/formsMG.pdf",
    "IHexpforms.pdf": "https://extension.usu.edu/ruraltax/files/IHexpforms.pdf",
}
_MODES = ("none", "symbols", "punctuation", *(f"digit-{n}" for n in range(10)))
_ROUTES = ("extract_pdf_text", "extract_pdf_words", "identity_words", "extract_tables")
_REFUSALS = ("PDF prints a run of unreadable glyphs", "PDF contains an unreadable identifier field")


class SweepError(Exception):
    """A setup or extraction problem made the measurement unusable."""


def _sources() -> dict[str, str]:
    layouts = runpy.run_path(str(_LAYOUTS))["RECORDS"]
    return {**{item[0]: item[1] for item in layouts}, **_EXTRA_SOURCES}


def _fails(character: str, mode: str) -> bool:
    if mode.startswith("digit-"):
        return character == mode[-1]
    kind = unicodedata.category(character)[0]
    return kind == "S" if mode == "symbols" else kind in ("P", "S")


def _decoder(original, mode: str):
    @wraps(original)
    def decode(font, cid):
        value = original(font, cid)
        if any(_fails(character, mode) for character in value):
            raise pdffont.PDFUnicodeNotDefined(getattr(font, "cidcoding", None), cid)
        return value

    return decode


@contextmanager
def _decode_mode(mode: str):
    if mode == "none":
        yield
        return
    classes = (pdffont.PDFFont, pdffont.PDFSimpleFont, pdffont.PDFCIDFont)
    with ExitStack() as stack:
        for font in classes:
            original = font.__dict__["to_unichr"]
            stack.enter_context(patch.object(font, "to_unichr", _decoder(original, mode)))
        yield


def _engine(root: Path) -> Path:
    source = Path(parse_utils.__file__).resolve()
    if source != (root / _ENGINE).resolve():
        raise SweepError("Unexpected parse_utils import path")
    return source


def _page_count(directory: Path, name: str) -> int:
    path = directory / name
    if not path.is_file() or path.is_symlink():
        raise SweepError(f"Missing local source PDF {name}")
    try:
        with pdfplumber.open(path) as pdf:
            count = len(pdf.pages)
    except Exception:
        raise SweepError(f"Cannot count pages in {name}") from None
    if not count:
        raise SweepError(f"No pages in {name}")
    return count


def _page_digest(directory: Path, name: str, page: int, route: str, mode: str) -> str | None:
    options = {"identity_layout": True} if route == "identity_words" else {}
    read = parse_utils.extract_pdf_words if route == "identity_words" else getattr(parse_utils, route)
    try:
        result = read(str(directory / name), pages=[page], workspace=str(directory), **options)
        # Hash the full result so words, geometry, and table cells all take
        # part in the comparison. Never return their actual contents.
        encoded = json.dumps(result, sort_keys=True, allow_nan=False).encode()
        return sha256(encoded).hexdigest()
    except ValueError as exc:
        if str(exc).startswith(_REFUSALS):
            return None
    except Exception:
        pass
    raise SweepError(f"Unexpected extraction failure in {mode}, {route}, {name}, page {page + 1}")


def _measure(directory: Path, names: list[str], modes: list[str]) -> dict:
    for logger in ("pdfminer", "pdfplumber"):
        logging.getLogger(logger).setLevel(logging.CRITICAL + 1)
    counts = {name: _page_count(directory, name) for name in names}
    report = {}
    for mode in modes:
        with _decode_mode(mode):
            report[mode] = {
                route: {
                    name: [_page_digest(directory, name, i, route, mode) for i in range(count)]
                    for name, count in counts.items()
                }
                for route in _ROUTES
            }
    return report


def _baseline(root: Path, directory: Path, names: list[str], modes: list[str]) -> tuple[Path, dict]:
    source = (root / _ENGINE).resolve()
    if not source.is_file() or source.samefile(_engine(_ROOT)) or not (root / "requirements.txt").is_file():
        raise SweepError("Baseline needs its own agents tree and requirements.txt")
    command = (
        "import json, runpy, sys; from pathlib import Path; "
        "driver = runpy.run_path(sys.argv[1]); "
        "source = driver['_engine'](Path.cwd()); "
        "data = driver['_measure'](Path(sys.argv[2]), *json.loads(sys.argv[3])); "
        "print(json.dumps({'source': str(source), 'data': data}))"
    )
    env = {key: value for key, value in os.environ.items() if key not in ("PYTHONPATH", "PYTHONSAFEPATH")}
    child = subprocess.run(
        [sys.executable, "-c", command, str(Path(__file__).resolve()), str(directory),
         json.dumps([names, modes])],
        cwd=root, env=env, capture_output=True, text=True, check=False,
    )
    if child.returncode:
        raise SweepError("Baseline PDF measurement failed")
    result = json.loads(child.stdout)
    if Path(result["source"]).resolve() != source:
        raise SweepError("Baseline subprocess imported the wrong parse_utils")
    return source, result["data"]


def _print_pages(label: str, pages: dict[str, list[int]]) -> None:
    print(f"  {label}: {sum(map(len, pages.values()))} pages")
    for name, numbers in pages.items():
        if numbers:
            print(f"    {name}: {', '.join(map(str, numbers))}")


def _refused(files: dict[str, list[str | None]]) -> dict[str, list[int]]:
    return {name: [i for i, digest in enumerate(pages, 1) if digest is None] for name, pages in files.items()}


def _changed(before: dict, after: dict) -> dict[str, list[int]]:
    if before.keys() != after.keys() or any(len(before[name]) != len(pages) for name, pages in after.items()):
        raise SweepError("Baseline returned a different file or page inventory")
    return {
        name: [i for i, (old, new) in enumerate(zip(before[name], pages, strict=True), 1) if old != new]
        for name, pages in after.items()
    }


def main(argv: list[str]) -> int:
    sources = _sources()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf_dir", type=Path, nargs="?")
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--list-sources", action="store_true")
    parser.add_argument("--source", action="append", choices=sources, help="restrict to a listed file")
    parser.add_argument("--mode", action="append", choices=_MODES, help="restrict to a decoder mode")
    args = parser.parse_args(argv)
    if args.list_sources:
        for name, url in sources.items():
            print(f"{name} {url}")
        return 0
    if args.pdf_dir is None:
        parser.error("provide PDF_DIR or use --list-sources")
    directory = args.pdf_dir.resolve()
    names = list(dict.fromkeys(args.source or sources))
    modes = list(dict.fromkeys(args.mode or _MODES))
    try:
        path = _engine(_ROOT)
        candidate = _measure(directory, names, modes)
        previous = None
        if args.baseline:
            baseline_path, previous = _baseline(args.baseline.resolve(), directory, names, modes)
        print(f"Candidate parse_utils: {path}")
        if previous is not None:
            print(f"Baseline parse_utils: {baseline_path}")
        for mode, routes in candidate.items():
            for route, files in routes.items():
                print(f"{mode} {route}")
                _print_pages("candidate refusals", _refused(files))
                if previous is not None:
                    older = previous[mode][route]
                    _print_pages("baseline refusals", _refused(older))
                    _print_pages("changed output or refusal", _changed(older, files))
    except SweepError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError):
        print("ERROR: Could not complete a verified PDF sweep", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
