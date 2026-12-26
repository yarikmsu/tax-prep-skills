"""What a person who starts from an empty folder in January, with the tax forms, meets first."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from agents.lib import return_builder, rollover
from agents.lib.tax_computations.federal.amt import compute_form_6251
from agents.lib.tax_computations.federal.ira_basis import opening_basis
from agents.lib.tax_law_fetcher import load_tax_law
from evals import ca_filing_2025
from tests.test_ca_5805_builder import priced

REPO = Path(__file__).resolve().parents[1]
SETUP = REPO / ".agents/skills/tax-setup/references"
IRS = "https://www.irs.gov/pub/irs-drop/rp-24-40.pdf"


def _fetcher(*args):
    return subprocess.run([sys.executable, "agents/lib/tax_law_fetcher.py", *map(str, args)], cwd=REPO,
                          capture_output=True, encoding="utf-8")


def _words(path):
    return " ".join(path.read_text(encoding="utf-8").split())


@pytest.fixture
def cache(tmp_path):
    assert _fetcher("create", 2025, tmp_path).returncode == 0
    return tmp_path


def _set_many(workspace, rows, year=2025):
    listed = workspace / "figures.json"
    listed.write_text(json.dumps(rows), encoding="utf-8")
    return _fetcher("set-many", listed, "--year", year, "--workspace", workspace)


def test_a_list_of_figures_is_written_with_a_source_for_each(cache):
    done = _set_many(cache, [
        {"path": "federal.filing_statuses.single.standard_deduction", "value": 15750, "source": "https://www.irs.gov/irb/2025-45_IRB"},
        {"path": "federal.capital_gains_rates.zero_pct_limit.single", "value": 48350, "source": IRS}])
    assert done.returncode == 0, done.stderr
    law = load_tax_law(2025, str(cache))
    assert law["federal"]["filing_statuses"]["single"]["standard_deduction"] == 15750
    assert law["federal"]["capital_gains_rates"]["zero_pct_limit"]["single"] == 48350
    dated = law["_provenance"]["federal.capital_gains_rates.zero_pct_limit.single"]
    assert dated["source"] == IRS and dated["applies_to"] == 2025


def test_a_figure_for_another_period_says_so(cache):
    row = {"path": "federal.historical_top_rate.2023", "value": 0.37, "source": IRS}
    assert _set_many(cache, [row | {"applies_to": 2022}]).returncode == 1
    for written in ("2023", 2023):  # `set` takes the year from the command line, as text
        done = _set_many(cache, [row | {"applies_to": written}])
        assert done.returncode == 0, done.stderr


def test_a_refused_figure_is_named_and_does_not_hide_the_others(cache):
    done = _set_many(cache, [
        {"path": "federal.filing_statuses.single.standard_deduction", "value": 15750, "source": "https://www.nerdwallet.com/x"},
        {"path": "federal.capital_gains_rates.zero_pct_limit.single", "value": 48350, "source": IRS},
        {"path": "federal.capital_gains_rates.fifteen_pct_limit.single", "value": 533400}])
    assert done.returncode == 1
    assert "federal.filing_statuses.single.standard_deduction" in done.stderr and "authoritative" in done.stderr
    assert "federal.capital_gains_rates.fifteen_pct_limit.single" in done.stderr and "1 of 3 figures written" in done.stdout
    law = load_tax_law(2025, str(cache))["federal"]
    assert law["filing_statuses"]["single"]["standard_deduction"] is None
    assert law["capital_gains_rates"]["zero_pct_limit"]["single"] == 48350


def test_figures_for_another_year_are_refused(cache):
    done = _set_many(cache, [{"path": "federal.capital_gains_rates.zero_pct_limit.single", "value": 48350, "source": IRS}], year=2024)
    assert done.returncode == 1 and "0 of 1 figures written" in done.stdout


@pytest.mark.parametrize("text", ["{}", "[]", "[1]", "not json"])
def test_a_list_that_cannot_be_read_is_one_plain_line(cache, text):
    listed = cache / "figures.json"
    listed.write_text(text, encoding="utf-8")
    done = _fetcher("set-many", listed, "--year", 2025, "--workspace", cache)
    assert done.returncode == 1 and "Traceback" not in done.stderr and "Error" in done.stderr


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_lists_the_commands(flag):
    done = _fetcher(flag)
    assert done.returncode == 0 and "set-many" in done.stdout and "freshness" in done.stdout


def test_a_filing_status_with_another_spelling_is_told_the_spelling():
    with pytest.raises(ValueError, match="Single, MFJ, MFS, HoH or QSS"):
        opening_basis({"filing_status": "single"})


@pytest.mark.parametrize("status", ["HoH", "HOH", "Single"])
def test_next_year_takes_over_the_ira_basis_of_each_spelling(status):
    prior = rollover.PriorReturn(2025, {"form_8606": {"basis_remaining": 4000}}, {"filing_status": status})
    current = rollover.CurrentState({}, {"filing_status": status, "prior_year": {}}, {})
    assert rollover._ira_changes(prior, current)[0].prior_value == 4000


def test_a_worksheet_that_the_final_check_wants_is_asked_for_at_once(tmp_path):
    for name in ("result.json", "taxpayer_profile.json", "tax_law_2025.json", "form_6251.md"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    said = {}
    for extra in ((), ("--input", "form_6251.md")):
        done = subprocess.run([sys.executable, "-m", "agents.lib.material_evidence", "--workspace", str(tmp_path), "--id", "input.amt",
                               "--label", "AMT", "--outcome", "computed", "--input", "result.json", "--input", "taxpayer_profile.json",
                               "--input", "tax_law_2025.json", *extra], cwd=REPO, capture_output=True, encoding="utf-8")
        assert done.returncode == 0, done.stderr
        said[bool(extra)] = done.stderr
    assert "reviewed worksheet" in said[False] and said[True] == ""


def test_the_california_screen_is_box_c_and_not_the_lower_total_income_figure():
    """2025 Form 540 instructions, line 61, Box C: Form 540 line 17 over $347,808, $463,745 or $231,868."""
    source = (REPO / "evals/ca_filing_2025.py").read_text(encoding="utf-8")
    row = re.search(r'"state\.amt_screening", dict\(zip\(STATUSES, \(([^)]*)\)', source)
    assert row and [int(n) for n in row[1].split(",")] == [347808, 463745, 231868, 347808, 463745]
    assert ca_filing_2025.STATUSES == ("single", "mfj", "mfs", "hoh", "qss")
    assert "Box C" in _words(SETUP / "tax-law-fetch.md")


def test_the_guides_say_what_a_first_reader_had_to_find_out():
    fetch, interview = _words(SETUP / "tax-law-fetch.md"), _words(SETUP / "interview.md")
    assert '{"min": 99951, "max": 100001, "tax": {"single": 5736' in fetch, "the shape of a California table row"
    assert "set-many" in fetch and "https://www.ftb.ca.gov/forms/{year}/{year}-540-booklet.html" in fetch
    assert "INCOMPLETE" in fetch.split("Medicare IRMAA {year}")[1].split("- Search:")[0]
    assert "`Single`, `MFJ`, `MFS`, `HoH` or `QSS`" in interview
    for key in ("current_tax_components_confirmed", "section_453a_interest", "accumulation_distribution_tax", "withholding_method"):
        assert f"`{key}`" in interview, key
    assert "CA's own AMT (Schedule P) is NOT computed" not in interview
    assert "the year of the forms" in _words(REPO / "docs/START-HERE.md")


def test_a_zero_california_penalty_does_not_read_like_one():
    profile, result, cache = priced()
    owed = return_builder.build_california(result, cache, [], profile)
    profile["ca_5805"]["prior_return"].update(tax=0, agi=0)
    none = return_builder.build_california(result, cache, [], profile)
    assert owed["line_113"] > 0 and "penalty computed" in owed["line_113_note"]
    assert none["line_113"] == 0 and "no FTB5805 penalty" in none["line_113_note"]


def test_the_federal_amt_note_sends_a_californian_to_the_state_worksheet():
    notes = " ".join(compute_form_6251(100000, "Single", 2025, 17000, exemption=88100, phaseout_start=626350,
                                       rate_28_breakpoint=239100, standard_deduction_taken=15750)["notes"])
    assert "Schedule P" in notes and "NOT computed" not in notes
