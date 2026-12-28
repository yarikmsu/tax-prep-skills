"""After the short interview for a mere check, no planner takes a question that nobody asked for a no."""
import importlib
import json

import pytest

YEAR = 2026
_PLANNERS = {
    "projection": ["--year", str(YEAR), "--inputs", "projection_inputs.json"],
    "scenario": ["--result", "result.json", "--year", str(YEAR), "wages=1000"],
    "loss_harvest": ["--result", "result.json", "--holdings", "holdings.json", "--year", str(YEAR)],
    "roth_ladder": ["--result", "result.json", "--year", str(YEAR), "--max", "10000"],
    "roth_plan": ["--name", "x"],
    "retirement_dashboard": ["--year", str(YEAR), "--profile", "taxpayer_profile.json", "--inputs", "projection_inputs.json",
                             "--tax-law", f"tax_law_{YEAR}.json", "--start", "result.json", "--magi", "90000"],
    "withholding": ["--result", "result.json", "--inputs", "projection_inputs.json", "--year", str(YEAR)],
    "ptet": [],
    "education_plan": ["--year", str(YEAR)],
}


@pytest.mark.parametrize("planner", _PLANNERS)
def test_a_planner_stops_after_the_short_interview(tmp_path, monkeypatch, capsys, planner):
    monkeypatch.setenv("TAX_WORKSPACE", str(tmp_path))
    (tmp_path / "scenarios").mkdir()
    for name in ("holdings", f"tax_law_{YEAR}", "scenarios/roth_plan_x.input"):
        (tmp_path / f"{name}.json").write_text(json.dumps({"tax_year": YEAR}), encoding="utf-8")
    (tmp_path / "projection_inputs.json").write_text(json.dumps({"tax_year": YEAR, "as_of_date": "01-31"}), encoding="utf-8")
    (tmp_path / "result.json").write_text(json.dumps(
        {"meta": {"tax_year": YEAR, "filing_status": "Single"}, "form_1040": {"line_24_total_tax": 0}}), encoding="utf-8")
    main = importlib.import_module(f"agents.lib.{planner}")._main

    def answer(flags):
        (tmp_path / "taxpayer_profile.json").write_text(json.dumps({"tax_year": YEAR, "flags": flags}), encoding="utf-8")
        try:
            code = main(list(_PLANNERS[planner]))
        except Exception as stopped:  # the workspace of this test is nearly empty: only the words matter
            return None, repr(stopped)
        return code, "".join(capsys.readouterr())
    code, text = answer({"short_interview": True})
    assert code in (1, 2) and "only the short interview" in text.lower() and "short_interview` to `false`" in text
    assert "only the short interview" not in answer({"short_interview": False})[1].lower()
    assert "only the short interview" not in answer({})[1].lower()
