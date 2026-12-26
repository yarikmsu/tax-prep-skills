"""`tax_law_fetcher.py needed`: the figures to fetch, from the interview alone."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib.tax_computations.federal.applicable_law import figures_to_fetch, filing_issues
from agents.lib.tax_law_fetcher import create_empty_tax_law, create_state_template, set_figure
from evals import ca_filing_2025 as filing
from evals import households

REPO = Path(__file__).resolve().parents[1]
ALEX = {"taxpayer": ("Alex", "Rivers", "0001", "1985-03-02", "Engineer")}
MISSING = ": required covered-year figure is missing."


def _run_cli(*args):
    return subprocess.run([sys.executable, str(REPO / "agents/lib/tax_law_fetcher.py"), *args], capture_output=True, text=True, cwd=REPO)


def _covered(path, listed):
    return any(path == row or path.startswith(row + ".") for row in listed)


def _paths(profile, law=None):
    rows, notes = figures_to_fetch(profile, law or create_empty_tax_law(profile["tax_year"]))
    return [row["path"] for row in rows], notes


@pytest.mark.parametrize("status", ["Single", "MFJ", "MFS", "HoH", "QSS"])
@pytest.mark.parametrize("flags", [{}, {"has_self_employment": True, "has_hsa": True, "has_ira_contributions": True, "has_k1_income": True},
                                   {"has_foreign_tax_paid": True, "age_65_plus_primary": True, "has_qualified_overtime": True}])
def test_the_list_holds_what_the_last_check_asks_for(status, flags):
    """The last check reads the finished return. The list is made before it, so it may ask for more and never for less."""
    person = households.profile(status, ALEX, **flags) | {"dependents": [{"first_name": "Casey", "ctc_eligible": True}]}
    law = create_empty_tax_law(2025) | {"state": create_state_template("CA", 2025)}
    listed, _ = _paths(person, law)
    result = {
        "meta": {"tax_year": 2025, "filing_status": status},
        "form_1040": {"line_1a_wages": 90000, "line_2b_taxable_interest": 500, "line_3a_qualified_dividends": 400, "line_3b_ordinary_dividends": 600,
                      "line_7_capital_gain": 900, "line_15_taxable_income": 60000, "line_19_ctc": 2200, "schedule_3_line_11_excess_ss": 10},
        "schedule_d": {"part_ii_long_term": {"line_15_net_long_term": 900}},
        "schedule_a": {"use_itemized": True}, "schedule_ca_itemized": {"use_itemized": True},
        "california_540": {"line_19_taxable_income": 60000, "line_64": 2000}}
    if flags.get("has_self_employment"):
        result["schedule_c"] = {"line_1_gross_receipts": 9000, "line_7_gross_income": 9000, "line_28_total_expenses": 1000,
                                "line_29_tentative_profit": 8000, "line_31_net": 8000}
    asked = [issue.removesuffix(MISSING) for issue in filing_issues(result, person, law) if issue.endswith(MISSING)]
    assert len(asked) > 20
    assert [path for path in asked if not _covered(path, listed)] == []


def test_a_finished_cache_has_an_empty_list(tmp_path):
    households.complete_law(tmp_path)
    law = json.loads((tmp_path / "tax_law_2025.json").read_text())
    assert _paths(households.profile("MFJ", ALEX), law) == ([], [])
    law["state"]["exemption_phaseout"]["reduction_per_step"] = None
    assert _paths(households.profile("MFJ", ALEX), law)[0] == ["state.exemption_phaseout.reduction_per_step"]


def test_only_figures_of_this_person_are_listed():
    listed, notes = _paths(households.profile("MFJ", ALEX))
    assert not any(word in path for path in listed for word in ("hsa_limits", "irmaa", "qbi", "se_tax", "exchange_rates", "child_tax_credit"))
    assert "federal.filing_statuses.mfj.standard_deduction" in listed and "federal.filing_statuses.hoh.standard_deduction" not in listed
    assert not any(path.endswith((".amt.exemption.single", ".amt.exemption.mfs")) for path in listed)
    assert any("state template" in note for note in notes), "the cache has no state block yet"


@pytest.mark.parametrize("year, status, figure", [(2025, "MFJ", None), (2026, "MFJ", "joint_amount"), (2026, "Single", "amount")])
def test_a_person_who_gives_needs_the_limits_of_a_gift(year, status, figure):
    listed, _ = _paths(households.profile(status, ALEX, has_charitable_giving=True) | {"tax_year": year})
    assert "federal.charitable_substantiation.acknowledgment_minimum" in listed
    assert [path for path in listed if "non_itemizer" in path] == ([f"federal.charitable_non_itemizer.{figure}"] if figure else [])


def test_an_ira_needs_its_income_limits_too():
    rows, _ = figures_to_fetch(households.profile("MFJ", ALEX, has_ira_contributions=True), create_empty_tax_law(2025))
    [limits] = [row["value"] for row in rows if "ira_limits" in row["path"]]
    assert {"contribution_limit", "catch_up_50_plus", "traditional_deduction_phaseout", "roth_income_phaseout"} <= set(limits)


def test_a_half_written_table_is_listed_by_its_parts(tmp_path):
    """`set-many` refuses a block over figures that were written one by one."""
    law = create_empty_tax_law(2025)
    law["federal"]["tax_table"] = {"max_taxable_income": 100000}
    assert {"federal.tax_table.pinned_rows", "federal.tax_table.row_segments", "federal.tax_table.worksheet_min_income"} == {
        path for path in _paths(households.profile("Single", ALEX), law)[0] if path.startswith("federal.tax_table")}


def test_the_order_and_the_shape_fit_the_list_command(tmp_path):
    """The Tax Table rows are checked against the brackets of all four columns, so those come first."""
    rows, _ = figures_to_fetch(households.profile("Single", ALEX), create_empty_tax_law(2025))
    paths = [row["path"] for row in rows]
    brackets = [f"federal.filing_statuses.{status}.brackets" for status in ("single", "mfj", "mfs", "hoh")]
    assert set(brackets) <= set(paths) and max(map(paths.index, brackets)) < paths.index("federal.tax_table")
    table = rows[paths.index("federal.tax_table")]
    assert table == {"path": "federal.tax_table", "value": {"max_taxable_income": None, "worksheet_min_income": None, "row_segments": [], "pinned_rows": []},
                     "source": ""}
    filing.seed_law(tmp_path)
    set_figure(2025, "federal.tax_table", filing.TY2025_TAX_TABLE, filing.TAX_TABLE, str(tmp_path), applies_to=2025)
    todo = tmp_path / "figures.json"
    todo.write_text(json.dumps(rows))
    done = _run_cli("set-many", str(todo), "--year", "2025", "--workspace", str(tmp_path))
    assert done.returncode == 1 and f"0 of {len(rows)} figures written" in done.stdout, "an empty row is refused"


def test_a_state_without_an_income_tax_and_a_profile_with_no_status():
    texas = households.profile("Single", ALEX) | {"address": {"state": "TX"}, "residency": {}}
    assert not any(path.startswith("state.") for path in _paths(texas)[0])
    with pytest.raises(ValueError, match="same covered year"):
        figures_to_fetch(texas, create_empty_tax_law(2026))
    with pytest.raises(ValueError, match="filing_status"):
        figures_to_fetch({"tax_year": 2025}, create_empty_tax_law(2025))


def test_the_command_prints_the_list(tmp_path):
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(households.profile("Single", ALEX)))
    assert _run_cli("needed", "2025", str(tmp_path)).returncode == 2, "no cache yet"
    assert _run_cli("create", "2025", str(tmp_path)).returncode == 0
    done = _run_cli("needed", "2025", str(tmp_path))
    assert done.returncode == 0, done.stderr
    assert {"federal.tax_table", "state.tax_table"} <= {row["path"] for row in json.loads(done.stdout)}
    assert "state template" in done.stderr
    assert _run_cli("needed", "2026", str(tmp_path)).returncode == 2, "the profile is for another year"
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(households.profile("Married", ALEX)))
    done = _run_cli("needed", "2025", str(tmp_path))
    assert done.returncode == 2 and "Single/MFJ/MFS/HoH/QSS" in done.stderr and "Traceback" not in done.stderr
    (tmp_path / "taxpayer_profile.json").unlink()
    done = _run_cli("needed", "2025", str(tmp_path))
    assert done.returncode == 2 and "taxpayer_profile.json" in done.stderr


def test_the_guide_names_the_command():
    for name in ("SKILL.md", "references/tax-law-fetch.md"):
        assert "tax_law_fetcher.py needed" in (REPO / ".agents/skills/tax-setup" / name).read_text(encoding="utf-8")
