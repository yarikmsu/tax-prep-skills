"""The outside check of the evals: it covers every household with totals, and it notices a difference."""
import json
import stat

import pytest

from evals import outside, returns


def test_every_household_with_totals_is_priced():
    """The W-2c and the planted text end in the joint return, so its totals cover them. A first-day case has another's totals."""
    named = [name for name, case in returns.CASES.items() if case.plan or case.lines]
    covered = [(case.lines, case.plan) for case in (returns.CASES[name] for name in (*outside.RETURNS, *outside.PLANS))]
    assert [name for name in named if (returns.CASES[name].lines, returns.CASES[name].plan) not in covered] == []
    ours = outside.expected()
    assert set(ours) == set(outside.RETURNS) | set(outside.PLANS)
    assert ours["joint_employees"] == {"agi": 142500, "taxable": 111000, "federal": 13933, "california": 4949.14}
    assert ours["converter"] == {"federal at the start": 3514, "federal change": 2286, "california change": 1138.82}


def test_a_household_has_its_couple_and_its_children():
    people, unit = outside.RETURNS["homeowners"]
    shape = outside.situation(people, unit, 2025)
    assert shape["marital_units"] == {"m": {"members": ["p0", "p1"]}, "m_p2": {"members": ["p2"]}, "m_p3": {"members": ["p3"]}}
    assert shape["tax_units"]["t"]["members"] == ["p0", "p1", "p2", "p3"]
    assert shape["tax_units"]["t"]["state_and_local_sales_or_income_tax"] == {2025: 18860}
    assert shape["households"]["h"]["state_code"] == {2025: "CA"} and shape["people"]["p1"]["employment_income"] == {2025: 120000}


class _Simulation:
    """Every figure is the pay of the household, in thousands; the 0.9% is 1."""
    def __init__(self, situation):
        self.pay = sum(sum(person.get("employment_income", {}).values()) for person in situation["people"].values()) / 1000

    def calculate(self, name, year):
        return type("Column", (), {"sum": lambda _: 1 if name == "additional_medicare_tax" else self.pay})()


def test_the_totals_are_put_together_the_same_way():
    found = outside.priced(_Simulation)
    assert found["joint_employees"] == {"agi": 138, "taxable": 138, "federal": 138 * 2 + 1, "california": 138}
    assert found["converter"]["federal at the start"] == pytest.approx(47.45 * 2 + 1)
    assert found["converter"]["federal change"] == found["converter"]["california change"] == 0


def _python(tmp_path, body):
    script = tmp_path / "python"
    script.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    script.chmod(stat.S_IRWXU)
    return str(script)


@pytest.mark.parametrize("change, code", [(0, 0), (.019, 0), (.021, 1), (float("nan"), 1)], ids=str)
def test_a_difference_is_named(tmp_path, monkeypatch, capsys, change, code):
    totals = outside.expected()
    totals["planner"]["federal change"] += change
    (tmp_path / "answer.json").write_text("a warning\n" + json.dumps({"version": outside.VERSION, "totals": totals}), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["outside", "--python", _python(tmp_path, f"cat '{tmp_path}/answer.json'\n")])
    assert outside._main() == code
    said = capsys.readouterr().out
    assert ("planner, federal change" in said) is bool(code) and ("19 households agree" in said) is not bool(code)


def test_a_calculator_that_does_not_run_is_not_an_agreement(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["outside", "--python", _python(tmp_path, "echo no such module >&2; exit 1\n")])
    assert outside._main() == 2
    told = capsys.readouterr()
    assert "no such module" in told.err and "agree" not in told.out
