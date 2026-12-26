#!/usr/bin/env python3
"""The validation receipt: what the gates saw, bound to the inputs they saw it on.

V8 of the backlog; shipped in PR #91, recorded in
`docs/changelog/epic-V.md`. The capability gate
(/tax-compute Step 0.7) and the tie-out gate (Step 12.7) each PASS against the
workspace as it stood when they ran. Nothing then bound that pass to those
inputs: a document could arrive, a figure could be edited, the law could be
re-fetched, and /tax-generate would assemble a filing package on gates that
were never scored against what it is packaging.

This module records, per gate, the digest of every file that gate read, and
`verify` re-reads them. A file that changed, one that appeared, one that went
away, and an outcome that was not a pass are each named.

WHAT IT IS NOT. A hash receipt detects STALENESS, not tampering: anything that
can edit `result.json` can rewrite the receipt beside it. It is a guard against
the ordinary way a return goes wrong — the second 1099 that arrives on Thursday
— and it is not a signature against a hostile process, which is why nothing here
is called a signature.

THE INVALIDATION SET IS THE INPUT SET AND NOTHING WIDER, per gate. A gate is not
invalidated by a file it never read: `answers.md` is deliberately absent, because
/tax-review appends to it after the return is computed and a receipt that fires
on that teaches the agent to re-run gates it has no reason to re-run — the
gates-that-cry-wolf failure PR #69 already paid for. What each gate reads is
`GATE_INPUTS` below, and that list is the contract.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.rollover import RolloverError, _validate_subpath  # noqa: E402
from agents.lib.secure_fs import atomic_write, is_reparse_point, redact  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    SourceInventory,
    WorkspaceError,
    abandoned_run,
    add_workspace_argument,
    clear_abandoned_run,
    hold_workspace,
    resolve_workspace,
    source_display_name,
    source_inventory,
)


class ReceiptError(Exception):
    """Raised when a receipt cannot be written or cannot be read."""


RECEIPT_NAME = "validation_receipt.json"
MATERIAL_EVIDENCE_NAME = "material_evidence.json"
# The receipt FORMAT. A reader that does not know a version refuses rather than
# guessing at a shape — an unrecognised receipt is not a valid one.
RECEIPT_VERSION = 1

PASS = "PASS"
# The second verdict a gate may STAND on, and only one gate has one. A return
# whose Form 1040 lines 1-38 this engine does not govern — a computed PFIC fund
# reclassifies amounts out of lines 3a and 3b, so the agent keeps those lines by
# hand — leaves `return_builder` with nothing to assert. Recording that as a
# failure would refuse a filing package for a return that is correct and
# complete, which is a gate firing on right answers; recording it as a PASS
# would claim a check that never happened. It is its own outcome, accepted for
# that gate alone, and the skill tells the agent to surface it to the user the
# way an unverifiable tie-out category is surfaced.
NOT_APPLICABLE = "OUT OF SCOPE"
_GATES = ("capabilities", "tie_out", "return_builder")
# Every gate a filing package depends on. `verify` requires all of them, so a
# workspace where only one ran is refused with the others named.
REQUIRED_GATES = _GATES

# The EXCEPTIONS to "a gate stands on a PASS and nothing else" — one gate, one
# extra outcome. Read through `.get(gate, (PASS,))`, so the default is the rule
# and this table holds only what departs from it.
_ACCEPTED: "dict[str, tuple[str, ...]]" = {"return_builder": (PASS, NOT_APPLICABLE)}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_digest(path: Path) -> str:
    """A file's digest, read in chunks: a scanned return runs to tens of MB and
    the 100 MB source cap parse_utils enforces is the upper bound here too.

    An unreadable file is a `ReceiptError` and never a bare `OSError`: both
    gates call this INSIDE the handler that protects their verdict, and an
    exception class that handler does not know turns a FAILED hard gate into a
    traceback and exit 1 — which /tax-compute Step 12.7 documents as "the ledger
    is missing", sending the agent to fix a ledger that is fine.
    """
    h = hashlib.sha256()
    try:
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
    except OSError as e:
        raise ReceiptError(f"could not read {redact(path)}: {redact(e)}") from e
    return h.hexdigest()


def tree_digest(root: Path, pattern: str = "*.py") -> str:
    """A digest identifying one tree of files: each path, then its contents.

    The PATH is hashed as well as the bytes, because a MOVED file is a different
    tree even when every byte is accounted for — two skill trees whose reference
    files have been renamed are not the same instructions, and a step that links
    `references/step-5.md` in a tree where that file is now called something else
    is one an agent cannot follow.

    `pattern` goes to `rglob`, so a nested tree is covered by "*.md" and a flat
    one by the default. The path is taken RELATIVE to `root`, which for a flat
    glob is the bare filename — that is deliberate, and it is why `engine_digest`
    below still produces the digest every receipt in the wild was written with.
    """
    h = hashlib.sha256()
    for path in sorted(root.rglob(pattern)):
        h.update(str(path.relative_to(root)).encode())
        h.update(_file_digest(path).encode())
    return h.hexdigest()


def engine_digest() -> str:
    """A digest over `agents/lib/*.py` — the engine that produced the result.

    Not a hand-maintained version string. This repository has been bitten four
    times by a quantity kept in two places (skill-invariants.sh MEASURED COSTS
    exists because of it), and a version constant nobody remembers to bump reads
    fresh while describing an engine that has moved. The digest cannot go stale
    because it is not a copy of anything.

    Read from the INSTALLED engine — this file's own directory — never from the
    workspace, so a receipt written for a temp-directory workspace still records
    the engine that wrote it.
    """
    return tree_digest(Path(__file__).resolve().parent)


def result_schema_digest() -> str:
    """The digest of `result_template.json` — the shape `result.json` was
    written against. A renamed template field has no compile-time signal
    (AGENTS.md §8 says so and tells you to check the generator by hand); a
    receipt written against one shape and verified against another at least
    says which side moved."""
    template = (Path(__file__).resolve().parent.parent
                / "templates" / "result_template.json")
    if not template.is_file():
        raise ReceiptError(
            f"no result template at {redact(template)} — the engine directory "
            "is incomplete; run agents/lib/preflight.py")
    return _file_digest(template)


def _tax_year(workspace: Path) -> "int | None":
    """The year the return is computed as, or None. The law file is named by it,
    and a workspace with no result yet (the capability gate runs first) has no
    year to name.

    `result.json` meta FIRST and the profile SECOND, which is the precedence
    every consumer uses and — more to the point — the precedence
    `return_builder.load` uses to pick the cache it PRICES LINE 16 FROM. Reading
    only the meta here left a real hole: `result_template.json` ships
    `meta.tax_year` as null, so on a workspace where only the profile carries
    the year the cache was loaded, used, and then left out of the input map
    entirely — a re-fetched bracket would not invalidate a gate whose verdict
    depends on it, and AGENTS.md §2 says nothing downstream catches a stale
    figure.
    """
    def _year(value):
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    def _read(name: str, key: str):
        path = workspace / name
        if not path.is_file():
            return None
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(doc, dict):
            return None
        node = doc.get("meta") if key == "meta" else doc
        return _year(node.get("tax_year")) if isinstance(node, dict) else None

    return _read("result.json", "meta") or _read("taxpayer_profile.json", "root")


def _documents(workspace: Path, inventory: SourceInventory | None = None) -> "list[str]":
    return (inventory if inventory is not None else source_inventory(workspace)).documents


def _entry_key(relname: str) -> str:
    """The map key for a workspace-relative path.

    A DIGEST of the name, not the name: a source document can be called
    `W2_<ssn>.pdf` — that is why `scan_workspace` refuses one — and this file is
    written to disk, where AGENTS.md §1 forbids a full identifier in any
    intermediate. The key stays collision-resistant and stable, and the redacted
    display name rides beside it for the messages.
    """
    return _sha256(relname.encode())


class _Reads(NamedTuple):
    """What one gate reads: fixed workspace files, plus the two sets that can
    only be resolved against a workspace."""
    files: "tuple[str, ...]"
    tax_law: bool      # the tax_law_<year>.json this return is priced from
    documents: bool    # everything under documents/


_RETURN_FILES = ("parse_ledger.json", "result.json", "taxpayer_profile.json")

# EVERY GATE'S INPUT SET, declared here and nowhere else, because this is the
# whole of what invalidates that gate's verdict. A table rather than the if/elif
# ladder it replaced: keyed by name, a gate added to `_GATES` without a thought
# about this file fell into whichever branch happened to be the `else` and got
# an input set nobody chose for it. `test_receipt.py` asserts this covers
# `_GATES` exactly, so the omission is a failure rather than a default.
#
# The SOURCE DOCUMENTS belong to the tie-out alone. Its whole question is
# whether every file under documents/ reached the return, so one arriving
# afterwards is exactly the drift its receipt exists to catch. The derived lines
# are a function of the four files above and of nothing else: a document that
# has not been parsed yet cannot have moved one, so invalidating that gate on it
# would fire on correct work — the gates-that-cry-wolf rule. Nothing is lost,
# because a filing package requires BOTH receipts and the tie-out's still
# refuses. The capability gate reads the profile's flags and nothing else, and
# it runs BEFORE result.json exists. Tie-out also reads normalized crypto source
# events so a changed option premium invalidates a previously repriced return.
_INPUTS = {
    "capabilities": _Reads(("taxpayer_profile.json",), False, False),
    "return_builder": _Reads(_RETURN_FILES, True, False),
    "tie_out": _Reads((*_RETURN_FILES, "crypto_transactions.json", MATERIAL_EVIDENCE_NAME), True, True),
}


def gate_inputs(workspace: Path, gate: str, *,
                contents: "dict[str, bytes | None] | None" = None,
                inventory: SourceInventory | None = None) -> dict:
    """{key: {name, digest}} for every file `gate` reads.

    A file that is absent is simply not in the map, and `verify` re-derives the
    map rather than re-hashing the recorded paths: that is what makes an ADDED
    document — the second 1099 arriving after the tie-out passed — a drift
    rather than an invisible one.

    `contents` supplies bytes the caller has ALREADY read, for a gate that
    parses a file and records it afterwards: re-reading there would hash a file
    the gate did not evaluate, and a profile edited in that window produced a
    PASS receipt for flags the gate never saw. A value of None binds absence.
    """
    # Against `_INPUTS` and not `_GATES`, which a test holds equal: one lookup
    # rather than a membership check and then a subscript that can still raise a
    # bare KeyError on the one case the check was supposed to have covered.
    if gate not in _INPUTS:
        raise ReceiptError(f"unknown gate {gate!r}; expected one of {', '.join(_GATES)}")
    workspace = Path(workspace).resolve()
    contents = contents or {}
    reads = _INPUTS[gate]
    names = list(reads.files)
    if reads.tax_law:
        year = _tax_year(workspace)
        if year is not None:
            names.append(f"tax_law_{year}.json")
    found = {}
    if reads.documents:
        snapshot = inventory if inventory is not None else source_inventory(workspace)
        names.extend(_documents(workspace, snapshot))
        # Invalidate an earlier pass when a refused entry appears without
        # opening the entry or recording an identifier in its name.
        for entry in snapshot.refused:
            found[_entry_key(f":refused:{entry.file}")] = {
                "name": f"Refused source entry {source_display_name(entry.file)}",
                "digest": _sha256(entry.reason.encode()),
            }
    for name in names:
        if name in contents:
            raw = contents[name]
            if raw is not None:
                found[_entry_key(name)] = {"name": redact(name), "digest": _sha256(raw)}
            continue
        path = workspace / name
        if not path.exists():
            continue
        # Containment is checked on the RESOLVED target and the key stays the
        # name as listed: a second document that is a symlink to the first
        # resolves to the same path, and keying on that collapsed two entries
        # into one — an added document invisible to the check that exists to see
        # exactly that.
        _validate_subpath(path, workspace)
        if path.is_file():
            found[_entry_key(name)] = {"name": redact(name),
                                       "digest": _file_digest(path)}
    return found


def _read(workspace: Path) -> dict:
    path = Path(workspace).resolve() / RECEIPT_NAME
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ReceiptError(
            f"{redact(path)} is not readable JSON: {redact(e)} — delete it and "
            "re-run the gates rather than editing it by hand") from e
    if not isinstance(data, dict):
        raise ReceiptError(f"{redact(path)} is not a receipt object")
    return data


def record(workspace, gate: str, outcome: str, *,
           inputs: "dict[str, str] | None" = None,
           disclosures: tuple[str, ...] = (),
           now: "datetime | None" = None) -> Path:
    """Write `gate`'s outcome and the digests of what it read. Returns the path.

    `inputs` is the map the gate captured BEFORE it evaluated, and passing it is
    how the receipt describes the run that happened rather than the workspace as
    it stands a second later. A gate reads its inputs, computes a verdict, prints
    it and writes its report; hashing here instead would bind that verdict to a
    document that arrived during those steps — a PASS certifying a file the gate
    never saw, which is the exact failure this module exists to catch. Omitted,
    the map is read now, which is right for a caller that has not evaluated
    anything (the CLI's `record`).

    MERGES: the gates run at opposite ends of /tax-compute — Step 0.7, then 12.6
    and 12.7 — and a later one must not erase an earlier one. Each entry carries
    its own inputs, so the earlier gate's pass stays bound to the files IT saw:
    a profile edited in between invalidates the capability gate and leaves the
    tie-out alone, which is the truth of what happened.
    """
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise ReceiptError(f"no workspace at {redact(workspace)}")
    if gate not in _GATES:
        raise ReceiptError(f"unknown gate {gate!r}; expected one of {', '.join(_GATES)}")
    if not isinstance(outcome, str) or not outcome.strip():
        raise ReceiptError("an outcome is a non-empty string (PASS, or what failed)")
    data = _read(workspace)
    if data and data.get("receipt_version") != RECEIPT_VERSION:
        # A receipt from another format is not merged into: its entries mean
        # whatever that version meant. Start a new one; the gates are re-run
        # anyway, which is what produces this call.
        data = {}
    data["receipt_version"] = RECEIPT_VERSION
    gates = data.get("gates")
    if not isinstance(gates, dict):
        gates = {}
    captured = gate_inputs(workspace, gate) if inputs is None else dict(inputs)
    if gate == "tie_out":
        previous = gates.get(gate)
        old_inputs = previous.get("inputs") if isinstance(previous, dict) else None
        evidence_key = _entry_key(MATERIAL_EVIDENCE_NAME)
        if isinstance(old_inputs, dict) and evidence_key in old_inputs and evidence_key not in captured:
            raise ReceiptError(f"Restore {MATERIAL_EVIDENCE_NAME} before re-running the tie-out.")
    data["gates"] = gates
    data["gates"][gate] = {
        "outcome": outcome,
        "at": (now or datetime.now()).replace(microsecond=0).isoformat(),
        "engine": engine_digest(),
        "result_schema": result_schema_digest(),
        "inputs": captured,
    }
    if disclosures:
        data["gates"][gate]["disclosures"] = list(disclosures)
    path = _write(workspace, data)
    # THE RESUMPTION CONDITION, checked rather than assumed. An interruption is
    # forgotten only once every required gate verifies clean against the files
    # that are here NOW — which is what "resumes from validated inputs" means,
    # and is not the same as "some later command ran". A gate recording a
    # FAILURE leaves the marker exactly where it was.
    #
    # `required=REQUIRED_GATES` and not the caller's narrower set: a run that
    # re-passes one gate has not re-validated the workspace, and clearing on
    # that would make the marker vanish at the first of three.
    #
    # `material=False`: the marker says whether the GATES re-ran on these
    # files. An open material item is a different reason, which re-running a
    # gate cannot clear, so counting it would keep "never finished" leading a
    # draft whose run did finish.
    if abandoned_run(workspace):
        report = verify(workspace, material=False)
        if not [r for r in report.reasons if r != _interruption_reason(workspace)]:
            clear_abandoned_run(workspace)
    return path


def record_after_verdict(workspace, gate: str, outcome: str, exit_code: int, *,
                         inputs: "dict | None" = None, disclosures: tuple[str, ...] = ()) -> int:
    """Record `outcome`, and return the code the gate's CLI should exit with.

    Every gate ends this way and each had hand-rolled it. The invariant is one
    sentence, and it is why this is a function rather than a third copy: a
    receipt that cannot be written must NEVER lower a verdict already printed.
    Never below 1 — the write really did fail, so this is not a clean pass — and
    never below the verdict's own code, so a gate that BLOCKED still exits 2
    when its receipt could not be written. A permissions fault must not be able
    to mask a tax-correctness fault, which is what a 2 downgraded to a 1 does:
    /tax-compute documents exit 1 as "the input is missing", sending the agent
    to fix a file that is fine while the block goes unread.

    CALL IT AFTER the verdict is printed, never before. `inputs` is the map the
    gate captured before it evaluated — see `record`.
    """
    try:
        record(workspace, gate, outcome, inputs=inputs, disclosures=disclosures)
    except (WorkspaceError, ReceiptError, RolloverError, OSError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return max(exit_code, 1)
    return exit_code


def _write(workspace: Path, data: dict) -> Path:
    """Temp-then-rename inside the workspace, then owner-only.

    The fourth hand-rolled copy of this dance in `agents/lib/` — V10 of the
    09-05 backlog is where they collapse into one writer in `secure_fs`; adding
    a fifth call site to that item is cheaper than shipping a receipt that can
    be half-written, which is the one state a reader cannot tell from a stale
    one.
    """
    path = workspace / RECEIPT_NAME
    # `secure_fs.atomic_write` is where the temp-then-rename lives now (V10),
    # secured before the first byte and removed on any failure. The receipt
    # names the taxpayer's own documents — `documents/W2_Acme.pdf` names an
    # employer before anyone opens it, AGENTS.md §1's listing rule — so an
    # unsecured moment is a disclosure, not an untidiness.
    try:
        with atomic_write(path) as handle:
            json.dump(data, handle, indent=2, sort_keys=True)
    except OSError as e:
        raise ReceiptError(f"could not write {redact(path)}: {redact(e)}") from e
    return path


class VerifyReport:
    """Whether a filing package may be assembled from this workspace.

    `reasons` are why it may NOT. `notes` are what a reader has to be told about
    one that may: a gate standing on an accepted outcome that is not a PASS did
    not verify what its name says it verifies, and "never silently
    out-of-scope" (AGENTS.md §4) is not satisfied by a line printed on stderr
    several steps earlier. They ride onto page 1 beside the limitations
    manifest, which is where this project already puts what a return does not
    cover.
    """

    def __init__(self, valid: bool, reasons: "list[str]",
                 notes: "list[str] | None" = None, disclosures: list[str] | None = None, *,
                 filing_law: dict | None = None):
        self.valid = valid
        self.reasons = reasons
        self.notes = list(notes or ())
        self.disclosures = list(disclosures or ())
        self.filing_law = filing_law or {}

    def to_dict(self) -> dict:
        data = {"valid": self.valid, "reasons": self.reasons, "notes": self.notes}
        if self.disclosures:
            data["disclosures"] = self.disclosures
        return data


def _interruption_reason(workspace: Path) -> "str | None":
    """The reason an INTERRUPTED run puts on the report, or None.

    Separate from the gate checks so `record` can ask "would the gates verify
    clean?" without this answer making that question unanswerable — a marker
    that blocks the verdict that clears it never clears.
    """
    abandoned = abandoned_run(workspace)
    if not abandoned:
        return None
    who = abandoned.get("command", "an unknown command")
    started = abandoned.get("started", "an unknown time")
    return (f"a run of {who!r} started {started} and never finished, so the "
            "artifacts here may mix two generations — the gates below ran "
            "either before it or during it. Re-run them; this clears itself "
            "when they pass on what is in the workspace now.")


def _material_checks(workspace: Path) -> tuple[dict[str, bytes | None], list[str]]:
    from agents.lib import capabilities, material_evidence

    captured: dict[str, bytes | None] = {MATERIAL_EVIDENCE_NAME: None,
                                         "taxpayer_profile.json": None}
    reasons = []
    profile_name = "taxpayer_profile.json"
    required_forms = {}
    try:
        profile_path = _validate_subpath(workspace / profile_name, workspace)
        if profile_path.exists() and not profile_path.is_file():
            raise ValueError("profile must be a regular file")
        raw = profile_path.read_bytes() if profile_path.is_file() else None
        captured[profile_name] = raw
        if raw is not None:
            profile = json.loads(raw)
            if not isinstance(profile, dict):
                raise ValueError("profile must be an object")
            required_forms = capabilities.required_form_items(profile)
    except (OSError, ValueError, RolloverError, capabilities.CapabilityError):
        reasons.append("Could not check required forms in taxpayer_profile.json.")

    items: dict = {}
    try:
        captured[MATERIAL_EVIDENCE_NAME], items = material_evidence.read(workspace)
    except (OSError, RolloverError, material_evidence.MaterialEvidenceError):
        reasons.append(f"Could not validate {MATERIAL_EVIDENCE_NAME}.")
    return captured, reasons + material_evidence.open_items(workspace, items, required_forms)


def _applicable_law_checks(workspace: Path, captured: dict[str, bytes | None],
                           result_bytes: bytes | None, ledger: list) -> tuple[list[str], dict]:
    from agents.lib.tax_computations.federal.applicable_law import filing_issues

    result_name = "result.json"
    try:
        raw = result_bytes
        if raw is None:
            raw = _validate_subpath(workspace / result_name, workspace).read_bytes()
        captured[result_name] = raw
        result = json.loads(raw)
        profile_raw = captured.get("taxpayer_profile.json")
        if profile_raw is None:
            return ["Applicable tax law requires taxpayer_profile.json. Run /tax-setup."], {}
        profile = json.loads(profile_raw)
        meta = result.get("meta") if isinstance(result, dict) else None
        if not isinstance(profile, dict) or not isinstance(meta, dict):
            return ["Could not determine the applicable tax law from the return and profile."], {}
        year = meta.get("tax_year") or profile.get("tax_year")
        if type(year) is not int or not 2000 <= year <= 2099:
            return ["The return needs a covered tax year before checking applicable law."], {}
        name = f"tax_law_{year}.json"
        path = workspace / name
        if not path.is_file():
            captured[name] = None
            return [f"Applicable tax law requires {name}. Run /tax-setup."], {}
        if is_reparse_point(path):
            return [f"Applicable tax law requires a local regular {name} file."], {}
        law_raw = _validate_subpath(path, workspace).read_bytes()
        captured[name] = law_raw
        law = json.loads(law_raw)
        if not isinstance(law, dict):
            return [f"Could not validate applicable law in {name}."], {}
        return filing_issues(result, profile, law, ledger=ledger), law
    except (OSError, ValueError, RolloverError):
        return ["Could not read the return inputs for the applicable tax-law check."], {}


def verify(workspace, required: "tuple[str, ...]" = REQUIRED_GATES, *, material: bool = True,
           for_filing: bool = False, result_bytes: bytes | None = None) -> VerifyReport:
    """Re-read what each gate read and report every way the receipt is stale.

    Every reason is stated, not just the first: an agent handed one drift at a
    time re-runs the gates once per file.

    An INTERRUPTED run is one of those ways, and it is reported even when every
    gate verifies: a killed run leaves artifacts part-written, and a receipt
    whose digests happen to match says only that nothing has changed SINCE —
    not that what is here was ever whole.

    `material=False` leaves out open material items, for a caller asking only
    whether the gates verify.

    Final export also checks applicable covered-year law. The captured cache
    bytes are compared with both gate receipts, so the readiness verdict and
    the computation must describe the same snapshot.
    """
    workspace = Path(workspace).resolve()
    # Material outcomes belong to tie-out. A caller verifying only another
    # gate is asking whether that gate checked its own inputs.
    captured, material_reasons = (_material_checks(workspace)
                                  if material and "tie_out" in required else ({}, []))
    filing_law: dict = {}
    if for_filing:
        from agents.lib.material_evidence import filing_input_issues
        from agents.lib.parse_records import ledger_drift
        from agents.lib.tie_out import TieOutError, load_ledger
        ledger = []
        try:
            # Read as the profile is, and bound with the other captured bytes
            # so the checks and the receipt describe one ledger. A key holding
            # None would read as a deleted file.
            ledger_path = _validate_subpath(workspace / "parse_ledger.json", workspace)
            if ledger_path.exists() and not ledger_path.is_file():
                raise ValueError("ledger must be a regular file")
            if ledger_path.is_file():
                captured["parse_ledger.json"] = raw_ledger = ledger_path.read_bytes()
                ledger = load_ledger(json.loads(raw_ledger))
                if drift := ledger_drift(workspace, ledger):
                    material_reasons.append(drift)
        except (OSError, ValueError, RolloverError, TieOutError):
            material_reasons.append("Could not validate parse_ledger.json for filing evidence.")
        law_issues, filing_law = _applicable_law_checks(workspace, captured, result_bytes, ledger)
        material_reasons += law_issues
        material_reasons += filing_input_issues(captured, ledger=ledger)
        material_reasons = list(dict.fromkeys(material_reasons))
    data = _read(workspace)
    if not data:
        return VerifyReport(False, [
            f"no {RECEIPT_NAME} in this workspace — the capability gate "
            "(/tax-compute Step 0.7), the derived-lines gate (Step 12.6) and "
            "the tie-out gate (Step 12.7) write it, so a workspace without one "
            "has not run them", *material_reasons], filing_law=filing_law)
    if data.get("receipt_version") != RECEIPT_VERSION:
        return VerifyReport(False, [
            f"{RECEIPT_NAME} declares version {data.get('receipt_version')!r}, "
            f"and this engine writes version {RECEIPT_VERSION} — re-run the gates",
            *material_reasons], filing_law=filing_law)
    reasons: "list[str]" = []
    notes: "list[str]" = []
    disclosures: list[str] = []
    gates = data.get("gates")
    if not isinstance(gates, dict):
        gates = {}
    engine = engine_digest()
    schema = result_schema_digest()
    for gate in required:
        entry = gates.get(gate)
        if not isinstance(entry, dict):
            reasons.append(f"the {gate} gate has not run in this workspace")
            continue
        outcome = entry.get("outcome")
        if outcome not in _ACCEPTED.get(gate, (PASS,)):
            reasons.append(f"the {gate} gate recorded {outcome!r}, not {PASS}")
        elif outcome != PASS:
            notes.append(
                f"the {gate} gate recorded {outcome!r}: it ran, and this return "
                "is one it does not govern, so what it checks was checked by "
                "nothing. Verify those figures by hand before filing.")
        elif gate == "tie_out":
            findings = entry.get("disclosures", [])
            if isinstance(findings, list) and all(isinstance(item, str) for item in findings):
                disclosures.extend(findings)
            else:
                reasons.append("The tie-out's source reconciliation disclosures are malformed.")
        if entry.get("engine") != engine:
            reasons.append(
                f"the {gate} gate ran on a different engine than this one — "
                "agents/lib/ changed since, so its verdict is about code that is "
                "no longer here")
        if entry.get("result_schema") != schema:
            reasons.append(
                f"the {gate} gate ran against a different result_template.json")
        recorded = entry.get("inputs")
        if not isinstance(recorded, dict):
            reasons.append(f"the {gate} gate's entry records no inputs")
            continue
        current = gate_inputs(workspace, gate, contents=captured)

        def _name(key):
            """The display name either side holds for a key. Already redacted
            when it was written; a receipt from a reader that lost it says so
            rather than printing a key nobody can act on."""
            for side in (recorded, current):
                entry = side.get(key)
                if isinstance(entry, dict) and entry.get("name"):
                    return entry["name"]
            return "a file this receipt no longer names"

        for key in sorted(set(recorded) | set(current), key=_name):
            if key not in current:
                reasons.append(f"{gate}: {_name(key)} is gone since that gate ran")
            elif key not in recorded:
                reasons.append(f"{gate}: {_name(key)} appeared after that gate ran")
            elif (recorded[key] or {}).get("digest") != current[key]["digest"]:
                reasons.append(f"{gate}: {_name(key)} changed since that gate ran")
    interrupted = _interruption_reason(workspace)
    if interrupted:
        # FIRST. Every other reason names a file to look at; this one names the
        # reason all of them may be wrong, and a reader working down a list
        # acts on what they read first.
        reasons.insert(0, interrupted)
    reasons.extend(material_reasons)
    return VerifyReport(not reasons, reasons, notes, disclosures, filing_law=filing_law)


def covers_result(workspace, result_path, *, contents: "bytes | None" = None) -> str:
    """"" when the tie-out gate validated exactly this file, else why not.

    `filing_package --result` accepts any path inside the workspace, and the
    gates only ever validate `result.json`. Verifying the receipt while
    packaging some other file is a valid receipt on a return no gate has seen,
    so the packaged file is checked by NAME and by DIGEST — a copy of
    result.json under another name is still not the file the ledger tied out
    against, and saying so by name is cheaper than explaining a coincidence.
    """
    workspace = Path(workspace).resolve()
    result_path = Path(result_path).resolve()
    name = str(result_path.relative_to(workspace)) \
        if result_path.is_relative_to(workspace) else str(result_path)
    if name != "result.json":
        return (f"the package would be assembled from {redact(name)}, and the "
                "gates validate result.json — no gate has seen this file")
    gates = _read(workspace).get("gates")
    entry = gates.get("tie_out") if isinstance(gates, dict) else None
    inputs = entry.get("inputs") if isinstance(entry, dict) else None
    recorded = (inputs or {}).get(_entry_key("result.json"))
    digest = recorded.get("digest") if isinstance(recorded, dict) else None
    # `contents` is the bytes the caller has already parsed. Re-reading the path
    # here checks a file that may no longer be the one being packaged: a
    # recompute landing between the read and this call validated the REPLACEMENT
    # while the package was still being assembled from the older result in
    # memory.
    if contents is not None:
        current = _sha256(contents)
    elif result_path.is_file():
        current = _file_digest(result_path)
    else:
        current = None
    if digest is not None and current is not None and digest != current:
        return "result.json changed since the tie-out gate ran"
    return ""


def _filing_dates(workspace: Path) -> "list[str]":
    """What a late return needs said. Never a reason or a note of the gates: the figures are right, and the package stays clean."""
    from agents.lib.tax_calendar import late_return_notes
    try:
        profile, result = (json.loads(_validate_subpath(workspace / name, workspace).read_text(encoding="utf-8"))
                           for name in ("taxpayer_profile.json", "result.json"))
        return late_return_notes(profile, result, datetime.now().date())
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RolloverError):
        return []  # the checks beside this one name what is wrong with the files


_USAGE = """usage:
  receipt.py record --workspace DIR --gate GATE --outcome PASS
    GATE is one of: capabilities, return_builder, tie_out
  receipt.py verify --workspace DIR [--json] [--for-filing]

`verify` exits 0 when the inputs pass the selected checks, 2 when the receipt
or a filing requirement is unresolved, and 1 when verification could not run."""


def _main(argv: list) -> int:
    import argparse
    if not argv:
        print(_USAGE)
        return 0
    parser = argparse.ArgumentParser(prog="agents.lib.receipt", usage=_USAGE)
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("record")
    add_workspace_argument(write)
    write.add_argument("--gate", required=True, choices=list(_GATES))
    write.add_argument("--outcome", required=True)
    check = sub.add_parser("verify")
    add_workspace_argument(check)
    check.add_argument("--json", action="store_true")
    check.add_argument("--for-filing", action="store_true", help="also check applicable covered-year law")
    args = parser.parse_args(argv)
    try:
        if args.command == "record":
            # The WRITE subcommand takes the lock; `verify` reads and does not.
            workspace = resolve_workspace(args.workspace)
            hold_workspace(workspace, "receipt")
            path = record(workspace, args.gate, args.outcome)
            print(f"recorded {args.gate}={args.outcome} in {redact(path)}")
            return 0
        workspace = resolve_workspace(args.workspace)
        report = verify(workspace, for_filing=args.for_filing)
        dates = _filing_dates(workspace) if args.for_filing else []
        if args.json:
            print(json.dumps(report.to_dict() | ({"filing_dates": dates} if dates else {}), indent=2))
        elif report.valid:
            print("VALID: every gate passed on the inputs that are here now.")
            for note in report.notes:
                print(f"  NOTE: {note}")
        else:
            print("STALE RECEIPT OR OPEN ITEMS — the return is not ready for final filing:")
            for reason in report.reasons:
                print(f"  - {reason}")
            print("\nResolve open items and re-run /tax-compute before assembling the package.")
        if not args.json:
            for note in dates:
                print(f"  NOTE: {note}")
        return 0 if report.valid else 2
    except (WorkspaceError, ReceiptError, RolloverError, OSError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
