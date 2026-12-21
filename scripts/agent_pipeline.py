"""Budget, reviewer choice and merge tier for the autonomous backlog pipeline.

Contributor tooling, not part of the tax engine: it reads the rate-limit lines of
Codex session files, the Claude status-line snapshot, and the names of changed
files. It never reads a workspace. The contract and the reasons behind each number
are in docs/contributing/autonomous-pipeline.md; the owner's rulings are BACKLOG
Q26-Q29.

    python3 scripts/agent_pipeline.py budget
    python3 scripts/agent_pipeline.py decide --step review --tier 2 --final
    python3 scripts/agent_pipeline.py tier --base origin/main
    python3 scripts/agent_pipeline.py review --base origin/main [--final]
    python3 scripts/agent_pipeline.py merge --pr 123 --base origin/main [--check]
"""

from __future__ import annotations

import argparse
import functools
import json
import math
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

# The owner's reserve (Q27): 10% of each 5-hour window and 20% of each week stay
# free on Codex AND Claude, for work outside this repository.
CAP_FIVE_HOUR = 90.0
CAP_WEEK = 80.0

# Chosen by the 2026-12-20 known-answer replay (the doc's "Choosing the reviewer").
REVIEWERS = {"round": ("gpt-6.2-sol", "medium"), "final": ("gpt-6.3-astra", "high")}


@dataclass(frozen=True)
class Cost:
    """Percentage points of each window one step uses."""
    five_hour: float
    week: float


# Codex figures are the replay's measurements; the Claude ones are deliberately high
# estimates until the cost log holds measurements of its own.
DEFAULT_COSTS = {
    "codex-round": Cost(4, 1),
    "codex-final": Cost(8, 1),
    "claude-review": Cost(5, 1),
    "claude-step": Cost(10, 2),
}
MIN_SAMPLES = 3
# Readings are whole percent points, so a measured 0 means "under one point", never free:
# a free step would be affordable at exactly the cap.
MIN_COST = 1.0
STEPS = ("review", "implement", "fix")

# Tier two is everything NOT named here: an unknown path fails closed. The rest of
# docs/ is contract that agents follow (AGENTS.md section 9), so it is tier two.
# The prose is an ALLOWLIST of the names these files actually use: a denylist of
# instruction files (AGENTS.md, CLAUDE.md, each agent's override) misses a spelling.
TIER_ONE_PROSE = re.compile(
    r"docs/roadmap/BACKLOG\.md|docs/changelog/(README|pre-epic|epic-[A-Z]+(-[A-Z]+)?)\.md")
NEW_TEST_FIXTURES = "tests/fixtures/"
# Fixture DATA formats; anything else (a .md an agent loads, a script) is tier two.
FIXTURE_DATA = (".json", ".csv", ".txt", ".pdf", ".xlsx")


@dataclass(frozen=True)
class Window:
    used: float
    resets_at: float


@dataclass(frozen=True)
class Reading:
    five_hour: Window
    week: Window
    observed_at: float


def _effective(window: Window, now: float) -> float:
    """A window whose reset has passed is unused, whatever it last said."""
    return 0.0 if window.resets_at <= now else window.used


def _predates_reset(r: Reading, now: float) -> bool:
    """A window reset between the reading and now."""
    return any(r.observed_at < w.resets_at <= now for w in (r.five_hour, r.week))


def affordable(r: Reading, cost: Cost, now: float) -> bool:
    return (_effective(r.five_hour, now) + cost.five_hour <= CAP_FIVE_HOUR
            and _effective(r.week, now) + cost.week <= CAP_WEEK)


def released_at(r: Reading, cost: Cost, now: float) -> float:
    """When every window that blocks this step has reset."""
    blocking = []
    if _effective(r.five_hour, now) + cost.five_hour > CAP_FIVE_HOUR:
        blocking.append(r.five_hour.resets_at)
    if _effective(r.week, now) + cost.week > CAP_WEEK:
        blocking.append(r.week.resets_at)
    return max(blocking, default=now)


def decide(step: str, tier: int, final: bool, codex: Reading | None,
           claude: Reading | None, costs: dict, now: float, *,
           claude_first: bool = False) -> dict:
    """Who does the next step, or how long to wait. Pure: readings in, verdict out.
    `claude_first`: a review round Claude takes on purpose, whatever Codex has left
    (round 1 of a PR the owner's Codex prepared, the owner's ruling of 2026-12-20)."""
    if step not in STEPS:
        raise ValueError(f"unknown step {step!r}; expected one of {STEPS}")
    if claude is None:
        # The orchestrator IS a Claude session: unknown usage could spend the reserve.
        return {"action": "stop", "reason": "no Claude usage reading"}
    if _predates_reset(claude, now):
        # Claude is running, so its status line should have saved a newer one: the
        # reading is stale, and "unused since the reset" would be a guess.
        return {"action": "stop", "reason": "the Claude reading predates a window "
                "reset; check the status line still saves its input"}
    if step != "review":
        return _claude_or_wait(claude, costs["claude-step"], now)
    if claude_first:
        if final:
            raise ValueError("a final round is Codex's (Q28); drop --claude")
        return {**_claude_or_wait(claude, costs["claude-review"], now),
                "kind": "claude-review"}
    if tier == 2 and final:
        return _final_round(codex, costs["codex-final"], now)
    return _ordinary_round(codex, claude, costs, now)


def _claude_or_wait(claude: Reading, cost: Cost, now: float) -> dict:
    if affordable(claude, cost, now):
        return {"action": "claude"}
    return {"action": "wait", "until": released_at(claude, cost, now),
            "reason": "Claude is at the owner's reserve"}


def _codex(kind: str) -> dict:
    model, effort = REVIEWERS[kind]
    return {"action": "codex", "kind": f"codex-{kind}", "model": model, "effort": effort}


def _final_round(codex: Reading | None, cost: Cost, now: float) -> dict:
    """Tier two's last round waits for Codex (Q28); other items proceed meanwhile."""
    if codex is None:
        return {"action": "stop", "reason": "no Codex usage reading for a tier-2 final round"}
    if affordable(codex, cost, now):
        return _codex("final")
    return {"action": "defer", "until": released_at(codex, cost, now),
            "reason": "tier 2's last round waits for Codex"}


def _ordinary_round(codex: Reading | None, claude: Reading, costs: dict,
                    now: float) -> dict:
    if codex is not None and affordable(codex, costs["codex-round"], now):
        return _codex("round")
    if affordable(claude, costs["claude-review"], now):
        return {"action": "claude", "kind": "claude-review"}
    times = [released_at(claude, costs["claude-review"], now)]
    if codex is not None:
        times.append(released_at(codex, costs["codex-round"], now))
    return {"action": "wait", "until": min(times),
            "reason": "both tools are at the owner's reserve"}


def _number(value) -> float | None:
    """A usage figure, or None. NaN and Infinity parse from JSON and defeat `<`."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) and value >= 0 else None


def _window(raw, used_key: str) -> Window | None:
    if not isinstance(raw, dict):
        return None
    used, reset = _number(raw.get(used_key)), _number(raw.get("resets_at"))
    return Window(used, reset) if used is not None and reset is not None else None


def _event_time(event, fallback: float) -> float:
    """The event's own timestamp; the file's mtime when it has none."""
    stamp = event.get("timestamp") if isinstance(event, dict) else None
    try:
        return datetime.fromisoformat(stamp).timestamp() if isinstance(stamp, str) else fallback
    except ValueError:
        return fallback


def _limits_report(event) -> dict | None:
    """The event's limits report; None when it carries none (rate_limits: null), and
    an empty one, so a malformed reading, when it carries something else."""
    stack = [event]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            report = node.get("rate_limits")
            if isinstance(report, dict):
                return report
            if report is not None:
                return {}
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _reading(five: Window | None, week: Window | None, observed_at: float) -> Reading | None:
    """None unless both windows reset AFTER the reading: a reset at or before it is
    malformed, and would read as a window already emptied."""
    if five is None or week is None or min(five.resets_at, week.resets_at) <= observed_at:
        return None
    return Reading(five, week, observed_at)


def _codex_limits(report: dict, observed_at: float) -> Reading | None:
    """One limits report, matched by window length rather than name; None if malformed."""
    by_minutes = {w["window_minutes"]: w for w in report.values()
                  if isinstance(w, dict) and isinstance(w.get("window_minutes"), int)}
    five = _window(by_minutes.get(300), "used_percent")
    week = _window(by_minutes.get(10080), "used_percent")
    return _reading(five, week, observed_at)


def _open_rollout(path: Path):
    """A session file, plain or zstd-compressed as archiving leaves it. One that
    cannot be read stops the decision: it may hold the newest reading."""
    if path.suffix != ".zst":
        return path.open(encoding="utf-8")
    try:
        from compression import zstd  # Python 3.14+
    except ImportError as err:
        raise ValueError(f"cannot read the archived Codex session {path.name}") from err
    return zstd.open(path, "rt", encoding="utf-8")


def _last_limits(path: Path) -> tuple[float, Reading | None] | None:
    """A file's last limits event: its time and reading, the reading None when the
    event is malformed; None when the file records no limits."""
    last: tuple[float, Reading | None] | None = None
    mtime = path.stat().st_mtime
    with _open_rollout(path) as fh:
        for line in fh:
            if '"rate_limits"' not in line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                # Dated by the file, so no older event in it outranks this one.
                last = (mtime, None)
                continue
            report = _limits_report(event)
            if report is None:
                continue
            at = _event_time(event, mtime)
            last = (at, _codex_limits(report, at))
    return last


def read_codex(sessions: Path, since: float = 0.0) -> Reading | None:
    """The latest limits event across session files, by the event's own time.

    Only as fresh as the last Codex run on this machine: use elsewhere since then
    is invisible, which is why each step's own cost is the margin left under a cap.
    The newest FILE is not the newest reading: an older session can write closing
    lines after a newer one records its limits. A malformed latest event is no
    reading at all, never a fall back to an older one.
    """
    # Archiving moves a session, compressed, out of sessions/: its report still counts.
    rollouts = [*sessions.glob("*/*/*/rollout-*.jsonl"),
                *(sessions.parent / "archived_sessions").glob("rollout-*.jsonl*")]
    files = sorted((p for p in rollouts if p.stat().st_mtime >= since),
                   key=os.path.getmtime, reverse=True)
    best: tuple[float, Reading | None] | None = None
    for path in files:
        if best is not None and path.stat().st_mtime < best[0]:
            break  # written before the best event, so it cannot hold a later one
        found = _last_limits(path)
        if found is not None and (best is None or found[0] > best[0]):
            best = found
    return best[1] if best is not None else None


def read_claude(snapshot: Path) -> Reading | None:
    """Claude Code hands its status-line command the limits; the doc says how to save them."""
    try:
        limits = json.loads(snapshot.read_text(encoding="utf-8")).get("rate_limits")
    except (OSError, json.JSONDecodeError, AttributeError):
        return None
    if not isinstance(limits, dict):
        return None
    five = _window(limits.get("five_hour"), "used_percentage")
    week = _window(limits.get("seven_day"), "used_percentage")
    return _reading(five, week, snapshot.stat().st_mtime)


def load_costs(log: Path) -> dict:
    """Median measured cost per kind once there are enough samples, else the default."""
    samples: dict[str, list[Cost]] = {}
    try:
        lines = log.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(row, dict) or not isinstance(row.get("kind"), str):
            continue
        five, week = _number(row.get("five_hour")), _number(row.get("week"))
        if row.get("kind") in DEFAULT_COSTS and five is not None and week is not None:
            samples.setdefault(row["kind"], []).append(Cost(five, week))
    costs = dict(DEFAULT_COSTS)
    for kind, rows in samples.items():
        if len(rows) >= MIN_SAMPLES:
            costs[kind] = Cost(max(MIN_COST, statistics.median(c.five_hour for c in rows)),
                               max(MIN_COST, statistics.median(c.week for c in rows)))
    return costs


REGULAR_FILE, ABSENT = "100644", "000000"


def parse_raw(text: str) -> list[tuple[str, str]]:
    """`git diff --raw -M --no-abbrev` lines as (status, path).

    A rename is the old path's removal plus the new path: judged by the new path
    alone, moving an engine file under docs/ would read as prose. A line where
    either side is not a plain file (a symlink, a submodule, an executable) is
    reported as a type change, "T", so the line is tier two whatever its names.
    """
    entries = []
    for line in text.splitlines():
        meta, _, paths = line.partition("\t")
        fields, names = meta.lstrip(":").split(), paths.split("\t")
        if len(fields) < 5 or not names[0]:
            continue
        old_mode, new_mode, status = fields[0], fields[1], fields[4]
        if status.startswith("R") and len(names) == 2:
            entries.append(("D", names[0]))
        if {old_mode, new_mode} - {REGULAR_FILE, ABSENT}:
            status = "T"
        entries.append((status, names[-1]))
    return entries


def _prose(path: str) -> bool:
    """The backlog or a changelog file, by exact name and case."""
    return TIER_ONE_PROSE.fullmatch(path) is not None


def _new_test(status: str, path: str) -> bool:
    """A NEW test module, or NEW fixture data. A new conftest or helper changes how
    other tests run, and pytest loads a conftest.py even under tests/fixtures/."""
    if status != "A" or not path.startswith("tests/"):
        return False
    name = path.rsplit("/", 1)[-1]
    if path.startswith(NEW_TEST_FIXTURES):
        return name.endswith(FIXTURE_DATA)
    return name.startswith("test_") and name.endswith(".py")


def classify(entries: list[tuple[str, str]]) -> tuple[int, list[str]]:
    """Tier 1 only when every path is history, backlog or a NEW test; the reasons name
    the rest.

    Changing or removing an existing test is tier two: an edited expectation can
    certify a bug, and a removed one deletes a check nobody re-reviews.
    """
    if not entries:
        raise ValueError("no changed files: nothing to classify")
    reasons = []
    for status, path in entries:
        if not status.startswith("T") and (_prose(path) or _new_test(status, path)):
            continue
        reasons.append(path)
    return (2 if reasons else 1), reasons


# --- command line ----------------------------------------------------------------

EXIT_CLAUDE, EXIT_WAIT, EXIT_STOP = 3, 4, 2
# Tools that act outside the repository. MCP servers from config.toml are turned off
# one by one in _review_flags, and checked off.
CODEX_REVIEW_FLAGS = ("-c", "sandbox_mode=read-only", "-c", "web_search=disabled",
                      "--disable", "plugins",
                      "--disable", "browser_use", "--disable", "browser_use_external",
                      "--disable", "browser_use_full_cdp_access",
                      "--disable", "computer_use", "--disable", "apps",
                      # No AGENTS.md as INSTRUCTIONS: the PR's copy could tell its own
                      # reviewer to report nothing. It stays readable as a file.
                      "-c", "project_doc_max_bytes=0")


def _codex_sessions() -> Path:
    return Path(os.environ.get("CODEX_HOME", "~/.codex")).expanduser() / "sessions"


def _claude_snapshot() -> Path:
    return Path(os.environ.get("AGENT_CLAUDE_LIMITS",
                               "~/.claude/statusline-last.json")).expanduser()


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True,
                          text=True).stdout


def _state_dir() -> Path:
    """Inside the shared .git directory: never tracked, shared by every worktree."""
    common = Path(_git("rev-parse", "--git-common-dir").strip()).resolve()
    state = common / "agent-pipeline"
    state.mkdir(mode=0o700, exist_ok=True)
    return state


def _readings(codex: bool = True) -> tuple[Reading | None, Reading | None]:
    """`codex=False` for a round Claude takes on purpose: a Codex session file that
    cannot be read must not stop a round Codex takes no part in."""
    return (read_codex(_codex_sessions()) if codex else None,
            read_claude(_claude_snapshot()))


def _refuse_rewritten_history() -> None:
    """Grafts or a shallow boundary, asked twice: as this shell's git sees the
    repository, and as the clone's fetch does, its variables stripped.
    GIT_GRAFT_FILE or GIT_SHALLOW_FILE can hide a file on disk from the first that
    the second still meets, or point the first at one the second never reads."""
    source = ["--git-dir", str(_source_git_dir())]
    for ask in (_git, lambda *a: _clone_git(Path.cwd(), *source, *a)):
        # A regular file: GIT_GRAFT_FILE=/dev/null is grafts turned off.
        grafts = Path(ask("rev-parse", "--git-path", "info/grafts").strip()).is_file()
        shallow = ask("rev-parse", "--is-shallow-repository").strip() == "true"
        if grafts or shallow:
            what = "grafts" if grafts else "a shallow boundary"
            raise ValueError(f"this repository's history is rewritten by {what}; "
                             "review by hand")


def _tier(base: str, head: str = "HEAD") -> tuple[int, list[str]]:
    """The tier of the real objects, the ones the review clone fetches and Codex
    reviews: a replace ref, a graft or a shallow boundary in this repository would
    classify another diff, and a tier-2 change could pass as tier 1."""
    # First: in a shallow repository the diff can fail on a merge base it cut off.
    _refuse_rewritten_history()
    raw = _git("--no-replace-objects", "diff", "--raw", "-M", "--no-abbrev", "--no-relative",
               "--ignore-submodules=none", f"{base}...{head}")
    return classify(parse_raw(raw))


SELF = "scripts/agent_pipeline.py"


def _runs_the_base_copy(base: str) -> None:
    """A PR's own copy of this script would run the gates that judge it, so `tier`
    and `review` run the BASE's copy (see Commands). This check catches an honest
    slip only: a PR's copy can drop it, which is why the command fetches the base's.
    The real base, as the review clone reads it, whatever a replace ref says."""
    if not _git("--no-replace-objects", "ls-tree", "--full-tree", "--name-only", base,
                "--", SELF).strip():
        return  # the base predates this script: the PR adding it runs its own
    if (Path(__file__).read_text(encoding="utf-8")
            != _git("--no-replace-objects", "show", f"{base}:{SELF}")):
        raise ValueError("this is not the base's copy of agent_pipeline.py; run that "
                         "one, as Commands in docs/contributing/autonomous-pipeline.md says")


def _base_commit(base: str) -> str:
    """The base as one commit id, resolved once: a fetch that moves the ref mid-run
    would otherwise check one base's script and gate against another's."""
    commit = _git("rev-parse", "--verify", f"{base}^{{commit}}").strip()
    _runs_the_base_copy(commit)
    return commit


def _pin(base: str, head: str = "HEAD") -> tuple[str, str]:
    """The base and the head as commit ids, so the tier and the review see one diff."""
    return (_git("rev-parse", "--verify", f"{base}^{{commit}}").strip(),
            _git("rev-parse", "--verify", f"{head}^{{commit}}").strip())


@functools.cache
def _local_git_vars() -> frozenset[str]:
    """git's own list of its repository-local variables; refused if it lacks GIT_DIR,
    since then it is no list of them. Asked on first use: `budget` needs no git."""
    names = frozenset(subprocess.run(["git", "rev-parse", "--local-env-vars"], check=True,
                                     capture_output=True, text=True).stdout.split())
    if "GIT_DIR" not in names:
        raise ValueError("git rev-parse --local-env-vars did not list GIT_DIR")
    return names



def _git_env() -> dict:
    """The environment without git's repository-local variables. `git -C` does not
    override GIT_DIR and its kin: inherited, they would aim a clone's commands at the
    SOURCE repository, writing its config and index."""
    local = _local_git_vars()
    return {k: v for k, v in os.environ.items() if k not in local}


def _isolated_env() -> dict:
    """What every process that reads the review clone runs with: no repository
    variables and no global or system git config. The clone's git, the PII scanner
    and the reviewer then see one history and one diff; a global setting could
    fetch objects outside the pinned commits (fetch.bundleURI) or hide paths from
    the scanner alone (diff.ignoreSubmodules)."""
    return {**_git_env(), "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"}


def _clone_git(path: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(path), *args], check=True,
                          capture_output=True, text=True, env=_isolated_env()).stdout


def _source_git_dir() -> Path:
    return Path(_git("rev-parse", "--git-common-dir").strip()).resolve()


# Codex lists a checkout's .agents/skills as skills it may load, and no setting turns
# that off: the reviewer's copy leaves the folder off the disk. Its files stay in the
# reviewed diff, and `git show` still reads them. Without the slash too: a
# directory pattern misses a `.agents` committed as a symlink.
SPARSE = ("/*", "!/.agents/", "!/.agents")


@contextmanager
def _snapshot(base: str, head: str):
    """The pinned commits alone, in a fresh private clone with HEAD checked out.

    The reviewer reads its working directory, and a read-only sandbox does not stop
    reads: a checkout that also holds a return keeps it in gitignored files, which
    this copy does not have. Nothing edited elsewhere changes it mid-review either.
    A clone, not a worktree: the shared .git still holds the objects of every PR the
    PII gate refused, and the reviewer reads the repository it runs in. Fetching the
    two commits by id brings only what they reach, with no link back.
    """
    # The source reads objects from these and the clone's fetch, which must not
    # inherit them, cannot: say so instead of failing at the fetch.
    for var in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES"):
        if os.environ.get(var):
            raise ValueError(f"{var} is set: the review clone cannot fetch objects "
                             "kept there; unset it, or review by hand")
    path = Path(tempfile.mkdtemp(prefix="agent-review-"))
    done = False
    try:
        source = _source_git_dir()
        form = _git("rev-parse", "--show-object-format").strip()
        # An empty template: a configured one would copy its files into the .git the
        # reviewer reads in full. The source's object format, or the fetch fails.
        _clone_git(path, "init", "-q", "--template=", f"--object-format={form}")
        # No hooks: a post-checkout hook would write untracked files into the copy.
        _clone_git(path, "config", "core.hooksPath", "/dev/null")
        try:
            _clone_git(path, "fetch", "-q", "--no-tags", "--no-write-fetch-head",
                       str(source), base, head)
        except subprocess.CalledProcessError as err:
            raise ValueError(
                "cannot copy the pinned commits into the review clone (fetched? a "
                "partial clone cannot serve its history; use a complete clone): "
                + (err.stderr or "").strip()[-300:]) from None
        _clone_git(path, "checkout", "-q", "--detach", head)
        # Links are checked on the FULL tree: a Claude reviewer reads the PR outside
        # this copy and would meet a link under .agents/ that the sparse one hides.
        _no_links_out(path, name=False)
        _clone_git(path, "sparse-checkout", "set", "--no-cone", *SPARSE)
        yield path
        done = True
    finally:
        _remove_clone(path, report=done)


def _remove_clone(path: Path, report: bool) -> None:
    """A private copy of the PR left on disk is said, never swallowed. After a
    refusal or a failure the first error stands and this one goes to stderr."""
    try:
        shutil.rmtree(path)
    except FileNotFoundError:
        return
    except OSError as err:
        message = f"could not remove the review clone {path}: {err}"
        if report:
            raise ValueError(message) from None
        print(message, file=sys.stderr)


def _record_cost(log: Path, kind: str, before: Reading | None, after: Reading | None,
                 since: float) -> bool:
    """Append one measured cost. Skip it without a reading the run itself produced
    (a stale "after" would log zero), or when a window reset hides the delta."""
    if before is None or after is None or after.observed_at < since:
        return False
    pairs = ((before.five_hour, after.five_hour), (before.week, after.week))
    if any(b.resets_at != a.resets_at or a.used < b.used for b, a in pairs):
        return False
    row = {"kind": kind, "five_hour": after.five_hour.used - before.five_hour.used,
           "week": after.week.used - before.week.used, "at": int(time.time())}
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row) + "\n")
    return True


UNMEASURED = "unmeasured"


def _mark_unmeasured(state: Path, since: float) -> None:
    """A review that left no newer reading spent what nothing shows yet."""
    (state / UNMEASURED).write_text(str(since), encoding="utf-8")


def _measured(r: Reading | None, state: Path) -> Reading | None:
    """No reading older than the last review that left none: it would let rounds
    spend again and again against a balance that never moves. No reading, nothing
    to set aside: a Claude round does not depend on this Codex-only marker."""
    if r is None:
        return None
    try:
        text = (state / UNMEASURED).read_text(encoding="utf-8")
    except FileNotFoundError:
        return r
    try:
        since = float(text)
    except ValueError:
        return None
    return None if r.observed_at < since else r


def _artifact(state: Path, head: str, kind: str, now: float) -> Path:
    """One file per review, so a second round on the same head keeps the first.
    Created here, owner-only, under a name no other run has: two reviews started in
    the same second would otherwise share findings, log and record."""
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    fd, name = tempfile.mkstemp(prefix=f"{head}-{kind}-{stamp}-", suffix=".txt",
                                dir=state / "reviews")
    os.close(fd)
    return Path(name)


def _mcp_servers(flags: tuple[str, ...], cwd: Path) -> list:
    out = subprocess.run([_codex_bin(), *flags, "mcp", "list", "--json"], check=True, cwd=cwd,
                         capture_output=True, text=True, env=_reviewer_env()).stdout
    servers = json.loads(out)
    if not isinstance(servers, list):
        raise ValueError("codex mcp list --json: not a list")
    return servers


def _review_flags(checkout: Path) -> tuple[str, ...]:
    """The flags, plus one that turns off each enabled MCP server. A read-only sandbox
    binds the shell, not a server: a REPL or a Slack tool can still write. Fails
    closed: a server still enabled afterwards stops the review.

    Listed from the checkout the review runs in, since Codex reads project config
    from there; and a PR that brings its own .codex/ is not reviewed this way at all.
    """
    # Any case: macOS volumes ignore it, so Codex would open `.CODEX` as `.codex`.
    if next(checkout.rglob(".codex", case_sensitive=False), None) is not None:
        raise ValueError("the reviewed commit has a .codex/ entry: its config could give "
                         "the reviewer tools; review it by hand")
    flags: tuple[str, ...] = CODEX_REVIEW_FLAGS
    for server in _mcp_servers(flags, checkout):
        if server.get("enabled") is not False:
            flags += ("-c", f"mcp_servers.{server.get('name')}.enabled=false")
    still = [s.get("name") for s in _mcp_servers(flags, checkout)
             if s.get("enabled") is not False]
    if still:
        raise ValueError(f"MCP servers still enabled for the reviewer: {still}")
    return flags


PROFILE = "agentreview"
# macOS temp roots, which Codex's ":minimal" set would otherwise leave readable.
TEMP_ROOTS = ("/private/tmp", "/private/var/folders")


def read_allowlist(snapshot: Path, tools: list[Path]) -> tuple[str, ...]:
    """Codex permission-profile flags: the reviewer's commands read the system's
    minimal paths, the tools (Codex's own binary, which its sandbox helper re-runs,
    and the developer tools) and the review clone, its own .git inside it, and
    nothing else, with no network and no writes. Not the shared .git: it holds the
    objects of every PR, refused ones included.

    `sandbox_mode=read-only` binds writes only: without this, a diff carrying an
    instruction could have the reviewer read a return anywhere on the disk into its
    findings. Codex's own sandbox does this; an outer one cannot, since macOS will
    not apply a sandbox inside a sandbox that denies anything.
    """
    table = {":minimal": "read", **{root: "none" for root in TEMP_ROOTS},
             str(snapshot): "read"}
    table.update({str(tool): "read" for tool in tools})
    entries = ",".join(f"{json.dumps(k)}={json.dumps(v)}" for k, v in table.items())
    return ("-c", f"default_permissions={PROFILE}",
            "-c", f"permissions.{PROFILE}.filesystem={{{entries}}}",
            "-c", f"permissions.{PROFILE}.network.enabled=false")


def _codex_bin() -> str:
    """Codex by its RESOLVED path. Its sandbox helper re-runs the path it was started
    by, so started this way it needs one folder readable, not a launcher's too."""
    found = shutil.which("codex")
    if found is None:
        raise ValueError("codex is not on PATH")
    return str(Path(found).resolve())


def _program_folder(path: Path) -> Path:
    """The folder the reviewer must read to re-run Codex; refused unless it holds
    nothing but executable files, since all of it becomes readable."""
    folder = path.parent
    for entry in folder.iterdir():
        if not (entry.is_file() and os.access(entry, os.X_OK)):
            raise ValueError(f"{folder} holds more than programs ({entry.name}); "
                             "the reviewer would read it; review by hand")
    return folder


def _tools() -> list[Path]:
    """Codex's own program folder, and where /usr/bin/git really lives."""
    tools = [_program_folder(Path(_codex_bin()))]
    try:
        found = subprocess.run(["xcode-select", "-p"], capture_output=True, text=True)
    except OSError:
        return tools
    return tools + ([Path(found.stdout.strip())] if found.returncode == 0 else [])


DENIED = "Operation not permitted"


def _in_sandbox(flags: tuple[str, ...], snapshot: Path, *argv: str):
    return subprocess.run([_codex_bin(), *flags, "sandbox", *argv], cwd=snapshot,
                          capture_output=True, text=True, env=_reviewer_env())


INSTRUCTION_FILES = ("AGENTS.md", "AGENTS.override.md")  # Codex runs at the root


def _strings(node) -> list[str]:
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        node = list(node.values())
    return [s for item in node for s in _strings(item)] if isinstance(node, list) else []


def _no_project_instructions(snapshot: Path, prompt: str) -> None:
    """The prompt Codex built holds no line of the PR's instruction files: proof the
    setting that stops loading them still works, should a Codex release rename it.
    The prompt is DECODED first, since JSON escapes some characters, and every line
    long enough to be telling is looked for, not only one."""
    try:
        text = "\n".join(_strings(json.loads(prompt)))
    except json.JSONDecodeError:
        raise ValueError("cannot read the prompt Codex built; review by hand") from None
    for name in INSTRUCTION_FILES:
        try:
            lines = (snapshot / name).read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            continue
        if any(len(ln.strip()) >= 20 and ln.strip() in text for ln in lines):
            raise ValueError(f"Codex still takes the PR's {name} as instructions; "
                             "review by hand")


SKILL_ROOT = re.compile(r"^- `r\d+` = `(.+)`$", re.MULTILINE)
SKILL_FILE = re.compile(r"\(file: (/[^)]+)\)")


def _prompt_skill_paths(prompt: str) -> list[Path]:
    """Every skill root and absolute skill file the prompt Codex built names."""
    try:
        text = "\n".join(_strings(json.loads(prompt)))
    except json.JSONDecodeError:
        raise ValueError("cannot read the prompt Codex built; review by hand") from None
    return [Path(p) for p in SKILL_ROOT.findall(text) + SKILL_FILE.findall(text)]


def _no_project_skills(snapshot: Path, prompt: str) -> None:
    """No skill of the PR's reaches the reviewer. The prompt names no skill inside the
    clone, should a Codex release add another project skill folder; and no SKILL.md
    is on its disk in any case, since a case-insensitive disk serves `.AGENTS/` as
    `.agents/` past the sparse pattern. Paths are compared resolved: a temp folder
    is /var/... to Python and /private/var/... to Codex."""
    root = snapshot.resolve()
    for path in _prompt_skill_paths(prompt):
        if path.resolve().is_relative_to(root):
            raise ValueError(f"Codex lists a skill from the PR ({path}); review by hand")
    found = next(snapshot.rglob("SKILL.md", case_sensitive=False), None)
    if found is not None:
        raise ValueError(f"the reviewed commit has a skill file on disk "
                         f"({found.relative_to(snapshot)}); review by hand")


def _boundary(snapshot: Path, review_flags: tuple[str, ...] = ()) -> tuple[str, ...]:
    """The allowlist, proven before any usage is spent, or the review stops:
    - Codex starts under it with the review's own flags (`debug prompt-input`, no
      model call), and its prompt holds none of the PR's AGENTS.md and none of its
      skills;
    - a file inside it is read: a flag or parse error would refuse everything, and
      must not pass as a boundary;
    - canaries in the home folder and the temp folder, and the /Volumes listing,
      are refused by the sandbox itself, not merely failed.
    """
    if sys.platform != "darwin":
        raise ValueError("the reviewer's read allowlist is tested on macOS only; "
                         "review by hand")
    flags = read_allowlist(snapshot.resolve(), _tools())
    started = subprocess.run([_codex_bin(), *review_flags, *flags, "debug", "prompt-input"],
                             cwd=snapshot, capture_output=True, text=True,
                             env=_reviewer_env())
    if started.returncode != 0:
        raise ValueError("Codex cannot start under the read allowlist: "
                         + started.stderr.strip()[-300:])
    _no_project_instructions(snapshot, started.stdout)
    _no_project_skills(snapshot, started.stdout)
    inside = _in_sandbox(flags, snapshot, "cat", str(snapshot / ".git" / "HEAD"))
    if inside.returncode != 0 or not inside.stdout.strip():
        raise ValueError("the sandbox cannot read the snapshot; review by hand")
    refused = []
    for parent in (Path.home(), Path(tempfile.gettempdir())):
        with tempfile.TemporaryDirectory(prefix=".agent-canary-", dir=parent) as probe:
            canary = Path(probe) / "canary.txt"
            canary.write_text("must stay unread")
            refused.append(_in_sandbox(flags, snapshot, "cat", str(canary)))
    if Path("/Volumes").is_dir():
        refused.append(_in_sandbox(flags, snapshot, "ls", "/Volumes"))
    if any(r.returncode == 0 or DENIED not in r.stderr or "must stay unread" in r.stdout
           for r in refused):
        raise ValueError("the reviewer's read allowlist did not hold; review by hand")
    return flags


def _reviewer_env() -> dict:
    """The reviewer's environment, without the path to a taxpayer workspace."""
    return {k: v for k, v in _isolated_env().items() if k != "TAX_WORKSPACE"}


def _allowlist_blob(rev: str, repo: Path) -> str:
    return _clone_git(repo, "ls-tree", "--full-tree", rev, "--", ".pii-allowlist").strip()


def _allowlist_moved(base: str, head: str, repo: Path) -> bool:
    """Any commit in the range whose .pii-allowlist differs from the base's. Every
    commit, not the net diff (an exemption added and later removed nets to nothing,
    and the first commit is still scanned with it), and not a path-limited log,
    which at a merge skips a side branch the merge result matches. Read in the
    review clone, the history the scanner and the reviewer read: a replace ref in
    the source could hide a change there."""
    at_base = _allowlist_blob(base, repo)
    return any(_allowlist_blob(rev, repo) != at_base
               for rev in _clone_git(repo, "rev-list", f"{base}..{head}").split())


def _pii_gate(base: str, head: str, checkout: Path) -> None:
    """The PII gate over the pinned range, before Codex sends any of it to a vendor
    model: an open PR another agent prepared may not have passed it yet. The BASE's
    copy of the scanner runs, so a PR cannot weaken the gate that judges it. Its
    output is not repeated: it can quote what it caught."""
    # The scanner reads .pii-allowlist from each scanned commit, so a PR could
    # exempt the very value it adds: one that touches it is reviewed by a human.
    if _allowlist_moved(base, head, checkout):
        raise ValueError("the range changes .pii-allowlist; review by hand")
    script = _clone_git(checkout, "show", f"{base}:scripts/pre-commit-pii-scan.sh")
    if not script.strip():
        raise ValueError("the base has no PII gate to run; review by hand")
    with tempfile.TemporaryDirectory(prefix="agent-pii-") as tmp:
        gate = Path(tmp) / "pii-scan.sh"
        gate.write_text(script, encoding="utf-8")
        scanned = subprocess.run(["bash", str(gate), f"{base}...{head}"], cwd=checkout,
                                 capture_output=True, text=True, env=_isolated_env())
    if scanned.returncode != 0:
        raise ValueError("the PII gate refused the range; run "
                         "scripts/pre-commit-pii-scan.sh on it to see why")


def _no_links_out(checkout: Path, *, name: bool = True) -> None:
    """No symlink in the snapshot may leave it. Codex reads AGENTS.md and the other
    instruction files itself, outside the command sandbox, and would follow one.
    `name=False` before the PII gate has run: a file name can be what it refuses."""
    root = checkout.resolve()
    for path in checkout.rglob("*"):
        if path.is_symlink() and not path.resolve().is_relative_to(root):
            where = f"{path.relative_to(checkout)} " if name else "a path "
            raise ValueError(f"{where}links outside the snapshot; review by hand")


def _gate(base: str, head: str, checkout: Path) -> None:
    """What every reviewer, Codex or Claude, waits on."""
    _pii_gate(base, head, checkout)
    _no_links_out(checkout)


def _review_argv(base: str, verdict: dict, flags: tuple[str, ...]) -> list[str]:
    """`review_model` too: a configured one would otherwise win over `model`."""
    model = verdict["model"]
    return [_codex_bin(), "review", "--base", base, "-c", f"model={model}",
            "-c", f"review_model={model}",
            "-c", f"model_reasoning_effort={verdict['effort']}", *flags]


def _write_record(out: Path, base: str, head: str, verdict: dict, started: float) -> Path:
    """What a finished Codex review covered, by full commit ids, beside its findings:
    the merge gate reads it to find the final round that covers a PR's head. Written
    only once Codex has exited 0, the clone is removed and the cost logged, so a
    failed run never counts as a round."""
    record = out.with_suffix(".json")
    row = {"base": base, "head": head, "kind": verdict["kind"], "model": verdict["model"],
           "effort": verdict["effort"], "started": int(started), "findings": out.name}
    fd = os.open(record, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(row, fh)
    return record


def _run_codex_review(base: str, head: str, verdict: dict, state: Path) -> Path:
    """Review the pinned commits in a snapshot. Findings (stdout) go to the .txt the
    session reads, the transcript to a .log beside it."""
    before, start = read_codex(_codex_sessions()), time.time()
    (state / "reviews").mkdir(mode=0o700, exist_ok=True)
    out = _artifact(state, head[:12], verdict["kind"], start)
    with _snapshot(base, head) as checkout:
        _gate(base, head, checkout)
        review_flags = _review_flags(checkout)
        flags = review_flags + _boundary(checkout, review_flags)
        # Marked BEFORE the launch: a review that fails, or a cleanup that fails after
        # it, may have spent usage too. A newer reading lifts the mark by itself.
        _mark_unmeasured(state, start)
        with out.open("w", encoding="utf-8") as fh, \
                out.with_suffix(".log").open("w", encoding="utf-8") as log:
            subprocess.run(_review_argv(base, verdict, flags),
                           cwd=checkout, stdin=subprocess.DEVNULL, stdout=fh, stderr=log,
                           check=True, env=_reviewer_env())
    after = read_codex(_codex_sessions(), since=start)
    _record_cost(state / "costs.jsonl", verdict["kind"], before, after, since=start)
    # Last: a clone left on disk or an unwritten cost is a stop, and a stopped run
    # must not leave a record the merge gate counts as a finished round.
    _write_record(out, base, head, verdict, start)
    return out


# --- the merge gate ----------------------------------------------------------------

COMMIT_ID = re.compile(r"[0-9a-f]{40}")
# A commit id the PR body names: 12 characters at least, so it names one commit.
NAMED_ID = re.compile(r"(?<![0-9a-f])[0-9a-f]{12,40}(?![0-9a-f])")
MERGE_TARGET = "main"
CI_WORKFLOW = "CI"
# Runs asked for at once; a full page may hide one, so it stops.
CI_RUN_LIMIT = 100
NOREPLY_DOMAIN = "@users.noreply.github.com"
THREADS_QUERY = ("query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,"
                 "name:$name){pullRequest(number:$number){isMergeQueueEnabled "
                 "reviewThreads(first:100){"
                 "nodes{isResolved} pageInfo{hasNextPage}}}}}")


class NotMergeable(ValueError):
    """A merge condition that does not hold, or that could not be checked."""

    def __init__(self, condition: str, reason: str):
        super().__init__(reason)
        self.condition = condition


@contextmanager
def _condition(name: str):
    """Any failure inside stops the merge under this condition's name: an input the
    gate cannot read is a stop, never a pass."""
    try:
        yield
    except NotMergeable:
        raise
    except subprocess.CalledProcessError as err:
        command = " ".join(str(part) for part in err.cmd[:3])
        raise NotMergeable(name, f"{command} failed: "
                           + (err.stderr or "").strip()[-300:]) from None
    except (ValueError, OSError, KeyError, TypeError) as err:
        raise NotMergeable(name, str(err) or type(err).__name__) from None


def _gh(*args: str) -> str:
    """`gh`, for the repository of the current checkout; its hints go to stderr."""
    return subprocess.run(["gh", *args], check=True, capture_output=True,
                          text=True).stdout


def _open_pr(number: int) -> dict:
    """The PR as GitHub would merge it: open, ready, onto main, from this repository."""
    pr = json.loads(_gh("pr", "view", str(number), "--json",
                        "number,state,isDraft,baseRefName,headRefOid,headRefName,"
                        "isCrossRepository,body"))
    if not isinstance(pr, dict) or pr.get("number") != number:
        raise ValueError(f"gh did not describe PR {number}")
    if pr.get("state") != "OPEN" or pr.get("isDraft") is not False:
        raise ValueError(f"the PR is {pr.get('state')}, draft {pr.get('isDraft')}: "
                         "only an open, ready PR merges")
    if pr.get("baseRefName") != MERGE_TARGET or pr.get("isCrossRepository") is not False:
        raise ValueError(f"the PR must target {MERGE_TARGET} from this repository")
    head = pr.get("headRefOid")
    if not isinstance(head, str) or not COMMIT_ID.fullmatch(head):
        raise ValueError("the PR's head is not a full commit id")
    if not isinstance(pr.get("headRefName"), str) or not pr["headRefName"]:
        raise ValueError("the PR names no head branch")
    if not isinstance(pr.get("body"), str):
        raise ValueError("the PR has no readable body")
    return pr


def _base_is_main(base: str) -> None:
    """The tier and the identity are read against the base, and GitHub merges onto
    main's tip: a stale base would judge another diff."""
    tip = _gh("api", f"repos/{{owner}}/{{repo}}/git/ref/heads/{MERGE_TARGET}",
              "--jq", ".object.sha").strip()
    if not COMMIT_ID.fullmatch(tip):
        raise ValueError(f"cannot read {MERGE_TARGET}'s tip on GitHub")
    if tip != base:
        raise ValueError(f"the base {base[:12]} is not {MERGE_TARGET}'s tip on GitHub "
                         f"({tip[:12]}); fetch origin and run its copy again")


def _has_commit(commit: str) -> bool:
    return subprocess.run(["git", "--no-replace-objects", "cat-file", "-e",
                           f"{commit}^{{commit}}"], capture_output=True).returncode == 0


def _up_to_date(base: str, head: str) -> None:
    """The head contains the base, so GitHub's squash is the head's tree and the diff
    the gate classified is the one that merges. Behind main, a three-way merge can
    move the PR's edits (a rename main made carries them to another path) or combine
    them with main's in a file no round read."""
    if subprocess.run(["git", "--no-replace-objects", "merge-base", "--is-ancestor",
                       base, head], capture_output=True).returncode != 0:
        raise ValueError(f"the branch does not contain {MERGE_TARGET}'s tip {base[:12]}; "
                         "update it locally (rebase or merge), push, and wait for CI")


def _have_head(number: int, head: str) -> None:
    """The head the gate checks is here, by its id: fetched when it is not."""
    if not _has_commit(head):
        _git("fetch", "-q", "--no-tags", "--no-write-fetch-head", "origin",
             f"refs/pull/{number}/head")
    if not _has_commit(head):
        raise ValueError(f"the PR's head {head[:12]} is not here after a fetch; it moved")


def _ci_green(head: str, branch: str) -> None:
    """The PR's own CI run on the exact head: a manual or scheduled run on the same
    commit does not scan the PR's range for PII, and neither does the run of another
    PR whose branch points at it. No run is a stop, never "nothing pending"."""
    runs = json.loads(_gh("run", "list", "--commit", head, "--event", "pull_request",
                          "--workflow", CI_WORKFLOW, "--limit", str(CI_RUN_LIMIT),
                          "--json", "status,conclusion,headSha,headBranch"))
    if not isinstance(runs, list) or not all(isinstance(run, dict) for run in runs):
        raise ValueError(f"cannot read the {CI_WORKFLOW} runs on {head[:12]}")
    if len(runs) >= CI_RUN_LIMIT:
        raise ValueError(f"{CI_RUN_LIMIT} or more {CI_WORKFLOW} runs on {head[:12]}: the "
                         "list may be cut off; check them by hand")
    if any(run.get("headSha") != head for run in runs):
        raise ValueError(f"gh listed a {CI_WORKFLOW} run that is not on {head[:12]}")
    # Another branch at the same commit is another PR's run: it neither counts nor stops.
    ours = [run for run in runs if run.get("headBranch") == branch]
    if not ours:
        raise ValueError(f"no {CI_WORKFLOW} run for the PR on {head[:12]}")
    for run in ours:
        if run.get("status") != "completed" or run.get("conclusion") != "success":
            raise ValueError(f"{CI_WORKFLOW} on {head[:12]} is {run.get('status')}, "
                             f"{run.get('conclusion') or 'no conclusion'}")


def _final_records(state: Path) -> list[dict]:
    """Finished final rounds by the reviewer the rule names, each beside its findings.
    One that is unreadable or does not qualify is skipped: it vouches for nothing."""
    model, effort = REVIEWERS["final"]
    found = []
    for path in sorted((state / "reviews").glob("*.json")):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            findings = path.with_suffix(".txt").read_text(encoding="utf-8")
        except (OSError, ValueError):
            continue
        if (isinstance(row, dict) and row.get("kind") == "codex-final"
                and (row.get("model"), row.get("effort")) == (model, effort)
                and row.get("findings") == path.with_suffix(".txt").name
                and all(isinstance(row.get(k), str) and COMMIT_ID.fullmatch(row[k])
                        for k in ("base", "head"))
                and findings.strip()):
            found.append(row)
    return found


def _differ(old: str, new: str) -> set[str]:
    """Every path whose content or mode differs between two commits, as the
    `git diff --raw` that `_tier` runs renders it: a quoted name matches its own
    quoting, and none is passed back to git as a pathspec."""
    return {path for _, path in parse_raw(_git(
        "--no-replace-objects", "diff", "--raw", "--no-renames", "--no-abbrev",
        "--no-relative", "--ignore-submodules=none", old, new))}


def _merge_base(a: str, b: str) -> str:
    return _git("--no-replace-objects", "merge-base", a, b).strip()


def _changed_since(record: dict, base: str, head: str, head_paths: list[str]) -> list[str]:
    """The PR's tier-2 paths whose change at the head is not the one the final round
    read: it starts from other content (a stacked PR's round, reviewed against its
    parent, never read the parent's change) or ends in other content. A path of the
    reviewed diff the PR later dropped counts too. A change missing from the reviewed
    diff is always one of the two. Ancestry is not required: a rebase that leaves
    these paths alone keeps the round."""
    reviewed, reviewed_base = record["head"], record["base"]
    _, reviewed_paths = _tier(reviewed_base, reviewed)
    ours = set(head_paths)
    start = _differ(_merge_base(reviewed_base, reviewed), _merge_base(base, head)) & ours
    end = _differ(reviewed, head) & (ours | set(reviewed_paths))
    return sorted(start | end)


def _covering_final(state: Path, base: str, head: str, head_paths: list[str],
                    body: str) -> str:
    """The final round that covers the head and whose commit the PR body names, so
    the round whose findings were triaged is on record. Its commit id."""
    records = _final_records(state)
    if not records:
        raise NotMergeable("final", "no finished final Codex round is recorded; run "
                           "review --final")
    named_ids = NAMED_ID.findall(body)
    named = [r for r in records if any(r["head"].startswith(n) for n in named_ids)]
    if not named:
        raise NotMergeable("triage", "the PR body names no recorded final round's commit "
                           "(12 characters at least); record the triage there")
    misses = []
    for record in sorted(named, key=lambda r: _number(r.get("started")) or 0, reverse=True):
        try:
            changed = _changed_since(record, base, head, head_paths)
        except (ValueError, subprocess.CalledProcessError):
            misses.append(f"{record['head'][:12]} cannot be read here")
            continue
        if not changed:
            return record["head"]
        misses.append(f"{record['head'][:12]} did not read this change to "
                      f"{', '.join(changed[:5])}")
    raise NotMergeable("final", "no named final round covers the head: "
                       + "; ".join(misses[:3]) + "; run review --final")


def _threads_resolved(number: int) -> dict:
    """No open review thread. Returns the PR as GraphQL reports it, for the ruleset
    condition's merge-queue answer."""
    data = json.loads(_gh("api", "graphql", "-F", "owner={owner}", "-F", "name={repo}",
                          "-F", f"number={number}", "-f", f"query={THREADS_QUERY}"))
    pr = data["data"]["repository"]["pullRequest"]
    threads = pr["reviewThreads"]
    nodes = threads["nodes"]
    if threads["pageInfo"]["hasNextPage"] is not False or not isinstance(nodes, list):
        raise ValueError("cannot read every review thread (more than one page, or "
                         "none listed); check them by hand")
    if not all(isinstance(n, dict) and n.get("isResolved") is True for n in nodes):
        raise ValueError("a review thread is open")
    return pr


def _one_identity(base: str, head: str) -> None:
    """Q29: author AND committer of every commit is the repository's user.email, the
    no-reply address of the GitHub account gh merges as, not merely some no-reply
    address. The reason names the commit, never the address."""
    account = _gh("api", "user", "--jq", '"\\(.id)+\\(.login)"').strip()
    email = _git("config", "--local", "--get", "user.email").strip()
    if email != account + NOREPLY_DOMAIN:
        raise ValueError("the repository's user.email is not the no-reply address of "
                         "the GitHub account gh uses")
    rows = _git("--no-replace-objects", "log", "--no-show-signature",
                "--format=%H%x00%ae%x00%ce", f"{base}..{head}").splitlines()
    if not rows:
        raise ValueError("no commit between the base and the head")
    for row in rows:
        commit, author, committer = row.split("\0")
        if author != email or committer != email:
            raise ValueError(f"commit {commit[:12]} is not authored and committed as the "
                             "repository's user.email")


def _main_kept_up_to_date(pr: dict) -> None:
    """`--match-head-commit` pins the head, not the base: a merge landing between the
    check and this one would have GitHub squash onto a main the gate never checked.
    Only the server closes that, so the owner's ruling (2026-12-21) makes it a
    condition: an active ruleset nobody bypasses requires CI on main with branches up
    to date."""
    rules = json.loads(_gh("api", f"repos/{{owner}}/{{repo}}/rules/branches/{MERGE_TARGET}"))
    if not isinstance(rules, list):
        raise ValueError(f"cannot read {MERGE_TARGET}'s rules")
    # A queue merges later, onto a main nobody checked, while `gh pr merge` succeeds.
    # GitHub's answer for the PR covers classic branch protection; the rules, rulesets.
    queued = any(isinstance(rule, dict) and rule.get("type") == "merge_queue"
                 for rule in rules)
    if queued or pr.get("isMergeQueueEnabled") is not False:
        raise ValueError(f"{MERGE_TARGET} merges through a queue; the gate cannot check "
                         "what the queue merges")
    ids: set[int] = {rule["ruleset_id"] for rule in rules
           if isinstance(rule, dict) and rule.get("type") == "required_status_checks"
           and isinstance(rule.get("parameters"), dict)
           and rule["parameters"].get("strict_required_status_checks_policy") is True
           and rule["parameters"].get("required_status_checks")
           and isinstance(rule.get("ruleset_id"), int)}
    for ruleset_id in sorted(ids):
        ruleset = json.loads(_gh("api", f"repos/{{owner}}/{{repo}}/rulesets/{ruleset_id}"))
        if (isinstance(ruleset, dict) and ruleset.get("enforcement") == "active"
                and ruleset.get("bypass_actors") == []):
            return
    raise ValueError(f"no active ruleset that nobody bypasses requires CI on "
                     f"{MERGE_TARGET} with branches up to date; the owner applies the one "
                     "AA159 step 2b's PR drafts")


def merge_gate(number: int, base: str, *, merge: bool) -> dict:
    """Merge PR `number` onto `base` only when every machine-checkable condition in
    docs/contributing/autonomous-pipeline.md holds, on the head it checked: GitHub
    refuses the merge if the head moved since. The first condition that fails stops."""
    with _condition("pr"):
        pr = _open_pr(number)
    head = pr["headRefOid"]
    with _condition("base"):
        _base_is_main(base)
    with _condition("head"):
        _have_head(number, head)
    with _condition("base"):
        _up_to_date(base, head)
    with _condition("ci"):
        _ci_green(head, pr["headRefName"])
    with _condition("tier"):
        tier, head_paths = _tier(base, head)
    final = None
    if tier == 2:
        with _condition("final"):
            final = _covering_final(_state_dir(), base, head, head_paths, pr["body"])
    with _condition("threads"):
        review_state = _threads_resolved(number)
    with _condition("identity"):
        _one_identity(base, head)
    with _condition("ruleset"):
        _main_kept_up_to_date(review_state)
    verdict = {"action": "ready", "pr": number, "head": head, "tier": tier, "final": final}
    if merge:
        with _condition("merge"):
            # Read again: a PR retargeted or moved during the checks is not the one
            # checked, and --match-head-commit pins the head alone.
            if _open_pr(number)["headRefOid"] != head:
                raise ValueError("the PR's head moved during the checks")
            _gh("pr", "merge", str(number), "--squash", "--match-head-commit", head)
        verdict["action"] = "merged"
    return verdict


def _exit_code(cmd: str, verdict: dict) -> int:
    """0: go ahead as `action` says. `review` exits 3 when Claude, not Codex, reviews."""
    if verdict["action"] == "claude" and cmd == "review":
        return EXIT_CLAUDE
    return {"codex": 0, "claude": 0, "wait": EXIT_WAIT,
            "defer": EXIT_WAIT}.get(verdict["action"], EXIT_STOP)


def _show(reading: Reading | None, now: float) -> dict | None:
    if reading is None:
        return None
    return {"five_hour": _effective(reading.five_hour, now),
            "week": _effective(reading.week, now),
            "observed_minutes_ago": round((now - reading.observed_at) / 60)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("budget", help="each tool's usage against the owner's caps")
    p = sub.add_parser("decide", help="who does the next step, or how long to wait")
    p.add_argument("--step", choices=STEPS, required=True)
    p.add_argument("--tier", type=int, choices=(1, 2), default=2)
    p.add_argument("--final", action="store_true")
    p = sub.add_parser("tier", help="the merge tier of a head against a base")
    p.add_argument("--base", default="origin/main")
    p.add_argument("--head", default="HEAD")
    p = sub.add_parser("review", help="run the chosen Codex review and log its cost")
    p.add_argument("--base", default="origin/main")
    p.add_argument("--head", default="HEAD")
    p.add_argument("--final", action="store_true")
    p.add_argument("--claude", action="store_true",
                   help="Claude reviews this round on purpose (a Codex-prepared PR's first)")
    p = sub.add_parser("merge", help="squash-merge a PR once every merge condition holds")
    p.add_argument("--pr", type=int, required=True)
    p.add_argument("--base", default="origin/main")
    p.add_argument("--check", action="store_true", help="check the conditions, merge nothing")
    args = parser.parse_args(argv)
    try:
        return _dispatch(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as err:
        verdict = {"action": "stop", "reason": str(err)}
        if isinstance(err, NotMergeable):
            verdict["condition"] = err.condition
        print(json.dumps(verdict))
        return EXIT_STOP


def _dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "merge":
        with _condition("base"):
            args.base = _base_commit(args.base)
    if args.cmd in ("tier", "review"):
        args.base = _base_commit(args.base)
    if args.cmd == "merge":  # git and GitHub alone, like tier
        print(json.dumps(merge_gate(args.pr, args.base, merge=not args.check)))
        return 0
    if args.cmd == "tier":  # git alone: a broken usage log must not block it
        tier, reasons = _tier(args.base, args.head)
        print(json.dumps({"tier": tier, "tier_two_paths": reasons}))
        return 0
    now = time.time()
    codex, claude = _readings(codex=not getattr(args, "claude", False))
    if args.cmd == "budget":
        print(json.dumps({"caps": {"five_hour": CAP_FIVE_HOUR, "week": CAP_WEEK},
                          "codex": _show(codex, now), "claude": _show(claude, now)}))
        return 0
    state = _state_dir()
    codex = _measured(codex, state)
    costs = load_costs(state / "costs.jsonl")
    if args.cmd == "decide":
        verdict = decide(args.step, args.tier, args.final, codex, claude, costs, now)
    else:
        base, head = _pin(args.base, args.head)
        verdict = decide("review", _tier(base, head)[0], args.final, codex, claude,
                         costs, now, claude_first=args.claude)
        if verdict["action"] == "codex":
            verdict["head"] = head
            verdict["output"] = str(_run_codex_review(base, head, verdict, state))
        elif verdict["action"] == "claude":  # no reviewer reads an ungated range
            with _snapshot(base, head) as checkout:
                _gate(base, head, checkout)
            verdict["head"] = head
    print(json.dumps(verdict))
    return _exit_code(args.cmd, verdict)


if __name__ == "__main__":
    sys.exit(main())
