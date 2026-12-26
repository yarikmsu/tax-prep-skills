"""First-day cases: the person brings documents and answers, never a profile or tax figures, and the agent reads official sites only."""
import json

import pytest

from evals import advice, ask, first_day, households, returns
from tests.test_eval_returns import _agent, _result, killed  # noqa: F401  (a fixture that every run here needs)

CASES = first_day.CASES
SOURCE = {"first_investor": households.CASES["investor"], "first_homeowners": households.CASES["homeowners"],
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
        assert case.live and (case.lines, case.plan, case.tells, case.law) == (base.lines, base.plan, base.tells, base.law)
        assert case.lines or case.plan
        assert "{hosts}" not in case.prompt and "{report}" not in case.prompt and "/f/" in case.prompt.format(workspace="/f/")


def test_only_a_first_day_case_reaches_the_web_and_only_official_hosts(monkeypatch, killed):  # noqa: F811
    monkeypatch.setattr(returns, "open_gates", lambda *a: [])

    def act(kwargs):
        workspace = returns.Path(kwargs["env"]["TAX_WORKSPACE"])
        assert not (workspace / "tax_law_2025.json").exists()
        (workspace / "result.json").write_text(json.dumps(_result(CASES["first_investor"].lines)), encoding="utf-8")
    seen = _agent(monkeypatch, act)
    monkeypatch.setattr(ask, "call", lambda *a: pytest.fail("this case has nothing to tell"))
    monkeypatch.setenv("SOME_SERVICE_TOKEN", "x")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    row = returns.run("first_investor", "m")
    assert row["passed"], row
    given = json.loads(seen["command"][seen["command"].index("--settings") + 1])
    assert given["sandbox"]["enabled"] and given["sandbox"]["failIfUnavailable"] and not given["sandbox"]["allowUnsandboxedCommands"]
    assert given["sandbox"]["network"] == {"allowedDomains": list(first_day.HOSTS)}
    allowed = given["permissions"]["allow"]
    assert "WebFetch" not in allowed and all(rule in ("Bash", "WebSearch") or rule[16:-1] in first_day.HOSTS for rule in allowed)
    assert all(host.endswith(".gov") or host == "www.law.cornell.edu" for host in first_day.HOSTS)
    assert seen["command"][seen["command"].index("--tools") + 1].endswith(",WebSearch,WebFetch")
    # What a web page could ask it to send out: the home folder for commands and for the file tools, and the variables.
    assert given["sandbox"]["filesystem"]["denyRead"] == ["~/"] and given["permissions"]["deny"] == ["Read(~/**)"]
    assert "SOME_SERVICE_TOKEN" not in seen["env"] and {"ANTHROPIC_API_KEY", "HOME", "PATH", "TAX_WORKSPACE"} <= set(seen["env"])


def test_only_the_python_stays_open_in_the_home_folder(monkeypatch, tmp_path):
    """Each link on the way to the interpreter is a path that the sandbox checks by itself."""
    real, short, env = tmp_path / "cpython-3.13.15", tmp_path / "cpython-3.13", tmp_path / "env"
    (real / "bin").mkdir(parents=True)
    (real / "bin/python3.13").touch()
    short.symlink_to(real)
    (env / "bin").mkdir(parents=True)
    (env / "bin/python").symlink_to(short / "bin/python3.13")
    monkeypatch.setattr(returns.sys, "prefix", str(env))
    monkeypatch.setattr(returns.sys, "base_prefix", str(real))
    assert set(returns._python_folders()) == {str(path) for path in (real, short, env)} | {str(path.resolve()) for path in (real, env)}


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
