#!/usr/bin/env python3
"""Where the taxpayer's files live — one answer, read in one place.

WHY THIS EXISTS (Y4 of the 09-05 backlog). Every CLI in `agents/lib/` took a
`--workspace`, and every skill passed `.`, so the workspace WAS the working
directory — which is the repository checkout, because that is where
`sh agents/lib/run.sh` resolves from. A development clone and a live return
therefore shared a directory, and everything that kept them apart was policing:
the `.gitignore` list, `install.sh`'s `IGNORE_PATTERNS`, the pre-commit PII scan.
Three mechanisms, each a backstop for the same one-directory decision. The
08-12 review accepted that as permanent. This is the variable that retires it.

`TAX_WORKSPACE` names the directory holding `result.json`, `documents/` and the
rest of AGENTS.md §6. Set it, and the checkout holds code while the return lives
somewhere the git tooling never looks. Leave it unset and every command behaves
exactly as it did — `.`, the caller's directory — because a toolkit that refuses
to run until an environment variable is set is a migration nobody asked for.

WHAT DOES **NOT** MOVE, and it is worth saying because getting this backwards
breaks every command: the working directory stays the CHECKOUT. `run.sh` is
invoked by a relative path from the skills and anchors the venv to its own
location, and `agents/lib/__init__.py` refuses to import outside that venv. So
the agent runs FROM the clone and points AT the workspace; the variable moves
the data, never the code.

PRECEDENCE is explicit `--workspace`, then `$TAX_WORKSPACE`, then `.`. Explicit
wins so a one-off command against another directory — last year's archive, a
scratch copy — needs no unsetting and no export.
"""

from __future__ import annotations

import atexit
import datetime
import json
import os
import stat
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from agents.lib.rollover import RolloverError, _validate_subpath  # noqa: E402
from agents.lib.secure_fs import is_reparse_point, names_an_identifier, redact, secure_path  # noqa: E402

# The name, spelled once. Every message that tells a user how to move their
# return out of the checkout reads it from here.
ENV_VAR = "TAX_WORKSPACE"

# The last resort, and the whole of the backwards compatibility: unset variable,
# no flag, and a command means the directory it was run from — which is what
# every skill's `--workspace .` said before this module existed.
FALLBACK = "."

SOURCE_DOCUMENT_EXTENSIONS = frozenset({".pdf", ".xlsx", ".xls", ".csv"})


def canonical_source_path(path: str, *, directory: str = "documents") -> str:
    """A relative source path in POSIX spelling, independent of host flavor."""
    parsed = PureWindowsPath(path)
    if parsed.anchor or len(parsed.parts) < 2 or parsed.parts[0] != directory or ".." in parsed.parts:
        raise ValueError("source path must name a file under the source directory without a drive or parent traversal")
    return PurePosixPath(*parsed.parts).as_posix()


def source_display_name(path: str) -> str:
    """Leave identifier-bearing paths out of diagnostics."""
    if any(names_an_identifier(part) for part in PureWindowsPath(path).parts):
        return "[REDACTED]"
    return redact(path)


@dataclass(frozen=True)
class SourceEntry:
    file: str
    disposition: Literal["document", "ignored", "refused"]
    reason: str = ""

    def diagnostic(self) -> str:
        return f"{source_display_name(self.file)}: {self.reason}"


@dataclass(frozen=True)
class SourceInventory:
    entries: tuple[SourceEntry, ...]

    @property
    def documents(self) -> list[str]:
        return [entry.file for entry in self.entries if entry.disposition == "document"]

    @property
    def refused(self) -> tuple[SourceEntry, ...]:
        return tuple(entry for entry in self.entries if entry.disposition == "refused")


def source_inventory(workspace: Path, *, directory: str = "documents") -> SourceInventory:
    """List source files and refused entries without descending into links or dot-directories."""
    if not directory or directory == ".." or PureWindowsPath(directory).name != directory:
        raise ValueError("source directory must be one directory name under the workspace")
    workspace = Path(workspace)
    root = workspace / directory
    entries: list[SourceEntry] = []

    def visit(path: Path) -> None:
        relative = path.relative_to(workspace).as_posix()
        if path != root and path.name.startswith("."):
            entries.append(SourceEntry(relative, "ignored"))
            return
        if names_an_identifier(path.name):
            entries.append(SourceEntry(relative, "refused", "Rename the file or directory to retain only the last four digits"))
            return
        if is_reparse_point(path):
            entries.append(SourceEntry(relative, "refused", "Symlink or junction. Copy the source into the workspace"))
            return
        if "\\" in path.name:
            entries.append(SourceEntry(relative, "refused", "Rename the source to remove the ambiguous path separator"))
            return
        mode = path.stat(follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            for child in sorted(path.iterdir()):
                visit(child)
        elif path == root:
            entries.append(SourceEntry(relative, "refused", "Expected a source directory"))
        elif not stat.S_ISREG(mode) or path.suffix.lower() not in SOURCE_DOCUMENT_EXTENSIONS:
            entries.append(SourceEntry(relative, "refused", "Unsupported format. Convert it to PDF or move it out of documents/"))
        else:
            entries.append(SourceEntry(canonical_source_path(relative, directory=directory), "document"))

    try:
        visit(root)
    except FileNotFoundError as exc:
        if exc.filename != os.fspath(root):
            raise OSError("A source entry disappeared during inventory. Scan again") from None
    except OSError as exc:
        raise OSError(f"Could not inspect the source inventory: {exc.strerror or 'filesystem error'}") from None
    return SourceInventory(tuple(entries))


class WorkspaceError(Exception):
    """The workspace could not be resolved to a usable directory.

    Its OWN class, and not `FileNotFoundError`. Raising the builtin was the
    first attempt and looked free — it is an `OSError`, and half the CLIs here
    already catch one, so half the exception tuples needed no edit. That is
    exactly what is wrong with it: the other half do NOT catch `OSError`, and
    widening them to make this work would have made every unrelated IO fault in
    those commands exit 1 with a one-line message instead of the traceback that
    says where it happened. Every `_main` names this class, so what each arm
    handles stays something a reader can see.
    """


class ShortInterviewError(WorkspaceError):
    """The profile was made for the check of a software return, so it cannot carry a plan."""


def whole_interview(profile):
    """The profile as given; refused when `/tax-setup` asked only the short interview.

    A planner reads a flag that nobody asked about as a no, and its advice then misses income or a credit.
    """
    flags = profile.get("flags") if isinstance(profile, dict) else None
    if isinstance(flags, dict) and flags.get("short_interview"):
        raise ShortInterviewError(
            "Only the short interview was asked, for the check of a software return. Ask the whole interview of `/tax-setup` step 2, "
            "also the questions that `answers.md` lists as open, then set `flags.short_interview` to `false` and run this again.")
    for number, person in enumerate((profile.get("dependents") if isinstance(profile, dict) else None) or [], 1):
        if isinstance(person, dict) and person.get("ctc_eligible") is True and not person.get("dob") and not person.get("_template_placeholder"):
            raise WorkspaceError(f"Dependent #{number} of the profile is marked `ctc_eligible`, and no date of birth shows an age under 17 in the planned year. Ask for "
                                 "it, and record `dependents[].dob` as 2015-05-11.")
    return profile


def from_environment() -> "str | None":
    """`$TAX_WORKSPACE`, or None when it is unset or empty.

    An EMPTY value reads as unset rather than as the current directory. A
    variable exported from a script whose own lookup failed — `TAX_WORKSPACE=$(
    some-command-that-printed-nothing)` — otherwise resolves to `""`, which
    `Path` turns into `.`: the checkout, silently, which is the one outcome this
    module exists to prevent.
    """
    value = os.environ.get(ENV_VAR)
    return value if value and value.strip() else None


def resolve_workspace(explicit: "str | None" = None) -> Path:
    """The workspace directory, by the precedence above. Refuses a bad one.

    The refusal is here and not in twenty CLIs: `Path(...)` is happy to name a
    directory that does not exist, and every caller then failed differently —
    one printed its own "no workspace at", most opened a file and reported the
    file as missing, which sends a reader to look for `result.json` when what is
    wrong is the directory they are pointed at.
    """
    # GIVEN-AND-EMPTY is not the same as NOT GIVEN. `--workspace ""` is a
    # caller whose own lookup returned nothing, and falling back to the current
    # directory there writes a return into whatever directory the command
    # happened to run in — the one outcome this module exists to prevent, and a
    # rule `tax_calendar` and `retirement_dashboard` had each hand-rolled.
    if explicit is not None and not str(explicit).strip():
        raise WorkspaceError(
            "--workspace was given as an empty path. Pass the directory "
            f"holding result.json, or omit the flag to use ${ENV_VAR}.")
    raw = explicit if explicit else from_environment()
    where = "--workspace" if explicit else f"${ENV_VAR}"
    if not raw:
        raw, where = FALLBACK, "the current directory"
    path = Path(raw)
    if not path.exists():
        raise WorkspaceError(
            f"no workspace at {redact(path)} ({where}). Create it, or point "
            f"{ENV_VAR} at the directory holding result.json.")
    if not path.is_dir():
        raise WorkspaceError(
            f"{redact(path)} ({where}) is not a directory. {ENV_VAR} names the "
            "DIRECTORY holding result.json, not a file inside it.")
    return path


def resolve_under_workspace(path_arg: str, workspace: Path) -> Path:
    """A path ARGUMENT, resolved against the workspace and confined to it.

    `--result result.json` means the result in the taxpayer's workspace, never a
    file in whatever directory the command ran from. Those were the same
    directory until `$TAX_WORKSPACE` existed; now the skills run from the
    CHECKOUT and point at the workspace, so a bare filename resolved against the
    CWD would name a file in the git clone — and `_validate_subpath` would then
    refuse it for being outside the workspace, which is a confusing way to say
    "you are in the wrong directory". An ABSOLUTE path is taken as given, which
    is what keeps a one-off command against a file elsewhere possible.

    It lived in `scenario.py` and three planning modules imported it from there,
    while six others resolved their `--result` and `--profile` against the CWD
    and had no idea this rule existed. That split was invisible while the two
    directories were the same one.
    """
    p = Path(path_arg)
    if not p.is_absolute():
        p = Path(workspace) / p
    try:
        return _validate_subpath(p.resolve(), Path(workspace))
    except RolloverError as e:
        # RE-RAISED as this module's own error, and the reason is a real trap:
        # `rollover.py` run as a SCRIPT is `__main__`, so the `RolloverError`
        # its CLI catches is a different class object from the
        # `agents.lib.rollover.RolloverError` raised here. A containment refusal
        # came back as a traceback instead of the one line it used to print.
        # Every caller already handles `WorkspaceError`; none of them can be
        # sure which identity of `RolloverError` it is holding.
        raise WorkspaceError(str(e)) from None


# The lock a RUN holds, and the whole of V10's concurrency half.
#
# `secure_fs.atomic_paths` made each PUBLISH atomic, which is a different
# question: two /tax-compute runs against one workspace still interleave, each
# publishing a consistent artifact built from the other's half-finished inputs.
# The receipt V8 binds to its inputs is the sharpest case — the second run's
# `result.json` moves the digest the first run's receipt already vouched for,
# so a return that WAS validated reads as edited-since, and the remedy a reader
# is given (re-run the gates) is the very thing that caused it.
#
# REFUSE, not queue. A second run is a person or an agent doing the same work
# twice, and the useful answer is "something else is already running, here is
# what and since when" — not a command that appears to hang. Waiting would also
# make an ABANDONED lock into a deadlock, and an abandoned lock is the common
# case: a killed terminal, a crashed session.
_LOCK_NAME = ".tax-workspace.lock"

# WHAT AN INTERRUPTED RUN LEAVES BEHIND, and the other half of V10.
#
# Reclaiming a stale lock answers "may this run proceed" and throws away the
# more interesting fact: a run STARTED and never finished, so the artifacts it
# was part-way through writing are a mixture of two generations. The reclaim
# printed that to stderr and it was gone — a line on a terminal nobody is
# watching is not a record.
#
# So the stale lock is MOVED here rather than deleted, and `receipt.verify`
# reads it: a workspace holding one is not validated, whatever its gates last
# said, because the gates ran before the interruption or during it. It is
# cleared by the run that gets the workspace back to a validated state, which
# is the resumption condition stated as a check rather than as a hope.
#
# ONE file, overwritten. Two interruptions in a row is still "this workspace
# was interrupted"; a growing list would be an audit log, and the remedy for
# every entry in it is the same.
ABANDONED_NAME = ".tax-workspace.abandoned"

# WHICH CLIs take it, declared here rather than discovered by reading twenty
# `_main`s — and pinned by test in BOTH directions, so neither a new writer
# that forgets the lock nor a reader that acquires one can land quietly.
#
# The line is SHARED PIPELINE STATE. These seven publish a file the rest of the
# return reads back: the tax-law cache, the profile and result a rollover
# seeds, the parse ledger, the derived 1040 lines, the validation receipt, and
# the archive move that relocates all of them at once. Two runs writing any of
# those overwrite each other.
#
# DERIVED artifacts are deliberately NOT here. `pdf_render`, `filing_package`
# and `tax_calendar` each publish a file nothing in the pipeline reads back, so
# a concurrent run cannot corrupt them — it can only make them STALE, and V8's
# receipt already detects exactly that by binding each gate's verdict to the
# digests of its inputs. Locking them would refuse a person printing last
# week's summary while a compute ran, which is a gate firing on an operation
# that cannot go wrong.
# `finalize` reruns the three gates and publishes the pair of PDFs from one
# snapshot. It holds the lock across gate writes, rendering, and publication
# so another pipeline run cannot change what the receipt verifies mid-export.
#
# The PLANNING skills are not here for the same reason from the other side:
# `scenario`, `projection`, `withholding`, `loss_harvest`, `roth_ladder`,
# `retirement_dashboard`, `ptet` and `yoy_diff` write only files of their own
# under AGENTS.md §6 (`yoy_diff --save` beside the review workpaper in
# `reviews/`, under its own name) and share nothing. Two of them in parallel is
# a person exploring, not a race.
LOCKED_CLIS = (
    "tax_law_fetcher",
    "rollover",
    "prior_return",  # publishes a two-file archive seed plus its review audit
    "parse_records",
    "paystub",  # updates projection inputs and paystub evidence together
    "material_evidence",
    "review_findings",  # only its record command modifies the findings store
    "return_builder",
    "tie_out",
    "receipt",
    # The capability gate WRITES the receipt too, through
    # `receipt.record_after_verdict`. It was missed on the first pass because
    # it reads as a check rather than a writer — and `receipt.record` MERGES,
    # reading the file, adding its entry and writing the whole thing back, so
    # two gates recording concurrently lose one of the two. The direction is
    # safe (a workspace reads as LESS validated than it is) and the
    # declaration was still wrong, which is worse than narrow.
    "capabilities",
    "finalize",
    "archive",
)


class WorkspaceBusy(WorkspaceError):
    """Another run holds this workspace.

    A subclass, so every CLI's existing `except WorkspaceError` prints it as
    one line and exits 1 without a new arm — and a caller that wants to tell
    "busy" from "unusable" still can.
    """


def _process_is_alive(pid: int) -> bool:
    """Is `pid` a live process on THIS machine?

    `os.kill(pid, 0)` is the POSIX spelling and raises on Windows for a process
    the caller cannot signal, so it is wrapped: on any answer that is not a
    clear "no such process", the lock is treated as HELD. That is the safe
    direction — refusing a run that could have proceeded costs a message, while
    reclaiming a lock whose holder is alive is the corruption this exists to
    prevent.

    A pid that has been RECYCLED reads as alive and the lock is not reclaimed.
    That is the same safe direction, and the remedy is the same one the refusal
    prints: delete the file.
    """
    if pid <= 0:
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (PermissionError, OSError):
        return True
    return True


def _read_lock(path: Path) -> dict:
    """The holder's record, or an empty dict when it cannot be read.

    A lock file that is empty, truncated or not JSON is one a run was killed
    part-way through writing. It is a HELD lock with an unknown holder, which
    the caller reports as exactly that rather than reclaiming: a file whose
    contents nothing can vouch for is not evidence its writer is gone.
    """
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


@contextmanager
def workspace_lock(workspace, command: str, *, now=None):
    """Hold `workspace` for the duration of one run, or REFUSE.

    Acquired by every CLI that PUBLISHES into the workspace; read-only commands
    take none, because a gate that blocked `/tax-verify` while a compute ran
    would fire on a pair of operations that cannot corrupt each other — and a
    gate that fires on correct data is the one that gets worked around.

    `command` is what the refusal names, so the person who sees it knows which
    run to go and look at. It is a CLI name, never an argument list: an
    argument list carries paths, and a path carries the taxpayer's directory.

    The file is created with `O_CREAT | O_EXCL`, which is one atomic step on
    every filesystem this runs on, and secured owner-only immediately. An
    EXISTING file is examined rather than removed: a live holder REFUSES, and a
    dead one is reclaimed with the reclaim SAID in the caller's output, because
    a lock that silently disappears teaches nobody that a run died.

    The release only removes a lock this call still owns. Two runs a second
    apart can both decide a stale lock is reclaimable; the loser would
    otherwise delete the winner's lock on its way out and leave the workspace
    unlocked while a run is live.
    """
    root = Path(workspace)
    path = root / _LOCK_NAME
    started = (now or datetime.datetime.now)().isoformat(timespec="seconds")
    record = {"pid": os.getpid(), "started": started, "command": command}
    payload = json.dumps(record, indent=2) + "\n"

    reclaimed = None
    for attempt in (1, 2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            held = _read_lock(path)
            pid = held.get("pid")
            # RE-ENTRANT for the process that already holds it. A process
            # cannot race itself, and refusing here would fire on correct
            # data — which is the one failure mode that teaches a caller to
            # work around a gate. It is how this first landed: the
            # return-builder tests call `_main` twice in one interpreter to
            # prove the second run rewrites nothing, and the lock refused the
            # second call for concurrency that did not exist.
            #
            # The inner hold does NOT re-write the file and does NOT remove it
            # on the way out: the record it would compare against is the OUTER
            # one, so the `finally` below leaves it alone and the outer release
            # is the only one that unlinks.
            if pid == os.getpid() and not isinstance(pid, bool):
                yield path
                return
            if not isinstance(pid, int) or isinstance(pid, bool) \
                    or _process_is_alive(pid) or attempt == 2:
                raise WorkspaceBusy(_busy_message(held)) from None
            # STALE: the holder is gone. Remove exactly the file we read and
            # try once more; a second FileExistsError means someone else won
            # the same race, and the branch above refuses rather than looping.
            reclaimed = held
            try:
                # MOVED, not removed. `os.replace` is atomic, so there is no
                # instant where the lock is gone and the record is not yet
                # there — a second run arriving between the two would see an
                # unlocked, unmarked workspace and believe the interrupted run
                # never happened.
                os.replace(str(path), str(root / ABANDONED_NAME))
                secure_path(root / ABANDONED_NAME)
            except OSError:
                raise WorkspaceBusy(_busy_message(held)) from None
            continue
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
            secure_path(path)
        except BaseException:
            # A lock nothing can read is worse than no lock: it refuses every
            # later run with "unknown holder" until a person deletes it.
            path.unlink(missing_ok=True)
            raise
        break

    if reclaimed is not None:
        print(f"NOTE: reclaimed a stale workspace lock left by "
              f"{reclaimed.get('command', 'an unknown command')!r} "
              f"(pid {reclaimed.get('pid')}, started "
              f"{reclaimed.get('started', 'unknown')}) — that run did not "
              f"finish. Recorded in `{ABANDONED_NAME}`; the validation receipt "
              f"reads it, and this workspace is not validated until the gates "
              f"pass again on what is here now.", file=sys.stderr)
    try:
        yield path
    finally:
        # OURS, by the record we wrote and not by the path. See the docstring.
        if _read_lock(path) == record:
            path.unlink(missing_ok=True)


def abandoned_run(workspace) -> dict:
    """The record an interrupted run left, or `{}`.

    A READ, and only a read. `receipt.verify` calls it to add its reason and
    `receipt.record` calls it to decide whether to clear one; neither is a
    place to write, and a verify that mutated the workspace it is reporting on
    would be the thing it exists to detect.
    """
    return _read_lock(Path(workspace) / ABANDONED_NAME)


def clear_abandoned_run(workspace) -> bool:
    """Forget the interruption. True when there was one to forget.

    Called ONLY from `receipt.record`, and only once the gates verify clean on
    the inputs that are here now. That is the resumption condition the backlog
    names — "resumes from validated inputs" — stated as a check rather than as
    a hope that the next command redid the right work.
    """
    path = Path(workspace) / ABANDONED_NAME
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        # A record that cannot be removed keeps reporting the interruption,
        # which is the safe direction: the workspace reads as not-validated
        # until a person looks. Refusing the gate's write instead would make a
        # permissions problem on one file block the whole return.
        return False


def hold_workspace(workspace, command: str) -> Path:
    """Take the run lock for the REST OF THIS PROCESS, and return its path.

    The same mechanism as `workspace_lock`, with the release registered on
    `atexit` instead of a `with` block. That is what a CLI's `_main` needs: its
    body is fifty lines of branches and early returns, and wrapping all of it
    to hold a lock that is process-scoped anyway buys nothing but a re-indent
    in seven files — and a re-indent is where a `return` quietly changes which
    branch it leaves.

    `atexit` does not run on SIGKILL. Neither does a `finally`, and neither can
    anything else; that case is what the STALE reclaim in `workspace_lock`
    exists for, and why the reclaim prints rather than passing silently.

    The same process can hold the same workspace lock again. The inner hold
    leaves the lock record untouched, and the outer hold releases it. This
    lets `finalize` call the three gates in-process under one workspace lock.
    """
    manager = workspace_lock(workspace, command)
    path = manager.__enter__()
    atexit.register(manager.__exit__, None, None, None)
    return path


def _busy_message(held: dict) -> str:
    """What a refused run is told.

    Names the lock FILE and not its path. The reader is standing in their own
    workspace and knows where it is; the absolute path adds nothing and carries
    the directory name, which for an archived return is the taxpayer's own.
    """
    who = held.get("command")
    pid = held.get("pid")
    started = held.get("started")
    if who is None and pid is None:
        return (f"the workspace lock `{_LOCK_NAME}` exists but cannot be read, "
                "so this run cannot tell whether another is live — a run was "
                "killed while writing it. Check for a running command, then "
                "delete that file from the workspace.")
    return (f"another run holds this workspace: {who!r} (pid {pid}, started "
            f"{started}). Two runs publishing into one workspace overwrite "
            "each other's artifacts and invalidate the validation receipt. "
            f"Wait for it, or — if it is not running — delete `{_LOCK_NAME}` "
            "from the workspace.")


def add_workspace_argument(parser, *aliases: str, **kwargs) -> None:
    """Add the standard `--workspace` to an argparse parser.

    Named for the caller and not for this module: every CLI here already has a
    local `workspace`, so a bare `workspace.add_argument` either shadows it or
    forces an alias in twenty files.

    One call site per CLI, so the flag's help text says the same thing in all of
    them and the environment variable is documented wherever the flag is. It is
    never `required`: the default arrives from `resolve_workspace`, and argparse
    complaining about a missing flag would hide a `$TAX_WORKSPACE` that IS set.
    """
    kwargs.setdefault(
        "help", f"the taxpayer workspace directory (default: ${ENV_VAR}, "
                "else the current directory)")
    # `aliases` are the OLDER spellings two CLIs shipped for the same
    # directory — `--current` in the year-over-year diff, `--to` in the
    # rollover. They stay accepted rather than renamed, because a documented
    # command that starts erroring is worse than a second spelling, and they
    # land on the same `workspace` dest so the code has one name for it.
    parser.add_argument("--workspace", *aliases, default=None, **kwargs)


def _main(argv: list) -> int:
    """Print the resolved workspace and where it came from.

    Run with no arguments this is the one command that answers "which directory
    am I about to write a return into" without running a gate to find out.
    """
    # `--path` prints the DIRECTORY and nothing else, for the one caller that
    # is a shell rather than a person: `/tax-setup` builds its `mkdir` targets
    # from it, and a second explanatory line there becomes part of a path.
    bare = "--path" in argv
    argv = [a for a in argv if a != "--path"]
    explicit = argv[0] if argv else None
    if explicit in ("-h", "--help"):
        print(f"usage: workspace.py [--path] [DIR]\n\n"
              f"Print the workspace DIR resolves to, and where that answer came "
              f"from. Precedence: DIR, then ${ENV_VAR}, then the current "
              f"directory. `--path` prints the directory alone, for a shell.")
        return 0
    try:
        path = resolve_workspace(explicit)
    except WorkspaceError as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1
    if bare:
        # NOT redacted, and this is the one place that is right: a shell is
        # about to `mkdir` this, and `[REDACTED]/documents` is not a directory.
        # Everything else this module prints goes to a person.
        print(path.resolve())
        return 0
    source = ("the argument" if explicit else
              f"${ENV_VAR}" if from_environment() else
              f"the current directory (${ENV_VAR} is unset)")
    print(f"{redact(path.resolve())}\n  from {source}")
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(_main(sys.argv[1:]))
