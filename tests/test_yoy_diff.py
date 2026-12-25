#!/usr/bin/env python3
"""Tests for agents/lib/yoy_diff.py — YoY What-Changed diff for /tax-review."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from agents.lib.yoy_diff import (
    compute_headlines,
    compute_line_movers,
    compute_section_changes,
    compute_yoy_diff,
    render_markdown,
)

# --- Inline fixtures -------------------------------------------------------

TAX_LAW = {
    "federal": {
        "filing_statuses": {
            "mfj": {"brackets": [
                {"rate": 0.10, "min": 0, "max": 23850},
                {"rate": 0.12, "min": 23851, "max": 96950},
                {"rate": 0.22, "min": 96951, "max": 206700},
                {"rate": 0.24, "min": 206701, "max": 394600},
                {"rate": 0.32, "min": 394601, "max": 501050},
                {"rate": 0.35, "min": 501051, "max": 751600},
                {"rate": 0.37, "min": 751601, "max": None},
            ]},
        }
    }
}

def _prior():
    return {
        "meta": {"tax_year": 2025, "filing_status": "MFJ"},
        "form_1040": {
            "line_11_agi": 180000, "line_15_taxable_income": 152500,
            "line_24_total_tax": 30000, "line_33_total_payments": 31200,
            "line_35a_refund": 1200, "line_37_amount_owed": 0,
            "line_1z_total_wages": 160000, "line_7_capital_gain": 4000,
        },
        "form_8889_hsa": {"line_13_hsa_deduction": 3850},
    }

def _current():
    return {
        "meta": {"tax_year": 2026, "filing_status": "MFJ"},
        "form_1040": {
            "line_11_agi": 215200, "line_15_taxable_income": 186100,
            "line_24_total_tax": 43000, "line_33_total_payments": 42420,
            "line_35a_refund": 0, "line_37_amount_owed": 580,
            "line_1z_total_wages": 190000, "line_7_capital_gain": 14000,
        },
        "schedule_c": {"line_31_net": 12000},
    }


def test_headlines_compute_all_metrics():
    h = compute_headlines(_prior(), _current(), TAX_LAW)
    by_label = {m.label: m for m in h}
    assert by_label["AGI"].current == 215200
    assert by_label["AGI"].prior == 180000
    assert by_label["AGI"].delta == 35200
    assert round(by_label["AGI"].delta_pct, 1) == 19.6
    assert by_label["Marginal bracket"].current == 22.0
    assert by_label["Marginal bracket"].unit == "pts"
    assert by_label["Refund / (Owed)"].prior == 1200
    assert by_label["Refund / (Owed)"].current == -580
    assert by_label["Refund / (Owed)"].delta == -1780


def test_headlines_zero_prior_agi_gives_none_pct():
    p = _prior()
    p["form_1040"]["line_11_agi"] = 0
    h = compute_headlines(p, _current(), TAX_LAW)
    agi = next(m for m in h if m.label == "AGI")
    assert agi.delta_pct is None


def test_headlines_empty_tax_law_marginal_bracket_none():
    h = compute_headlines(_prior(), _current(), {})
    mb = next(m for m in h if m.label == "Marginal bracket")
    assert mb.current is None
    assert mb.prior is None


def test_line_movers_threshold_filters():
    movers = compute_line_movers(_prior(), _current(), threshold=1000)
    labels = {m.label for m in movers}
    assert "Wages (1040 line 1z)" in labels      # +30000
    assert "Capital gain (1040 line 7)" in labels  # +10000
    assert "HSA deduction (Form 8889)" in labels   # -3850 (3850 -> 0)
    assert "Schedule C net" in labels              # 0 -> 12000


def test_line_movers_names_schedule_1a_driver():
    """Codex round-3 P3: a taxpayer newly claiming Schedule 1-A (line 13b)
    should see it named as a YoY driver, not just an unexplained taxable-income
    move."""
    prior, current = _prior(), _current()
    current["form_1040"]["line_13b_schedule_1a_deductions"] = 18000
    movers = compute_line_movers(prior, current, threshold=1000)
    # The report covers two years, and the 2026 form moved these lines.
    assert "Schedule 1-A deductions" in {m.label for m in movers}


def test_line_movers_sorted_by_abs_delta_desc():
    movers = compute_line_movers(_prior(), _current(), threshold=1000)
    deltas = [abs(m.delta) for m in movers]
    assert deltas == sorted(deltas, reverse=True)
    assert movers[0].label == "Wages (1040 line 1z)"  # 30000 largest


def test_line_movers_custom_threshold_excludes_small():
    movers = compute_line_movers(_prior(), _current(), threshold=11000)
    labels = {m.label for m in movers}
    assert "Wages (1040 line 1z)" in labels       # 30000 >= 11000
    assert "Capital gain (1040 line 7)" not in labels  # 10000 < 11000


def test_line_movers_missing_section_treated_as_zero():
    movers = compute_line_movers(_prior(), _current(), threshold=1000)
    sc = next(m for m in movers if m.label == "Schedule C net")
    assert sc.prior == 0
    assert sc.current == 12000
    assert sc.delta == 12000


def test_line_movers_includes_state_only_when_both_years_have_ca():
    # Neither fixture has california_540 by default -> no state movers.
    base_prior = _prior()
    base_current = _current()
    movers = compute_line_movers(base_prior, base_current, threshold=1000)
    assert not any(m.label.startswith("State ") for m in movers)

    # Both years carry CA with a large state-tax swing -> state mover appears.
    p = _prior(); p["california_540"] = {"ca_total_tax": 5000}
    c = _current(); c["california_540"] = {"ca_total_tax": 9000}
    movers = compute_line_movers(p, c, threshold=1000)
    assert any(m.label == "State total tax" and m.delta == 4000 for m in movers)

    # Only current year has CA -> state fields excluded (no phantom delta).
    p2 = _prior()  # no california_540
    c2 = _current(); c2["california_540"] = {"ca_total_tax": 9000}
    movers = compute_line_movers(p2, c2, threshold=1000)
    assert not any(m.label.startswith("State ") for m in movers)


def test_line_movers_includes_delta_exactly_at_threshold():
    p = _prior()
    c = _current()
    # Force capital gain delta to exactly 1000: prior 4000 -> current 5000.
    p["form_1040"]["line_7_capital_gain"] = 4000
    c["form_1040"]["line_7_capital_gain"] = 5000
    movers = compute_line_movers(p, c, threshold=1000)
    assert any(m.label == "Capital gain (1040 line 7)" and m.delta == 1000 for m in movers)


def test_section_appeared():
    changes = compute_section_changes(_prior(), _current())
    appeared = [c for c in changes if c.kind == "appeared"]
    assert any(c.section == "schedule_c" for c in appeared)


def test_section_disappeared():
    changes = compute_section_changes(_prior(), _current())
    disappeared = [c for c in changes if c.kind == "disappeared"]
    assert any(c.section == "form_8889_hsa" for c in disappeared)


def test_section_no_change_when_identical():
    same = _prior()
    changes = compute_section_changes(same, dict(same))
    assert changes == []


def test_section_all_zero_values_treated_as_absent():
    p = _prior()
    c = _current()
    # schedule_d present in current but all-zero -> NOT counted as appeared.
    c["schedule_d"] = {"line_16_combined": 0, "part_i": {"net": 0.0}}
    changes = compute_section_changes(p, c)
    assert not any(ch.section == "schedule_d" for ch in changes)


def test_section_scaffold_only_block_treated_as_absent():
    # A retained template block carrying only scaffold defaults (a string field,
    # _-prefixed keys, zero numbers) must NOT count as an appeared section.
    p = _prior()  # no schedule_c
    c = _current()
    c["schedule_c"] = {"_include_if": "has_self_employment flag is true",
                       "accounting_method": "Cash", "_note_line_31": "note",
                       "line_31_net": 0}
    changes = compute_section_changes(p, c)
    assert not any(ch.section == "schedule_c" for ch in changes)


def test_state_movers_suppressed_when_one_year_scaffold_only():
    # Prior keeps a zeroed/scaffold california_540; current has real CA tax.
    # No artificial state delta should be reported (key presence alone is not enough).
    p = _prior(); p["california_540"] = {"_include_if": "state is CA", "ca_total_tax": 0}
    c = _current(); c["california_540"] = {"ca_total_tax": 9000}
    movers = compute_line_movers(p, c, threshold=1000)
    assert not any(m.label.startswith("State ") for m in movers)


def test_section_boolean_scaffold_flag_not_counted_present():
    # fbar_fincen_114 template defaults include filed_separately=true. A block with
    # only boolean/scaffold flags and empty accounts must NOT count as present...
    p = _prior()  # no fbar_fincen_114
    c = _current()
    c["fbar_fincen_114"] = {"_include_if": "...", "required": False,
                            "filed_separately": True, "note": "x", "accounts": []}
    changes = compute_section_changes(p, c)
    assert not any(ch.section == "fbar_fincen_114" for ch in changes)
    # ...but real accounts make FBAR appear, so genuine transitions aren't missed.
    c["fbar_fincen_114"]["accounts"] = [{"institution": "Foreign Bank", "account_last4": "1234"}]
    changes = compute_section_changes(p, c)
    assert any(ch.section == "fbar_fincen_114" and ch.kind == "appeared" for ch in changes)


def test_cli_rejects_non_finite_threshold(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    for bad in ("nan", "inf"):
        res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                        "--current", str(tmp_path), "--year", "2026", "--threshold", bad])
        assert res.returncode == 1, bad
        assert "ERROR" in res.stderr


def test_compute_yoy_diff_wires_together():
    report = compute_yoy_diff(_prior(), _current(), TAX_LAW)  # default threshold 1000
    assert report.prior_year == 2025
    assert report.current_year == 2026
    assert len(report.headlines) == 7
    assert any(m.label == "Wages (1040 line 1z)" for m in report.line_movers)
    assert any(c.section == "schedule_c" for c in report.sections_changed)


def test_render_markdown_contains_expected_sections():
    report = compute_yoy_diff(_prior(), _current(), TAX_LAW)
    md = render_markdown(report)
    assert "## YoY What-Changed — TY2025 → TY2026" in md
    assert "### Headlines" in md
    assert "| AGI " in md
    assert "### Line movers" in md
    assert "Wages (1040 line 1z)" in md
    assert "### Sections that appeared" in md


def test_render_markdown_zero_movers_note():
    same = _prior()
    report = compute_yoy_diff(same, dict(same), TAX_LAW, threshold=1000)
    md = render_markdown(report)
    assert "No line items moved" in md


def test_render_markdown_agi_row_exact_format():
    report = compute_yoy_diff(_prior(), _current(), TAX_LAW)
    md = render_markdown(report)
    # AGI: prior 180000 -> current 215200, delta +35200, +19.6%
    assert "| AGI | $180,000 | $215,200 | +$35,200 | +19.6% |" in md


# --- CLI tests ----------------------------------------------------------------

def _write_workspace(tmp_path, year, result, with_tax_law=True):
    """Create a minimal workspace dir with result.json (+ tax_law) and an archive."""
    (tmp_path / "result.json").write_text(json.dumps(result))
    if with_tax_law:
        (tmp_path / f"tax_law_{year}.json").write_text(json.dumps(TAX_LAW))
    return tmp_path


def _write_archive(tmp_path, prior_year, prior_result):
    arch = tmp_path / "archive" / str(prior_year)
    arch.mkdir(parents=True)
    (arch / "result.json").write_text(json.dumps(prior_result))
    (arch / "taxpayer_profile.json").write_text(json.dumps(
        {"filing_status": prior_result["meta"]["filing_status"]}))
    return arch


def _run_cli(args):
    script = Path(__file__).parent.parent / "agents" / "lib" / "yoy_diff.py"
    return subprocess.run([sys.executable, str(script), *args],
                          capture_output=True, text=True)


def test_cli_json_output_parseable(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026", "--json"])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["prior_year"] == 2025
    assert any(m["label"] == "AGI" for m in payload["headlines"])


def test_cli_markdown_output(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026"])
    assert res.returncode == 0, res.stderr
    assert "## YoY What-Changed — TY2025 → TY2026" in res.stdout


def test_cli_missing_archive_exits_nonzero(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026"])
    assert res.returncode == 1
    assert "ERROR" in res.stderr


def test_cli_year_mismatch_exits_nonzero(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    bad = _prior(); bad["meta"]["tax_year"] = 2024
    _write_archive(tmp_path, 2025, bad)
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026"])
    assert res.returncode == 1
    assert "ERROR" in res.stderr


def test_cli_threshold_override_changes_movers(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    # Default threshold 1000 includes capital gain (delta 10000); a 20000
    # threshold should exclude it while still including wages (delta 30000).
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026",
                    "--threshold", "20000", "--json"])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    labels = {m["label"] for m in payload["line_movers"]}
    assert "Wages (1040 line 1z)" in labels
    assert "Capital gain (1040 line 7)" not in labels


def test_cli_missing_current_result_exits_nonzero(tmp_path):
    # Archive exists, but no result.json in the current workspace.
    _write_archive(tmp_path, 2025, _prior())
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026"])
    assert res.returncode == 1
    assert "ERROR" in res.stderr


def test_headlines_prior_bracket_uses_prior_year_tax_law():
    # Prior year used a different schedule than the current year. The prior
    # marginal bracket must come from prior_tax_law, not the current tax_law.
    prior_law = {"federal": {"filing_statuses": {"mfj": {"brackets": [
        {"rate": 0.10, "min": 0, "max": 100000},
        {"rate": 0.50, "min": 100001, "max": None},
    ]}}}}
    h = compute_headlines(_prior(), _current(), TAX_LAW, prior_tax_law=prior_law)
    mb = next(m for m in h if m.label == "Marginal bracket")
    assert mb.prior == 50.0    # 152,500 taxable → prior_law top bracket
    assert mb.current == 22.0  # 186,100 → current TAX_LAW (96,951–206,700)
    # Without prior_tax_law the prior bracket falls back to the current schedule.
    mb_fb = next(m for m in compute_headlines(_prior(), _current(), TAX_LAW)
                 if m.label == "Marginal bracket")
    assert mb_fb.prior == 22.0


def test_cli_current_year_mismatch_exits_nonzero(tmp_path):
    # Current result.json carries the wrong tax year for the requested --year.
    cur = _current(); cur["meta"]["tax_year"] = 2025  # should be 2026
    _write_workspace(tmp_path, 2026, cur)
    _write_archive(tmp_path, 2025, _prior())
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"),
                    "--current", str(tmp_path), "--year", "2026"])
    assert res.returncode == 1
    assert "ERROR" in res.stderr


class TestFloridaOptionalSection:
    def test_florida_state_in_optional_sections(self):
        from agents.lib.yoy_diff import OPTIONAL_SECTIONS, STATE_MOVER_FIELDS
        assert "florida_state" in OPTIONAL_SECTIONS
        assert "california_540" in OPTIONAL_SECTIONS  # regression pin
        # FL contributes NO movers — there is no Florida income tax to move.
        # The list is keyed per SECTION now (the NY module's restructure), so
        # the absence is a missing KEY rather than an absent path.
        assert "florida_state" not in STATE_MOVER_FIELDS

    def test_florida_state_informational_section_reads_present(self):
        # A typical non-itemizing FL filer: the statement string is the only
        # real content — state_return_required is False (a bool) and the
        # sales-tax-deduction block is all zeros. The generic _is_nonempty
        # scan would otherwise never see this as "present".
        from agents.lib.yoy_diff import _section_present
        doc = {"florida_state": {
            "no_income_tax_statement": "Florida imposes no personal income tax.",
            "state_return_required": False,
            "sales_tax_deduction": {"table_amount": 0, "local_addition": 0,
                                    "big_ticket_tax": 0, "total_line_5a_candidate": 0},
            "use_tax_note": None,
            "note": None,
        }}
        assert _section_present(doc, "florida_state") is True

    def test_florida_state_empty_scaffold_not_present(self):
        # A retained-but-unpopulated template block (statement never filled
        # in) must NOT count as present.
        from agents.lib.yoy_diff import _section_present
        doc = {"florida_state": {
            "_include_if": "state is FL",
            "no_income_tax_statement": None,
            "state_return_required": False,
            "sales_tax_deduction": {"table_amount": 0, "local_addition": 0,
                                    "big_ticket_tax": 0, "total_line_5a_candidate": 0},
            "use_tax_note": None,
            "note": None,
        }}
        assert _section_present(doc, "florida_state") is False

    def test_untouched_result_template_florida_section_not_present(self):
        # Codex round-11 P2: result_template.json used to ship the real
        # affirmative sentence as no_income_tax_statement's DEFAULT value,
        # so an un-pruned scaffold in a non-FL taxpayer's result.json (or a
        # current-year result predating a /tax-compute run) would already
        # read as "FL section present". Load the ACTUAL template — not a
        # hand-built doc — to pin that its shipped default reads as absent.
        from agents.lib.yoy_diff import _section_present
        template = json.load(open(
            Path(__file__).resolve().parent.parent / "agents" / "templates"
            / "result_template.json"))
        assert _section_present(template, "florida_state") is False

    def test_florida_state_appear_disappear_via_informational_key(self):
        # End-to-end through compute_section_changes: a NY -> FL move year
        # must register florida_state as "appeared".
        p = _prior()  # no florida_state
        c = _current()
        c["florida_state"] = {
            "no_income_tax_statement": "Florida imposes no personal income tax.",
            "state_return_required": False,
        }
        changes = compute_section_changes(p, c)
        assert any(ch.section == "florida_state" and ch.kind == "appeared"
                  for ch in changes)

    def test_california_section_presence_unchanged_by_informational_map(self):
        # CA is NOT in INFORMATIONAL_SECTIONS — its presence logic must stay
        # on the generic numeric/list scan (regression pin).
        from agents.lib.yoy_diff import _section_present
        doc = {"california_540": {"ca_total_tax": 0, "_include_if": "state is CA"}}
        assert _section_present(doc, "california_540") is False
        doc2 = {"california_540": {"ca_total_tax": 9000}}
        assert _section_present(doc2, "california_540") is True


class TestStateMoversAreKeyedPerSection:
    """The list was flat and CA-only, gated on `california_540` being present
    in both years. That is correct for one modeled state and silently wrong for
    two: appending New York's paths would have gated NEW YORK's movers on
    CALIFORNIA's sections."""

    def _ca(self, taxable, tax, refund):
        return {"california_540": {"ca_taxable_income": taxable,
                                   "ca_total_tax": tax, "ca_refund": refund}}

    def _ny(self, taxable, tax, city, refund):
        return {"new_york_it201": {
            "line_37_taxable_income": taxable,
            "line_46_total_state_tax": tax,
            "line_58_total_city_and_yonkers": city,
            "line_78_refund": refund}}

    def test_new_york_movers_do_not_depend_on_a_california_section(self):
        from agents.lib.yoy_diff import _state_fields_present
        rows = _state_fields_present(self._ny(100, 5, 2, 1),
                                     self._ny(200, 9, 4, 2))
        paths = [p for _, p in rows]
        assert paths == ["new_york_it201.line_37_taxable_income",
                         "new_york_it201.line_46_total_state_tax",
                         "new_york_it201.line_58_total_city_and_yonkers",
                         "new_york_it201.line_78_refund"]
        assert not [p for p in paths if "california" in p]

    def test_california_movers_do_not_depend_on_a_new_york_section(self):
        from agents.lib.yoy_diff import _state_fields_present
        rows = _state_fields_present(self._ca(100, 5, 1), self._ca(200, 9, 2))
        assert [p for _, p in rows] == ["california_540.ca_taxable_income",
                                        "california_540.ca_total_tax",
                                        "california_540.ca_refund"]

    def test_a_section_present_in_only_one_year_contributes_nothing(self):
        """A mover is a MOVEMENT. One year's figures against an absent section
        is the whole figure read as a delta, which is not what happened."""
        from agents.lib.yoy_diff import _state_fields_present
        assert _state_fields_present({}, self._ny(200, 9, 4, 2)) == []
        assert _state_fields_present(self._ny(100, 5, 2, 1), {}) == []

    def test_a_mover_between_two_modeled_states_reports_neither(self):
        """CA one year, NY the next: a delta between two different states' tax
        is not a movement in anything, and printing one would invent a
        $9-to-$5 "State total tax" fall out of a move."""
        from agents.lib.yoy_diff import _state_fields_present
        assert _state_fields_present(self._ca(100, 5, 1),
                                     self._ny(200, 9, 4, 2)) == []

    def test_the_city_row_has_no_california_counterpart_and_that_is_the_point(self):
        """A New York City resident's year-over-year move is invisible in the
        state figures, and it is often the larger one."""
        from agents.lib.yoy_diff import STATE_MOVER_FIELDS
        ny = dict((label, path) for label, path in
                  STATE_MOVER_FIELDS["new_york_it201"])
        assert ny["City / Yonkers / MCTMT"] == (
            "new_york_it201.line_58_total_city_and_yonkers")
        assert len(STATE_MOVER_FIELDS["california_540"]) == 3

    def test_the_state_total_is_line_46_not_line_39(self):
        """Line 39 is the tax BEFORE the credits and before line 45's other
        New York State taxes. Reporting it as the state total under-states
        every return that has either."""
        from agents.lib.yoy_diff import STATE_MOVER_FIELDS
        paths = [p for _, p in STATE_MOVER_FIELDS["new_york_it201"]]
        assert "new_york_it201.line_46_total_state_tax" in paths
        assert not [p for p in paths if "line_39" in p]

    def test_every_registered_path_is_a_real_template_field(self):
        """A path that resolves to nothing reads as a $0 figure in both years
        and therefore never moves — a row that can only ever be silent."""
        import json
        from pathlib import Path
        from agents.lib.yoy_diff import STATE_MOVER_FIELDS
        repo = Path(__file__).resolve().parents[1]
        template = json.loads(
            (repo / "agents/templates/result_template.json").read_text())
        for section, fields in STATE_MOVER_FIELDS.items():
            assert section in template, section
            for _, path in fields:
                head, _, field = path.partition(".")
                assert head == section, path
                assert field in template[section], path


# --- AA46: earlier-year columns and the saved report --------------------------

def _older(year, agi, wages):
    doc = _prior()
    doc["meta"]["tax_year"] = year
    doc["form_1040"].update(line_11_agi=agi, line_1z_total_wages=wages)
    return doc


def test_earlier_years_add_columns_without_changing_any_delta_or_mover():
    plain = compute_yoy_diff(_prior(), _current(), TAX_LAW)
    earlier = [(2023, _older(2023, 150000, 130000), TAX_LAW),
               (2024, _older(2024, 165000, 145000), None)]
    report = compute_yoy_diff(_prior(), _current(), TAX_LAW, earlier=earlier)
    assert report.trend_years == (2023, 2024)
    by_label = {m.label: m for m in report.headlines}
    assert by_label["AGI"].history == (150000, 165000)
    # TY2024 carries no tax law, so it shows no bracket rather than one
    # priced on another year's schedule; TY2023's 152,500 is 22% on TAX_LAW.
    assert by_label["Marginal bracket"].history == (22.0, None)
    assert [(m.label, m.prior, m.current, m.delta, m.delta_pct) for m in report.headlines] == [
        (m.label, m.prior, m.current, m.delta, m.delta_pct) for m in plain.headlines]
    assert [m.label for m in report.line_movers] == [m.label for m in plain.line_movers]
    wages = next(m for m in report.line_movers if m.json_path == "form_1040.line_1z_total_wages")
    assert wages.history == (130000, 145000)


def test_an_earlier_year_without_the_state_section_shows_no_state_figure():
    p, c = _prior(), _current()
    p["california_540"] = {"ca_total_tax": 5000}
    c["california_540"] = {"ca_total_tax": 9000}
    older = _older(2024, 165000, 145000)  # filed in another state that year
    report = compute_yoy_diff(p, c, TAX_LAW, earlier=[(2024, older, TAX_LAW)])
    state = next(m for m in report.line_movers if m.label == "State total tax")
    assert state.history == (None,)


@pytest.mark.parametrize("years", [(2024, 2023), (2024, 2024), (2025,)])
def test_earlier_years_must_be_distinct_ordered_and_before_the_prior_year(years):
    with pytest.raises(ValueError, match="oldest first"):
        compute_yoy_diff(_prior(), _current(), TAX_LAW,
                         earlier=[(y, _older(y, 1, 1), None) for y in years])


def test_render_puts_earlier_columns_before_the_compared_years():
    report = compute_yoy_diff(_prior(), _current(), TAX_LAW,
                              earlier=[(2024, _older(2024, 165000, 145000), None)])
    md = render_markdown(report)
    assert "every Δ is TY2025 → TY2026" in md
    assert "| Metric | TY2024 | TY2025 | TY2026 | Δ | Δ % |" in md
    assert "| AGI | $165,000 | $180,000 | $215,200 | +$35,200 | +19.6% |" in md
    assert "| Marginal bracket | — | 22% | 22% | +0 pts | — |" in md


def test_cli_trend_years_reads_each_earlier_archive(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    older = _write_archive(tmp_path, 2024, _older(2024, 165000, 145000))
    _write_archive(tmp_path, 2023, _older(2023, 150000, 130000))
    # TY2024's own schedule puts its 152,500 of taxable income at 12%, where
    # the prior or current year's TAX_LAW would say 22%. TY2023 has no law.
    law_2024 = {"federal": {"filing_statuses": {"mfj": {"brackets": [
        {"rate": 0.10, "min": 0, "max": 100000}, {"rate": 0.12, "min": 100001, "max": None}]}}}}
    (older / "tax_law_2024.json").write_text(json.dumps(law_2024))
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"), "--current", str(tmp_path),
                    "--year", "2026", "--trend-years", "2", "--json"])
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["trend_years"] == [2023, 2024]
    by_label = {m["label"]: m for m in payload["headlines"]}
    assert by_label["AGI"]["history"] == [150000, 165000]
    assert by_label["Marginal bracket"]["history"] == [None, 12.0]


@pytest.mark.skipif(os.name != "posix", reason="symlink creation needs privileges on Windows")
def test_cli_trend_years_refuses_an_archive_linked_outside_the_workspace(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    outside = tmp_path.parent / f"{tmp_path.name}-outside-2024"
    outside.mkdir()
    (outside / "result.json").write_text(json.dumps(_older(2024, 999999, 1)))
    (outside / "taxpayer_profile.json").write_text(json.dumps({"filing_status": "MFJ"}))
    (tmp_path / "archive" / "2024").symlink_to(outside, target_is_directory=True)
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"), "--current", str(tmp_path),
                    "--year", "2026", "--trend-years", "1"])
    assert res.returncode == 1 and "999,999" not in res.stdout


@pytest.mark.parametrize("damage", ["law_is_a_list", "meta_is_null"])
def test_cli_malformed_trend_archive_refuses_cleanly(tmp_path, damage):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    older = _write_archive(tmp_path, 2024, _older(2024, 165000, 145000))
    if damage == "law_is_a_list":
        (older / "tax_law_2024.json").write_text(json.dumps([{"federal": {}}]))
    else:
        doc = _older(2024, 165000, 145000)
        (older / "result.json").write_text(json.dumps({**doc, "meta": None}))
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"), "--current", str(tmp_path),
                    "--year", "2026", "--trend-years", "1"])
    assert res.returncode == 1 and res.stderr.startswith("ERROR") and "Traceback" not in res.stderr


@pytest.mark.parametrize("args,fragment", [
    (["--trend-years", "2"], "archive"), (["--trend-years", "4"], "invalid choice")])
def test_cli_trend_years_refuses_a_missing_archive_or_more_than_three(tmp_path, args, fragment):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    _write_archive(tmp_path, 2024, _older(2024, 165000, 145000))  # no 2023
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"), "--current", str(tmp_path),
                    "--year", "2026", *args])
    assert res.returncode != 0 and fragment in res.stderr


def test_cli_save_writes_the_printed_report_owner_only(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    base = ["--prior", str(tmp_path / "archive" / "2025"), "--current", str(tmp_path), "--year", "2026"]
    res = _run_cli(base)
    assert res.returncode == 0 and not (tmp_path / "reviews").exists()
    res = _run_cli([*base, "--save"])
    assert res.returncode == 0, res.stderr
    saved = tmp_path / "reviews" / "yoy_diff_2025_to_2026.md"
    assert saved.read_text(encoding="utf-8") + "\n" == res.stdout
    assert "yoy_diff_2025_to_2026.md" in res.stderr
    if os.name == "posix":
        assert saved.stat().st_mode & 0o777 == 0o600
        assert (tmp_path / "reviews").stat().st_mode & 0o777 == 0o700
        # An existing reviews/ left listable is tightened, not trusted.
        (tmp_path / "reviews").chmod(0o755)
        assert _run_cli([*base, "--save"]).returncode == 0
        assert (tmp_path / "reviews").stat().st_mode & 0o777 == 0o700
    # Never beside the per-document summaries a parse aggregates.
    assert not (tmp_path / "summaries").exists()


@pytest.mark.skipif(os.name != "posix", reason="symlink creation needs privileges on Windows")
def test_cli_save_refuses_a_linked_reviews_directory(tmp_path):
    _write_workspace(tmp_path, 2026, _current())
    _write_archive(tmp_path, 2025, _prior())
    elsewhere = tmp_path.parent / f"{tmp_path.name}-outside"
    elsewhere.mkdir()
    (tmp_path / "reviews").symlink_to(elsewhere, target_is_directory=True)
    res = _run_cli(["--prior", str(tmp_path / "archive" / "2025"), "--current", str(tmp_path),
                    "--year", "2026", "--save"])
    assert res.returncode == 1 and "symlink or junction" in res.stderr
    assert list(elsewhere.iterdir()) == []
