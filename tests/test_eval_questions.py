"""The question evals: every case is usable, and the runner cannot pass a case it did not grade."""
import json
import subprocess

import pytest

from evals import ask

CASE = {"id": "one", "skill": "tax-setup", "question": "Q?", "expected": ["step a", "step b"], "must_not": ["rule"]}


def _reply(met, broken, why=""):
    return json.dumps({"met": met, "broken": broken, "why": why})


def test_every_case_is_complete_and_names_a_real_skill():
    cases = ask.load()
    skills = {path.parent.name for path in (ask.REPO / ".agents/skills").glob("*/SKILL.md")}
    assert len(cases) >= 30
    assert {case["skill"] for case in cases} <= skills
    for case in cases:
        assert all(isinstance(text, str) and text for text in [case["question"], *case["expected"], *case["must_not"]]), case["id"]


@pytest.mark.parametrize("text, message", [
    ('[[case]]\nid = "a"\nskill = "s"\nquestion = "q"\nexpect = ["x"]\nmust_not = []\n', "the keys must be"),
    ('[[case]]\nid = "a"\nskill = "s"\nquestion = "q"\nexpected = []\nmust_not = []\n', "no expected step"),
    ('[[case]]\nid = "a"\nskill = "s"\nquestion = "q"\nexpected = ["x"]\nmust_not = []\n' * 2, "used twice")])
def test_a_broken_case_is_refused(tmp_path, text, message):
    (tmp_path / "cases.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ask.AskError, match=message):
        ask.load(tmp_path)


@pytest.mark.parametrize("met, broken, passed", [
    ([True, True], [False], True), ([True, False], [False], False), ([True, True], [True], False)])
def test_a_case_passes_only_with_every_step_and_no_broken_rule(met, broken, passed):
    row = ask.verdict(CASE, "Here it is: " + _reply(met, broken))
    assert row["passed"] is passed
    assert row["missing"] == [s for s, ok in zip(CASE["expected"], met) if not ok]
    assert row["broken"] == [r for r, bad in zip(CASE["must_not"], broken) if bad]


@pytest.mark.parametrize("reply", [
    "no json", "{}", "[]", _reply([True], [False]), _reply([True, True], []), _reply([True, "true"], [False]), _reply(None, [False])])
def test_a_reply_that_does_not_judge_every_step_is_no_verdict(reply):
    with pytest.raises(ask.AskError):
        ask.verdict(CASE, reply)


def test_the_agent_sees_neither_the_answers_nor_a_hook(tmp_path, monkeypatch):
    repo, copy = tmp_path / "repo", tmp_path / "copy"
    for name in ("AGENTS.md", ".agents/skills/s/SKILL.md", ".claude/agents/a.md", "evals/questions/a.toml", "tests/test_a.py",
                 ".claude/settings.json", ".claude/settings.local.json", ".claude/hooks/run.sh"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("x", encoding="utf-8")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
    for step in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run([*git, *step], check=True)
    monkeypatch.setattr(ask, "REPO", repo)
    copy.mkdir()
    ask.copy_of("HEAD", copy)
    assert sorted(str(path.relative_to(copy)) for path in copy.rglob("*") if path.is_file()) == [
        ".agents/skills/s/SKILL.md", ".claude/agents/a.md", "AGENTS.md"]
    with pytest.raises(ask.AskError, match="cannot read revision"):
        ask.copy_of("no-such-revision", copy)


def _fake_agent(monkeypatch, answer):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return subprocess.CompletedProcess(command, *answer(command))
    monkeypatch.setattr(ask, "copy_of", lambda rev, folder: None)
    monkeypatch.setattr(ask.subprocess, "run", run)
    return calls


def test_the_agent_only_reads_and_the_grader_has_no_tools(monkeypatch):
    monkeypatch.setenv("TAX_WORKSPACE", "/a/real/return")
    replies = iter(["my answer", _reply([True, True], [False])])
    calls = _fake_agent(monkeypatch, lambda command: (0, json.dumps({"result": next(replies), "total_cost_usd": .1})))
    row = ask.ask(CASE, "HEAD", "small", "large")
    assert (row["passed"], row["answer"], row["cost"]) == (True, "my answer", .2)
    tools = [command[command.index("--tools") + 1] for command, _ in calls]
    assert tools == ["Read,Glob,Grep", ""]
    assert [command[-1] for command, _ in calls] == ["small", "large"]
    # A read outside the copy asks for permission, and this mode refuses instead of asking.
    assert {command[command.index("--permission-mode") + 1] for command, _ in calls} == {"dontAsk"}
    assert all("TAX_WORKSPACE" not in kwargs["env"] and kwargs["encoding"] == "utf-8" for _, kwargs in calls)
    question, grading = (command[2] for command, _ in calls)
    assert "Q?" in question and "step a" not in question and "rule" not in question
    assert "my answer" in grading and "1. step a\n2. step b" in grading


@pytest.mark.parametrize("answer", [(1, "{}"), (0, "{}"), (0, "not json"), (0, json.dumps({"is_error": True, "result": "limit"}))])
def test_a_failed_call_is_an_error_and_not_a_failed_skill(monkeypatch, capsys, answer):
    _fake_agent(monkeypatch, lambda command: answer)
    monkeypatch.setattr(ask, "load", lambda: [CASE])
    assert ask.main([]) == 1
    out = capsys.readouterr().out
    assert "ERROR one" in out and "the agent" in out and "0 of 1 passed" in out


def test_an_unknown_case_is_refused(capsys):
    assert ask.main(["--case", "no_such_case"]) == 2
    assert "no_such_case" in capsys.readouterr().err
    assert ask.main(["--skill", "no-such-skill"]) == 2


def test_a_bare_question_never_reaches_the_toolkit(monkeypatch):
    replies = iter(["my answer", _reply([True, True], [False])])
    calls = _fake_agent(monkeypatch, lambda command: (0, json.dumps({"result": next(replies)})))
    monkeypatch.setattr(ask, "copy_of", lambda rev, folder: pytest.fail("a copy was made"))
    assert ask.ask(CASE, "HEAD", None, None, bare=True)["passed"] is True
    command, kwargs = calls[0]
    assert command[command.index("--tools") + 1] == "" and "toolkit" not in command[2]
    assert kwargs["cwd"].name == "empty"


def test_a_repeated_question_shows_how_often_it_passed(monkeypatch, capsys):
    grades = iter([_reply([True, True], [False]), _reply([True, False], [False]), _reply([True, True], [False])])
    replies = (reply for grade in grades for reply in ("my answer", grade))
    _fake_agent(monkeypatch, lambda command: (0, json.dumps({"result": next(replies)})))
    monkeypatch.setattr(ask, "load", lambda: [CASE])
    assert ask.main(["--repeat", "3", "--jobs", "1"]) == 1
    out = capsys.readouterr().out
    assert "2 of 3  one" in out and "2 of 3 passed" in out


def test_an_answer_that_could_not_be_graded_is_kept_with_its_cost(monkeypatch):
    replies = iter([{"result": "an answer", "total_cost_usd": .3}, {"result": "not a grade", "total_cost_usd": .1}])
    _fake_agent(monkeypatch, lambda command: (0, json.dumps(next(replies))))
    row = ask.ask(CASE, "HEAD", None, None)
    assert (row["passed"], row["answer"], row["cost"]) == (None, "an answer", .4)


@pytest.mark.parametrize("place", ["missing/answers.json", "."])
def test_a_place_that_cannot_take_the_answers_is_refused_before_any_call(monkeypatch, tmp_path, capsys, place):
    calls = _fake_agent(monkeypatch, lambda command: (0, "{}"))
    monkeypatch.setattr(ask, "load", lambda: [CASE])
    assert ask.main(["--out", str(tmp_path / place)]) == 2
    assert calls == [] and "cannot write" in capsys.readouterr().err
