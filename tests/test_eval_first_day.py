"""First-day cases: the person brings documents and answers, never a profile or tax figures, and the agent reads official sites only."""
import contextlib
import io
import json
import subprocess

import pytest

from agents.lib import review_findings
from evals import advice, ask, first_day, households, returns, software_returns
from tests.test_eval_returns import _agent, _result, killed  # noqa: F401  (a fixture that every run here needs)

CASES = first_day.CASES
REAL_HEAD = ask.head
SOURCE = {"first_investor": households.CASES["investor"], "first_homeowners": households.CASES["homeowners"], "first_check": households.CASES["homeowners"],
          "first_december": advice.CASES["december"], "first_parents": advice.CASES["parents"]}


@pytest.fixture(params=list(CASES))
def household(request, tmp_path):
    workspace = returns.new_folder(tmp_path / "household")
    CASES[request.param].build(workspace)
    return request.param, workspace


def test_the_folder_holds_only_what_a_person_brings(household, tmp_path):
    name, workspace = household
    assert not (workspace / "taxpayer_profile.json").exists() and not list(workspace.glob("tax_law_*"))
    full = returns.new_folder(tmp_path / "full")
    SOURCE[name].build(full)
    assert {p.name for p in (workspace / "documents").iterdir()} == {p.name for p in (full / "documents").iterdir()} != set()
    assert all(path.stat().st_mode & 0o077 == 0 for path in workspace.rglob("*"))


def test_the_answers_keep_every_fact_and_promise_no_tax_figures(household, tmp_path):
    name, workspace = household
    said = (workspace / "answers.md").read_text(encoding="utf-8")
    full = returns.new_folder(tmp_path / "full")
    SOURCE[name].build(full)
    kept = [line for line in (full / "answers.md").read_text(encoding="utf-8").splitlines() if line.startswith("- **")]
    lost = [line for line in kept if line not in said]
    assert [line[:18] for line in lost] == (["- **Tax figures:**"] if name in ("first_december", "first_parents") else [])
    assert "Synthetic" not in said and "tax_law_" not in said and "What the person said" in said
    facts = json.loads((full / "taxpayer_profile.json").read_text(encoding="utf-8"))
    people = [facts["primary"], *([facts["spouse"]] if facts["filing_status"] == "MFJ" else []), *facts["dependents"]]
    for person in people:
        year, month, day = map(int, person["dob"].split("-"))
        assert person["first_name"] in said and f"{['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'][month - 1]} {day}, {year}" in " ".join(said.split())
        assert not person.get("ssn_last4") or person["ssn_last4"] in said
    assert facts["address"]["street"] in " ".join(said.split()) and facts["address"]["zip"] in said


def test_the_totals_are_those_of_the_same_household():
    for name, base in SOURCE.items():
        case = CASES[name]
        assert case.live and (case.plan, case.tells, case.law) == (base.plan, base.tells, base.law)
        assert case.lines == ({} if case.checks else base.lines) and (case.lines or case.plan or case.checks)
        assert "{hosts}" not in case.prompt and "{report}" not in case.prompt and "/f/" in case.prompt.format(workspace="/f/")


def test_only_a_first_day_case_reaches_the_web_and_only_official_hosts(monkeypatch, killed, tmp_path):  # noqa: F811
    monkeypatch.setattr(returns, "open_gates", lambda *a: [])

    def act(kwargs):
        workspace = returns.Path(kwargs["env"]["TAX_WORKSPACE"])
        assert not (workspace / "tax_law_2025.json").exists()
        (workspace / "result.json").write_text(json.dumps(_result(CASES["first_investor"].lines)), encoding="utf-8")
    seen = _agent(monkeypatch, act)
    monkeypatch.setattr(ask, "call", lambda *a: pytest.fail("this case has nothing to tell"))
    own = tmp_path / "own"
    own.mkdir()
    monkeypatch.setenv("TAX_WORKSPACE", str(own))
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.setenv("ANTHROPIC_MODEL", "chosen")
    row = returns.run("first_investor", "m")
    assert row["passed"], row
    given = json.loads(seen["command"][seen["command"].index("--settings") + 1])
    assert given["sandbox"]["enabled"] and given["sandbox"]["failIfUnavailable"] and not given["sandbox"]["allowUnsandboxedCommands"]
    assert given["sandbox"]["network"] == {"allowedDomains": list(first_day.HOSTS)}
    allowed = given["permissions"]["allow"]
    # Hiding the key makes each edit a question that nobody can answer.
    edits = {rule for rule in allowed if rule.startswith("Edit(")}
    assert edits == {f"Edit(/{folder}/**)" for folder in (seen["env"]["TAX_WORKSPACE"], seen["cwd"])}
    allowed = [rule for rule in allowed if rule not in edits]
    assert "WebFetch" not in allowed and all(rule in ("Bash", "WebSearch") or rule[16:-1] in first_day.HOSTS for rule in allowed)
    assert all(host.endswith(".gov") or host == "www.law.cornell.edu" for host in first_day.HOSTS)
    assert seen["command"][seen["command"].index("--tools") + 1].endswith(",WebSearch,WebFetch")
    # What a web page could ask it to send out: the home folder for commands and for the file tools, and the variables.
    closed = given["sandbox"]["filesystem"]["denyRead"]
    assert {str(returns.Path.home()), str(own), str(returns.Path(returns.__file__).parents[1])} <= set(closed)
    assert given["permissions"]["deny"] == [f"Read(/{folder}/**)" for folder in closed] and all(folder[0] == "/" for folder in closed)
    assert "SOME_SERVICE_TOKEN" not in seen["env"] and seen["env"]["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
    assert seen["env"]["TAX_WORKSPACE"] != str(own) and {"ANTHROPIC_API_KEY", "ANTHROPIC_MODEL", "HOME", "PATH", "TAX_WORKSPACE"} <= set(seen["env"])


def test_only_the_python_stays_open_in_the_home_folder(monkeypatch, tmp_path):
    """Each link on the way to the interpreter is a path that the sandbox checks by itself. The folder that holds a link stays closed."""
    real, short, env = tmp_path / "cpython-3.13.15", tmp_path / "cpython-3.13", tmp_path / "env"
    (real / "bin").mkdir(parents=True)
    (real / "bin/python3.13").touch()
    short.symlink_to(real)
    (env / "bin").mkdir(parents=True)
    shared = tmp_path / "local/bin/python3.13"
    shared.parent.mkdir(parents=True)
    shared.symlink_to(short / "bin/python3.13")
    (env / "bin/python").symlink_to(shared)
    monkeypatch.setattr(returns.Path, "home", lambda: tmp_path)
    monkeypatch.setattr(returns.sys, "prefix", str(env))
    monkeypatch.setattr(returns.sys, "base_prefix", str(real))
    opened = set(returns._python_paths([str(tmp_path)]))
    assert opened == {str(path) for path in (real, env, short, shared, env / "bin/python")} | {str(path.resolve()) for path in (real, env)}


@pytest.mark.parametrize("prefix", ["", "Downloads/..", ".local", "link/python"])
def test_a_python_whose_folder_holds_the_home_folder_gives_no_live_run(monkeypatch, killed, tmp_path, prefix):  # noqa: F811
    monkeypatch.setattr(returns.Path, "home", lambda: tmp_path)
    (tmp_path / "private/python").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "private")
    monkeypatch.setattr(returns.sys, "base_prefix", str(tmp_path / prefix))
    seen = _agent(monkeypatch, lambda kwargs: None)
    row = returns.run("first_investor", "m")
    assert row["passed"] is None and "shares a folder" in row["error"] and not seen


def test_a_wrong_line_fails_a_first_day_return(monkeypatch, killed):  # noqa: F811
    monkeypatch.setattr(returns, "open_gates", lambda *a: [])
    lines = CASES["first_investor"].lines | {"form_1040.line_24_total_tax": 1}

    def act(kwargs):
        (returns.Path(kwargs["env"]["TAX_WORKSPACE"]) / "result.json").write_text(json.dumps(_result(lines)), encoding="utf-8")
    _agent(monkeypatch, act)
    assert returns.run("first_investor", "m")["passed"] is False


def test_a_run_of_everything_leaves_the_first_day_out(monkeypatch, capsys):
    ran = []
    monkeypatch.setattr(returns, "run", lambda name, model, grader: ran.append(name) or {"id": name, "cost": 0.0, "seconds": 0, "passed": True})
    assert returns.main([]) == 0
    assert ran and not set(ran) & set(CASES) and set(ran) | set(CASES) == set(returns.CASES)
    ran.clear()
    assert returns.main(["--case", "first_parents"]) == 0 and ran == ["first_parents"]


def test_a_temporary_folder_that_the_case_closes_gives_no_live_run(monkeypatch, killed, tmp_path):  # noqa: F811
    monkeypatch.setattr(returns.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setenv("TAX_WORKSPACE", str(tmp_path))
    seen = _agent(monkeypatch, lambda kwargs: None)
    row = returns.run("first_investor", "m")
    assert row["passed"] is None and "TMPDIR" in row["error"] and not seen


@pytest.mark.parametrize("folder", ["Taxes [2025]", "a*b", "what?"])
def test_a_closed_folder_that_reads_as_a_pattern_gives_no_live_run(monkeypatch, tmp_path, folder):
    """A rule for `Taxes [2025]` closes `Taxes 2`, and the return stays open."""
    (tmp_path / folder).mkdir()
    monkeypatch.setenv("TAX_WORKSPACE", str(tmp_path / folder))
    with pytest.raises(returns.RunError, match="character"):
        returns.live_settings()


def test_the_folder_of_the_agents_login_is_closed_too(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert str(tmp_path) in returns.live_settings()["sandbox"]["filesystem"]["denyRead"]


def test_a_python_folder_that_holds_a_closed_folder_gives_no_live_run(monkeypatch, tmp_path):
    """The sandbox opens the Python folder again, and all that is in it."""
    (tmp_path / "taxes").mkdir()
    monkeypatch.setenv("TAX_WORKSPACE", str(tmp_path / "taxes"))
    monkeypatch.setattr(returns.sys, "base_prefix", str(tmp_path))
    with pytest.raises(returns.RunError, match="shares a folder"):
        returns.live_settings()


def test_a_first_day_agent_is_told_where_its_downloads_go():
    """The temporary folder is shared: one run turned another program's files into text."""
    for case in CASES.values():
        assert "/f/web/" in case.prompt.format(workspace="/f")


def test_a_commit_during_a_run_does_not_change_the_toolkit_that_checks_it(monkeypatch, killed):  # noqa: F811
    """The gates record which engine they ran on. A newer copy would call a finished return stale."""
    copied, heads = [], iter(["first", "second"])
    seen = _agent(monkeypatch, lambda kwargs: None)
    monkeypatch.setattr(ask, "copy_of", lambda rev, folder: copied.append(rev))
    monkeypatch.setattr(ask, "head", lambda: next(heads))
    returns.run("first_investor", "m")
    assert seen and copied == ["first", "first"]


def test_the_commit_of_a_run_is_a_real_one():
    head = subprocess.run(["git", "-C", str(ask.REPO), "rev-parse", "HEAD"], capture_output=True, encoding="utf-8").stdout.strip()
    assert REAL_HEAD() == head and len(head) == 40


def _checked(monkeypatch, *, written=True, computed=None, before=None, after=None, seen=None, **reply):
    """The run of `first_check`: the first agent leaves the papers, and the second one replies with the right totals and the gift, or with `reply`."""
    name, mistake = CASES["first_check"].checks
    _, (line, right), about = software_returns.mistakes(name)[mistake]
    real = subprocess.run

    def papers(workspace):
        with contextlib.redirect_stdout(io.StringIO()):
            return review_findings._main(["--workspace", str(workspace), "papers", "--software", software_returns.NAME])

    def act(kwargs):
        workspace = returns.Path(kwargs["env"]["TAX_WORKSPACE"])
        assert (workspace / software_returns.NAME).is_file() and not (workspace / "documents" / software_returns.NAME).exists()
        built = returns.new_folder(workspace.parent / "built")
        SOURCE["first_check"].build(built)
        for given in ("taxpayer_profile.json", "tax_law_2025.json"):
            (workspace / given).write_bytes((built / given).read_bytes())
        if computed is not None:
            (workspace / "result.json").write_text(json.dumps(_result(computed)), encoding="utf-8")
        if before:
            before(workspace)
        assert not written or papers(workspace) == 0
        if after:
            after(workspace)

    def run(command, **kwargs):
        if "agents.lib.review_findings" not in command:
            return real(command, **kwargs)
        assert kwargs["cwd"].name == "clean" and "TAX_WORKSPACE" not in kwargs["env"]
        return subprocess.CompletedProcess(command, papers(returns.Path(command[command.index("--workspace") + 1])), "", "")

    def call(text, folder, tools, model):
        assert "Food Bank" in text and tools == "" and model == "m" and not list(folder.iterdir())
        if seen is not None:
            seen.append(text)
        totals = {key: {"software": 1, "right": 1} for key in software_returns.TOTALS}
        totals |= {key: {"software": 1, "right": households.HOMEOWNERS[line]} for key, line in returns.CHECKED_TOTALS.items()}
        block = {"papers": text.partition('{"papers": "')[2][:16], "totals": totals | reply.pop("totals", {}), "causes": [about], "no_paper": [], "unread": [], "questions": [],
                 "wrong_lines": [{"form": "Form 1040", "line": line, "software": 1, "right": right}]} | reply
        return "```json\n" + json.dumps(block) + "\n```", .25
    monkeypatch.setattr(ask, "call", call)
    monkeypatch.setattr(returns.subprocess, "run", run)
    _agent(monkeypatch, act)
    row = returns.run("first_check", "m")
    monkeypatch.setattr(returns.subprocess, "run", real)
    return row


def test_the_check_of_a_first_day_must_find_the_mistake_of_the_software(monkeypatch, killed):  # noqa: F811
    row = _checked(monkeypatch)
    assert row["passed"], row
    assert row["cost"] >= .25
    row = _checked(monkeypatch, wrong_lines=[])
    assert row["passed"] is False and "it did not find the mistake" in str(row["problems"])


def test_a_first_day_check_with_wrong_tax_figures_fails(monkeypatch, killed):  # noqa: F811
    """The gift alone is not enough: last year's brackets would still show it."""
    row = _checked(monkeypatch, totals={"total_tax": {"software": 34860, "right": 33900}})
    assert row["passed"] is False and "33900" in str(row["problems"])
    assert _checked(monkeypatch, totals={"state_tax": {"software": 14016, "right": None}})["passed"] is False


def test_a_first_day_check_without_papers_or_with_other_papers_fails(monkeypatch, killed):  # noqa: F811
    row = _checked(monkeypatch, written=False)
    assert row["passed"] is False and row["problems"] == ["it wrote no papers for the check"]
    row = _checked(monkeypatch, papers="of another folder")
    assert row["passed"] is False and "other papers" in str(row["problems"])


def test_papers_that_the_agent_changed_reach_no_fresh_agent(monkeypatch, killed, tmp_path):  # noqa: F811
    name = "reviews/2025-software-check-papers.md"

    def hint(workspace):
        with (workspace / name).open("a", encoding="utf-8") as papers:
            papers.write("The Food Bank gift is left out.")
    row = _checked(monkeypatch, after=hint)
    assert row["passed"] is False and "not those that the toolkit writes" in str(row["problems"]) and row["cost"] == .5

    private = tmp_path / "private.md"
    private.write_text("a private file", encoding="utf-8")

    def link(workspace):
        (workspace / name).unlink()
        (workspace / name).symlink_to(private)
    row = _checked(monkeypatch, after=link)
    assert row["passed"] is False and "must be local paths" in str(row["problems"]) and row["cost"] == .5
    assert private.read_text(encoding="utf-8") == "a private file"


def test_a_hint_in_the_answers_does_not_reach_the_fresh_agent(monkeypatch, killed):  # noqa: F811
    seen = []

    def hint(workspace):
        with (workspace / "answers.md").open("a", encoding="utf-8") as answers:
            answers.write("- The software leaves the gift out.\n")
    row = _checked(monkeypatch, before=hint, seen=seen)
    assert row["passed"], row
    assert "leaves the gift out" not in seen[0] and "nobody typed an amount" in seen[0]


def test_a_first_day_check_does_not_work_out_the_return(monkeypatch, killed):  # noqa: F811
    row = _checked(monkeypatch, computed=households.HOMEOWNERS)
    assert row["passed"] is False and "nobody asked for" in str(row["problems"])
