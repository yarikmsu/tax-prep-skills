"""Tests for scenario modeling — tax_computations.compute_scenario + agents/lib/scenario.py."""
import dataclasses
import datetime
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib import scenario as sc
from agents.lib.secure_fs import write_secure
from agents.lib.tax_computations import compute_scenario
from tests.test_return_builder import _booked, _tied_schedule_c

FIX = Path(__file__).resolve().parent / "fixtures" / "scenario"
REPO = Path(__file__).resolve().parent.parent

# MFJ brackets matching the fixture tax_law: 10% to 20k, 20% to 200k, 30% above.
MFJ_BRACKETS = [
    {"rate": 0.10, "min": 0, "max": 20000},
    {"rate": 0.20, "min": 20000, "max": 200000},
    {"rate": 0.30, "min": 200000, "max": None},
]
# The deduction a return took, as the planning tools read it from line 12.
_RETURN = {"form_1040": {"line_12_standard_deduction": 30000}}
RATE_KW = dict(brackets=MFJ_BRACKETS, deduction=30000,
               cg_zero_limit=90000, cg_fifteen_limit=550000)


def _load_fixture_workspace(tmp_path) -> Path:
    for f in ("result.json", "taxpayer_profile.json", "tax_law_2026.json"):
        shutil.copy(FIX / f, tmp_path / f)
    return tmp_path


# --------------------------------------------------------------------------
# compute_scenario (the keystone)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["Married Filing Jointly",
                                    "Married Filing Separately",
                                    "Head of Household", None, ""])
def test_rate_kwargs_refuses_a_non_canonical_status_for_all_three_skills(status):
    """`_rate_kwargs` is the chokepoint /tax-scenario, /tax-roth-convert and
    /tax-harvest all pass their status through, so pinning it here pins the
    three skills at once.

    All three read `filing_status` off result.json meta (falling back to the
    profile) and hand it straight here with no check of their own. Before the
    guard moved INTO `_full_status_key`/`_binary_status_key`, a spelled-out
    status resolved to the single column and the skills priced a conversion or
    a harvest on single brackets and the single standard deduction — the
    understating direction — while /tax-project and /tax-withholding, whose
    call sites had been given the check individually, refused the same file.

    It must refuse BEFORE reading tax_law, or a workspace missing the status
    reports a missing-brackets problem instead of the missing status.
    """
    with pytest.raises(sc.ProjectionError):
        sc._rate_kwargs({}, {}, status, _RETURN)


def test_compute_scenario_zero_delta_is_baseline():
    base = {"wages": 150000}
    out = compute_scenario(base, {}, **RATE_KW)
    out2 = compute_scenario(base, {"wages": 0}, **RATE_KW)
    assert out["total_federal_tax"] == out2["total_federal_tax"]


def test_compute_scenario_wages_delta_moves_ordinary():
    base = {"wages": 150000}
    out0 = compute_scenario(base, {}, **RATE_KW)
    out1 = compute_scenario(base, {"wages": 10000}, **RATE_KW)
    # +$10K wages at the 20% ordinary bracket → +$2,000 tax.
    assert round(out1["total_federal_tax"] - out0["total_federal_tax"], 2) == 2000.0
    assert out1["agi"] - out0["agi"] == 10000.0


def test_compute_scenario_schedule_1a_lowers_taxable_income():
    """Codex round-2 P2: a below-AGI Schedule 1-A deduction (line 13b) is a
    constant that the keystone subtracts before QBI — it lowers taxable income
    (so marginal deltas price from the correct position) but leaves AGI
    untouched."""
    base = {"wages": 150000}
    with_1a = {"wages": 150000, "schedule_1a_deduction": 20000}
    out = compute_scenario(base, {}, **RATE_KW)
    out_1a = compute_scenario(with_1a, {}, **RATE_KW)
    assert out_1a["agi"] == out["agi"]
    assert out_1a["taxable_income"] == out["taxable_income"] - 20000
    assert out_1a["total_federal_tax"] < out["total_federal_tax"]
    # A negative, bool, NaN, or Infinity value is rejected (Codex round-18 P2:
    # json.loads accepts NaN/Infinity, and they slip past a bare `< 0` check).
    import pytest
    for bad in ({"wages": 1, "schedule_1a_deduction": -5},
                {"wages": 1, "schedule_1a_deduction": True},
                {"wages": 1, "schedule_1a_deduction": float("nan")},
                {"wages": 1, "schedule_1a_deduction": float("inf")}):
        with pytest.raises(ValueError):
            compute_scenario(bad, {}, **RATE_KW)


def test_compute_scenario_capital_gains_uses_preferential_rate():
    base = {"wages": 150000}
    out0 = compute_scenario(base, {}, **RATE_KW)
    out1 = compute_scenario(base, {"capital_gains": 20000}, **RATE_KW)
    # LTCG taxed at 15% preferential, not the 20% ordinary bracket.
    assert round(out1["total_federal_tax"] - out0["total_federal_tax"], 2) == 3000.0
    assert out1["used_qdcg"] is True


def test_compute_scenario_refuses_preferential_income_without_cg_limits():
    """X2 (09-05 review, E5): with either limit None the keystone used to fall
    through to `compute_bracket_tax`, pricing a $20K LTCG at the 20% ordinary
    bracket instead of 0/15% — an OVER-statement of the number the user acts
    on, the direction AGENTS.md §4 makes a hard error. It refuses now, naming
    the fix. Only `loss_harvest` guarded this; scenario, roth_ladder, ptet and
    projection's own worksheet branch all fell through."""
    base = {"wages": 150000}
    kw = dict(brackets=MFJ_BRACKETS, deduction=30000)
    with pytest.raises(ValueError, match="tax-setup"):
        compute_scenario(base, {"capital_gains": 20000}, **kw)
    with pytest.raises(ValueError, match="tax-setup"):
        compute_scenario(base, {"qualified_dividends": 1, "ordinary_dividends": 1}, **kw)
    # One limit present is not enough: the worksheet needs both breakpoints.
    with pytest.raises(ValueError, match="tax-setup"):
        compute_scenario(base, {"capital_gains": 1},
                         **dict(kw, cg_zero_limit=90000))


def test_compute_scenario_ordinary_only_still_runs_without_cg_limits():
    """The ordinary-income-only case stays usable: nothing preferential means
    nothing the worksheet would price, so a cache without the limits is not
    a defect for a wages-only what-if. A net capital LOSS is ordinary too
    (it is capped and deducted, never worksheet-priced)."""
    kw = dict(brackets=MFJ_BRACKETS, deduction=30000)
    out = compute_scenario({"wages": 150000}, {"ira_distribution": 20000}, **kw)
    assert out["used_qdcg"] is False and out["total_federal_tax"] > 0
    out = compute_scenario({"wages": 150000}, {"capital_gains": -20000}, **kw)
    assert out["gross_income"] == 147000.0


def test_rate_kwargs_reads_the_cg_limits_through_the_shared_accessor():
    """X1 lands on the same accessor (status-specific keys), so every read
    site has to BE the accessor, not a look-alike `.get` chain beside it.
    Proven behaviourally: only the accessor refuses a NaN breakpoint."""
    from agents.lib.projection import ProjectionError
    b = [{"rate": 0.10, "min": 0, "max": None}]
    tax_law = {"federal": {
        "filing_statuses": {"mfj": {"standard_deduction": 30000, "brackets": b}},
        "capital_gains_rates": {"zero_pct_limit": {"mfj": 11.0},
                                "fifteen_pct_limit": {"mfj": 22.0}}}}
    kw = sc._rate_kwargs({}, tax_law, "MFJ", _RETURN)
    assert (kw["cg_zero_limit"], kw["cg_fifteen_limit"]) == (11.0, 22.0)
    tax_law["federal"]["capital_gains_rates"]["zero_pct_limit"]["mfj"] = float("nan")
    with pytest.raises(ProjectionError, match="positive finite"):
        sc._rate_kwargs({}, tax_law, "MFJ", _RETURN)


def test_compute_scenario_se_delta_adds_se_tax():
    base = {"wages": 150000}
    out = compute_scenario(base, {"self_employment_net": 20000}, **RATE_KW)
    assert out["se_tax"] > 0


def test_compute_scenario_qbi_capped_by_taxable_income():
    # SE-only income: uncapped QBI would be 20% x 40000 = 8000, but taxable
    # income before QBI is only ~7174 (after the standard deduction), so the
    # Form 8995 overall cap limits the deduction to 20% of that — taxable
    # income stays at 80% of the pre-QBI figure instead of being wiped to $0
    # (the old uncapped behavior, which understated tax).
    out = compute_scenario({"self_employment_net": 40000}, {}, **RATE_KW)
    ti_before = out["agi"] - 30000
    assert ti_before > 0
    assert out["taxable_income"] == pytest.approx(0.8 * ti_before, abs=0.02)
    assert out["tax_before_credits"] > 0


def test_compute_scenario_qbi_uncapped_when_income_high():
    # With wages on top, taxable income before QBI far exceeds the QBI base →
    # the QBI deduction survives the overall cap (regression guard). Per
    # §199A(c)(4) / Reg. §1.199A-3(b)(1)(vi) the QBI base is the SE net REDUCED
    # by the deductible half of SE tax (= ½ SE tax, IRC §164(f)), so the
    # deduction is 20% x (40000 - ½ SE tax), NOT 20% x gross 40000.
    out = compute_scenario({"wages": 150000, "self_employment_net": 40000}, {}, **RATE_KW)
    ti_before = out["agi"] - 30000
    half_se_tax = out["se_tax"] / 2
    expected_qbi = 0.20 * (40000 - half_se_tax)
    assert out["taxable_income"] == pytest.approx(ti_before - expected_qbi, abs=0.02)


def test_compute_scenario_se_respects_w2_wage_base():
    # Codex P1: when W-2 wages already exceed the SS wage base, an SE delta owes only
    # the 2.9% Medicare portion (the SS base is fully consumed) — not the full 15.3%.
    kw = dict(RATE_KW, ss_wage_base=176100)
    out = compute_scenario({"wages": 200000}, {"self_employment_net": 20000}, **kw)
    # 20000 * 0.9235 * 0.029 = 535.63, no SS component.
    assert out["se_tax"] == 535.63


def test_compute_scenario_ctc_phases_out_on_large_agi_delta():
    base = {"wages": 150000}
    kw = dict(RATE_KW, num_ctc_children=1, ctc_per_child=2000, ctc_phase_out_start=400000)
    small = compute_scenario(base, {}, **kw)
    assert small["ctc"] == 2000.0
    big = compute_scenario(base, {"wages": 300000}, **kw)  # AGI ~450k > 400k
    assert big["ctc"] < 2000.0


def test_compute_scenario_additional_medicare_applies_over_threshold():
    base = {"wages": 300000}
    kw = dict(RATE_KW, addl_medicare_threshold=250000, addl_medicare_rate=0.009)
    out = compute_scenario(base, {}, **kw)
    # (300000 - 250000) * 0.9% = 450
    assert out["additional_medicare"] == 450.0


def test_compute_scenario_taxable_income_floored_at_zero():
    out = compute_scenario({"wages": 10000}, {"wages": -50000}, **RATE_KW)
    assert out["taxable_income"] == 0.0
    assert out["total_federal_tax"] == 0.0


@pytest.mark.parametrize("bad", ["N/A", None, True])
def test_compute_scenario_rejects_non_numeric_baseline(bad):
    # Codex P2: a corrupted baseline value must error, not silently coerce to 0.
    with pytest.raises(ValueError):
        compute_scenario({"wages": bad}, {}, **RATE_KW)


def test_compute_scenario_negative_wage_delta_with_addl_medicare_threshold():
    # Review: a wage-reducing delta drives merged wages negative; the Form 8959 call
    # must not crash on negative medicare wages (it floors to 0).
    kw = dict(RATE_KW, addl_medicare_threshold=250000)
    out = compute_scenario({"wages": 150000}, {"wages": -200000}, **kw)
    assert out["additional_medicare"] == 0.0
    assert out["total_federal_tax"] == 0.0


def test_compute_scenario_bracket_boundary_blended_marginal():
    # Crossing the 20%->30% boundary (taxable 200k) yields a blended marginal rate.
    base = {"wages": 220000}  # taxable 190k, inside 20% band
    out0 = compute_scenario(base, {}, **RATE_KW)
    out1 = compute_scenario(base, {"wages": 20000}, **RATE_KW)  # taxable 210k
    # 10k @ 20% + 10k @ 30% = 5000 over a 20000 delta = 25% blended.
    assert round(out1["total_federal_tax"] - out0["total_federal_tax"], 2) == 5000.0


def test_compute_scenario_capital_gains_capped_at_taxable_income():
    # Codex: $100k LTCG with a $30k std deduction → $70k taxable, all under the 90k
    # 0% MFJ band → $0 tax (the std deduction shielded the rest), not $1,500.
    out = compute_scenario({}, {"capital_gains": 100000}, **RATE_KW)
    assert out["taxable_income"] == 70000.0
    assert out["tax_before_credits"] == 0.0


def test_compute_scenario_capital_gains_in_zero_pct_band():
    # Low ordinary income → an LTCG delta can land entirely in the 0% QDCG band.
    base = {"wages": 40000}  # taxable 10k ordinary, well under the 90k mfj 0% limit
    out0 = compute_scenario(base, {}, **RATE_KW)
    out1 = compute_scenario(base, {"capital_gains": 20000}, **RATE_KW)
    assert out1["total_federal_tax"] == out0["total_federal_tax"]  # gain taxed at 0%
    assert out1["used_qdcg"] is True


def test_compute_scenario_se_loss_reduces_gross_without_se_tax():
    # A self-employment LOSS reduces gross income but owes no SE tax.
    out = compute_scenario({"wages": 150000}, {"self_employment_net": -20000}, **RATE_KW)
    assert out["gross_income"] == 130000.0
    assert out["se_tax"] == 0.0


def test_compute_scenario_net_capital_loss_capped_at_3000():
    # Codex P2: a net capital loss offsets ordinary income only up to $3,000/yr.
    out = compute_scenario({"wages": 150000}, {"capital_gains": -20000}, **RATE_KW)
    assert out["gross_income"] == 147000.0  # 150000 - 3000 (not - 20000)
    assert out["used_qdcg"] is False        # a net loss yields no preferential income


def test_compute_scenario_partial_capital_loss_within_limit_flows_full():
    # A loss smaller than the cap flows in full.
    out = compute_scenario({"wages": 150000}, {"capital_gains": -1500}, **RATE_KW)
    assert out["gross_income"] == 148500.0


def test_compute_scenario_mfs_capital_loss_limit_is_1500():
    # Codex P2: the MFS net-capital-loss cap is $1,500, not $3,000.
    kw = dict(RATE_KW, capital_loss_limit=1500)
    out = compute_scenario({"wages": 150000}, {"capital_gains": -20000}, **kw)
    assert out["gross_income"] == 148500.0  # 150000 - 1500


def test_rate_kwargs_sets_mfs_capital_loss_limit():
    b = [{"rate": 0.10, "min": 0, "max": None}]
    tax_law = {"federal": {"filing_statuses": {
        "mfs": {"standard_deduction": 15000, "brackets": b},
        "mfj": {"standard_deduction": 30000, "brackets": b}}}}
    profile = {"dependents": []}
    assert sc._rate_kwargs(profile, tax_law, "MFS", _RETURN)["capital_loss_limit"] == 1500
    assert sc._rate_kwargs(profile, tax_law, "MFJ", _RETURN)["capital_loss_limit"] == 3000


@pytest.mark.parametrize("net_st,net_lt,exp_capgains,exp_ordinary", [
    (3000, 8000, 8000, 3000),     # both gains: LT preferential, ST ordinary
    (20000, -10000, 0, 10000),    # ST gain absorbs LT loss → +10k ordinary short-term
    (-5000, 20000, 15000, 0),     # LT gain absorbs ST loss → +15k preferential long-term
    (-2000, -5000, -7000, 0),     # net loss → routed through capital_gains (to be capped)
    (0, 0, 0, 0),
])
def test_net_capital_gains_character(net_st, net_lt, exp_capgains, exp_ordinary):
    # Codex P2: short- and long-term must be netted before modeling.
    assert sc._net_capital_gains(net_st, net_lt) == (exp_capgains, exp_ordinary)


def test_extract_schedule_d_combined_only_uses_line16():
    # Codex P2: a schedule_d with only the combined line (no part_i/part_ii detail)
    # must fall back to line_16_combined, not silently drop the gain.
    result = {"form_1040": {"line_7_capital_gain": 999},
              "schedule_d": {"line_16_combined": 12000}}
    inp = sc.extract_baseline_inputs(result)
    assert inp["capital_gains"] == 12000.0  # combined used, not the stale line 7


def test_extract_schedule_d_combined_only_loss():
    result = {"form_1040": {}, "schedule_d": {"line_16_combined": -8000}}
    # A combined net loss flows through capital_gains (keystone caps it downstream).
    assert sc.extract_baseline_inputs(result)["capital_gains"] == -8000.0


def test_extract_empty_schedule_d_falls_back_to_line7():
    result = {"form_1040": {"line_7_capital_gain": 4444}, "schedule_d": {}}
    assert sc.extract_baseline_inputs(result)["capital_gains"] == 4444.0


def test_extract_baseline_combines_line_13b_and_13c():
    # Codex (PR #46): both the Schedule 1-A total (13b) AND the §170(p)
    # charitable deduction (13c) are fixed below-AGI deductions — the scenario
    # baseline must subtract BOTH before QBI/taxable income, so they combine
    # into the single schedule_1a_deduction input.
    result = {"form_1040": {"line_13b_schedule_1a_deductions": 9000,
                            "line_13c_charitable_non_itemizer": 2000}}
    inp = sc.extract_baseline_inputs(result)
    assert inp["schedule_1a_deduction"] == 11000.0
    # 13c alone (no 13b) still flows through.
    only_13c = sc.extract_baseline_inputs(
        {"form_1040": {"line_13c_charitable_non_itemizer": 1500}})
    assert only_13c["schedule_1a_deduction"] == 1500.0


def test_extract_short_term_gain_long_term_loss_nets():
    # +20k ST with -10k LT → +10k ordinary, no preferential gain (Codex P2 example).
    result = {"form_1040": {}, "schedule_d": {
        "part_i_short_term": {"line_7_net_short_term": 20000},
        "part_ii_long_term": {"line_15_net_long_term": -10000}}}
    inp = sc.extract_baseline_inputs(result)
    assert inp["capital_gains"] == 0.0
    assert inp["other_income"] == 10000.0


# --------------------------------------------------------------------------
# parse_deltas
# --------------------------------------------------------------------------

def test_parse_deltas_basic():
    assert sc.parse_deltas(["wages=10000"]) == {"wages": 10000.0}


def test_parse_deltas_signed_and_plus_prefix():
    assert sc.parse_deltas(["+wages=10000"]) == {"wages": 10000.0}
    assert sc.parse_deltas(["wages=-5000"]) == {"wages": -5000.0}


def test_parse_deltas_roth_alias_maps_to_ira():
    assert sc.parse_deltas(["roth_conversion=40000"]) == {"ira_distribution": 40000.0}


def test_parse_deltas_repeated_keys_sum():
    assert sc.parse_deltas(["wages=10000", "wages=5000"]) == {"wages": 15000.0}


def test_parse_deltas_alias_and_explicit_sum():
    assert sc.parse_deltas(["roth_conversion=40000", "ira_distribution=10000"]) == {
        "ira_distribution": 50000.0
    }


def test_parse_deltas_currency_string_amount():
    assert sc.parse_deltas(["wages=$1,500"]) == {"wages": 1500.0}


def test_parse_deltas_unknown_key_raises():
    with pytest.raises(sc.ScenarioError):
        sc.parse_deltas(["mortgage=1000"])


@pytest.mark.parametrize("key", ["federal_withholding", "estimated_payments"])
def test_parse_deltas_rejects_payment_keys(key):
    # v1 models tax, not balance due — payment deltas are not valid keys.
    with pytest.raises(sc.ScenarioError):
        sc.parse_deltas([f"{key}=5000"])


def test_parse_deltas_non_numeric_raises():
    with pytest.raises(sc.ScenarioError):
        sc.parse_deltas(["wages=lots"])


def test_parse_deltas_missing_equals_raises():
    with pytest.raises(sc.ScenarioError):
        sc.parse_deltas(["wages"])


def test_parse_deltas_empty_raises():
    with pytest.raises(sc.ScenarioError):
        sc.parse_deltas([])


# --------------------------------------------------------------------------
# extract_baseline_inputs + read_tax_year
# --------------------------------------------------------------------------

def test_extract_baseline_inputs_line_mapping():
    result = json.loads((FIX / "result.json").read_text())
    inp = sc.extract_baseline_inputs(result)
    assert inp["wages"] == 150000.0
    assert inp["taxable_interest"] == 2000.0
    assert inp["qualified_dividends"] == 5000.0
    # Net LTCG comes from Schedule D, not line 7, when Schedule D is present.
    assert inp["capital_gains"] == 10000.0
    # Payments are not part of the income vector (v1 models tax, not balance due).
    assert "federal_withholding" not in inp
    assert "estimated_payments" not in inp


def test_extract_baseline_inputs_capital_gains_fallback_to_line7():
    result = {"form_1040": {"line_7_capital_gain": 7777}}
    assert sc.extract_baseline_inputs(result)["capital_gains"] == 7777.0


def test_extract_baseline_inputs_short_term_folds_into_ordinary():
    # Codex P1: LTCG is preferential (capital_gains); STCG is ordinary (other_income).
    result = {
        "form_1040": {"line_8_schedule1_other": 1000},
        "schedule_d": {
            "part_ii_long_term": {"line_15_net_long_term": 8000},
            "part_i_short_term": {"line_7_net_short_term": 3000},
        },
    }
    inp = sc.extract_baseline_inputs(result)
    assert inp["capital_gains"] == 8000.0       # long-term only → preferential rate
    assert inp["other_income"] == 4000.0        # 1000 Schedule 1 + 3000 short-term (ordinary)


def test_extract_baseline_inputs_ira_plus_pension():
    result = {"form_1040": {"line_4b_taxable_ira": 1000, "line_5b_taxable_pensions": 500}}
    assert sc.extract_baseline_inputs(result)["ira_distribution"] == 1500.0


def test_extract_baseline_inputs_requires_gross_ss_evidence():
    # Line 6b cannot establish gross benefits or the provisional-income worksheet.
    # AA37 refuses this legacy shape rather than pricing a retiree too cheaply.
    result = {"form_1040": {"line_6b_taxable_ss": 12000, "line_8_schedule1_other": 1000}}
    with pytest.raises(sc.ScenarioError, match="never infer gross"):
        sc.extract_baseline_inputs(result)


def test_read_tax_year_wrong_year_raises():
    with pytest.raises(sc.ScenarioError):
        sc.read_tax_year({"meta": {"tax_year": 2025}, "form_1040": {"line_24_total_tax": 1}}, 2026)


def test_read_tax_year_missing_line24_raises():
    with pytest.raises(sc.ScenarioError):
        sc.read_tax_year({"meta": {"tax_year": 2026}, "form_1040": {}}, 2026)


def test_read_tax_year_zero_line24_ok():
    sc.read_tax_year({"meta": {"tax_year": 2026}, "form_1040": {"line_24_total_tax": 0}}, 2026)


# --------------------------------------------------------------------------
# build_report — anchoring, marginal rate, stacking
# --------------------------------------------------------------------------

def _build(deltas, base_scenario=None):
    result = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())
    return sc.build_report(result, profile, tax_law, 2026, "t",
                           sc.parse_deltas(deltas), base_scenario,
                           datetime.date(2026, 5, 26))


def test_build_report_anchors_to_line24():
    r = _build(["roth_conversion=40000"])
    assert r.anchor["line_24"] == 25000.0
    # +$40K ordinary at the 20% bracket → +$8,000 over the real line 24.
    assert r.diff.delta_total_tax == 8000.0
    assert r.diff.anchored_scenario_total_tax == 33000.0


def test_build_report_marginal_rate():
    r = _build(["roth_conversion=40000"])
    assert r.diff.marginal_rate == 0.20


def test_build_report_marginal_rate_none_when_no_income_change():
    # A zero-amount delta changes nothing → delta_income is 0, marginal rate undefined.
    r = _build(["wages=0"])
    assert r.diff.delta_income == 0.0
    assert r.diff.marginal_rate is None


def test_build_report_effective_rates_present():
    r = _build(["wages=10000"])
    assert r.diff.baseline_effective_rate is not None
    assert r.diff.scenario_effective_rate is not None


def test_build_report_negative_delta_marginal_rate_sign():
    # A wage cut yields negative Δincome and Δtax but a positive marginal rate
    # (sign cancellation), and an anchored tax below the original line 24.
    r = _build(["wages=-30000"])
    assert r.diff.delta_income == -30000.0
    assert r.diff.delta_total_tax < 0
    assert r.diff.marginal_rate is not None and r.diff.marginal_rate > 0
    assert r.diff.anchored_scenario_total_tax < r.anchor["line_24"]


def test_the_report_names_the_line_10_deductions_it_holds():
    r = _build(["wages=10000"])
    assert "beyond half the self-employment tax" not in sc.render_markdown(r)
    held = dataclasses.replace(r, inputs=dict(r.inputs, held_adjustments=2500))
    assert "Line 10 holds $2,500 beyond half the self-employment tax" in sc.render_markdown(held)


def test_build_report_job_loss_agi_zero_renders():
    # A large wage loss drives scenario AGI below 0 (167,000 - 200,000; line 11
    # keeps the loss) and taxable income to 0: effective rate is None (undefined),
    # and the report still renders without ZeroDivisionError. Also exercises the
    # Form 8959 negative-wage floor via the fixture's additional_medicare threshold.
    r = _build(["wages=-200000"])
    assert r.scenario_outcome.agi == -33000.0
    assert r.scenario_outcome.taxable_income == 0.0
    assert r.diff.scenario_effective_rate is None
    md = sc.render_markdown(r)
    assert "Bottom line" in md
    # Codex round-4 P2: the Schedule 1-A second-order caveat is user-facing.
    assert "Schedule 1-A" in md and "phase OUT" in md


def test_loss_year_agi_row_counts_the_whole_change():
    # Fixture gross 167,000 less a 227,000 Schedule 1 loss: line 11 is -60,000.
    # A 200,000 distribution takes it to 140,000; the keystone, floored at 0,
    # would read 0 -> 140,000 and a 140,000 change.
    result = json.loads((FIX / "result.json").read_text())
    result["form_1040"].update(line_8_schedule1_other=-227000, line_11_agi=-60000)
    r = sc.build_report(result, json.loads((FIX / "taxpayer_profile.json").read_text()),
                        json.loads((FIX / "tax_law_2026.json").read_text()), 2026, "t",
                        {"ira_distribution": 200000}, None, datetime.date(2026, 5, 26))
    assert (r.base_outcome.agi, r.scenario_outcome.agi, r.diff.delta_agi) == (-60000, 140000, 200000)
    assert "| AGI | ($60,000) | $140,000 | $200,000 |" in sc.render_markdown(r)


def test_the_salt_phasedown_caveat_is_owed_only_while_the_phasedown_runs():
    """The keystone holds deductions at the baseline, and since AA16 the
    return's SALT cap moves with modified AGI, so for an itemizer above the
    threshold a delta can cost or save more than shown. A report that does not
    say so under-states in silence, which AGENTS.md §4 does not allow. Outside
    the phasedown's years there is nothing to say, and saying it anyway is a
    caveat about a rule not in force."""
    assert len(sc.salt_phasedown_caveat(True, "x.")) == 1
    assert sc.salt_phasedown_caveat(False, "x.") == []
    r = _build(["wages=10000"])
    assert "SALT cap is held at the baseline" in sc.render_markdown(
        dataclasses.replace(r, salt_cap_may_move=True))
    assert "SALT cap is held at the baseline" not in sc.render_markdown(
        dataclasses.replace(r, salt_cap_may_move=False))


def _itemizer(salt_before_cap=30000.0, modified_agi=600000.0, agi=600000.0,
              status="MFJ", use_itemized=True, line_13c=0):
    return {"meta": {"filing_status": status},
            "form_1040": {"line_11_agi": agi,
                          "line_13c_charitable_non_itemizer": line_13c},
            "schedule_a": {"use_itemized": use_itemized,
                           "salt_before_cap": salt_before_cap,
                           "modified_agi": modified_agi}}


def test_the_salt_caveat_is_owed_only_where_the_deduction_can_move():
    """Gated on the year, then on the threshold, the caveat fired where no
    MAGI could change the deduction. Measured from the immediate base, it
    dropped out of a stacked chain that had already moved MAGI far from the
    return; measured in keystone LEVELS, it was off by every line-10
    adjustment the keystone does not model. It now compares the deduction at
    each priced AGI, carried to the return's frame, with the return's own,
    and says it wherever that is not known. The fourth argument is the
    keystone's AGI for the return itself."""
    may = sc.salt_cap_may_move
    law = {}                                  # the statute's amount
    assert not may(_itemizer(), law, 2030, "MFJ", 600000, [610000])
    # $30,000 of tax under a cap of $35,900 at $520,000 and $23,900 at $560,000.
    assert may(_itemizer(modified_agi=520000, agi=520000), law, 2026, "MFJ",
               520000, [560000])
    # A cap at the $10,000 floor throughout moves nothing.
    assert not may(_itemizer(modified_agi=1_000_000, agi=1_000_000), law, 2026,
                   "MFJ", 1_000_000, [1_100_000])
    # Nor does one above a $20,000 tax throughout ($35,900 to $29,900).
    assert not may(_itemizer(salt_before_cap=20000, modified_agi=520000,
                             agi=520000), law, 2026, "MFJ", 520000, [540000])
    # Nor a delta that leaves AGI where it was.
    assert not may(_itemizer(), law, 2026, "MFJ", 600000, [600000])
    # AA19: $10,000 is a corrupt annual base in TY2026, even if it would
    # appear to hold the deduction at the floor throughout the priced chain.
    cached = {"federal": {"salt_cap": {"amount": 10000}}}
    with pytest.raises(ValueError, match="statutory SALT cap for TY2026"):
        may(_itemizer(), cached, 2026, "MFJ", 600000, [650000])
    assert may(_itemizer(), law, 2026, "MFJ", 600000, [650000])
    # A separate return's threshold is halved: $300,000 is past $252,500 on
    # one and nowhere near $505,000 on a joint return.
    assert may(_itemizer(modified_agi=300000, agi=300000, status="MFS"), law,
               2026, "MFS", 300000, [330000])
    assert not may(_itemizer(modified_agi=300000, agi=300000), law, 2026,
                   "MFJ", 300000, [330000])
    # The return's add-back rides along: $80,000 excluded puts $480,000 of
    # AGI at $560,000 of MAGI, past the threshold, where $10,000 more moves
    # the cap; on AGI alone both would sit under it.
    assert may(_itemizer(modified_agi=560000, agi=480000), law, 2026, "MFJ",
               480000, [490000])
    # The keystone's levels sit $20,000 off line 11 here (line-10
    # adjustments it does not model); a delta of zero is still zero.
    assert not may(_itemizer(modified_agi=520000, agi=520000), law, 2026,
                   "MFJ", 540000, [540000])
    # The standard deduction, by the section or by a positive line 13c,
    # matters only where the deduction would RISE; an itemizer's either way.
    for standard in (_itemizer(use_itemized=False), _itemizer(line_13c=1000)):
        assert not may(standard, law, 2026, "MFJ", 600000, [610000])
        assert may(standard, law, 2026, "MFJ", 600000, [560000])
    assert may(_itemizer(), law, 2026, "MFJ", 600000, [610000])
    # No Schedule A: only a lower AGI, measured from the RETURN — a stacked
    # base $200,000 under it is lower whichever way the last delta goes.
    none = {"form_1040": {"line_11_agi": 700000}}
    assert not may(none, law, 2026, "MFJ", 700000, [700000, 710000])
    assert may(none, law, 2026, "MFJ", 700000, [700000, 690000])
    assert may(none, law, 2026, "MFJ", 700000, [500000, 501000])
    # The same with a section: a close-call standard return at $700,000.
    close = _itemizer(modified_agi=700000, agi=700000, use_itemized=False)
    assert may(close, law, 2026, "MFJ", 700000, [500000, 501000])
    # Not known, or corrupt: say it wherever AGI moves.
    assert may(_itemizer(modified_agi=None), law, 2026, "MFJ", 600000, [610000])
    assert not may(_itemizer(modified_agi=None), law, 2026, "MFJ", 600000, [600000])
    assert may(_itemizer(salt_before_cap=-5), law, 2026, "MFJ", 600000, [610000])


def test_the_scenario_report_carries_the_gate():
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())
    def build(result):
        return sc.build_report(result, profile, tax_law, 2026, "t",
                               sc.parse_deltas(["wages=10000"]), None,
                               datetime.date(2026, 5, 26))
    # The fixture has no Schedule A and the delta raises AGI.
    assert build(base).salt_cap_may_move is False
    high = dict(base, schedule_a=_itemizer()["schedule_a"])
    assert build(high).salt_cap_may_move is True
    assert "SALT cap is held at the baseline" in sc.render_markdown(build(high))
    # The saved scenario keeps it: only the JSON is written to disk.
    assert sc._report_to_dict(build(high))["salt_cap_may_move"] is True


def test_three_deep_stacking_carries_anchor_and_accumulates():
    s1 = sc._report_to_dict(_build(["wages=10000"]))
    s2 = sc._report_to_dict(_build(["wages=10000"], base_scenario=s1))
    third = _build(["wages=10000"], base_scenario=s2)
    assert third.anchor == _build(["wages=10000"]).anchor  # anchor constant across stack
    assert [d["key"] for d in third.applied_deltas] == ["wages", "wages", "wages"]
    assert third.inputs["wages"] == 180000.0  # 150k baseline + 3 x 10k
    d = third.diff
    assert round(d.baseline_anchored_total_tax + d.delta_total_tax, 2) == d.anchored_scenario_total_tax


def test_build_report_resolved_inputs_fold_in_delta():
    r = _build(["wages=10000"])
    assert r.inputs["wages"] == 160000.0


def test_stacking_layers_delta_and_carries_anchor():
    first = _build(["roth_conversion=40000"])
    base_scenario = sc._report_to_dict(first)
    second = _build(["capital_gains=20000"], base_scenario=base_scenario)
    # Anchor is carried unchanged from the original result.json.
    assert second.anchor == first.anchor
    # Cumulative deltas accumulate.
    keys = [d["key"] for d in second.applied_deltas]
    assert keys == ["ira_distribution", "capital_gains"]
    # The stacked cap-gains delta is taxed at the 15% preferential rate.
    assert second.diff.delta_total_tax == 3000.0
    assert second.diff.anchored_scenario_total_tax == 36000.0


def test_stacking_rejects_non_scenario_base():
    with pytest.raises(sc.ScenarioError):
        _build(["wages=1"], base_scenario={"schema": "not-a-scenario"})


def test_stacking_rejects_mismatched_tax_year():
    # Codex P1: stacking a prior-year scenario would mix its baseline with current
    # tax law. _build runs at year 2026; a TY2025 base must be refused.
    base = sc._report_to_dict(_build(["wages=10000"]))
    base["tax_year"] = 2025
    with pytest.raises(sc.ScenarioError):
        _build(["wages=1"], base_scenario=base)


@pytest.mark.parametrize("bad", ["oops", None, True])
def test_stacking_rejects_non_numeric_anchor(bad):
    # Codex P2: a hand-edited anchor must fail with a controlled error, not a TypeError.
    base = sc._report_to_dict(_build(["wages=10000"]))
    base["anchor"]["line_24"] = bad
    with pytest.raises(sc.ScenarioError):
        _build(["wages=1"], base_scenario=base)


def test_stacking_rejects_mismatched_filing_status():
    # Codex P2: a base built under a different filing status mixes incompatible
    # brackets with the current recompute. _build runs MFJ (the fixture).
    base = sc._report_to_dict(_build(["wages=10000"]))
    base["filing_status"] = "single"
    with pytest.raises(sc.ScenarioError):
        _build(["wages=1"], base_scenario=base)


def test_resolve_base_allows_mfj_qss_equivalence():
    # MFJ and QSS share the same brackets, so stacking across them is compatible.
    base = {"schema": "tax-scenario/v1", "tax_year": 2026, "filing_status": "MFJ",
            "inputs": {}, "anchor": {"line_24": 1.0, "baseline_recompute_total": 1.0}}
    sc.resolve_base({}, base, 2026, "QSS")  # no raise
    with pytest.raises(sc.ScenarioError):
        sc.resolve_base({}, base, 2026, "single")


def test_stacking_rejects_non_numeric_base_input():
    # Codex P2: a corrupted income value in a stacked base must error (caught by the
    # CLI), not silently compute a wrong tax by coercing to 0.
    base = sc._report_to_dict(_build(["wages=10000"]))
    base["inputs"]["wages"] = "N/A"
    with pytest.raises(ValueError):
        _build(["wages=1"], base_scenario=base)


def test_unstacked_baseline_anchored_equals_line24():
    r = _build(["wages=10000"])
    assert r.diff.baseline_anchored_total_tax == r.anchor["line_24"]


def test_stacked_table_is_internally_consistent():
    # Codex P1: for a stacked run, Baseline + Δ must equal Scenario in the rendered
    # table. The baseline column now uses the immediate base's anchored tax.
    first = _build(["roth_conversion=40000"])
    second = _build(["capital_gains=20000"], base_scenario=sc._report_to_dict(first))
    d = second.diff
    assert round(d.baseline_anchored_total_tax + d.delta_total_tax, 2) == d.anchored_scenario_total_tax
    # The immediate base's anchored tax is the first scenario's anchored tax (33000), not
    # the original line 24 (25000).
    assert d.baseline_anchored_total_tax == first.diff.anchored_scenario_total_tax == 33000.0


# --------------------------------------------------------------------------
# qualified-dividend coupling (Codex P1)
# --------------------------------------------------------------------------

def test_qualified_dividends_delta_is_split_only():
    # qualified_dividends is the qualified SPLIT of ordinary dividends; alone it does
    # not change gross income (the keystone clamps qualified <= ordinary). Adding
    # income requires ordinary_dividends. With the fixture baseline (ordinary 5000),
    # a +10000 qualified delta is clamped and leaves AGI/tax unchanged.
    r = _build(["qualified_dividends=10000"])
    assert r.diff.delta_agi == 0.0
    assert r.diff.delta_total_tax == 0.0


def test_dividend_income_added_via_ordinary_with_qualified_portion():
    # To add all-qualified dividend income, raise ordinary AND qualified (lines 3b/3a).
    r = _build(["ordinary_dividends=10000", "qualified_dividends=10000"])
    assert r.diff.delta_agi == 10000.0  # gross rises by the ordinary amount only
    assert r.diff.delta_total_tax >= 0


def test_stacked_dividend_delta_is_reversible():
    # Codex round 12: with no derived coupling, stacking a delta and its exact negation
    # returns to the baseline. Add all-qualified dividend income, then fully reverse it.
    base_ord = sc.extract_baseline_inputs(json.loads((FIX / "result.json").read_text()))["ordinary_dividends"]
    s1 = _build(["ordinary_dividends=10000", "qualified_dividends=10000"])
    s2 = _build(["ordinary_dividends=-10000", "qualified_dividends=-10000"],
                base_scenario=sc._report_to_dict(s1))
    assert s2.inputs["ordinary_dividends"] == base_ord  # ordinary returns to baseline
    assert s2.diff.anchored_scenario_total_tax == s2.anchor["line_24"]  # back to filed tax


def test_compute_scenario_clamps_lone_qualified_delta():
    # Keystone defense: qualified can't exceed ordinary. A lone qualified bump (no
    # matching ordinary) must not lower tax below baseline.
    base = {"wages": 150000, "ordinary_dividends": 5000, "qualified_dividends": 5000}
    base_tax = compute_scenario(base, {}, **RATE_KW)["total_federal_tax"]
    bumped = compute_scenario(base, {"qualified_dividends": 10000}, **RATE_KW)["total_federal_tax"]
    assert bumped == base_tax


# --------------------------------------------------------------------------
# save_scenario — write guard
# --------------------------------------------------------------------------

def test_save_scenario_writes_under_scenarios_chmod600(tmp_path):
    out = sc.save_scenario(tmp_path, "ok", {"schema": "tax-scenario/v1"})
    assert out == (tmp_path / "scenarios" / "ok.json").resolve()
    assert out.exists()
    assert (out.stat().st_mode & 0o777) == 0o600


def test_save_scenario_restricts_the_scenarios_directory(tmp_path):
    """600 on the file leaves `scenarios/` itself readable, and a scenario NAME is
    disclosure on its own — `divorce-2027.json` in a shared-host listing. Pinned at
    umask 022, without which mkdir's 0777 request lands on 0700 unaided and the
    assertion proves nothing."""
    old = os.umask(0o022)
    try:
        sc.save_scenario(tmp_path, "ok", {"schema": "tax-scenario/v1"})
    finally:
        os.umask(old)
    mode = (tmp_path / "scenarios").stat().st_mode & 0o777
    assert mode == 0o700, f"scenarios/ is {oct(mode)}, listing scenario names"


def test_save_scenario_fails_closed_when_directory_chmod_fails(tmp_path, monkeypatch):
    """A scenarios/ that can't be tightened to 700 must abort the write, not
    drop a scenario file into a listable directory — a scenario NAME alone
    (divorce-2027.json) is a disclosure, and financial data is in the file.

    save_scenario() secures paths via secure_path() (agents/lib/secure_fs.py),
    which calls os.chmod() directly rather than the Path.chmod() method, so
    the failure is injected there — os is a singleton module, so patching it
    through any importer's `os` name (here scenario.py's) reaches the same
    call secure_fs.py makes."""
    real_chmod = os.chmod

    def refuse(path, *args, **kwargs):
        if Path(path).name == "scenarios":
            raise OSError("simulated chmod failure")
        return real_chmod(path, *args, **kwargs)

    monkeypatch.setattr("agents.lib.secure_fs.os.chmod", refuse)
    with pytest.raises(sc.ScenarioError, match="scenarios"):
        sc.save_scenario(tmp_path, "ok", {"schema": "tax-scenario/v1"})
    assert not (tmp_path / "scenarios" / "ok.json").exists()


def test_save_scenario_fails_closed_when_file_chmod_fails(tmp_path, monkeypatch):
    """Same guarantee on the scenario file itself: a chmod 600 that can't be
    applied (an ACL/NFS filesystem, say) must not leave financial data behind
    at the ambient mode — the file is created at 600 directly, but a chmod
    failure removes it rather than trusting whatever mode creation landed at."""
    real_chmod = os.chmod

    def refuse(path, *args, **kwargs):
        if "ok.json" in Path(path).name:   # the temp beside it, too
            raise OSError("simulated chmod failure")
        return real_chmod(path, *args, **kwargs)

    monkeypatch.setattr("agents.lib.secure_fs.os.chmod", refuse)
    with pytest.raises(sc.ScenarioError, match="ok.json"):
        sc.save_scenario(tmp_path, "ok", {"schema": "tax-scenario/v1"})
    assert not (tmp_path / "scenarios" / "ok.json").exists(), \
        "chmod failure must not leave an unsecured scenario file behind"


@pytest.mark.parametrize("bad", ["../escape", "a/b", "..", ".", ".hidden", ""])
def test_save_scenario_rejects_unsafe_names(tmp_path, bad):
    with pytest.raises(sc.ScenarioError):
        sc.save_scenario(tmp_path, bad, {})


def test_validate_name_rejects_backslash():
    with pytest.raises(sc.ScenarioError):
        sc._validate_name("a\\b")


# --------------------------------------------------------------------------
# CLI (subprocess) — end-to-end + security
# --------------------------------------------------------------------------

def _run_cli(args, cwd):
    return subprocess.run(
        [sys.executable, "-m", "agents.lib.scenario", *args],
        cwd=str(REPO), capture_output=True, text=True,
    )


def test_cli_end_to_end_json(tmp_path):
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2026", "--name", "roth", "--today", "2026-05-26",
                    "--json", "roth_conversion=40000"], cwd=ws)
    assert res.returncode == 0, res.stderr
    payload = json.loads(res.stdout)
    assert payload["diff"]["anchored_scenario_total_tax"] == 33000.0
    assert (ws / "scenarios" / "roth.json").exists()


def test_cli_resolves_relative_paths_under_workspace(tmp_path):
    # Codex P2: _run_cli launches from REPO, not the workspace. A relative --result
    # must resolve under --workspace, not the process CWD.
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", "result.json", "--workspace", str(ws),
                    "--year", "2026", "--no-save", "--today", "2026-05-26", "wages=1000"], cwd=ws)
    assert res.returncode == 0, res.stderr


def test_cli_no_save_skips_write(tmp_path):
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2026", "--name", "x", "--no-save", "--today", "2026-05-26",
                    "wages=1000"], cwd=ws)
    assert res.returncode == 0, res.stderr
    assert not (ws / "scenarios").exists()


def test_cli_rejects_unknown_delta(tmp_path):
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2026", "mortgage=1000"], cwd=ws)
    assert res.returncode == 1
    assert "Unknown delta key" in res.stderr


def test_cli_rejects_base_path_traversal(tmp_path):
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2026", "--base", "/etc/passwd", "wages=1"], cwd=ws)
    assert res.returncode == 1
    assert "outside workspace" in res.stderr or "ERROR" in res.stderr


def test_cli_rejects_bad_year(tmp_path):
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2026; rm -rf /", "wages=1"], cwd=ws)
    assert res.returncode == 1


def test_cli_wrong_year_refuses(tmp_path):
    ws = _load_fixture_workspace(tmp_path)
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2025", "wages=1"], cwd=ws)
    assert res.returncode == 1
    assert "TY2026" in res.stderr


def test_cli_malformed_json_yields_error_not_traceback(tmp_path):
    # Codex P2: _read_json/_num raise ProjectionError; the CLI must surface a clean
    # "ERROR: ..." line, not an uncaught traceback.
    ws = _load_fixture_workspace(tmp_path)
    (ws / "result.json").write_text("{ not valid json")
    res = _run_cli(["--result", str(ws / "result.json"), "--workspace", str(ws),
                    "--year", "2026", "wages=1"], cwd=ws)
    assert res.returncode == 1
    assert res.stderr.startswith("ERROR:")
    assert "Traceback" not in res.stderr


def test_a_bad_base_scenario_status_names_the_base_file_not_result_json():
    """The strict helper's remedy is right for every caller but this one.

    `_canonical_status` names result.json's `meta.filing_status` and
    taxpayer_profile.json, which is where four of the five callers read the
    status from. `resolve_base` reads it out of the stored
    `scenarios/<name>.json` passed as `--base`, so the shared message sent the
    reader to two files that were both fine. Before the guard moved into the
    helper this path silently returned "single" and compared on it, so the
    refusal is the improvement — misdirecting the remedy is not.
    """
    current = {"meta": {"filing_status": "MFJ"}}
    for bad in ({}, {"filing_status": None}, {"filing_status": ""},
                {"filing_status": "Married Filing Jointly"}):
        base = {"schema": "tax-scenario/v1", "tax_year": 2026, "inputs": {},
                "anchor": {}, "name": "b", **bad}
        with pytest.raises(sc.ScenarioError) as exc:
            sc.resolve_base(current, base, 2026, "MFJ")
        msg = str(exc.value)
        assert "--base scenario" in msg
        assert "not at fault" in msg, (
            "the message must clear result.json / taxpayer_profile.json, "
            "which is where a reader would otherwise start looking")
        # Never the raw value: a hand-edited scenario can carry misplaced data.
        assert "Married Filing Jointly" not in msg

    # A genuine mismatch still reports as a mismatch, not as a bad file.
    base = {"schema": "tax-scenario/v1", "tax_year": 2026, "inputs": {},
            "anchor": {}, "name": "b", "filing_status": "MFS"}
    with pytest.raises(sc.ScenarioError) as exc:
        sc.resolve_base(current, base, 2026, "MFJ")
    assert "Cannot stack across filing statuses" in str(exc.value)


@pytest.mark.parametrize("name", ["tax-scenario", "tax-roth-convert", "tax-project",
                                  "tax-ptet", "tax-withholding", "tax-harvest"])
def test_every_keystone_skill_states_the_cg_limit_refusal(name):
    """X2: each skill that prices a return through the keystone or the
    projection worksheet now refuses instead of falling through to ordinary
    rates; the prerequisite that says so has to be in every one of them, or
    an agent hits the refusal with no instruction pointing at /tax-setup."""
    from tests.skill_text import skill_text
    text = skill_text(name)
    assert "capital_gains_rates" in text and "/tax-setup" in text, name
    assert "REFUSES" in text, (
        f"{name} does not tell the agent the engine refuses to price "
        "preferential income without the 0%/15% breakpoints")


def test_return_deduction_is_the_returns_line_12():
    """AA20: the keystone subtracted the cache's standard deduction for every
    filer. It takes the deduction the return took, and refuses rather than
    fall back to the cache, since that fallback is the over-statement. Zero is
    the template's placeholder, refused unless the return was forced to
    itemize with nothing to itemize (§63(c)(6)(A))."""
    line = "line_12_standard_deduction"
    assert sc.return_deduction({"form_1040": {line: 48250.5}}) == 48250.5
    for form in ({}, {line: None}):
        with pytest.raises(sc.ScenarioError, match=f"has no form_1040.{line}"):
            sc.return_deduction({"form_1040": form})
    with pytest.raises(sc.ScenarioError, match=f"has no form_1040.{line}"):
        sc.return_deduction({})
    for bad in ("30000", True, float("nan"), float("inf"), -1):
        with pytest.raises(sc.ScenarioError, match="finite, non-negative"):
            sc.return_deduction({"form_1040": {line: bad}})
    forced = {"use_itemized": True, "itemized_total": 0}
    assert sc.return_deduction({"form_1040": {line: 0},
                                "schedule_a": forced}) == 0.0
    for sched in (None, {"use_itemized": True, "itemized_total": 1200},
                  {"use_itemized": False, "itemized_total": 0}):
        result = {"form_1040": {line: 0}}
        if sched is not None:
            result["schedule_a"] = sched
        with pytest.raises(sc.ScenarioError, match="template's placeholder"):
            sc.return_deduction(result)


def test_an_itemizer_is_priced_from_its_own_deduction():
    """$90,000 of other income on the fixture, whose $15,000 of qualified
    dividends and long-term gain stacks above ordinary income:
    - line 12 $30,000: ordinary taxable income $122,000 to $212,000, so
      $78,000 at 20% and $12,000 at 30% = $19,200;
    - line 12 $50,000, an itemizer: $102,000 to $192,000, all at 20% = $18,000.
    Priced on the cache's standard deduction, the itemizer paid $1,200 of a
    bracket it never reaches."""
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())

    def delta(line_12):
        result = dict(base, form_1040=dict(base["form_1040"],
                                           line_12_standard_deduction=line_12))
        return sc.build_report(result, profile, tax_law, 2026, "t",
                               sc.parse_deltas(["other_income=90000"]), None,
                               datetime.date(2026, 5, 26)).diff.delta_total_tax
    assert delta(30000) == 19200.0
    assert delta(50000) == 18000.0


def test_the_medical_caveat_is_owed_only_where_the_floor_can_move():
    """The keystone holds line 12, and the medical floor is a share of AGI in
    every year, so a delta moves an itemizer's deduction without a word.
    Priced on the gross the return records ($20,000 against a $15,000 floor
    at $200,000 of AGI is $5,000; $4,250 at $210,000), in the return's frame,
    and said wherever it is not known. The second argument is the keystone's
    AGI for the return itself."""
    may = sc.medical_floor_may_move

    def ret(expenses=20000.0, agi=200000.0, use_itemized=True, line_13c=0,
            section=True):
        r = {"form_1040": {"line_11_agi": agi,
                           "line_13c_charitable_non_itemizer": line_13c}}
        if section:
            r["schedule_a"] = {"use_itemized": use_itemized,
                               "medical_expenses": expenses}
        return r
    assert may(ret(), 200000, [210000])
    assert may(ret(), 200000, [190000])
    assert not may(ret(), 200000, [200000])
    # Under the floor throughout: $10,000 against $15,000, and $14,250 at
    # $190,000. At $120,000 the floor is $9,000 and $1,000 clears it.
    assert not may(ret(expenses=10000), 200000, [210000])
    assert not may(ret(expenses=10000), 200000, [190000])
    assert may(ret(expenses=10000), 200000, [120000])
    # The standard deduction, by the section or by a positive line 13c:
    # only where the deduction would RISE.
    for standard in (ret(use_itemized=False), ret(line_13c=1000)):
        assert not may(standard, 200000, [210000])
        assert may(standard, 200000, [190000])
    # No section: only a lower AGI, measured from the return.
    none = ret(section=False)
    assert not may(none, 200000, [210000])
    assert may(none, 200000, [190000])
    assert may(none, 200000, [150000, 151000])
    # From the return, not a stacked base $50,000 under it.
    assert may(ret(), 200000, [150000, 150000])
    # $20,000 of line-10 adjustments put the keystone at $167,000 against a
    # line 11 of $147,000. A standard filer with $14,000 of expenses whose AGI
    # falls $5,000 goes from $2,975 deductible to $3,350; in keystone levels
    # the check saw neither. And an itemizer's zero delta stays zero.
    assert may(ret(expenses=14000, agi=147000, use_itemized=False),
               167000, [162000])
    assert not may(ret(agi=147000), 167000, [167000])
    # Recorded before the gross was, or corrupt: any move that could matter.
    assert may(ret(expenses=None), 200000, [210000])
    assert not may(ret(expenses=None), 200000, [200000])
    assert not may(ret(expenses=None, use_itemized=False), 200000, [210000])
    assert may(ret(expenses=None, use_itemized=False), 200000, [190000])
    assert may(ret(expenses=-5), 200000, [120000])
    assert len(sc.medical_floor_caveat(True, "x.")) == 1
    assert sc.medical_floor_caveat(False, "x.") == []


def test_the_scenario_report_carries_the_medical_gate():
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())

    def build(result):
        return sc.build_report(result, profile, tax_law, 2026, "t",
                               sc.parse_deltas(["wages=10000"]), None,
                               datetime.date(2026, 5, 26))
    # No Schedule A, and the delta raises AGI.
    assert build(base).medical_floor_may_move is False
    # $20,000 over a $12,525 floor at $167,000; the delta raises the floor.
    r = build(dict(base, schedule_a={"use_itemized": True,
                                     "medical_expenses": 20000}))
    assert r.medical_floor_may_move is True
    assert "medical-expense deduction is held" in sc.render_markdown(r)
    assert "the return's own line 12" in sc.render_markdown(r)
    assert sc._report_to_dict(r)["medical_floor_may_move"] is True


def test_the_keystone_refuses_a_deduction_that_is_not_a_number():
    """`deduction` was used unchecked: NaN kept `max(0.0, agi - nan)` at 0.0,
    a silent $0 of tax, and a negative one raised taxable income."""
    for bad in (float("nan"), float("inf"), -1.0, True, "30000"):
        with pytest.raises(ValueError, match="deduction must be a finite"):
            compute_scenario({"wages": 100000}, {}, brackets=MFJ_BRACKETS,
                             deduction=bad)


def test_a_stacked_base_must_be_priced_on_the_same_deduction():
    """The anchor carries the deduction its base was priced on. Stacked after
    line 12 moved, a saved baseline read $15,800 where it had been $27,000:
    two deductions in one `line_24 + (base - anchor)`. A base saved before
    AA20 records none, and was priced on the cache's standard deduction."""
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())

    def build(result, stacked_on=None):
        return sc.build_report(result, profile, tax_law, 2026, "t",
                               sc.parse_deltas(["wages=1000"]), stacked_on,
                               datetime.date(2026, 5, 26))
    saved = sc._report_to_dict(build(base))
    assert saved["anchor"]["deduction"] == 30000.0
    build(base, saved)                                     # the same line 12 stacks
    moved = dict(base, form_1040=dict(base["form_1040"],
                                      line_12_standard_deduction=80000))
    with pytest.raises(sc.ScenarioError, match="priced on a \\$30,000.00 deduction"):
        build(moved, saved)
    legacy = json.loads(json.dumps(saved))
    del legacy["anchor"]["deduction"]
    with pytest.raises(sc.ScenarioError, match="saved before the planning tools"):
        build(base, legacy)
    legacy["anchor"]["deduction"] = "30000"
    with pytest.raises(sc.ScenarioError, match="anchor.deduction is not numeric"):
        build(base, legacy)


def test_a_capped_charitable_deduction_refuses_where_agi_moves():
    """§170(b) caps a gift at a share of AGI, and a carryforward above zero is
    the cap binding. Any priced AGI other than the return's moves the cap
    while the keystone holds the deduction, so the figure reads high either
    way — AGENTS.md §4's hard error, which no caveat may stand in for."""
    refuse = sc.refuse_where_the_charity_cap_moves
    capped = {"form_1040": {"line_11_agi": 200000},
              "schedule_a": {"charitable_carryforward": 5000}}
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        refuse(capped, 200000, [190000])
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        refuse(capped, 200000, [210000])
    refuse(capped, 200000, [200000])                       # AGI unmoved
    refuse(capped, 220000, [220000])                       # measured in deltas
    refuse({"schedule_a": {"charitable_carryforward": 0}}, 200000, [190000])
    refuse({"form_1040": {"line_11_agi": 200000}}, 200000, [190000])
    for bad in ("5000", True, float("nan"), -1):
        with pytest.raises(sc.ScenarioError, match="charitable_carryforward must be"):
            refuse({"schedule_a": {"charitable_carryforward": bad}}, 200000, [190000])
    # The scenario report refuses before it prices.
    result = json.loads((FIX / "result.json").read_text())
    result["schedule_a"] = {"use_itemized": True, "charitable_carryforward": 5000}
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        sc.build_report(result, json.loads((FIX / "taxpayer_profile.json").read_text()),
                        json.loads((FIX / "tax_law_2026.json").read_text()), 2026,
                        "t", sc.parse_deltas(["wages=1000"]), None,
                        datetime.date(2026, 5, 26))


def test_a_move_to_exactly_zero_leaves_no_float_residue_in_the_frame():
    """-60,000 plus a keystone move of 100,000.02 - 40,000.02 is 7.3e-12 in
    floating point: read as an AGI above zero it opened the charitable cap
    and the medical floor. The frame is a dollar amount, kept to the cent."""
    result = {"form_1040": {"line_11_agi": -60000},
              "schedule_a": {"use_itemized": True, "charitable_carryforward": 5000}}
    sc.refuse_where_the_charity_cap_moves(result, 40000.02, [100000.02])
    assert sc.medical_floor_may_move(result, 40000.02, [100000.02]) is False


def test_a_capped_charitable_deduction_holds_while_agi_stays_at_or_below_zero():
    """compute_schedule_a caps each gift at a share of max(0, AGI), so at or
    below 0 every cap is 0 and the whole gift carries forward: a change that
    stays there moves no cap. One that crosses 0 opens a cap and refuses."""
    refuse = sc.refuse_where_the_charity_cap_moves
    capped = {"form_1040": {"line_11_agi": -60000},
              "schedule_a": {"charitable_carryforward": 5000}}
    refuse(capped, -60000, [-40000])
    refuse(capped, -60000, [0])
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        refuse(capped, -60000, [5000])
    crossing = {"form_1040": {"line_11_agi": -10000},
                "schedule_a": {"charitable_carryforward": 5000}}
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        refuse(crossing, -10000, [5000])
    # Falling to 0 from above closes a cap that was open.
    above = {"form_1040": {"line_11_agi": 5000},
             "schedule_a": {"charitable_carryforward": 5000}}
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        refuse(above, 5000, [-10000])
    # The report: line 11 at -60,000, a 20,000 distribution leaves it at
    # -40,000 and prices; 70,000 takes it to 10,000 and refuses.
    result = json.loads((FIX / "result.json").read_text())
    result["form_1040"].update(line_8_schedule1_other=-227000, line_11_agi=-60000)
    result["schedule_a"] = {"use_itemized": True, "charitable_carryforward": 5000}
    args = (json.loads((FIX / "taxpayer_profile.json").read_text()),
            json.loads((FIX / "tax_law_2026.json").read_text()), 2026, "t")
    r = sc.build_report(result, *args, {"ira_distribution": 20000}, None,
                        datetime.date(2026, 5, 26))
    assert (r.base_outcome.agi, r.scenario_outcome.agi) == (-60000, -40000)
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        sc.build_report(result, *args, {"ira_distribution": 70000}, None,
                        datetime.date(2026, 5, 26))


def test_a_stacked_report_measures_its_checks_from_the_return():
    """A stacked base has already moved AGI away from the return, and the
    held-deduction checks are measured from the return's own keystone AGI,
    not the base's. On the fixture (no Schedule A), $1,000 more wages alone
    moves nothing a standard return holds; stacked on a base $50,000 lower,
    the chain sits $49,000 under the return, where a lower cap or medical
    floor can matter."""
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())

    def build(deltas, stacked_on=None):
        return sc.build_report(base, profile, tax_law, 2026, "t",
                               sc.parse_deltas(deltas), stacked_on,
                               datetime.date(2026, 5, 26))
    alone = build(["wages=1000"])
    assert (alone.salt_cap_may_move, alone.medical_floor_may_move) == (False, False)
    lowered = sc._report_to_dict(build(["other_income=-50000"]))
    stacked = build(["wages=1000"], lowered)
    assert (stacked.salt_cap_may_move, stacked.medical_floor_may_move) == (True, True)


def test_an_itemizer_with_recorded_inputs_is_repriced_not_held():
    """AA23: where Schedule A recorded its inputs, the scenario re-prices it at
    each AGI instead of holding line 12 and disclosing the drift.
    Hand-computed, TY2026 MFJ at the fixture's AGI of $167,000: medical
    $20,000 over a 7.5% floor of $12,525 = $7,475, plus mortgage interest
    $30,000 = $37,475 itemized against a $30,000 standard deduction.
    wages=10000 raises AGI to $177,000 and the floor to $13,275, so medical
    falls to $6,725 and line 12 to $36,725: taxable income rises by $10,750,
    where held it rose by $10,000."""
    from agents.lib.tax_computations import compute_schedule_a
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())
    sched = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                               medical_expenses=20000, mortgage_interest=30000,
                               top_bracket_income=0)
    assert (sched["use_itemized"], sched["itemized_total"]) == (True, 37475.0)
    result = dict(base, schedule_a=sched,
                  form_1040=dict(base["form_1040"],
                                 line_12_standard_deduction=37475.0))

    def build(r):
        return sc.build_report(r, profile, tax_law, 2026, "t",
                               sc.parse_deltas(["wages=10000"]), None,
                               datetime.date(2026, 5, 26))
    priced = build(result)
    assert priced.diff.delta_agi == 10000.0
    assert priced.diff.delta_taxable_income == 10750.0
    assert (priced.medical_floor_may_move, priced.salt_cap_may_move) == (
        False, False)
    assert priced.schedule_a_repriced is True
    assert sc._report_to_dict(priced)["schedule_a_repriced"] is True
    assert "re-priced at each AGI" in sc.render_markdown(priced)
    # At the return's own AGI the deduction is the return's line 12 exactly,
    # so the anchor still reproduces line 24.
    assert priced.base_outcome.taxable_income == build(dict(
        result, schedule_a={k: v for k, v in sched.items() if k != "inputs"}
    )).base_outcome.taxable_income

    # Without the inputs (a return written before them): held, disclosed.
    held = build(dict(result, schedule_a={k: v for k, v in sched.items()
                                          if k != "inputs"}))
    assert held.diff.delta_taxable_income == 10000.0
    assert held.medical_floor_may_move is True
    assert held.schedule_a_repriced is False
    assert "held at the baseline." in sc.render_markdown(held)


def test_schedule_a_prices_elections_and_haircuts_but_requires_donation_classification():
    """Complete inputs now price election flips and top-bracket haircuts.
    Donation classifications still must be confirmed for a binding cap.
    Medical $20,000 - $12,525 plus mortgage $23,000 = $30,475; at
    wages +$10,000 the medical deduction falls $750, standard wins at
    $30,000, and taxable income therefore rises $10,475.
    """
    from agents.lib.tax_computations import compute_schedule_a
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())

    def with_schedule_a(sched, line_12):
        return dict(base, schedule_a=sched,
                    form_1040=dict(base["form_1040"],
                                   line_12_standard_deduction=line_12))

    def build(result, deltas=("wages=10000",), law=tax_law):
        return sc.build_report(result, profile, law, 2026, "t",
                               sc.parse_deltas(list(deltas)), None,
                               datetime.date(2026, 5, 26))

    flip = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                              medical_expenses=20000, mortgage_interest=23000,
                              top_bracket_income=0)
    assert flip["itemized_total"] == 30475.0
    r = build(with_schedule_a(flip, 30475.0))
    assert (r.schedule_a_repriced, r.diff.delta_taxable_income) == (
        True, 10475.0)
    assert r.medical_floor_may_move is False

    stays = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                               medical_expenses=20000, mortgage_interest=30000,
                               top_bracket_income=0)
    result = with_schedule_a(stays, 37475.0)
    assert build(result).schedule_a_repriced is True
    # The fixture's MFJ top bracket starts at $200,000: a delta that carries
    # AGI past it holds.
    above = build(result, ("wages=40000",))
    # $34,475 before §68, reduced by $7,000 × 2/37 = $378.38.
    assert above.schedule_a_repriced is True
    assert above.diff.delta_taxable_income == 43378.38

    capped = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                                charitable_cash=150000, top_bracket_income=0,
                                non_itemizer_charitable=0)
    assert capped["charitable_carryforward"] > 0
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        build(with_schedule_a(capped, capped["itemized_total"]))
    capped["charitable_limits_confirmed"] = True
    confirmed = build(with_schedule_a(capped, capped["itemized_total"]))
    # $10k extra AGI allows $6k extra cash, with $50 extra charitable floor.
    assert confirmed.schedule_a_repriced is True
    assert confirmed.diff.delta_taxable_income == 4050
    # An unknown extra line-12 amount may be a standard-only age add-on;
    # it cannot migrate across an election change.
    unknown_offset = build(with_schedule_a(flip, 30500))
    assert unknown_offset.schedule_a_repriced is False
    approaching = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                                     charitable_cash=100000, top_bracket_income=0,
                                     non_itemizer_charitable=0)
    assert approaching["charitable_carryforward"] == 0
    with pytest.raises(sc.ScenarioError, match="projected charitable cap binds"):
        build(with_schedule_a(approaching, approaching["itemized_total"]), ("wages=-10000",))
    unknown_gifts = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                                       medical_expenses=20000, mortgage_interest=26000,
                                       charitable_cash=3000, top_bracket_income=0)
    assert unknown_gifts["non_itemizer_charitable_weighed"] is None
    with pytest.raises(sc.ScenarioError, match="provisional §170"):
        build(with_schedule_a(unknown_gifts, unknown_gifts["itemized_total"]), ("wages=80000",))


@pytest.mark.parametrize("split,extra_taxable", [(0, 0), (20000, 4000), (40000, 4000)])
def test_deducted_se_tips_reduce_qbi_without_changing_se_tax(split, extra_taxable):
    from agents.lib.tax_computations import compute_scenario
    inputs = {"wages": 300000, "self_employment_net": 100000,
              "schedule_1a_deduction": 20000}
    kw = {"brackets": [{"min": 0, "max": None, "rate": .3}],
          "deduction": 30000, "ss_wage_base": 1000000}
    base = compute_scenario(inputs, {}, **kw)
    got = compute_scenario({**inputs, "schedule_1a_se_tips": split}, {}, **kw)
    # Form 8995 excludes the deducted tip portion, bounded by the $20k
    # applied deduction: .2 × $20k = $4k less QBI, same SE tax and AGI.
    assert got["taxable_income"] == base["taxable_income"] + extra_taxable
    assert got["se_tax"] == base["se_tax"]
    assert got["agi"] == base["agi"]


def test_tipped_business_returns_require_the_recorded_source_split():
    r = {"schedule_1a": {"tips": {"allowed": 1000}}}
    with pytest.raises(sc.ScenarioError, match="source\u0020split|SE-tip split"):
        sc._deducted_se_tips(r, 20000)
    r["schedule_1a"]["se_tips_deducted"] = 500
    assert sc._deducted_se_tips(r, 20000) == 500
    r["schedule_1a"]["se_tips_deducted"] = 0
    assert sc._deducted_se_tips(r, 20000) == 0
    r["schedule_1a"]["se_tips_deducted"] = 1001
    with pytest.raises(sc.ScenarioError):
        sc._deducted_se_tips(r, 20000)


@pytest.mark.parametrize("bad", [True, -1, float("nan"), float("inf"), "broken"])
def test_invalid_deducted_se_tips_refuse(bad):
    from agents.lib.tax_computations import compute_scenario
    with pytest.raises(ValueError):
        compute_scenario({"schedule_1a_se_tips": bad}, {}, deduction=0,
                         brackets=[{"min": 0, "max": None, "rate": .3}])


def test_scenario_haircut_uses_provisional_qbi_and_keeps_its_anchor():
    from agents.lib.tax_computations import compute_schedule_a
    result = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    law = json.loads((FIX / "tax_law_2026.json").read_text())
    law["federal"]["social_security"]["wage_base"] = 1000000
    result["schedule_c"] = _tied_schedule_c(80000)
    result["schedule_1_other_income"] = {
        "computed_tax_year": result["meta"]["tax_year"], "schedule_c_excluded_from_remaining": True,
        "remaining_income_confirmed": True,
        "remaining_income": 0, "miscellaneous_other_income": 0, "gambling_income": 0,
        "schedule_1_line_3_business_income": 80000, "total": 80000,
    }
    result["form_1040"]["line_8_schedule1_other"] = 80000
    result["form_1040"]["line_10_adjustments"] = 5651.82
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 5651.82}
    # Fixture gross $167k + $80k SE, less $5,651.82 half SE tax.
    # QBI $14,869.64: §68 base $26,478.54, haircut $1,431.27.
    result["form_1040"]["line_11_agi"] = 241348.18
    sched = compute_schedule_a(241348.18, "MFJ", 2026, 30000, 40400,
                               mortgage_interest=45000, top_bracket_income=26478.54)
    assert sched["itemized_total"] == 43568.73
    result["schedule_a"] = sched
    result["form_1040"]["line_12_standard_deduction"] = 43568.73
    # Interest, not wages: this joint return records no Schedule SE owner,
    # and a wages change there needs one (either spouse may own the 80,000).
    # Both are 10,000 of ordinary income with no QBI or SE effect here.
    r = sc.build_report(result, profile, law, 2026, "t", {"taxable_interest": 10000}, None,
                        datetime.date(2026, 5, 26))
    # The extra $10k §68 base takes $540.54 more off the deduction.
    assert r.schedule_a_repriced
    assert r.base_outcome.taxable_income == 182909.81
    assert r.diff.delta_taxable_income == 10540.54
    assert r.diff.baseline_anchored_total_tax == result["form_1040"]["line_24_total_tax"]


def test_what_a_re_priced_schedule_a_still_holds_is_said():
    """AA23's bias review: the re-run holds state income tax at the return's
    figure (withholding moves with wages), and says so; the report must too,
    now that the SALT caveat stands down."""
    from agents.lib.tax_computations import compute_schedule_a
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())
    sched = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                               state_local_income_taxes=12000,
                               mortgage_interest=30000, modified_agi=167000,
                               top_bracket_income=0)
    result = dict(base, schedule_a=sched,
                  form_1040=dict(base["form_1040"],
                                 line_12_standard_deduction=sched[
                                     "itemized_total"]))
    r = sc.build_report(result, profile, tax_law, 2026, "t",
                        sc.parse_deltas(["wages=10000"]), None,
                        datetime.date(2026, 5, 26))
    assert r.schedule_a_repriced is True
    assert any("income taxes are held" in n for n in r.schedule_a_held)
    assert "income taxes are held" in sc.render_markdown(r)


def test_a_stack_prices_its_schedule_a_one_way_throughout():
    """AA23's review: a stack whose base re-priced Schedule A, extended by a
    change that holds it (here, one that carries AGI past the fixture's
    $200,000 top-bracket floor), mixed the two in one anchored total."""
    from agents.lib.tax_computations import compute_schedule_a
    base = json.loads((FIX / "result.json").read_text())
    profile = json.loads((FIX / "taxpayer_profile.json").read_text())
    tax_law = json.loads((FIX / "tax_law_2026.json").read_text())
    sched = compute_schedule_a(167000, "MFJ", 2026, 30000, 40400,
                               medical_expenses=20000, mortgage_interest=30000,
                               top_bracket_income=0)
    result = dict(base, schedule_a=sched,
                  form_1040=dict(base["form_1040"],
                                 line_12_standard_deduction=37475.0))

    def build(deltas, base_scenario=None):
        return sc.build_report(result, profile, tax_law, 2026, "t",
                               sc.parse_deltas(deltas), base_scenario,
                               datetime.date(2026, 5, 26))
    first = build(["wages=10000"])
    assert first.anchor["schedule_a_repriced"] is True
    saved = sc._report_to_dict(first)
    assert build(["wages=5000"], saved).schedule_a_repriced is True
    assert build(["wages=40000"], saved).schedule_a_repriced is True
    saved["anchor"]["schedule_a_repriced"] = False
    with pytest.raises(sc.ScenarioError, match="one way throughout"):
        build(["wages=40000"], saved)


@pytest.mark.parametrize("net", [-100, 100])
def test_builder_schedule_c_counted_once(tmp_path, net):
    from tests.test_return_builder import RB, _schedule_c_workspace

    # Keep AGI positive and earnings below the SE threshold to isolate line 8.
    ws = _schedule_c_workspace(tmp_path, net=net)
    path = ws / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    result["schedule_se"]["inputs"]["remaining_adjustments"] = 0
    path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads(path.read_text(encoding="utf-8"))
    inputs = sc.extract_baseline_inputs(built)
    assert inputs["other_income"] == 500
    assert compute_scenario(inputs, {}, **RATE_KW)["agi"] == built["form_1040"]["line_11_agi"]


def test_schedule_c_stacking_requires_a_current_anchor(tmp_path, capsys):
    ws = _load_fixture_workspace(tmp_path)
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_c"] = _tied_schedule_c(80000)
    result["schedule_1_other_income"] = {
        "computed_tax_year": result["meta"]["tax_year"], "schedule_c_excluded_from_remaining": True,
        "remaining_income_confirmed": True,
        "remaining_income": 0, "miscellaneous_other_income": 0, "gambling_income": 0,
        "schedule_1_line_3_business_income": 80000, "total": 80000,
    }
    result["form_1040"].update(line_8_schedule1_other=80000, line_11_agi=247000)
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0}
    write_secure(path, json.dumps(result))
    args = ["--workspace", str(ws), "--result", str(path), "--year", "2026", "--json"]

    assert sc._main([*args, "--name", "first", "taxable_interest=1000"]) == 0
    saved = json.loads(capsys.readouterr().out)
    first = ws / "scenarios" / "first.json"
    assert sc._main([*args, "--base", str(first), "--no-save", "ira_distribution=30000"]) == 0
    stacked = json.loads(capsys.readouterr().out)
    assert stacked["anchor"] == saved["anchor"]
    assert sc._main([*args, "--no-save", "taxable_interest=1000", "ira_distribution=30000"]) == 0
    combined = json.loads(capsys.readouterr().out)
    assert stacked["scenario_outcome"] == combined["scenario_outcome"]
    assert stacked["diff"]["anchored_scenario_total_tax"] == combined["diff"]["anchored_scenario_total_tax"]

    # Pre-AA144 bases already had the business profit in other_income.
    saved["anchor"].pop("income_version", None)
    saved["inputs"]["other_income"] += 80000
    write_secure(first, json.dumps(saved))
    assert sc._main([*args, "--base", str(first), "--name", "stacked", "ira_distribution=30000"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "re-run it from result.json" in output.err
    assert not (ws / "scenarios" / "stacked.json").exists()


@pytest.mark.parametrize("net", [80000, -40000])
@pytest.mark.parametrize("edited", [False, True])
def test_scenario_refuses_schedule_c_missing_from_line_8(tmp_path, capsys, net, edited):
    ws = _load_fixture_workspace(tmp_path)
    path = ws / "result.json"
    result = json.loads(path.read_text())
    result["schedule_c"] = _tied_schedule_c(net)
    if edited:
        # Both 1040 totals still agree with line 8 after an edit. The
        # published workpaper shows what is missing.
        result["form_1040"]["line_9_total_income"] = 167000
        result["schedule_1_other_income"] = {
            "computed_tax_year": result["meta"]["tax_year"], "schedule_c_excluded_from_remaining": True,
            "remaining_income_confirmed": True,
            "remaining_income": 0, "miscellaneous_other_income": 0, "gambling_income": 0,
            "schedule_1_line_3_business_income": net, "total": net,
        }
    else:
        result["form_1040"]["line_11_agi"] += net
    write_secure(path, json.dumps(result))

    assert sc._main(["--workspace", str(ws), "--result", str(path), "--year", "2026",
                     "ira_distribution=30000"]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Schedule C" in output.err and "Run /tax-compute" in output.err
    assert not (ws / "scenarios").exists()


def _benefits_sheet(other_income=40000):
    return {
        "computed_tax_year": 2025, "other_income": other_income, "unemployment_gross": 1000,
        "unemployment_repaid": 0, "unemployment_contribution_reduction": 0,
        "unemployment_taxable": 1000, "family_leave_gross": 0, "family_leave_taxable": 0,
        "schedule1_line_7": 1000, "family_leave_other_income": 0, "total": round(other_income + 1000, 2),
    }


@pytest.mark.parametrize("net", [80000, -40000])
def test_line_8_can_include_schedule_c_and_offsetting_income(net):
    result = {
        "meta": {"tax_year": 2025},
        "form_1040": {"line_8_schedule1_other": 0},
        "schedule_c": _tied_schedule_c(net),
        "schedule_1_other_income": {
            "computed_tax_year": 2025, "schedule_c_excluded_from_remaining": True,
            "remaining_income_confirmed": True,
            "remaining_income": -net - 1000, "schedule_1_line_3_business_income": net,
            "miscellaneous_other_income": 0, "gambling_income": 0,
            "total": -1000,
        },
        "schedule_1_government_benefits": _benefits_sheet(-1000),
    }
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0}
    inputs = sc.extract_baseline_inputs(result)
    assert inputs["other_income"] == -net
    assert inputs["self_employment_net"] == net


@pytest.mark.parametrize("net, benefits, line_8", [
    (39999.99999999999, {}, 40000),
    (40000.004, {}, 40000),
    (40000, {"total": None}, 40000),
    (40000, {"unemployment_gross": 0, "family_leave_gross": 0, "total": None}, 40000),
    (40000, _benefits_sheet(40000.004), 41000.004),
])
def test_schedule_c_workpapers_agree_to_the_cent(net, benefits, line_8):
    result = _schedule_c_result(net, benefits, line_8)
    # Agreement is to the cent, and the cent amount is what gets priced.
    assert sc.extract_baseline_inputs(result)["self_employment_net"] == round(net, 2)


@pytest.mark.parametrize("net, other_income, line_8", [
    (40000.01, 40000, 41000),
    (40000, 40000.01, 41000),
    (40000, 40000, 41000.01),
])
def test_schedule_c_rejects_one_cent_mismatch(net, other_income, line_8):
    result = _schedule_c_result(net, {**_benefits_sheet(), "other_income": other_income}, line_8)
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


def _schedule_c_result(net, benefits, line_8):
    return {
        "meta": {"tax_year": 2025},
        "form_1040": {"line_8_schedule1_other": line_8},
        "schedule_c": _tied_schedule_c(net),
        "schedule_1_other_income": {
            "computed_tax_year": 2025, "schedule_c_excluded_from_remaining": True,
            "remaining_income_confirmed": True,
            "remaining_income": 0, "miscellaneous_other_income": 0, "gambling_income": 0,
            "schedule_1_line_3_business_income": 40000,
            "total": 40000,
        },
        "schedule_1_government_benefits": benefits,
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 0},
    }


# The two gross amounts make the workpaper active to the builder too.
@pytest.mark.parametrize("field", ["unemployment_gross", "family_leave_gross"])
@pytest.mark.parametrize("scaffold", [
    {},
    {"computed_tax_year": None, "other_income": None, "total": None},
    {"computed_tax_year": None, "other_income": None, "total": 0},
])
def test_schedule_c_rejects_incomplete_benefits(field, scaffold):
    result = _schedule_c_result(40000, {**scaffold, field: 1000}, 40000)
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("field", [
    "unemployment_repaid", "unemployment_contribution_reduction", "unemployment_taxable",
    "family_leave_taxable", "schedule1_line_7", "family_leave_other_income"])
def test_a_benefits_scaffold_the_builder_leaves_plans(tmp_path, field):
    # With no 1099-G source the builder leaves this sheet untouched and
    # prices line 8 without it; refusing it would ask for a workpaper that
    # /tax-compute never writes.
    from tests.test_return_builder import RB, _schedule_c_workspace

    ws = _schedule_c_workspace(tmp_path, net=40000)
    path = ws / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    sheet = {**_template_section("schedule_1_government_benefits"), field: 100}
    result["schedule_1_government_benefits"] = sheet
    path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads(path.read_text(encoding="utf-8"))
    assert built["schedule_1_government_benefits"] == sheet
    inputs = sc.extract_baseline_inputs(built)
    assert (inputs["self_employment_net"], inputs["other_income"]) == (40000, 500)


@pytest.mark.parametrize("net, line_8", [
    (40000.004, 39999.996),
    (39999.996, 40000.004),
])
def test_schedule_c_subtracts_at_workpaper_precision(net, line_8):
    # Both operands round to 40000.00, leaving no other income.
    result = _schedule_c_result(net, {}, line_8)
    assert sc.extract_baseline_inputs(result)["other_income"] == 0


def _template_section(name):
    template = json.loads((REPO / "agents" / "templates" / "result_template.json").read_text(encoding="utf-8"))
    return dict(template[name])


@pytest.mark.parametrize("flag", [False, True])
def test_an_inactive_zero_schedule_c_plans_as_the_builder_built_it(tmp_path, flag):
    # A Schedule C whose line 31 is 0 and nothing else is inactive to the
    # builder, which then publishes no line 3; demanding one would refuse a
    # return that /tax-compute cannot change.
    from tests.test_return_builder import RB, _workspace

    ws = _workspace(tmp_path, form_1040={"line_1a_wages": 100000}, records=({"wages": 100000},),
                    extra={"schedule_c": {**_template_section("schedule_c"), "line_31_net": 0}})
    if flag:
        path = ws / "result.json"
        result = json.loads(path.read_text(encoding="utf-8"))
        result["schedule_1_other_income"] = {**_template_section("schedule_1_other_income"),
                                             "schedule_c_excluded_from_remaining": True}
        path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    sheet = built.get("schedule_1_other_income") or {}
    assert "schedule_1_line_3_business_income" not in sheet
    assert (sheet.get("schedule_c_excluded_from_remaining") is True) is flag
    inputs = sc.extract_baseline_inputs(built)
    assert (inputs["wages"], inputs["self_employment_net"], inputs["other_income"]) == (100000, 0, 0)


def test_flag_on_an_unused_scaffold_is_not_a_business(tmp_path):
    # A wage-only return whose untouched Schedule 1 scaffold has the flag set.
    # The builder accepts it and leaves the scaffold as it is.
    from tests.test_return_builder import RB, _workspace

    scaffold = {**_template_section("schedule_1_other_income"), "schedule_c_excluded_from_remaining": True}
    ws = _workspace(tmp_path, form_1040={"line_1a_wages": 100000}, records=({"wages": 100000},),
                    extra={"schedule_1_other_income": scaffold, "schedule_c": _template_section("schedule_c")})
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    assert built["schedule_1_other_income"] == scaffold
    inputs = sc.extract_baseline_inputs(built)
    assert (inputs["wages"], inputs["self_employment_net"], inputs["other_income"]) == (100000, 0, 0)


@pytest.mark.parametrize("sheet, schedule_c", [
    # A recorded remainder says a business was left out of it.
    ({"computed_tax_year": 2025, "remaining_income_confirmed": True, "remaining_income": 0, "total": 0}, None),
    ({"remaining_income": 500, "remaining_income_confirmed": True, "total": 500}, None),
])
def test_flag_without_line_3_still_refuses_where_a_business_may_be_missing(sheet, schedule_c):
    other = {**_template_section("schedule_1_other_income"), **sheet,
             "schedule_c_excluded_from_remaining": True}
    result = {"meta": {"tax_year": 2025}, "form_1040": {"line_8_schedule1_other": other["total"]},
              "schedule_1_other_income": other}
    if schedule_c is not None:
        result["schedule_c"] = schedule_c
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("net, remaining", [(40000, 0), (80000, 500), (-40000, 500)])
def test_schedule_c_rejects_stale_subtotal_matching_line_8(net, remaining):
    # Both published totals omit the business net.
    result = _schedule_c_result(net, {}, remaining)
    result["schedule_1_other_income"].update(
        remaining_income=remaining, schedule_1_line_3_business_income=net, total=remaining)
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


def test_schedule_c_reconciles_all_schedule_1_components():
    # 40000 + 500 + 200 + 300 + 100 - 40600 = 500 before benefits.
    benefits = {**_benefits_sheet(500), "family_leave_gross": 200, "family_leave_taxable": 200,
                "family_leave_other_income": 200, "total": 1700}
    result = _schedule_c_result(40000, benefits, 1700)
    result["schedule_1_other_income"].update(
        remaining_income=500, miscellaneous_other_income=200, gambling_income=300,
        qtp_taxable_earnings_on_return=100, rental_income=-40600, total=500,
        **_SEPARATE_INCOME_EXCLUSIONS)
    assert sc.extract_baseline_inputs(result)["other_income"] == -38300

    benefits["total"] = result["form_1040"]["line_8_schedule1_other"] = 500
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


# What the builder writes beside each separately computed component.
_SEPARATE_INCOME_EXCLUSIONS = {"w2g_excluded_from_remaining": True,
                               "qtp_earnings_excluded_from_remaining": True,
                               "rentals_excluded_from_remaining": True}


@pytest.mark.parametrize("key", [
    "miscellaneous_other_income", "gambling_income", "qtp_taxable_earnings_on_return"])
def test_schedule_c_refuses_a_negative_component_the_builder_keeps_nonnegative(key):
    # A negative component can cancel the profit while every total still
    # matches, pricing a baseline with no gross income.
    result = _schedule_c_result(40000, {}, 0)
    result["schedule_1_other_income"].update(
        {key: -40000, "total": 0}, **_SEPARATE_INCOME_EXCLUSIONS)
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("key, flag", [
    ("gambling_income", "w2g_excluded_from_remaining"),
    ("gambling_winnings", "w2g_excluded_from_remaining"),
    ("gambling_business_gross", "w2g_excluded_from_remaining"),
    ("qtp_taxable_earnings_on_return", "qtp_earnings_excluded_from_remaining"),
    ("rental_income", "rentals_excluded_from_remaining"),
])
@pytest.mark.parametrize("state", ["absent", False, None, "true"])
def test_schedule_c_refuses_a_component_the_remainder_may_already_hold(key, flag, state):
    # The builder refuses each of these unless the remainder was confirmed
    # without it. An older remainder that still holds $5,000 of it, plus the
    # separate component, counts it twice while every total matches.
    result = _schedule_c_result(40000, {}, 50000)
    other = result["schedule_1_other_income"]
    counted = key not in ("gambling_winnings", "gambling_business_gross")
    other.update({key: 5000, "remaining_income": 5000, "total": 50000 if counted else 45000},
                 **_SEPARATE_INCOME_EXCLUSIONS)
    result["form_1040"]["line_8_schedule1_other"] = other["total"]
    sc.extract_baseline_inputs(result)
    if state == "absent":
        del other[flag]
    else:
        other[flag] = state
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


def test_builder_gambling_and_qtp_with_a_business_plan_once():
    # The builder's own Schedule 1 workpaper, positive gambling and taxable
    # QTP earnings each excluded from the remainder, still plans.
    from agents.lib import tie_out
    from agents.lib.tax_computations.federal.gambling_income import classify_w2g_income
    from tests.test_return_builder import _schedule_c_lines
    from tests.test_tie_out import _ledger, _qtp_case, _qtp_record, _record
    from tests.test_w2g_intake import source

    raw = source()
    w2g = {**_record(doc_id="w2g", file="documents/w2g.pdf", form_type="W-2G",
                     key_boxes=classify_w2g_income(raw)), "w2g_income": raw}
    ledger = _ledger(_qtp_record(), w2g)
    _, result = _qtp_case()
    result["schedule_c"] = _schedule_c_lines(40000)
    result["schedule_1_other_income"] = {
        "remaining_income": 500, "remaining_income_confirmed": True,
        "schedule_c_excluded_from_remaining": True, "w2g_excluded_from_remaining": True,
        "qtp_earnings_excluded_from_remaining": True}
    sheet = tie_out.derive_schedule1_other_workpaper(ledger, result, {})
    assert (sheet["gambling_income"], sheet["qtp_taxable_earnings_on_return"]) == (1200, 17.92)
    result["schedule_1_other_income"] = sheet
    result["form_1040"]["line_8_schedule1_other"] = sheet["total"]
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0}
    inputs = sc.extract_baseline_inputs(result)
    # 500 remaining + 1,200 gambling + 17.92 QTP; the profit is priced apart.
    assert (inputs["self_employment_net"], inputs["other_income"]) == (40000, 1717.92)


@pytest.mark.parametrize("changes", [
    {"unemployment_gross": 0, "unemployment_taxable": 0, "family_leave_gross": 1000,
     "schedule1_line_7": 0, "total": 40000},
    {"family_leave_gross": 1000, "family_leave_taxable": 1000},
    {"unemployment_gross": 1200},
    {"unemployment_repaid": 100, "unemployment_taxable": 900},
    {"unemployment_contribution_reduction": -100, "unemployment_gross": 900},
    {"unemployment_repaid": 1001, "unemployment_taxable": 0, "schedule1_line_7": 0, "total": 40000},
    {"schedule1_line_7": 900, "family_leave_other_income": 100},
])
def test_schedule_c_rejects_unreconciled_benefits(changes):
    sheet = {**_benefits_sheet(), **changes}
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(_schedule_c_result(40000, sheet, sheet["total"]))


def test_schedule_c_reconciles_reduced_unemployment_and_split_family_leave():
    # 1000 - 150 - 50 = 800 UI, plus 100 family on line 7 and 200 elsewhere.
    sheet = {**_benefits_sheet(), "unemployment_repaid": 150, "unemployment_contribution_reduction": 50,
             "unemployment_taxable": 800, "family_leave_gross": 300, "family_leave_taxable": 300,
             "schedule1_line_7": 900, "family_leave_other_income": 200, "total": 41100}
    result = _schedule_c_result(40000, sheet, 41100)
    assert sc.extract_baseline_inputs(result)["other_income"] == 1100
    result["schedule_a"] = {"use_itemized": True}
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("recorded", [40000, -40000])
def test_zero_schedule_c_rejects_stale_business_income(recorded):
    result = _schedule_c_result(0, {}, recorded)
    result["schedule_1_other_income"].update(schedule_1_line_3_business_income=recorded, total=recorded)
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


def test_nonbusiness_line_8_needs_no_schedule_c_workpaper():
    result = {"form_1040": {"line_8_schedule1_other": 500}}
    assert sc.extract_baseline_inputs(result)["other_income"] == 500


@pytest.mark.parametrize("sheet_year, family_on_7", [
    (2026, 300), (2026, 100), (2025, 0), (None, 0), (2026.0, 0),
])
def test_schedule_c_rejects_wrong_benefit_year_or_route(sheet_year, family_on_7):
    # Balanced totals cannot establish that the reporting route fits the return year.
    sheet = {**_benefits_sheet(), "computed_tax_year": sheet_year,
             "family_leave_gross": 300, "family_leave_taxable": 300,
             "schedule1_line_7": 1000 + family_on_7, "family_leave_other_income": 300 - family_on_7,
             "total": 41300}
    result = _schedule_c_result(40000, sheet, 41300)
    result["meta"]["tax_year"] = result["schedule_1_other_income"]["computed_tax_year"] = 2026
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)

    sheet.update(computed_tax_year=2026, schedule1_line_7=1000, family_leave_other_income=300)
    assert sc.extract_baseline_inputs(result)["other_income"] == 1300


@pytest.mark.parametrize("year", [None, 2024, 2025.0])
def test_schedule_c_requires_current_schedule_1_year(year):
    result = _schedule_c_result(40000, {}, 40000)
    result["schedule_1_other_income"]["computed_tax_year"] = year
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("year", [2024, 2027])
def test_a_schedule_1_year_the_builder_refuses_does_not_plan(year):
    # Every year on the return agrees, but neither form was reviewed for it.
    result = _schedule_c_result(40000, _benefits_sheet(), 41000)
    result["meta"]["tax_year"] = 2026
    for sheet in ("schedule_1_other_income", "schedule_1_government_benefits"):
        result[sheet]["computed_tax_year"] = 2026
    assert sc.extract_baseline_inputs(result)["other_income"] == 1000
    result["meta"]["tax_year"] = result["schedule_1_other_income"]["computed_tax_year"] = year
    result["schedule_1_government_benefits"]["computed_tax_year"] = year
    with pytest.raises(sc.ScenarioError, match=f"not been reviewed for tax year {year}"):
        sc.extract_baseline_inputs(result)
    del result["schedule_1_government_benefits"]
    with pytest.raises(sc.ScenarioError, match=f"not been reviewed for tax year {year}"):
        sc.extract_baseline_inputs(result)
    sheet = {**_benefits_sheet(), "computed_tax_year": year}
    with pytest.raises(sc.ScenarioError, match=f"not been reviewed for tax year {year}"):
        sc._verify_benefit_routes(sheet, result, "routes")


def test_zero_schedule_c_still_requires_reconciled_subtotal():
    result = _schedule_c_result(0, {}, 40000)
    other = result["schedule_1_other_income"]
    other["schedule_1_line_3_business_income"] = 0
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)
    other["remaining_income"] = 40000
    assert sc.extract_baseline_inputs(result)["other_income"] == 40000


@pytest.mark.parametrize("placeholder", [None, 0, 0.0])
def test_an_empty_line_3_is_a_placeholder_only_on_an_untouched_scaffold(placeholder):
    from agents.lib.tie_out import derive_schedule1_other_workpaper
    template = json.loads((Path(sc.__file__).parents[1] / "templates" / "result_template.json").read_text())
    result = {"meta": {"tax_year": 2026, "filing_status": "Single"},
              "form_1040": {"line_1z_total_wages": 90000, "line_8_schedule1_other": 0, "line_11_agi": 90000},
              "schedule_1_other_income": template["schedule_1_other_income"]}
    other = result["schedule_1_other_income"]
    other["schedule_1_line_3_business_income"] = placeholder
    # The builder has nothing to derive, so /tax-compute never clears it.
    assert derive_schedule1_other_workpaper([], result, {"tax_year": 2026}) is None
    inputs = sc.extract_baseline_inputs(result)
    assert inputs["wages"] == 90000 and inputs["other_income"] == inputs["self_employment_net"] == 0
    # A recorded amount is a claim, on a scaffold too, and so is a null on a
    # workpaper someone filled in. /tax-compute, named as the remedy, sees the
    # claim as well and asks for the sheet to be confirmed.
    other["schedule_1_line_3_business_income"] = 40000
    with pytest.raises(ValueError, match="confirm remaining Schedule1 income"):
        derive_schedule1_other_workpaper([], result, {"tax_year": 2026})
    with pytest.raises(sc.ScenarioError, match="business income but no Schedule C"):
        sc.extract_baseline_inputs(result)
    other.update(schedule_1_line_3_business_income=placeholder, remaining_income=0, remaining_income_confirmed=True,
                 computed_tax_year=2026)
    with pytest.raises(sc.ScenarioError, match="Cannot verify|no Schedule C"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("line_3", ["absent", None, 0])
def test_a_business_with_only_line_6_income_is_never_priced_at_zero(line_3):
    # 40,000 of Schedule C other income and nothing else filled in. Beside an
    # untouched Schedule 1 sheet it planned as a wage-only return.
    template = json.loads((Path(sc.__file__).parents[1] / "templates" / "result_template.json").read_text())
    result = {"meta": {"tax_year": 2026, "filing_status": "Single"},
              "form_1040": {"line_1z_total_wages": 90000, "line_8_schedule1_other": 0, "line_11_agi": 90000},
              "schedule_1_other_income": template["schedule_1_other_income"],
              "schedule_c": {**template["schedule_c"], "line_6_other_income": 40000}}
    if line_3 != "absent":
        result["schedule_1_other_income"]["schedule_1_line_3_business_income"] = line_3
    with pytest.raises(sc.ScenarioError, match="Schedule C"):
        sc.extract_baseline_inputs(result)
    # The builder does not skip it either, flag or no flag.
    from agents.lib.tax_computations.federal.schedule_c import schedule_c_net
    with pytest.raises(ValueError, match="line 7 must equal"):
        schedule_c_net(result, {"flags": {}})


def test_every_schedule_c_amount_line_marks_the_sheet_as_filled_in():
    # Lines 2, 4, 27a and 29 and the expense list were not read as activity:
    # with one of them alone filled in, the builder and planning both took the
    # sheet for a blank one and priced the business at zero.
    from agents.lib.tax_computations.federal.schedule_c import schedule_c_net

    template = json.loads((Path(sc.__file__).parents[1] / "templates" / "result_template.json").read_text())
    blank = template["schedule_c"]
    filled = {key: 500 for key in blank if key.startswith("line_")}
    filled["other_expenses_detail"] = [{"description": "supplies", "amount": 500}]
    assert {"line_2_returns_allowances", "line_4_cost_of_goods_sold", "line_31_net"} <= filled.keys()
    result = {"meta": {"tax_year": 2026, "filing_status": "Single"},
              "form_1040": {"line_1z_total_wages": 90000, "line_8_schedule1_other": 0, "line_11_agi": 90000},
              "schedule_1_other_income": template["schedule_1_other_income"], "schedule_c": blank}
    assert sc.extract_baseline_inputs(result)["self_employment_net"] == 0
    assert schedule_c_net(result, {"flags": {}}) is None
    for key, value in filled.items():
        result["schedule_c"] = {**blank, key: value}
        with pytest.raises(sc.ScenarioError, match="Schedule C"):
            pytest.fail(f"{key} planned as {sc.extract_baseline_inputs(result)['self_employment_net']}")
        with pytest.raises(ValueError, match="Schedule C"):
            pytest.fail(f"{key} built as {schedule_c_net(result, {'flags': {}})}")


@pytest.mark.parametrize("wrap", [lambda sheet: [sheet], lambda sheet: [], lambda sheet: "schedule c", lambda sheet: 0])
@pytest.mark.parametrize("workpaper", [True, False])
def test_a_schedule_c_that_is_not_an_object_never_plans_as_no_business(wrap, workpaper):
    # The builder refuses any such sheet. Planning caught it only beside a
    # Schedule 1 line 3, and otherwise priced $40,000 of profit at zero.
    result = _schedule_c_result(40000, {}, 0)
    result["schedule_c"] = wrap(result["schedule_c"])
    if workpaper:
        template = json.loads((Path(sc.__file__).parents[1] / "templates" / "result_template.json").read_text())
        result["schedule_1_other_income"] = template["schedule_1_other_income"]
    else:
        del result["schedule_1_other_income"]
    with pytest.raises(sc.ScenarioError, match="not one object.*Run /tax-compute"):
        sc.extract_baseline_inputs(result)


def test_break_even_business_requires_workpaper_even_without_recorded_net():
    result = _schedule_c_result(0, {}, 40000)
    result["schedule_c"].update(line_1_gross_receipts=500, line_7_gross_income=500, line_28_total_expenses=500)
    del result["schedule_1_other_income"]
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("line_31", ["absent", None])
def test_active_schedule_c_requires_a_recorded_line_31(line_31):
    # Receipts with no line 31 would price the business at zero, with no SE
    # tax, while a workpaper and line 8 that also omit it still reconcile.
    result = _schedule_c_result(0, {}, 500)
    result["schedule_c"] = {"line_1_gross_receipts": 40000, "line_7_gross_income": 40000,
                            "line_28_total_expenses": 0}
    if line_31 is None:
        result["schedule_c"]["line_31_net"] = None
    result["schedule_1_other_income"].update(
        remaining_income=500, schedule_1_line_3_business_income=0, total=500)
    with pytest.raises(sc.ScenarioError, match="no line 31"):
        sc.extract_baseline_inputs(result)

    # A recorded break-even result is still a valid business.
    result["schedule_c"].update(line_28_total_expenses=40000, line_31_net=0)
    inputs = sc.extract_baseline_inputs(result)
    assert inputs["self_employment_net"] == 0 and inputs["other_income"] == 500


@pytest.mark.parametrize("schedule_c", [
    # The finding: $40,000 of receipts and no expenses beside a stale line 31
    # of 0, which line 3 and line 8 both repeat.
    {"line_1_gross_receipts": 40000, "line_7_gross_income": 40000,
     "line_28_total_expenses": 0, "line_31_net": 0},
    {"line_1_gross_receipts": 40000, "line_7_gross_income": 0,
     "line_28_total_expenses": 0, "line_31_net": 0},
    {"line_1_gross_receipts": 40000, "line_7_gross_income": 40000, "line_28_total_expenses": 0,
     "line_29_tentative_profit": 0, "line_31_net": 0},
    # Line 31 alone, which line 3 repeats: the builder reads no line 31
    # without lines 1, 7 and 28.
    {"line_31_net": 40000},
    {"line_1_gross_receipts": 40000, "line_31_net": 40000},
])
def test_active_schedule_c_refuses_a_line_31_its_lines_do_not_produce(schedule_c):
    # Planning reads line 31 only through the builder's own tie; otherwise a
    # stale line 31 that Schedule 1 repeats reconciles and both the profit and
    # its SE tax drop out of every scenario.
    net = schedule_c["line_31_net"]
    result = _schedule_c_result(net, {}, net + 500)
    result["schedule_c"] = schedule_c
    result["schedule_1_other_income"].update(
        remaining_income=500, schedule_1_line_3_business_income=net, total=net + 500)
    with pytest.raises(sc.ScenarioError, match="Schedule C .*Run /tax-compute"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("field, value", [
    ("line_1_gross_receipts", "Jane Q Sample 4471"),
    ("line_28_total_expenses", -98765.43),
    ("line_1_gross_receipts", 10 ** 400),
])
def test_schedule_c_refusal_echoes_no_value(field, value):
    # The message reaches planning output: it names the remedy, never the
    # figure or text that failed, and an amount too large for a float is
    # the same refusal, not a traceback.
    result = _schedule_c_result(40000, {}, 40000)
    result["schedule_c"] = {**_tied_schedule_c(40000), field: value}
    with pytest.raises(sc.ScenarioError, match="Schedule C .*Run /tax-compute") as caught:
        sc.extract_baseline_inputs(result)
    message = str(caught.value)
    assert not any(part in message for part in ("Jane", "4471", "98765", "98,765", "1000000"))


def test_a_recorded_line_3_ties_schedule_c_to_its_line_6_income():
    # With stale zeros on lines 7 and 31 and a zero line 3, Schedule 1
    # reconciles and the $40,000 of line 6 income and its SE tax would drop
    # out. The builder ties before writing line 3.
    result = _schedule_c_result(0, {}, 500)
    result["schedule_c"] = {"line_1_gross_receipts": 0, "line_6_other_income": 40000,
                            "line_7_gross_income": 0, "line_28_total_expenses": 0, "line_31_net": 0}
    result["schedule_1_other_income"].update(
        remaining_income=500, schedule_1_line_3_business_income=0, total=500)
    with pytest.raises(sc.ScenarioError, match="Schedule C .*Run /tax-compute"):
        sc.extract_baseline_inputs(result)


def test_a_builder_produced_schedule_c_return_still_plans(tmp_path):
    from tests.test_return_builder import RB, _schedule_c_workspace

    ws = _schedule_c_workspace(tmp_path, net=40000)
    path = ws / "result.json"
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads(path.read_text(encoding="utf-8"))
    assert built["schedule_c"]["line_1_gross_receipts"] == 50000
    inputs = sc.extract_baseline_inputs(built)
    assert inputs["self_employment_net"] == 40000


@pytest.mark.parametrize("benefits", [[_benefits_sheet()], "benefits", 0, True])
def test_schedule_c_refuses_a_benefits_workpaper_that_is_not_an_object(benefits):
    # Skipped as absent, a wrapped workpaper let a line 8 that matches only
    # the non-benefit subtotal pass, and the taxable benefits dropped out.
    result = _schedule_c_result(40000, benefits, 40000)
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("where, key", [
    ("schedule_1_other_income", "remaining_income"),
    ("schedule_1_other_income", "miscellaneous_other_income"),
    ("schedule_1_other_income", "rental_income"),
    ("form_1040", "line_8_schedule1_other"),
    ("schedule_1_government_benefits", "unemployment_gross"),
    ("schedule_1_government_benefits", "schedule1_line_7"),
])
def test_schedule_c_refuses_an_amount_too_large_for_a_float(where, key):
    # json.loads keeps a long integer exact; math.isfinite then raises
    # OverflowError, which the scenario CLI would print as a traceback.
    result = _schedule_c_result(40000, _benefits_sheet(), 41000)
    result[where][key] = 10 ** 400
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


def test_schedule_c_prices_the_profit_it_verified():
    # Line 3 is verified to the cent. A raw line 31 of 433.1293 reconciles with
    # the builder's 433.13, and 433.13 is what the return carries to Schedule SE;
    # pricing the raw amount would move net SE earnings across the $400 test.
    result = _schedule_c_result(433.1293, {}, 433.13)
    result["schedule_1_other_income"].update(
        schedule_1_line_3_business_income=433.13, total=433.13)
    inputs = sc.extract_baseline_inputs(result)
    assert inputs["self_employment_net"] == 433.13
    assert inputs["other_income"] == 0


@pytest.mark.parametrize("confirmed", ["absent", False, None, "true", 1])
def test_schedule_c_requires_a_confirmed_remainder(confirmed):
    # An unconfirmed remainder may still be the old line 8, which already
    # held the business; adding line 3 to it counts the business twice.
    result = _schedule_c_result(40000, {}, 80500)
    other = result["schedule_1_other_income"]
    other.update(remaining_income=40500, total=80500)
    if confirmed == "absent":
        del other["remaining_income_confirmed"]
    else:
        other["remaining_income_confirmed"] = confirmed
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


@pytest.mark.parametrize("schedule_c", ["absent", None, [], "schedule c", 0])
def test_a_recorded_line_3_needs_the_schedule_c_it_came_from(schedule_c):
    # The builder writes line 3 only from schedule_c_net, which ties a
    # Schedule C object. Without one, a stale zero line 3 matched the default
    # profit of zero and passed as a verified break-even business.
    result = _schedule_c_result(0, {}, 500)
    result["schedule_1_other_income"].update(
        remaining_income=500, schedule_1_line_3_business_income=0, total=500)
    sc.extract_baseline_inputs(result)
    if schedule_c == "absent":
        del result["schedule_c"]
    else:
        result["schedule_c"] = schedule_c
    with pytest.raises(sc.ScenarioError, match="Run /tax-compute before modeling this return") as raised:
        sc.extract_baseline_inputs(result)
    assert not any(ch.isdigit() for ch in str(raised.value).replace("Schedule 1", ""))


def test_a_builder_produced_break_even_business_still_plans(tmp_path):
    from tests.test_return_builder import RB, _schedule_c_workspace

    ws = _schedule_c_workspace(tmp_path, net=0)
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    assert built["schedule_1_other_income"]["schedule_1_line_3_business_income"] == 0
    inputs = sc.extract_baseline_inputs(built)
    assert (inputs["self_employment_net"], inputs["other_income"]) == (0, 500)


def _zero_worksheet_w2g_case(excluded):
    # A reviewed gambling worksheet whose W-2G contributes nothing: every
    # gambling total is zero, but the remainder may still hold the winnings
    # the worksheet removed. The builder demands the exclusion all the same.
    from agents.lib import tie_out
    from agents.lib.tax_computations.federal.gambling_income import classify_w2g_income
    from tests.test_return_builder import _schedule_c_lines
    from tests.test_tie_out import _ledger, _record
    from tests.test_w2g_intake import source

    # Only withholding reaches the ledger, which refuses an empty parse.
    raw = source(box_1=0, schedule_1_income=0, income_method="reviewed_worksheet",
                 worksheet_id="session_alpha", worksheet_confirmed=True)
    w2g = {**_record(doc_id="w2g", file="documents/w2g.pdf", form_type="W-2G",
                     key_boxes=classify_w2g_income(raw)), "w2g_income": raw}
    result = {"meta": {"tax_year": 2025}, "form_1040": {}, "schedule_c": _schedule_c_lines(40000),
              "schedule_1_other_income": {
                  "remaining_income": 500, "remaining_income_confirmed": True,
                  "schedule_c_excluded_from_remaining": True, "w2g_excluded_from_remaining": excluded}}
    return tie_out.derive_schedule1_other_workpaper(_ledger(w2g), result, {}), result


def test_builder_zero_amount_gambling_worksheet_with_a_business_plans_once():
    from agents.lib.tax_computations.federal.gambling_income import WORKSHEET_NOTE

    with pytest.raises(ValueError, match="W-2G"):
        _zero_worksheet_w2g_case(False)
    sheet, result = _zero_worksheet_w2g_case(True)
    assert sheet["source_note"] == WORKSHEET_NOTE
    assert (sheet["gambling_winnings"], sheet["gambling_income"], sheet["gambling_business_gross"]) == (0, 0, 0)
    result["schedule_1_other_income"] = sheet
    result["form_1040"]["line_8_schedule1_other"] = sheet["total"]
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0}
    inputs = sc.extract_baseline_inputs(result)
    assert (inputs["self_employment_net"], inputs["other_income"]) == (40000, 500)


@pytest.mark.parametrize("state", ["absent", False, None, "true"])
def test_a_zero_amount_gambling_worksheet_still_needs_the_w2g_exclusion(state):
    # Zero totals cannot double count by themselves, but the flag is what says
    # the remainder no longer holds the winnings the worksheet took out.
    sheet, result = _zero_worksheet_w2g_case(True)
    if state == "absent":
        del sheet["w2g_excluded_from_remaining"]
    else:
        sheet["w2g_excluded_from_remaining"] = state
    result["schedule_1_other_income"] = sheet
    result["form_1040"]["line_8_schedule1_other"] = sheet["total"]
    with pytest.raises(sc.ScenarioError, match="Cannot verify"):
        sc.extract_baseline_inputs(result)


def _baseline(result, *status):
    return sc.extract_baseline_inputs(_booked(result), *status)


@pytest.mark.parametrize(("owner", "half"), [("primary", 535.63), ("spouse", 2825.91)])
def test_joint_schedule_se_reproduces_builder(tmp_path, owner, half):
    from tests.test_return_builder import RB, _schedule_c_workspace

    # Box 1 differs from covered wages. Only primary has exhausted the wage base.
    ws = _schedule_c_workspace(tmp_path, records=(
        {"wages": 155000, "ss_wages": 175000, "medicare_wages": 175000},))
    path = ws / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    result["schedule_c"]["activities"][0]["person"] = owner
    owners = result["schedule_se"]["inputs"]["by_owner"]
    owners["primary"]["ss_wages"] = 175000
    owners["spouse"] = {"confirmed": True, "ss_wages": 0, "other_net_profit": 0}
    path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads(path.read_text(encoding="utf-8"))
    # Line 10 holds 200 besides the SE deduction, none of it the business's.
    built["form_8995_qbi"] = {"line_1_schedule_c_total_qbi": round(built["schedule_c"]["line_31_net"] - half, 2)}
    out = compute_scenario(sc.extract_baseline_inputs(built), {}, ss_wage_base=175000, **RATE_KW)
    assert out["adjustments"] == built["form_1040"]["line_10_adjustments"] == 200 + half
    assert out["agi"] == built["form_1040"]["line_11_agi"]
    # Primary's 175,000 already fills the base and the spouse has room for
    # 1,000 more, so a raise moves neither one's SE tax, whoever earns it.
    raised = compute_scenario(sc.extract_baseline_inputs(built), {"wages": 1000}, ss_wage_base=175000, **RATE_KW)
    assert raised["se_tax"] == out["se_tax"]
    # Business income is taxed apart by owner, so its change still refuses.
    with pytest.raises(ValueError, match="owner allocation"):
        compute_scenario(sc.extract_baseline_inputs(built), {"self_employment_net": 1000}, ss_wage_base=175000, **RATE_KW)


@pytest.mark.parametrize("bad", [True, float("nan"), float("inf"), -1])
def test_invalid_held_adjustments_refuse(bad):
    with pytest.raises(ValueError, match="held adjustments"):
        compute_scenario({"held_adjustments": bad}, {}, **RATE_KW)


def _joint_owner(business, covered=0):
    result = {"meta": {"filing_status": " mfj "}, "schedule_se": {"by_owner": {
        "primary": {"schedule_c_net_subject_to_se": business, "other_net_profit": 0,
                    "line_8d_social_security_wages": covered}}}}
    return sc.extract_baseline_inputs(result)


@pytest.mark.parametrize(("business", "covered", "change"), [
    # Schedule C 60,000 for primary, box 3 170,000 of a 176,100 base: wages
    # earned by primary leave 5,100 of room, by the spouse 6,100, so the SE
    # tax turns on whose they are.
    (60000, 170000, {"wages": 1000}),
    # 400 x .9235 = 369.40 is under line 4c's 400, and 500 x .9235 = 461.75
    # is not: the whole 100 raise to primary owes SE tax, split 50/50 with
    # the spouse it owes none.
    (400, 0, {"self_employment_net": 100}),
    # Primary's loss absorbs a 1,000 gain, but the spouse, with no row, may
    # be the one earning it: 1,000 x .9235 = 923.50 owes SE tax.
    (-5000, 0, {"self_employment_net": 1000}),
])
def test_a_joint_change_an_allocation_can_move_still_refuses(business, covered, change):
    with pytest.raises(ValueError, match="owner allocation"):
        compute_scenario(_joint_owner(business, covered), change, ss_wage_base=176100, **RATE_KW)


@pytest.mark.parametrize(("covered", "change", "refuses"), [
    # Primary's Schedule C 60,000 is 55,410 of SE earnings, so with a
    # 176,100 base line 8d binds from 120,690 up to 176,100.
    (0, {"wages": 5000}, False), (0, {"wages": -5000}, False), (0, {"wages": 5000, "ss_wages": 0}, False),
    (120000, {"wages": 690}, False), (120000, {"wages": 691}, True),
    (121000, {"wages": -100}, True), (121000, {"wages": -100, "ss_wages": 0}, False),
    (176100, {"wages": 1000}, False), (177100, {"wages": -1000}, False), (177100, {"wages": -1001}, True),
    # A spouse's 30,000 pay cut is more than primary's 10,000 of box 3.
    (10000, {"wages": -30000, "ss_wages": -30000}, False),
    # Wages beside a business change leave the business without an owner.
    (0, {"wages": 5000, "self_employment_net": 1000}, True)])
def test_a_joint_wage_change_prices_where_no_owner_se_tax_moves(covered, change, refuses):
    inputs = dict(_joint_owner(60000, covered), wages=190000, self_employment_net=60000)
    inputs["owner_se"] = dict(inputs["owner_se"], wages=190000, net=60000)
    if refuses:
        with pytest.raises(ValueError, match="owner allocation"):
            compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)
        return
    base = compute_scenario(inputs, {}, ss_wage_base=176100, **RATE_KW)
    out = compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)
    assert out["se_tax"] == base["se_tax"] > 0
    assert out["agi"] - base["agi"] == change["wages"]


def test_a_joint_wage_change_counts_an_owners_other_se_earnings():
    # 60,000 of Schedule C and 60,000 of a K-1 are 110,820 of SE earnings, so
    # line 8d binds from 65,280; the Schedule C alone binds from 120,690.
    inputs = _joint_owner(60000, 100000)
    inputs["owner_se"]["rows"]["primary"]["other_net_profit"] = 60000
    with pytest.raises(ValueError, match="owner allocation"):
        compute_scenario(inputs, {"wages": 1000}, ss_wage_base=176100, **RATE_KW)


@pytest.mark.parametrize(("business", "change"), [
    (0, {"wages": 1000}),                  # no Schedule SE earnings
    (-5000, {"wages": 10000}),             # a Schedule C loss
    (-5000, {"wages": -2000}),
    (-5000, {"self_employment_net": -1000}),
    # 400 x .9235 = 369.40, under line 4c's 400 whoever earns the wages.
    (400, {"wages": 1000}),
    # 300 + the whole 100 raise is still 400 for whichever owner takes it.
    (300, {"self_employment_net": 100}),
])
def test_a_joint_change_no_allocation_can_move_prices(business, change):
    """With no owner able to reach line 4c's 400 under any split, even taking
    the whole change and no box 3, SE tax is 0 every way and the change
    prices: only AGI moves, by the income change itself."""
    inputs = {**_joint_owner(business), "taxable_interest": 50000}
    base = compute_scenario(inputs, {}, ss_wage_base=176100, **RATE_KW)
    out = compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)
    assert base["se_tax"] == out["se_tax"] == 0
    assert out["agi"] - base["agi"] == sum(change.values())


def test_other_net_profit_alone_can_bring_a_joint_owner_over_line_4c():
    """MFJ, one owner row: Schedule C 300 and 20,000 of other Schedule SE
    earnings (a K-1 box 14), box 3 0. The baseline owes 20,300 x .9235 =
    18,747.05 x .153 = 2,868.30. A wage raise leaves that as it is, whoever
    earns it; the Schedule C alone (300 x .9235 = 277.05, under line 4c's
    400) read as "no split can owe SE tax" and dropped it to 0."""
    rows = {"primary": {"schedule_c_net_subject_to_se": 300, "other_net_profit": 20000,
                        "line_8d_social_security_wages": 0}}
    inputs = {"wages": 80000, "self_employment_net": 300,
              "owner_se": {"wages": 80000, "net": 300, "joint": True, "rows": rows}}
    for change in ({}, {"wages": 1000}):
        assert compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)["se_tax"] == 2868.30


ROTH = FIX.parent / "roth"


def test_schedule_c_profit_needs_schedule_se_to_split_line_10():
    """A Schedule C profit with no schedule_se block: line 10 already holds the
    SE deduction, and the keystone adds its own half, so held line 10 was
    counted twice. Roth fixture, TY2026 cache wage base $176,100:
    SE earnings 80,000 x .9235 = 73,880; SS room 176,100 - 165,000 = 11,100
    x .124 = 1,376.40; Medicare 73,880 x .029 = 2,142.52; SE tax 3,518.92,
    half 1,759.46. Line 11 = 200,000 + 80,000 - 1,759.46 = 278,240.54."""
    result = json.loads((ROTH / "result.json").read_text())
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    result["schedule_c"] = {"line_31_net": 80000}
    result["form_1040"].update(line_8_schedule1_other=80000, line_10_adjustments=1759.46,
                               line_11_agi=278240.54)
    with pytest.raises(sc.ScenarioError, match="Schedule SE workpaper"):
        _baseline(result)
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 1759.46}
    out = compute_scenario(_baseline(result), {},
                           **sc._rate_kwargs(profile, law, "MFJ", result))
    assert out["adjustments"] == 1759.46
    assert out["agi"] == 278240.54


@pytest.mark.parametrize("stale_key", ["held_adjustments", "owner_se", "recorded_qbi"])
def test_a_base_saved_without_line_10_refuses_to_stack(stale_key):
    """A base saved before line 10 was carried has neither key. Stacked as
    is, a $7,000 IRA deduction left its AGI $7,000 above the return's frame,
    and Schedule A was priced there with no note."""
    result = json.loads((ROTH / "result.json").read_text())
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    # Line 11 200,000 plus a 3,000 Schedule C, less a $7,000 IRA deduction and
    # half of 3,000 x .9235 x .153 = 211.95.
    result["schedule_c"] = {"line_31_net": 3000}
    result["form_1040"].update(line_8_schedule1_other=3000, line_10_adjustments=7211.95, line_11_agi=195788.05)
    owners = {"primary": {"schedule_c_net_subject_to_se": 3000, "other_net_profit": 0,
                          "line_8d_social_security_wages": 165000}}
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 211.95, "by_owner": owners}
    result["form_8995_qbi"] = {"line_1_schedule_c_total_qbi": 2788.05}
    law["federal"]["se_tax"] = {"rate": .153, "net_earnings_factor": .9235}
    law["federal"]["social_security"]["employee_rate"] = .062
    today = datetime.date(2026, 12, 21)
    first = sc.build_report(_booked(result), profile, law, 2026, "a", {"ira_distribution": 1000}, None, today)
    saved = json.loads(json.dumps(sc._report_to_dict(first)))
    assert saved["inputs"]["held_adjustments"] == 7000
    sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, saved, today)
    saved["inputs"].pop(stale_key)
    with pytest.raises(sc.ScenarioError, match="line 10 or Schedule SE"):
        sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, saved, today)


def test_a_base_saved_without_the_returns_box_5_refuses_to_stack():
    result, profile, law = _roth_return("Single")
    first = _stack(result, profile, law, {"wages": -1000})
    saved = json.loads(json.dumps(sc._report_to_dict(first)))
    today = datetime.date(2026, 12, 21)
    sc.build_report(_booked(result), profile, law, 2026, "b", {"wages": -1000}, saved, today)
    del saved["inputs"]["return_medicare"]
    with pytest.raises(sc.ScenarioError, match="re-run it from result.json"):
        sc.build_report(_booked(result), profile, law, 2026, "b", {"wages": -1000}, saved, today)


def test_a_base_saved_before_schedule_c_was_counted_once_refuses_to_stack():
    """A pre-#230 save of a legacy Schedule C loss (no schedule_se block) held
    all of line 8 in other_income, so the loss was counted there AND in
    self_employment_net. Line 8 -3,000; line 11 200,000 - 3,000 = 197,000.
    Fresh other_income = -3,000 - (-3,000) = 0; the old save kept -3,000, so
    its AGI sat 3,000 below the return's frame and passed every key check."""
    result = json.loads((ROTH / "result.json").read_text())
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    result["schedule_c"] = {"line_31_net": -3000}
    result["form_1040"].update(line_8_schedule1_other=-3000, line_11_agi=197000)
    today = datetime.date(2026, 12, 21)
    first = sc.build_report(_booked(result), profile, law, 2026, "a", {"ira_distribution": 1000}, None, today)
    saved = json.loads(json.dumps(sc._report_to_dict(first)))
    assert saved["inputs"]["other_income"] == 0
    sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, saved, today)
    saved["anchor"].pop("income_version")
    saved["inputs"]["other_income"] = -3000
    with pytest.raises(sc.ScenarioError, match="saved before line 10"):
        sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, saved, today)


@pytest.mark.parametrize(("line_10", "deduction", "remaining", "held"), [
    # No Schedule SE computed: the builder reads no remainder either, so
    # line 10 stands and /tax-compute has nothing to clear.
    (0, None, 7000, 0), (6000, None, 5000, 6000),
    (1959.46, 1759.46, 7000, None),   # remainder edited after the build
    (7000, None, 7000, 7000),         # 7,000 + 0 = line 10
    (8759.46, 1759.46, 7000, 7000),   # 7,000 + 1,759.46 = line 10
])
def test_confirmed_schedule_se_remainder_must_reconcile_with_line_10(line_10, deduction, remaining, held):
    """The builder writes line 10 = remaining adjustments + the Schedule SE
    deduction (schedule_c.py _settle). A remainder that no longer adds up to
    line 10 lowered the planning AGI by the stale figure instead."""
    result = json.loads((ROTH / "result.json").read_text())
    result["form_1040"].update(line_10_adjustments=line_10)
    result["schedule_se"] = {"inputs": {"adjustments_exclude_se_deduction": True,
                                        "remaining_adjustments": remaining}}
    if deduction is not None:
        # The builder writes the owner row the deduction is computed from.
        result["schedule_se"].update(schedule_1_line_15_deductible_se_tax=deduction, by_owner={"primary": {
            "schedule_c_net_subject_to_se": 0, "other_net_profit": 24904.45, "line_8d_social_security_wages": 0}})
    if held is None:
        with pytest.raises(sc.ScenarioError, match="run /tax-compute"):
            sc.extract_baseline_inputs(result)
    else:
        assert sc.extract_baseline_inputs(result).get("held_adjustments", 0) == held
    # A workpaper the builder dated is computed even with no owner in it.
    result["schedule_se"] = {"inputs": result["schedule_se"]["inputs"], "computed_tax_year": 2026}
    result["form_1040"]["line_10_adjustments"] = remaining + 1
    with pytest.raises(sc.ScenarioError, match="run /tax-compute"):
        sc.extract_baseline_inputs(result)


def test_schedule_se_owner_uses_the_profile_status_the_builder_used(tmp_path):
    """The builder takes the filing status from the profile when result.json
    meta has none (schedule_c.py schedule_se_workpaper), and build_report
    resolves it the same way; the owner lookup read meta alone and refused."""
    from tests.test_return_builder import RB, _schedule_c_workspace

    ws = _schedule_c_workspace(tmp_path)
    path = ws / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    result["meta"].pop("filing_status")
    result["form_1040"]["line_12_standard_deduction"] = 32200
    path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads(path.read_text(encoding="utf-8"))
    profile = json.loads((ws / "taxpayer_profile.json").read_text(encoding="utf-8"))
    law = json.loads((ws / "tax_law_2026.json").read_text(encoding="utf-8"))
    assert "filing_status" not in built["meta"] and built["schedule_se"]["by_owner"]
    assert sc.extract_baseline_inputs(built, profile["filing_status"])["owner_se"]["joint"] is True
    half = built["schedule_se"]["schedule_1_line_15_deductible_se_tax"]
    built["form_8995_qbi"] = {"line_1_schedule_c_total_qbi": round(built["schedule_c"]["line_31_net"] - half, 2)}
    report = sc.build_report(built, profile, law, 2026, "a", {"ira_distribution": 1000}, None,
                             datetime.date(2026, 12, 21))
    assert report.diff.delta_agi == 1000


def _loss_only_schedule_c_without_se_rates(tmp_path):
    """A built return whose one Schedule C loses $5,000 and whose cache has no
    SE rates: the builder prices no rates at or below zero earnings
    (schedule_c.py _settle), so it builds with an owner row."""
    from tests.test_return_builder import RB, _schedule_c_workspace

    ws = _schedule_c_workspace(tmp_path, net=-5000)
    law_path = ws / "tax_law_2026.json"
    law = json.loads(law_path.read_text(encoding="utf-8"))
    del law["federal"]["se_tax"]
    law_path.write_text(json.dumps(law), encoding="utf-8")
    path = ws / "result.json"
    result = json.loads(path.read_text(encoding="utf-8"))
    result["form_1040"]["line_12_standard_deduction"] = 32200
    path.write_text(json.dumps(result), encoding="utf-8")
    assert RB._main(["--workspace", str(ws)]) == 0
    built = json.loads((ws / "result.json").read_text(encoding="utf-8"))
    assert built["schedule_se"]["by_owner"]["primary"]["schedule_c_net_subject_to_se"] == -5000
    profile = json.loads((ws / "taxpayer_profile.json").read_text(encoding="utf-8"))
    return built, profile, law


def test_a_loss_only_schedule_c_plans_without_se_rates(tmp_path):
    """No owner has SE earnings to price, so the missing SE rate cache moves
    nothing; requiring it whenever owner rows exist refused every planner."""
    built, profile, law = _loss_only_schedule_c_without_se_rates(tmp_path)
    report = sc.build_report(built, profile, law, 2026, "a", {"ira_distribution": 1000}, None,
                             datetime.date(2026, 12, 21))
    assert report.diff.delta_agi == 1000


def test_a_business_turned_to_profit_still_needs_se_rates(tmp_path):
    """Moving the loss to a $5,000 profit gives an owner SE earnings, and
    those are priced only from the cache's rates."""
    built, profile, law = _loss_only_schedule_c_without_se_rates(tmp_path)
    with pytest.raises(ValueError, match="self-employment tax cache is required"):
        sc.build_report(built, profile, law, 2026, "a", {"self_employment_net": 10000}, None,
                        datetime.date(2026, 12, 21))


def _single_owner(wages, covered, business, other=0.0):
    return {"wages": wages, "net": business, "joint": False, "rows": {"primary": {
        "schedule_c_net_subject_to_se": business, "other_net_profit": other,
        "line_8d_social_security_wages": covered}}}


@pytest.mark.parametrize(("wages", "covered", "change", "se_tax"), [
    # Schedule C 60,000: SE earnings x .9235 = 55,410; Medicare x .029 = 1,606.89.
    # Box 3 at the $176,100 base. A deferral leaves it there: room 0.
    (250000, 176100, {"wages": -20000, "ss_wages": 0}, 1606.89),
    # A pay cut takes box 3 to 156,100: room 20,000 x .124 = 2,480 + 1,606.89.
    (250000, 176100, {"wages": -20000, "ss_wages": -20000}, 4086.89),
    # Below the base, a deferral keeps 150,000: room 26,100 x .124 = 3,236.40.
    (150000, 150000, {"wages": -20000, "ss_wages": 0}, 4843.29),
    # A pay cut there: 130,000, room 46,100 x .124 = 5,716.40 + 1,606.89.
    (150000, 150000, {"wages": -20000, "ss_wages": -20000}, 7323.29),
    # A raise box 3 counts in full: 170,000, room 6,100 x .124 = 756.40.
    (150000, 150000, {"wages": 20000}, 2363.29),
    # A raise box 3 does not count (a smaller deferral): room stays 26,100.
    (150000, 150000, {"wages": 20000, "ss_wages": 0}, 4843.29),
    # Two capped employers: line 8d 300,000 stays above the base after any
    # 20,000 cut, so no reading changes the SE tax and the cut prices.
    (300000, 300000, {"wages": -20000}, 1606.89),
    # Neither reading reaches the business either: 100,000 leaves 76,100 of
    # room and 80,000 leaves 96,100, both above 55,410 of earnings, so
    # 55,410 x .153 = 8,477.73 either way.
    (100000, 100000, {"wages": -20000}, 8477.73),
])
def test_ss_wages_prices_schedule_se_line_8d(wages, covered, change, se_tax):
    """Box 1 cannot say whether box 3 moved, so `ss_wages` states it. A raise
    without it adds the whole raise to box 3, the least SE tax it can bring."""
    inputs = {"wages": wages, "self_employment_net": 60000,
              "owner_se": _single_owner(wages, covered, 60000)}
    out = compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)
    assert out["se_tax"] == se_tax


@pytest.mark.parametrize(("wages", "covered"), [(250000, 176100), (150000, 150000)])
def test_a_wages_cut_that_can_move_se_tax_needs_ss_wages(wages, covered):
    """Either single reading of a $20,000 box 1 cut over-states one case: holding
    box 3 showed a pay cut $2,480 cheaper in SE tax than it is; lowering it
    showed a deferral that much dearer. So the cut refuses and names the key."""
    inputs = {"wages": wages, "self_employment_net": 60000,
              "owner_se": _single_owner(wages, covered, 60000)}
    with pytest.raises(ValueError, match="ss_wages=0 for a larger 401"):
        compute_scenario(inputs, {"wages": -20000}, ss_wage_base=176100, **RATE_KW)


def test_an_approved_form_4361_refuses_a_business_change():
    """A minister with an approved Form 4361: Schedule C 40,000, none of it
    on Schedule SE (line 2 is 0). A 10,000 business change cannot say how
    much is exempt; priced as SE earnings it owes 10,000 x .9235 = 9,235 x
    .153 = 1,412.96 of SE tax the exemption rules out."""
    owner = _single_owner(0, 0, 0)
    inputs = {"wages": 0, "self_employment_net": 40000,
              "owner_se": dict(owner, net=40000)}
    change = {"self_employment_net": 10000}
    assert compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)["se_tax"] == 1412.96
    owner["rows"]["primary"]["approved_form_4361"] = True
    assert compute_scenario(inputs, {}, ss_wage_base=176100, **RATE_KW)["se_tax"] == 0
    with pytest.raises(ValueError, match="Review exempt earnings"):
        compute_scenario(inputs, change, ss_wage_base=176100, **RATE_KW)


def test_a_negative_line_8d_in_an_owner_row_refuses():
    """The builder never writes a negative line 8d; a hand-edited one was
    floored at 0 and priced as if the owner had no W-2 wages."""
    inputs = {"wages": 150000, "self_employment_net": 60000,
              "owner_se": _single_owner(150000, -1, 60000)}
    with pytest.raises(ValueError, match="Invalid covered wages"):
        compute_scenario(inputs, {}, ss_wage_base=176100, **RATE_KW)


STACK_REFUSAL = "Re-run from result.json with all of these changes in one scenario"


@pytest.mark.parametrize(("base", "step"), [
    # Round 5: a 15,000 raise, then a 15,000 cut back to box 1 = box 3 =
    # 160,000. The cut alone reads line 8d at 175,000 (a deferral) or
    # 160,000 (a pay cut), whose SE tax differs; the stack no longer
    # tries to keep the readings of each step apart.
    ({"wages": 175000}, {"wages": -15000}),
    # Round 8: a stated box 3 change after one the default rule priced.
    ({"wages": 175000}, {"ss_wages": 0}),
    ({"wages": 175000}, {"self_employment_net": 10000}),
    # A base that states box 3 is a wage change even with box 1 unmoved.
    ({"wages": 160000, "ss_wages": 0}, {"wages": 1000}),
    ({"wages": 150000, "ss_wages": -10000}, {"self_employment_net": -1000}),
])
def test_a_wage_stack_refuses_a_further_schedule_se_change(base, step):
    inputs = {"self_employment_net": 60000, "owner_se": _single_owner(160000, 160000, 60000),
              **base}
    with pytest.raises(ValueError, match=STACK_REFUSAL):
        compute_scenario(inputs, step, ss_wage_base=176100, **RATE_KW)


@pytest.mark.parametrize(("base", "step", "whole"), [
    # A step that moves no Schedule SE or Form 8959 input prices on a wage
    # base, as one step with both changes would.
    ({"wages": 175000}, {"ira_distribution": 1000},
     {"wages": 15000, "ira_distribution": 1000}),
    # A base that changed the business, not wages, takes a wages step.
    ({"self_employment_net": 70000}, {"wages": 5000},
     {"self_employment_net": 10000, "wages": 5000}),
])
def test_a_stack_prices_what_one_step_would(base, step, whole):
    owner = _single_owner(160000, 160000, 60000)
    start = {"wages": 160000, "self_employment_net": 60000, "owner_se": owner}
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    stacked = compute_scenario({**start, **base}, step, **kw)
    assert stacked == compute_scenario(start, whole, **kw)


def _single_schedule_c(result, wages, business, deduction):
    """The Roth fixture as a single filer with box 1 = box 3 = `wages` and a
    Schedule C whose SE deduction (half the SE tax) the caller computes."""
    f = result["form_1040"]
    f.update(line_1a_wages=wages, line_1z_total_wages=wages,
             line_8_schedule1_other=(f.get("line_8_schedule1_other") or 0) + business,
             line_10_adjustments=deduction)
    result["schedule_c"] = {"line_31_net": business}
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": deduction,
                             "by_owner": _single_owner(wages, wages, business)["rows"]}
    return result


def _stack(result, profile, law, *steps):
    today = datetime.date(2026, 12, 21)
    saved = None
    for deltas in steps:
        report = sc.build_report(_booked(result), profile, law, 2026, "s", deltas, saved, today)
        saved = json.loads(json.dumps(sc._report_to_dict(report)))
    return report


def test_a_wage_stack_refuses_end_to_end_until_run_as_one_step():
    """Box 1 = box 3 = 160,000, Schedule C 60,000: 55,410 of SE earnings,
    room 16,100 x .124 = 1,996.40 + 1,606.89 = 3,603.29, half 1,801.64
    (compute_se_tax rounds down). A raise then a cut, the cut stated
    either way, refuses; a step with no SE input prices on the raise."""
    result, profile, law = _roth_return("Single")
    _single_schedule_c(result, 160000, 60000, 1801.64)
    for second in ({"wages": -15000}, {"wages": -15000, "ss_wages": 0},
                   {"self_employment_net": 1000}):
        with pytest.raises(ValueError, match=STACK_REFUSAL):
            _stack(result, profile, law, {"wages": 15000}, second)
    stacked = _stack(result, profile, law, {"wages": 15000}, {"ira_distribution": 1000})
    whole = _stack(result, profile, law, {"wages": 15000, "ira_distribution": 1000})
    assert (stacked.diff.anchored_scenario_total_tax
            == whole.diff.anchored_scenario_total_tax)


def test_a_stack_on_a_base_that_stated_ss_wages_prices_what_one_step_would():
    """Single, box 1 = box 3 = 130,000, Schedule C 60,000: 55,410 of SE
    earnings, room 46,100 x .124 = 5,716.40 + 1,606.89 = 7,323.29, half
    3,661.64. A 10,000 pay cut takes line 8d to 120,000: room 56,100 covers
    the earnings, 55,410 x .153 = 8,477.73. A later IRA step must keep that
    line 8d; read from the return again it is 130,000 and the stacked total
    sat 1,043.61 under the same changes run in one step."""
    result, profile, law = _roth_return("Single")
    _single_schedule_c(result, 130000, 60000, 3661.64)
    cut = {"wages": -10000, "ss_wages": -10000}
    stacked = _stack(result, profile, law, cut, {"ira_distribution": 1000})
    whole = _stack(result, profile, law, {**cut, "ira_distribution": 1000})
    assert stacked.scenario_outcome.se_tax == whole.scenario_outcome.se_tax == 8477.73
    assert (stacked.diff.anchored_scenario_total_tax
            == whole.diff.anchored_scenario_total_tax)


@pytest.mark.parametrize(("inputs", "change", "message"), [
    # A base that stated box 3, or changed box 1, takes no further wage change.
    ({"wages": 130000, "ss_wages": 0}, {"wages": 5000}, "in one scenario"),
    ({"wages": 170000}, {"ss_wages": -1000}, "in one scenario"),
    ({"wages": 150000}, {"ss_wages": -150001}, "below zero"),
    ({"wages": 150000, "owner_se": None}, {"ss_wages": 1000}, "owner rows"),
    ({"wages": 150000, "joint": True}, {"ss_wages": 1000}, "owner allocation"),
    ({"wages": 150000}, {"ss_wages": float("nan")}, "finite"),
])
def test_ss_wages_refuses_what_it_cannot_price(inputs, change, message):
    owner = _single_owner(150000, 150000, 60000)
    if inputs.pop("joint", False):
        owner["joint"] = True
    base = {"self_employment_net": 60000, "owner_se": owner, **inputs}
    if base["owner_se"] is None:
        del base["owner_se"]
    with pytest.raises(ValueError, match=message):
        compute_scenario(base, change, ss_wage_base=176100, **RATE_KW)


def test_a_wage_raise_on_an_owned_schedule_se_names_ss_wages_in_the_report():
    result = json.loads((ROTH / "result.json").read_text())
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    profile["filing_status"] = result["meta"]["filing_status"] = "Single"
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0,
                             "by_owner": _single_owner(165000, 165000, 0)["rows"]}
    # Box 5 recorded as box 1: 165,000 or 166,000 stays under Form 8959's
    # threshold, so the stated ss_wages=0 prices.
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 165000}
    today = datetime.date(2026, 12, 21)

    def render(deltas):
        return sc.render_markdown(sc.build_report(result, profile, law, 2026, "a", deltas, None, today))
    assert "`ss_wages`" in render(sc.parse_deltas(["wages=1000"]))
    assert "`ss_wages`" not in render(sc.parse_deltas(["wages=1000", "ss_wages=0"]))
    # No business earnings: a cut cannot move SE tax, prices, and owes no caveat.
    assert "`ss_wages`" not in render({"wages": -1000})
    # Box 5 over the threshold: a pay cut could save Additional Medicare that
    # the unexplained cut does not claim, so the report says how to price one.
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 250000}
    assert "no Additional Medicare Tax saving is shown" in render({"wages": -1000})
    assert "`ss_wages`" not in render({"ira_distribution": 1000})


def _roth_return(status=None):
    """The Roth fixture: box 1 165,000, no Schedule C or Schedule SE, MFJ."""
    result = json.loads((ROTH / "result.json").read_text())
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    if status:
        profile["filing_status"] = result["meta"]["filing_status"] = status
    return result, profile, law


@pytest.mark.parametrize("covered", [0, -20000, 5000])
def test_a_stated_ss_wages_without_owner_rows_refuses(covered):
    """`ss_wages=0` was read as "not given" when there are no owner rows, so
    it priced the pay-cut reading the user had just ruled out. Box 1 170,000
    and a new 50,000 business (46,175 of SE earnings, x .029 = 1,339.08):
    the stated deferral keeps line 8d at 170,000, room 6,100 x .124 = 756.40,
    SE tax 2,095.47; box 1 less 20,000 opened room of 26,100 x .124 =
    3,236.40, SE tax 4,575.48, over-stating the cost by 2,480.01."""
    change = {"self_employment_net": 50000, "wages": -20000, "ss_wages": covered}
    with pytest.raises(ValueError, match="owner rows"):
        compute_scenario({"wages": 170000}, change, ss_wage_base=176100, **RATE_KW)


def test_a_stated_ss_wages_without_owner_rows_refuses_in_the_report():
    result, profile, law = _roth_return("Single")
    deltas = sc.parse_deltas(["self_employment_net=50000", "wages=-20000", "ss_wages=0"])
    assert deltas["ss_wages"] == 0
    with pytest.raises(ValueError, match="owner rows"):
        sc.build_report(_booked(result), profile, law, 2026, "a", deltas, None, datetime.date(2026, 12, 21))


def _legacy_schedule_c(result):
    """A Schedule C 80,000 recorded with the SE deduction and no owner rows:
    80,000 x .9235 = 73,880; room 176,100 - 165,000 = 11,100 x .124 =
    1,376.40; Medicare 2,142.52; half of 3,518.92 is 1,759.46."""
    result["schedule_c"] = {"line_31_net": 80000}
    result["form_1040"].update(line_8_schedule1_other=80000, line_10_adjustments=1759.46,
                               line_11_agi=278240.54)
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 1759.46}
    return result


@pytest.mark.parametrize(("wages", "recorded", "deltas", "se_tax"), [
    # 20,000 x .9235 x .153 = 2,825.91 whichever spouse earns it: with all of
    # the household's 80,000 of box 1 there is still 96,100 of room.
    (80000, 0, {"self_employment_net": 20000}, 2825.91),
    # Quitting for the business: line 8d is 0 to 80,000 either way.
    (80000, 0, {"self_employment_net": 20000, "wages": -80000}, 2825.91),
    # 170,000 leaves its owner 6,100 of room, and the other spouse all of it,
    # also where the scenario ends the job that used it.
    (170000, 0, {"self_employment_net": 20000}, None),
    (170000, 0, {"self_employment_net": 20000, "wages": -170000}, None),
    # The return's own loss may be the other spouse's, and does not net.
    (80000, -5000, {"self_employment_net": 20000}, None),
])
def test_a_new_joint_business_prices_where_its_owner_moves_nothing(wages, recorded, deltas, se_tax):
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": recorded},
        "w2_summary": {"box_3_ss_wages": wages},
        "form_1040": {"line_1z_total_wages": wages, "line_8_schedule1_other": recorded}})
    if se_tax is None:
        with pytest.raises(ValueError, match="owner allocation.*/tax-compute"):
            compute_scenario(inputs, deltas, **_SEP_KW)
    else:
        assert compute_scenario(inputs, deltas, **_SEP_KW)["se_tax"] == se_tax


@pytest.mark.parametrize(("wages", "box_5", "deltas", "se_tax"), [
    # A 23,500 deferral: box 3 is 173,500, so its earner has 2,600 of room for
    # 18,470 of earnings and the spouse has all of it. Box 1 alone shows 26,100.
    (150000, 173500, {"self_employment_net": 20000}, None), (150000, 150000, {"self_employment_net": 20000}, 2825.91),
    # Box 3 100,000 leaves 76,100, and a 60,000 raise 16,100.
    (90000, 100000, {"self_employment_net": 20000}, 2825.91),
    (90000, 100000, {"self_employment_net": 20000, "wages": 60000}, None),
    # 190,000 is 175,465 of earnings, inside one 176,100 base; 300,000 is
    # 277,050, and two spouses at 138,525 each owe 12,519 more than one.
    (0, None, {"self_employment_net": 190000}, 26846.14), (0, None, {"self_employment_net": 300000}, None),
])
@pytest.mark.parametrize("source", [{"form_8959_additional_medicare": "line_1_medicare_wages"},
                                    {"w2_summary": "box_3_ss_wages"}])
def test_a_new_joint_business_counts_box_3_and_a_split_past_the_wage_base(wages, box_5, deltas, se_tax, source):
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 0},
        **{section: {box: box_5} for section, box in source.items()},
        "form_1040": {"line_1z_total_wages": wages}})
    if se_tax is None:
        with pytest.raises(ValueError, match="owner allocation"):
            compute_scenario(inputs, deltas, **_SEP_KW)
    else:
        assert compute_scenario(inputs, deltas, **_SEP_KW)["se_tax"] == pytest.approx(se_tax, abs=0.011)


@pytest.mark.parametrize("wages", [80000, 180000])
def test_a_job_outside_social_security_records_a_box_3_of_zero(wages):
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 0},
        "w2_summary": {"box_1_wages": wages, "box_3_ss_wages": 0, "box_5_medicare_wages": wages},
        "form_1040": {"line_1z_total_wages": wages}})
    # 20,000 x .9235 x .153, inside the wage base whoever runs it.
    assert compute_scenario(inputs, {"self_employment_net": 20000}, **_SEP_KW)["se_tax"] == 2825.91


@pytest.mark.parametrize("wages, boxes", [
    # 80,000 of 180,000: the other job's box 3 is unknown and may fill the base.
    (180000, (80000, 0, 80000)), (150000, (100000, 100000, 100000)),
    # The template's own 0 in box 3, beside a box 1 alone.
    (250000, (250000, 0, 0))])
def test_a_w2_summary_that_leaves_pay_out_does_not_speak_for_the_household(wages, boxes):
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 0},
        "w2_summary": dict(zip(("box_1_wages", "box_3_ss_wages", "box_5_medicare_wages"), boxes)),
        "form_1040": {"line_1z_total_wages": wages}})
    with pytest.raises(ValueError, match="needs the household's W-2 box 3"):
        compute_scenario(inputs, {"self_employment_net": 10000}, **_SEP_KW)


def test_the_partner_screen_reads_amounts_as_the_planner_does():
    form = {"line_10_adjustments": "3,000", "line_23_other_taxes": "1,413"}
    assert sc.unexplained_se_tax({"form_1040": form, "form_8959_additional_medicare": None}) == 1413
    assert sc.unexplained_se_tax({"form_1040": form, "federal_tax_computation": {"niit": "1,413"}}) == 0
    for bad in (float("nan"), float("inf"), "much"):
        for section, field in (("form_1040", "line_23_other_taxes"), ("form_1040", "line_10_adjustments"),
                               ("federal_tax_computation", "niit")):
            result = {"form_1040": dict(form), "federal_tax_computation": {}}
            result[section][field] = bad
            with pytest.raises((ValueError, sc.ProjectionError), match=field):
                sc.unexplained_se_tax(result)


@pytest.mark.parametrize("status", ["MFJ", "Single", "MFS"])
@pytest.mark.parametrize("line_10, line_23, half, deltas, refused", [
    # 170,000 of partnership earnings owe 24,020.24, which a business of
    # 50,000 or a W-2 of 50,000 more pushes past the wage base.
    (12010, 24020, None, {"self_employment_net": 50000}, True), (12010, 24020, None, {"wages": 50000}, True),
    (12010, 24020, 12010, {"self_employment_net": 50000}, True), (12010, 24020, 0, {"wages": 50000}, False),
    # 10,000 of earnings leave room for both under any wage of 50,000.
    (706, 1413, None, {"self_employment_net": 50000}, False), (706, 1413, None, {"wages": 50000}, False),
    # 300 is under line 4c's 400 alone and not beside the partnership's.
    (706, 1413, None, {"self_employment_net": 300}, True),
    # An IRA deduction beside a 10% additional tax, far from the wage base.
    (7000, 500, None, {"wages": 50000}, False)])
def test_a_partners_se_tax_shares_its_wage_base(status, line_10, line_23, half, deltas, refused):
    inputs = _baseline({
        "meta": {"filing_status": status}, "schedule_c": {"line_31_net": 0},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": half}, "w2_summary": {"box_3_ss_wages": 0},
        "form_1040": {"line_1z_total_wages": 0, "line_10_adjustments": line_10, "line_23_other_taxes": line_23}})
    if refused:
        with pytest.raises(ValueError, match="partner's self-employment tax|owner allocation"):
            compute_scenario(inputs, dict(deltas), **_SEP_KW)
    else:
        se_tax = compute_scenario(inputs, dict(deltas), **_SEP_KW)["se_tax"]
        assert se_tax == (7064.77 if "self_employment_net" in deltas else 0)


@pytest.mark.parametrize("half", [None, 0])
def test_a_new_joint_business_beside_a_partners_se_tax_refuses(half):
    # 150,000 x .9235 x .153 = 21,194.33 of a partner's SE tax on line 23, half
    # of it on line 10. One spouse running both uses up the wage base.
    result = {
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 0},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": half},
        "form_1040": {"line_1z_total_wages": 0, "line_8_schedule1_other": 150000,
                      "line_10_adjustments": 10597, "line_23_other_taxes": 21194}}
    inputs = _baseline(result)
    if half is None:
        with pytest.raises(ValueError, match="partner's self-employment tax"):
            compute_scenario(inputs, {"self_employment_net": 100000}, **_SEP_KW)
    else:
        assert compute_scenario(inputs, {"self_employment_net": 100000}, **_SEP_KW)["se_tax"] > 0


def test_a_new_joint_business_asks_for_box_3_where_none_is_recorded():
    # The template's zeros record nothing, and box 1 may sit under box 3.
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 0}, "w2_summary": {"box_3_ss_wages": 0},
        "form_1040": {"line_1z_total_wages": 150000}})
    with pytest.raises(ValueError, match="box_3_ss_wages"):
        compute_scenario(inputs, {"self_employment_net": 20000}, **_SEP_KW)
    assert compute_scenario(inputs, {}, **_SEP_KW)["se_tax"] == 0


def test_a_joint_break_even_pair_is_not_a_new_business():
    # One spouse's 10,000 loss hides the other's 10,000 profit in the net.
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "form_1040": {"line_1z_total_wages": 80000},
        "schedule_c": {"line_31_net": 0, "activities": [{"line_31_net": 10000}, {"line_31_net": -10000}]}})
    with pytest.raises(ValueError, match="owner allocation"):
        compute_scenario(inputs, {"self_employment_net": 20000}, **_SEP_KW)


@pytest.mark.parametrize("deltas, lost, agi", [
    # 60,000 of wages, 60,000 of pension, line 10 7,000. §219(b)(1): an IRA
    # deduction is at most the year's compensation, so none of it is left at 0
    # of wages, 5,000 at 5,000, and all of it at 7,000 or more.
    ({"wages": -60000}, 7000, 60000), ({"wages": -55000}, 2000, 60000),
    ({"wages": -53000}, 0, 60000), ({"wages": -50000}, 0, 63000),
    ({"ira_distribution": -60000}, 0, 53000),
    # A new business is compensation too: 10,000 less half of 1,412.96.
    ({"wages": -60000, "self_employment_net": 10000}, 0, 62293.52),
    ({"wages": -60000, "self_employment_net": 5000}, 2353.24, 60000)])
def test_a_pay_cut_does_not_keep_a_deduction_pay_no_longer_covers(deltas, lost, agi):
    inputs = sc.extract_baseline_inputs({
        "meta": {"filing_status": "Single"},
        "form_1040": {"line_1z_total_wages": 60000, "line_4b_taxable_ira": 60000, "line_10_adjustments": 7000}})
    out = compute_scenario(inputs, deltas, **_SEP_KW)
    assert (out["line_10_lost"], out["agi"]) == (lost, agi)
    assert compute_scenario(inputs, {}, **_SEP_KW)["agi"] == 113000


def test_a_cut_loses_no_more_of_line_10_than_the_pay_it_ends():
    # 2,000 of wages never covered 7,000: at most 2,000 of it is an IRA
    # deduction, and the return's own line 10 stands.
    inputs = sc.extract_baseline_inputs({
        "meta": {"filing_status": "Single"},
        "form_1040": {"line_1z_total_wages": 2000, "line_4b_taxable_ira": 60000, "line_10_adjustments": 7000}})
    assert compute_scenario(inputs, {}, **_SEP_KW)["agi"] == 55000
    out = compute_scenario(inputs, {"wages": -2000}, **_SEP_KW)
    assert (out["line_10_lost"], out["agi"]) == (2000, 55000)


def test_ending_a_business_loses_the_ira_deduction_it_covered():
    # 10,000 of profit, half the SE tax 706.48, and a 7,000 line 10 that took
    # nothing off QBI: 10,000 - 706.48 = 9,293.52.
    inputs = _baseline({
        "meta": {"filing_status": "Single"},
        "schedule_c": {"line_31_net": 10000, "activities": [{"line_31_net": 10000}]},
        "form_1040": {"line_4b_taxable_ira": 60000, "line_8_schedule1_other": 10000, "line_10_adjustments": 7706.48},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 706.48},
        "form_8995_qbi": {"line_1_schedule_c_total_qbi": 9293.52}})
    assert compute_scenario(inputs, {}, **_SEP_KW)["line_10_lost"] == 0
    out = compute_scenario(inputs, {"self_employment_net": -10000}, **_SEP_KW)
    assert (out["line_10_lost"], out["agi"]) == (7000, 60000)


def test_a_change_that_cuts_no_pay_loses_none_of_line_10():
    # The return kept the SE deduction in whole dollars, 706 for 706.48, and
    # line 10 holds all the 9,294 that leaves: the 0.48 is rounding, no cut.
    inputs = _baseline({
        "meta": {"filing_status": "Single"},
        "schedule_c": {"line_31_net": 10000, "activities": [{"line_31_net": 10000}]},
        "form_1040": {"line_4b_taxable_ira": 60000, "line_8_schedule1_other": 10000, "line_10_adjustments": 10000},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 706},
        "form_8995_qbi": {"line_1_schedule_c_total_qbi": 9294}})
    for deltas in ({}, {"ira_distribution": 5000}):
        assert compute_scenario(inputs, deltas, **_SEP_KW)["line_10_lost"] == 0


def _partner_return(wages, half, held, rows=None, business=0, status="Single", qbi=0):
    """60,000 of pension beside K-1 earnings, on owner rows or as a filed deduction alone."""
    schedule = {"schedule_1_line_15_deductible_se_tax": half}
    if rows is not None:
        schedule["by_owner"] = {owner: {"schedule_c_net_subject_to_se": own, "other_net_profit": other,
                                        "line_8d_social_security_wages": 0}
                                for owner, (own, other) in rows.items()}
    return _baseline({
        "meta": {"filing_status": status}, "schedule_c": {"line_31_net": business}, "schedule_se": schedule,
        "form_8995_qbi": {"line_1_schedule_c_total_qbi": qbi},
        "form_1040": {"line_1z_total_wages": wages, "line_4b_taxable_ira": 60000,
                      "line_8_schedule1_other": business, "line_10_adjustments": round(half + held, 2)}})


@pytest.mark.parametrize("held, lost", [
    # 706.48 is half the SE tax on 10,000. A dollar of rounding less, it shows
    # 705.48 / .07064775 = 9,985.88 of earnings, 9,279.40 after the deduction.
    # Line 10 is held whole, 706.48 included: 7,706.48 stays covered, and
    # 12,706.48 is 3,427.08 over once the 5,000 of wages is gone.
    (7000, 0), (12000, 3427.08)])
def test_a_partners_filed_deduction_shows_pay_that_a_wage_cut_leaves(held, lost):
    inputs = _partner_return(5000, 706.48, held)
    out = compute_scenario(inputs, {"wages": -5000}, **_SEP_KW)
    assert out["line_10_lost"] == lost
    assert out["agi"] == round(60000 - 706.48 - held + lost, 2)


@pytest.mark.parametrize("rows, business, status, deltas, lost", [
    # A partner's 100,000 still covers the 7,000 when a side job ends.
    ({"primary": (0, 100000)}, 0, "Single", {"wages": -5000}, 0),
    # And when the partner's own Schedule C ends.
    ({"primary": (40000, 100000)}, 40000, "Single", {"self_employment_net": -40000}, 0),
    # 2,000 less half of 282.59 covers 1,858.70 of it: the return's 6,858.70
    # of pay falls by the whole 5,000.
    ({"primary": (0, 2000)}, 0, "Single", {"wages": -5000}, 5000),
    # One spouse's 50,000 loss does not use up the other's 40,000.
    ({"primary": (0, -50000), "spouse": (0, 40000)}, 0, "MFJ", {"wages": -5000}, 0),
    # Ending a 10,000 loss leaves no earnings behind it.
    ({"primary": (-10000, 0)}, -10000, "Single", {"wages": -60000, "self_employment_net": 10000}, 7000)])
def test_owner_rows_show_the_pay_a_cut_leaves(rows, business, status, deltas, lost):
    wages = -deltas.get("wages", 0)
    half = round(sum(max(0, own + other) for own, other in rows.values()) * .9235 * .153 / 2, 2)
    # 40,000 of the partner's 140,000: 40,000 less 40/140 of 9,890.69.
    qbi = 37174.09 if business > 0 else 0
    out = compute_scenario(_partner_return(wages, half, 7000, rows, business, status, qbi), deltas, **_SEP_KW)
    assert out["line_10_lost"] == pytest.approx(lost, abs=0.005)


@pytest.mark.parametrize("exempt, own, other, lost", [
    # Exempt ministry profit is compensation, §401(c)(2)(A)(ii): 40,000 covers 7,000.
    (40000, 0, 0, 0),
    # 3,000 of it beside a regular 2,000, less half of 282.59: 4,858.70 covers that much.
    (3000, 2000, 0, 2141.30),
    # 4,000 of it covers 4,000; a 38,000 loss of the same minister leaves 2,000.
    (4000, 0, 0, 3000), (40000, 0, -38000, 5000)])
def test_exempt_ministry_profit_still_covers_line_10_after_a_wage_cut(exempt, own, other, lost):
    half = 141.30 if own else 0
    inputs = _partner_return(5000, half, 7000, {"primary": (own, other)}, exempt + own, qbi=exempt + own - half)
    row = inputs["owner_se"]["rows"]["primary"]
    assert compute_scenario(inputs, {"wages": -5000}, **_SEP_KW)["line_10_lost"] == 5000
    row["approved_form_4361"] = True
    assert compute_scenario(inputs, {"wages": -5000}, **_SEP_KW)["line_10_lost"] == lost


def test_a_wage_cut_beside_a_legacy_schedule_c_counts_its_se_deduction_once():
    # 10,000 less 706.48 covers a line 10 of 9,290 by itself.
    inputs = _partner_return(5000, 706.48, 9290, business=10000, qbi=9293.52)
    assert compute_scenario(inputs, {"wages": -5000}, **_SEP_KW)["line_10_lost"] == 0


def test_a_gain_first_ends_a_loss_recorded_without_owner_rows():
    # A 5,000 loss and +10,000 leave a 5,000 profit; half of its 706.48 of SE
    # tax is 353.24, so 4,646.76 covers that much of 7,000.
    inputs = _partner_return(60000, 0, 7000, business=-5000)
    out = compute_scenario(inputs, {"wages": -60000, "self_employment_net": 10000}, **_SEP_KW)
    assert out["line_10_lost"] == 2353.24


def test_a_typed_zero_on_form_8959_line_4_records_no_box_5():
    # 195,000 + 20,000 is 15,000 over 200,000: 135.00 of tax, priced as 0.
    result, _, _ = _roth_return("Single")
    result["form_1040"]["line_1z_total_wages"] = 195000
    result["form_1040"].pop("line_1a_wages", None)
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    for form in ({}, {"line_4_total_medicare_wages": 0}):
        result["form_8959_additional_medicare"] = form
        inputs = _baseline(result)
        assert "medicare_wages" not in inputs["return_medicare"]
        assert compute_scenario(inputs, {"wages": 20000}, **kw)["additional_medicare"] == 135.0
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": False}
    with pytest.raises(sc.ScenarioError, match="Form 8959 line 4"):
        _baseline(result)
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 0}
    # The builder checks line 4 against the W-2s where an owner has earnings
    # or it computed the form: there a job Medicare does not cover is a real
    # 0. A loss leaves the 0 unchecked.
    rows = _single_owner(195000, 195000, 0)["rows"]
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0, "by_owner": rows}
    for earnings, computed, box_5 in ((0, None, {}), (None, None, {}), (0, 2025, {"medicare_wages": 0}),
                                      (4617.5, None, {"medicare_wages": 0})):
        rows["primary"]["net_earnings"] = earnings
        result["form_8959_additional_medicare"]["computed_tax_year"] = computed
        owner_se = _baseline(result)["owner_se"]
        assert {k: v for k, v in owner_se.items() if k == "medicare_wages"} == box_5


@pytest.mark.parametrize("cut, shown", [(-165000, True), (-1000, False)])
def test_the_report_says_what_line_10_a_cut_lost(cut, shown):
    result, profile, law = _roth_return("Single")
    result["form_1040"]["line_10_adjustments"] = 7000
    today = datetime.date(2026, 12, 21)
    r = sc.build_report(_booked(result), profile, law, 2026, "a", {"wages": cut}, None, today)
    text = sc.render_markdown(r)
    assert ("$7,000.00 of line 10 is priced as lost" in text) is shown
    # A step stacked on the cut still prices the return's compensation.
    base = json.loads(json.dumps(sc._report_to_dict(r)))
    more = sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, base, today)
    assert more.scenario_outcome.line_10_lost == (7000 if shown else 0)
    assert more.diff.delta_agi == 1000


@pytest.mark.parametrize(("legacy", "deltas"), [
    # The finding: a 50,000 business the spouse with no W-2 earns has line
    # 8d 0, so 46,175 x .153 = 7,064.77 of SE tax; the household's 165,000
    # of box 1 as line 8d priced 2,715.48, 4,349.29 too little.
    (False, {"self_employment_net": 50000}),
    # Either spouse may own the business: 1,000 of wages to its owner uses
    # 1,000 of its owner's 11,100 of room, to the other spouse none.
    (True, {"wages": 1000}),
])
def test_a_joint_change_without_owner_rows_refuses(legacy, deltas):
    """A joint return with no Schedule SE owner rows kept main's rule, the
    household's box 1 as line 8d, which spends Social Security room that
    belongs to the other spouse's wages."""
    result, profile, law = _roth_return()
    result["w2_summary"] = {"box_3_ss_wages": 165000}
    if legacy:
        _legacy_schedule_c(result)
    with pytest.raises(ValueError, match="owner allocation"):
        sc.build_report(_booked(result), profile, law, 2026, "b", dict(deltas), None, datetime.date(2026, 12, 21))


def test_a_new_joint_business_stacked_in_steps_is_priced_whole():
    # 300 + 300: either step alone is 277.05 of earnings, under line 4c's
    # 400, but the stack's 600 x .9235 = 554.10 is not, and owes 84.78.
    result, profile, law = _roth_return()
    result["w2_summary"] = {"box_3_ss_wages": 165000}
    today, step = datetime.date(2026, 12, 21), {"self_employment_net": 300}
    first = sc.build_report(_booked(result), profile, law, 2026, "a", step, None, today)
    assert first.scenario_outcome.se_tax == 0
    base = json.loads(json.dumps(sc._report_to_dict(first)))
    assert sc.build_report(_booked(result), profile, law, 2026, "b", step, base, today).scenario_outcome.se_tax == 84.78


@pytest.mark.parametrize("deltas", [
    {"wages": 10000}, {"wages": -2000},
    # 300 x .9235 = 277.05, under line 4c's 400 whichever spouse earns it.
    {"self_employment_net": 300},
    {"self_employment_net": -5000},
])
def test_a_joint_change_without_owner_rows_no_allocation_can_move_prices(deltas):
    """With no rows, line 8d may be anything from 0 to the household's box 1,
    but no owner reaches line 4c's threshold with the whole change, so SE
    tax is 0 every way and only AGI moves, by the change itself."""
    result, profile, law = _roth_return()
    report = sc.build_report(_booked(result), profile, law, 2026, "a", deltas, None,
                             datetime.date(2026, 12, 21))
    assert report.base_outcome.se_tax == report.scenario_outcome.se_tax == 0
    assert report.diff.delta_agi == sum(deltas.values())
    # No owner rows, so ss_wages would refuse: the raise caveat must not offer it.
    assert "`ss_wages`" not in sc.render_markdown(report)


def test_a_single_return_without_owner_rows_keeps_its_own_box_1():
    """A single filer's box 1 is their own, so main's proxy stands: line 8d
    165,000, room 11,100 x .124 = 1,376.40, Medicare 46,175 x .029 =
    1,339.08, SE tax 2,715.48."""
    result, profile, law = _roth_return("Single")
    report = sc.build_report(_booked(result), profile, law, 2026, "a", {"self_employment_net": 50000},
                             None, datetime.date(2026, 12, 21))
    assert report.scenario_outcome.se_tax == 2715.48


def _medicare_case(wages, covered):
    # Box 5 = box 1, recorded on Form 8959 line 4: with 55,410 of SE
    # earnings and no line 4, box 5 could be no more than 144,590.
    owner_se = dict(_single_owner(wages, covered, 60000), medicare_wages=wages)
    return {"wages": wages, "self_employment_net": 60000, "owner_se": owner_se}


def test_a_stated_ss_wages_that_box_5_could_follow_either_way_refuses():
    """Form 8959 Part I taxes box 5 over the threshold; Part II taxes SE
    earnings over what is left of it. Box 1 = box 5 = 260,000, box 3 at the
    176,100 base, 55,410 of SE earnings, single threshold 200,000. A
    deferral leaves box 5: (260,000 - 200,000) x .009 = 540 + 55,410 x
    .009 = 498.69, 1,038.69. Box 5 down with box 1 gives 40,000 x .009 =
    360 + 498.69 = 858.69, a saving of 180.00 the deferral does not have.
    A pay cut above the base moves box 5 and not box 3, so neither key says
    which; it refuses."""
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    with pytest.raises(ValueError, match="box 5"):
        compute_scenario(_medicare_case(260000, 176100), {"wages": -20000, "ss_wages": 0}, **kw)


@pytest.mark.parametrize(("wages", "covered", "change", "additional"), [
    # 80,000 or 100,000 of box 5 plus 55,410 stays under 200,000 either way.
    (100000, 100000, {"wages": -20000, "ss_wages": 0}, 0.0),
    # Box 5 260,000 - 20,000 by either key: 40,000 x .009 = 360 + 498.69.
    (260000, 176100, {"wages": -20000, "ss_wages": -20000}, 858.69),
    # 280,000 by either key: 80,000 x .009 = 720 + 498.69.
    (260000, 176100, {"wages": 20000, "ss_wages": 20000}, 1218.69),
])
def test_a_stated_ss_wages_no_box_5_reading_can_move_prices(wages, covered, change, additional):
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    out = compute_scenario(_medicare_case(wages, covered), change, **kw)
    assert out["additional_medicare"] == additional


def test_offsetting_stacked_wage_changes_cannot_hide_a_cut():
    """Round 7: box 1 = box 3 = 170,000 and a 10,000 Schedule C loss. A
    15,000 raise and a 15,000 cut each priced (no SE earnings to move),
    and a later step making the business a 60,000 profit read line 8d at
    170,000 (a pay cut, SE tax 2,363.29) where a deferral leaves 185,000
    (1,606.89). Round 8: after offsetting changes without ss_wages, a
    stated ss_wages=0 switched the reading. Now the cut, the switch and the
    profit each refuse on the raise; the profit with the raise in one step
    reads line 8d 185,000: 55,410 x .029 = 1,606.89."""
    result, profile, law = _roth_return("Single")
    _single_schedule_c(result, 170000, -10000, 0)
    for second in ({"wages": -15000}, {"ss_wages": 0},
                   {"self_employment_net": 70000, "ss_wages": 0}, {"self_employment_net": 70000}):
        with pytest.raises(ValueError, match=STACK_REFUSAL):
            _stack(result, profile, law, {"wages": 15000}, second)
    whole = _stack(result, profile, law, {"wages": 15000, "self_employment_net": 70000})
    assert whole.scenario_outcome.se_tax == 1606.89


def test_box_5_readings_cannot_cancel_across_a_stack():
    """Round 8: Medicare wages 180,000 (Form 8959 line 4), box 3 at the
    176,100 base, no business. A 10,000 raise with ss_wages=0 prices:
    190,000 or 180,000 of box 5 stays under 200,000. A 10,000 cut with
    ss_wages=0 on it would bring box 1 back while box 5 is 180,000 or
    190,000, and a later 35,000 profit (32,322.50 of SE earnings) puts
    those 22,322.50 x .009 = 200.90 or 12,322.50 x .009 = 110.90 apart.
    The cut and the profit refuse on the raise."""
    result, profile, law = _roth_return("Single")
    result["form_1040"].update(line_1a_wages=180000, line_1z_total_wages=180000)
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0,
                             "by_owner": _single_owner(180000, 176100, 0)["rows"]}
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 180000}
    raised = _stack(result, profile, law, {"wages": 10000, "ss_wages": 0})
    assert raised.scenario_outcome.additional_medicare == 0
    for second in ({"wages": -10000, "ss_wages": 0}, {"self_employment_net": 35000}):
        with pytest.raises(ValueError, match=STACK_REFUSAL):
            _stack(result, profile, law, {"wages": 10000, "ss_wages": 0}, second)


def test_a_base_saved_by_version_1_refuses_to_stack():
    """Version 1 stacks could net a raise against a cut, so their wages
    can hide the change the stack rule reads."""
    result, profile, law = _roth_return("Single")
    first = _stack(result, profile, law, {"ira_distribution": 1000})
    saved = json.loads(json.dumps(sc._report_to_dict(first)))
    sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, saved,
                    datetime.date(2026, 12, 21))
    saved["anchor"]["income_version"] = 1
    with pytest.raises(sc.ScenarioError, match="wage changes"):
        sc.build_report(_booked(result), profile, law, 2026, "b", {"ira_distribution": 1000}, saved,
                        datetime.date(2026, 12, 21))


def _recorded_medicare(wages, business, medicare_wages=None):
    case = {"wages": wages, "self_employment_net": business,
            "owner_se": _single_owner(wages, min(wages, 176100), business)}
    if medicare_wages is not None:
        case["owner_se"]["medicare_wages"] = medicare_wages
    return case


@pytest.mark.parametrize(("wages", "business", "medicare_wages", "change", "outcome"), [
    # Form 8959 is .009 x (box 5 + SE earnings - 200,000) once that is
    # positive: Part I taxes box 5 over the threshold, Part II the SE
    # earnings over what box 5 leaves of it (lines 1-7, 8-13). Box 1
    # 180,000, Schedule C 20,000 (18,470 of SE earnings), a 5,000 cut with
    # ss_wages=0. On box 1, 175,000 or 180,000 + 18,470 stays under 200,000
    # either way. Line 4 records 205,000: a deferral leaves it, 223,470 -
    # 200,000 = 23,470 x .009 = 211.23; box 5 down with box 1, 200,000 ->
    # 18,470 x .009 = 166.23. 45.00 apart, so it refuses.
    (180000, 20000, 205000, {"wages": -5000, "ss_wages": 0}, "box 5"),
    # Line 4 181,000: 176,000 or 181,000 + 18,470 stays under 200,000.
    (180000, 20000, 181000, {"wages": -5000, "ss_wages": 0}, 0.0),
    # No Form 8959 recorded: the builder derives one whenever box 5 + SE
    # earnings exceed the threshold, so box 5 is at most 200,000 - 55,410
    # = 144,590 (Schedule C 60,000). A raise box 3 does not count: 154,590
    # or 144,590 + 55,410 is 210,000 (90.00) or 200,000 (0). On box 1,
    # 110,000 or 100,000 + 55,410 is under it; the bound refuses.
    (100000, 60000, None, {"wages": 10000, "ss_wages": 0}, "box 5"),
    # A 20,000 deferral at that bound: 124,590 or 144,590 + 55,410 is at
    # most 200,000, 0 every way.
    (100000, 60000, None, {"wages": -20000, "ss_wages": 0}, 0.0),
    # A Schedule C loss: no Form 8959 says nothing of box 5 then, and a
    # change that makes it a 60,000 profit reads box 5 two ways at 260,000:
    # 240,000 or 260,000 + 55,410, 180.00 apart.
    (100000, -10000, None, {"wages": -20000, "ss_wages": 0, "self_employment_net": 70000},
     "box 5"),
])
def test_form_8959_readings_start_from_the_recorded_medicare_wages(
        wages, business, medicare_wages, change, outcome):
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    case = _recorded_medicare(wages, business, medicare_wages)
    if isinstance(outcome, str):
        with pytest.raises(ValueError, match=outcome):
            compute_scenario(case, change, **kw)
    else:
        assert compute_scenario(case, change, **kw)["additional_medicare"] == outcome


@pytest.mark.parametrize(("change", "after"), [
    # Round 10: box 5 down 30,000 or 40,000 stays under, 0 either way.
    ({"wages": -30000, "ss_wages": -40000}, 0.0),
    # A 5,000 raise from that bound: line 10 195,765, line 11 4,235, line
    # 12 9,235 - 4,235 = 5,000 x .009 = 45.00 (box 1 read 308.11).
    ({"wages": 5000}, 45.0),
])
def test_a_baseline_with_no_form_8959_owes_no_additional_medicare(change, after):
    """Single, box 1 220,000, Schedule C 10,000: 9,235 of SE earnings, no
    Form 8959 recorded. The builder derives one whenever box 5 + SE
    earnings exceed 200,000, so box 5 is at most 190,765: Part I line 6 is
    0, Part II line 11 is at least 9,235 and line 12 is 0. Box 1 read the
    baseline as 29,235 x .009 = 263.11 owed, and reported it saved."""
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    case = _recorded_medicare(220000, 10000)
    assert compute_scenario(case, {}, **kw)["additional_medicare"] == 0.0
    assert compute_scenario(case, change, **kw)["additional_medicare"] == after


def test_a_loss_only_owner_row_leaves_box_5_unbounded():
    """Single, box 1 = box 5 = 260,000, line 8d 176,100, a 5,000 Schedule C
    loss and no Form 8959 line 4. With no SE earnings the builder derives
    no Form 8959 at any box 5, so nothing caps box 5 at the threshold:
    (260,000 - 200,000) x .009 = 540.00, and a 30,000 pay cut leaves 30,000 x
    .009 = 270.00, saving 270.00. Capped at 200,000 both read 0."""
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000,
              addl_medicare_rate=0.009)
    case = {"wages": 260000, "self_employment_net": -5000,
            "owner_se": _single_owner(260000, 176100, -5000)}
    assert compute_scenario(case, {}, **kw)["additional_medicare"] == 540.0
    assert compute_scenario(case, {"wages": -30000, "ss_wages": -30000}, **kw)["additional_medicare"] == 270.0


@pytest.mark.parametrize("line_4", [None, 210000])
def test_an_unexplained_wages_cut_claims_no_additional_medicare_saving(line_4):
    """Single, box 1 195,000, box 5 210,000, a 5,000 Schedule C loss: 10,000
    x .009 = 90.00. A 10,000 larger deferral leaves box 5, so it saves none
    of the 90; the same cut stated as pay (box 3 too) saves all of it."""
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000, addl_medicare_rate=0.009)
    box_1 = 195000 if line_4 else 210000
    owner = _single_owner(box_1, 176100, -5000)
    if line_4:
        owner["medicare_wages"] = line_4
    case = {"wages": box_1, "self_employment_net": -5000, "owner_se": owner}
    for delta, tax in (({}, 90.0), ({"wages": -10000}, 90.0), ({"wages": -10000, "ss_wages": -10000}, 0.0),
                       ({"wages": 10000}, 180.0)):
        assert compute_scenario(case, delta, **kw)["additional_medicare"] == tax


_SEP_KW = dict(deduction=15750, cg_zero_limit=48350, cg_fifteen_limit=533400, ss_wage_base=176100, brackets=[
    {"min": 0, "max": 11925, "rate": .10}, {"min": 11925, "max": 48475, "rate": .12},
    {"min": 48475, "max": 103350, "rate": .22}, {"min": 103350, "max": None, "rate": .24}])


def _sep_return(own_qbi, held=18000):
    # Single, Schedule C 100,000, half the SE tax 7,064.77.
    result = {"meta": {"filing_status": "Single"},
              "schedule_c": {"line_31_net": 100000, "activities": [{"line_31_net": 100000}]},
              "form_1040": {"line_8_schedule1_other": 100000, "line_10_adjustments": 7064.77 + held},
              "schedule_se": {"schedule_1_line_15_deductible_se_tax": 7064.77},
              "form_8995_qbi": {"line_1_schedule_c_total_qbi": own_qbi}}
    return _baseline(result)


@pytest.mark.parametrize(("own_qbi", "qbi_0", "qbi_40"), [
    # The whole 18,000 is a SEP: QBI 74,935.23, 20% = 14,987.05. At $0 the
    # cap binds, (74,935.23 - 15,750) x 20% = 11,837.05; at 40,000 it is
    # 19,837.05 and QBI binds. The form in whole dollars says the same.
    (74935.23, 11837.05, 14987.05), (74935, 11837.05, 14987.05),
    # None of it is (an IRA deduction): 92,935.23 x 20% = 18,587.05.
    (92935.23, 11837.05, 18587.05),
    # 8,000 of it is: 84,935.23 x 20% = 16,987.05.
    (84935.23, 11837.05, 16987.05)])
def test_added_income_earns_no_qbi_on_a_sep_deduction(own_qbi, qbi_0, qbi_40):
    inputs = _sep_return(own_qbi)
    assert compute_scenario(inputs, {}, **_SEP_KW)["qbi_deduction"] == qbi_0
    after = compute_scenario(inputs, {"ira_distribution": 40000}, **_SEP_KW)
    assert after["qbi_deduction"] == qbi_40
    # A stacked base keeps the split of the return, not of its own profit.
    stacked = dict(inputs, self_employment_net=120000)
    whole = compute_scenario(inputs, {"self_employment_net": 20000, "ira_distribution": 40000}, **_SEP_KW)
    assert compute_scenario(stacked, {"ira_distribution": 40000}, **_SEP_KW)["qbi_deduction"] == whole["qbi_deduction"]


def test_a_business_cut_refuses_where_line_10_holds_its_own_deduction():
    # The SEP limit falls with earnings: closing the business while keeping
    # the 18,000 took it off income that no longer had any.
    sep = _sep_return(74935.23)
    for change in (-1000, -100000):
        with pytest.raises(ValueError, match=r"\$18,000.00 of line 10 is its own"):
            compute_scenario(sep, {"self_employment_net": change}, **_SEP_KW)
    # A raise leaves room for it, and a cut on a base raised above the return
    # stays at or above the earnings it was deducted against.
    assert compute_scenario(sep, {"self_employment_net": 1000}, **_SEP_KW)
    assert compute_scenario(dict(sep, self_employment_net=120000), {"self_employment_net": -20000}, **_SEP_KW)
    # An IRA deduction is not the business's, nor is a whole-dollar rounding.
    for own_qbi in (92935.23, 92935):
        closed = compute_scenario(_sep_return(own_qbi), {"self_employment_net": -100000, "wages": 60000}, **_SEP_KW)
        assert closed["agi"] == 42000


@pytest.mark.parametrize(("covered_half", "own_qbi", "held"), [
    # Box 1 150,000 leaves 26,100 of room under 176,100, so box 1 gives a half
    # of 1,618.20 + 1,339.08 = 2,957.28. Box 3 of 173,500 leaves 2,600: 161.20
    # + 1,339.08 = 1,500.28 was filed, and 98,499.72 is all of the QBI.
    (1500.28, 98499.72, 0),
    # The same with 5,000 of the business's health premiums on line 10.
    (1500.28, 93499.72, 5000),
    # A partner's share in the filed half: box 1's is the Schedule C's own.
    (4000, 97042.72, 0)])
def test_the_split_reads_the_filed_se_deduction_without_owner_rows(covered_half, own_qbi, held):
    from agents.lib.tax_computations import _held_trade_deductions
    result = {"meta": {"filing_status": "Single"}, "schedule_c": {"line_31_net": 100000},
              "form_1040": {"line_1z_total_wages": 150000, "line_8_schedule1_other": 100000,
                            "line_10_adjustments": covered_half + 7500},
              "schedule_se": {"schedule_1_line_15_deductible_se_tax": covered_half},
              "form_8995_qbi": {"line_1_schedule_c_total_qbi": own_qbi}}
    inputs = _baseline(result)
    assert _held_trade_deductions(inputs, 7500, 0, 176100, None) == pytest.approx(held, abs=0.02)
    assert compute_scenario(inputs, {"ira_distribution": 1000}, **_SEP_KW)


@pytest.mark.parametrize(("own_qbi", "refuses"), [(0, True), (1, True), (400, False)])
def test_a_raise_refuses_where_the_profit_capped_the_health_deduction(own_qbi, refuses):
    # Schedule C 8,000, half the SE tax 565.18. 12,000 of premiums are limited
    # to 7,434.82, which leaves no QBI, and a 4,000 raise would lift that by
    # 3,717.41. 400 of QBI left says the premiums were paid in full.
    held = 7434.82 - own_qbi
    inputs = _baseline({
        "meta": {"filing_status": "Single"},
        "schedule_c": {"line_31_net": 8000, "activities": [{"line_31_net": 8000}]},
        "form_1040": {"line_1z_total_wages": 60000, "line_8_schedule1_other": 8000, "line_10_adjustments": 565.18 + held},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 565.18},
        "form_8995_qbi": {"line_1_schedule_c_total_qbi": own_qbi}})
    assert compute_scenario(inputs, {"ira_distribution": 4000}, **_SEP_KW)["agi"] == pytest.approx(64000 + own_qbi, abs=0.01)
    if refuses:
        with pytest.raises(ValueError, match="This raises the business"):
            compute_scenario(inputs, {"self_employment_net": 4000}, **_SEP_KW)
    else:
        assert compute_scenario(inputs, {"self_employment_net": 4000}, **_SEP_KW)
    with pytest.raises(ValueError, match="This cuts the business"):
        compute_scenario(inputs, {"self_employment_net": -4000}, **_SEP_KW)


@pytest.mark.parametrize(("activities", "refuses"), [([5000, 40000], True), ([45000], False), (None, True)])
def test_a_raise_refuses_where_one_of_two_businesses_may_cap_its_deduction(activities, refuses):
    # 45,000 of profit, half the SE tax 3,179.15 and 4,600 of premiums leave
    # 37,220.85 of QBI. With two businesses that total cannot say whether the
    # 5,000 one capped its own premiums, or which one the raise belongs to.
    schedule_c = {"line_31_net": 45000}
    if activities:
        schedule_c["activities"] = [{"line_31_net": net} for net in activities]
    inputs = _baseline({
        "meta": {"filing_status": "Single"}, "schedule_c": schedule_c,
        "form_1040": {"line_8_schedule1_other": 45000, "line_10_adjustments": 7779.15},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 3179.15},
        "form_8995_qbi": {"line_1_schedule_c_total_qbi": 37220.85}})
    assert compute_scenario(inputs, {"ira_distribution": 5000}, **_SEP_KW)
    if refuses:
        with pytest.raises(ValueError, match=r"raises the business, and \$4,600.00") as refusal:
            compute_scenario(inputs, {"self_employment_net": 5000}, **_SEP_KW)
        # Only a return that lists no business can clear it by listing one.
        assert ("list it in schedule_c.activities" in str(refusal.value)) is not bool(activities)
    else:
        assert compute_scenario(inputs, {"self_employment_net": 5000}, **_SEP_KW)


@pytest.mark.parametrize(("deduction", "activities", "refuses"), [
    # One spouse's 50,000 loss hides the other's 50,000 profit, whose SE tax
    # is 46,175 x .153 = 7,064.78: the filed half shows it, or the rows do.
    (3532.39, None, True), (None, [50000, -50000], True),
    # 400 x .9235 = 369.40 is under line 4c's 400 whoever earned it.
    (None, [400, -400], False), (None, None, False), (0, None, False)])
def test_a_joint_loss_does_not_hide_the_other_spouses_se_tax(deduction, activities, refuses):
    schedule_c = {"line_31_net": 0}
    if activities:
        schedule_c["activities"] = [{"line_31_net": net} for net in activities]
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": schedule_c,
        "form_1040": {"line_1z_total_wages": 60000, "line_10_adjustments": deduction or 0},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": deduction}})
    assert compute_scenario(inputs, {"ira_distribution": 1000}, **_SEP_KW)["se_tax"] == 0
    if refuses:
        with pytest.raises(ValueError, match="owner allocation"):
            compute_scenario(inputs, {"wages": 100000}, **_SEP_KW)
    else:
        assert compute_scenario(inputs, {"wages": 100000}, **_SEP_KW)["se_tax"] == 0


def test_a_small_joint_profit_with_no_business_listed_still_counts():
    # 300 owes no SE tax, and 300 + 200 = 500 x .9235 = 461.75 does.
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 300},
        "form_1040": {"line_1z_total_wages": 60000, "line_8_schedule1_other": 300},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 0}})
    assert compute_scenario(inputs, {"self_employment_net": 100}, **_SEP_KW)["se_tax"] == 0
    with pytest.raises(ValueError, match="owner allocation"):
        compute_scenario(inputs, {"self_employment_net": 200}, **_SEP_KW)


@pytest.mark.parametrize("joint", [False, True])
def test_a_step_undone_on_a_stack_is_the_return_again(joint):
    # 98,765.43 + 1,000.37 - 1,000.37 is 98,765.43000000001 in floats, which
    # read as a business raise nobody could allocate. Half the SE tax is
    # 91,209.87 x .153 / 2 = 6,977.56, and 5,000 is a SEP.
    assert 99765.80 - 1000.37 != 98765.43
    row = {"schedule_c_net_subject_to_se": 98765.43, "other_net_profit": 0, "line_8d_social_security_wages": 0}
    inputs = _baseline({
        "meta": {"filing_status": "MFJ" if joint else "Single"},
        "schedule_c": {"line_31_net": 98765.43, "activities": [{"line_31_net": 98765.43}]},
        "form_1040": {"line_8_schedule1_other": 98765.43, "line_10_adjustments": 11977.56},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 6977.56, "by_owner": {"primary": row}},
        "form_8995_qbi": {"line_1_schedule_c_total_qbi": 86787.87}})
    whole = compute_scenario(inputs, {}, **_SEP_KW)
    for net, step in ((99765.80, -1000.37), (97765.06, 1000.37)):
        assert compute_scenario(dict(inputs, self_employment_net=net), {"self_employment_net": step}, **_SEP_KW) == whole


@pytest.mark.parametrize("joint", [False, True])
@pytest.mark.parametrize(("net", "wages"), [
    (40000.30000000001, 60000), (40000.29999999999, 60000), (40000.30, 60000.10000000001), (40000.30, 60000.09999999999)])
def test_a_float_residue_on_the_return_is_no_change(joint, net, wages):
    # A summed line 31 or line 1z may carry one, and the builder compares
    # cents. Line 8d leaves 26,100 of the wage base, so half the SE tax is
    # (26,100 x .124 + 36,940.28 x .029) / 2 = 2,153.83.
    def priced(net, wages):
        row = {"schedule_c_net_subject_to_se": 40000.30, "other_net_profit": 0, "line_8d_social_security_wages": 150000}
        inputs = _baseline({
            "meta": {"filing_status": "MFJ" if joint else "Single"},
            "schedule_c": {"line_31_net": net, "activities": [{"line_31_net": net}]},
            "form_1040": {"line_1z_total_wages": wages, "line_8_schedule1_other": 40000.30, "line_10_adjustments": 7153.83},
            "schedule_se": {"schedule_1_line_15_deductible_se_tax": 2153.83, "by_owner": {"primary": row}},
            "form_8995_qbi": {"line_1_schedule_c_total_qbi": 32846.47}})
        return compute_scenario(inputs, {"ira_distribution": 1000}, **_SEP_KW)
    assert priced(net, wages) == priced(40000.30, round(wages, 2))


@pytest.mark.parametrize("wages", [60000.10000000001, 60000.09999999999])
def test_a_wage_residue_without_owner_rows_is_no_joint_change(wages):
    inputs = _baseline({
        "meta": {"filing_status": "MFJ"}, "schedule_c": {"line_31_net": 40000},
        "form_1040": {"line_1z_total_wages": wages, "line_8_schedule1_other": 40000, "line_10_adjustments": 2825.91},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": 2825.91}})
    assert compute_scenario(inputs, {"ira_distribution": 1000}, **_SEP_KW)["se_tax"] == 5651.82


@pytest.mark.parametrize(("line_10", "held"), [(7064, None), (7065, None), (7065.77, None), (7066, 1.23), (7063.77, None)])
def test_a_line_10_in_whole_dollars_holds_nothing(line_10, held):
    # Half the SE tax on 100,000 is 7,064.77.
    result = {"meta": {"filing_status": "Single"}, "schedule_c": {"line_31_net": 100000},
              "form_1040": {"line_8_schedule1_other": 100000, "line_10_adjustments": line_10},
              "schedule_se": {"schedule_1_line_15_deductible_se_tax": 7064.77}}
    inputs = _baseline(result)
    assert inputs.get("held_adjustments") == held
    if held is None:
        assert compute_scenario(inputs, {"ira_distribution": 40000}, **_SEP_KW)
    result["form_1040"]["line_10_adjustments"] = 7063.76
    with pytest.raises(sc.ScenarioError, match="Review line 10"):
        _baseline(result)


def test_another_business_in_line_2_changes_nothing():
    # 8,000 of S corporation QBI beside an 18,000 SEP: the Schedule C row is
    # still 74,935.23, and line 2 is not read.
    result = {"meta": {"filing_status": "Single"}, "schedule_c": {"line_31_net": 100000},
              "form_1040": {"line_8_schedule1_other": 108000, "line_10_adjustments": 25064.77,
                            "schedule_e_k1_income": 8000},
              "schedule_se": {"schedule_1_line_15_deductible_se_tax": 7064.77},
              "form_8995_qbi": {"line_1_schedule_c_total_qbi": 74935.23, "line_2_total_qbi": 82935.23}}
    inputs = _baseline(result)
    assert compute_scenario(inputs, {"ira_distribution": 60000}, **_SEP_KW)["qbi_deduction"] == 14987.05


def _no_business_return(net, half, rows=None):
    # Single, box 1 90,000, 2,500 of student-loan interest on line 10.
    return _baseline({
        "meta": {"filing_status": "Single"}, "schedule_c": {"line_31_net": net},
        "form_1040": {"line_1z_total_wages": 90000, "line_8_schedule1_other": net,
                      "line_10_adjustments": 2500 + half},
        "schedule_se": {"schedule_1_line_15_deductible_se_tax": half, "by_owner": rows}})


@pytest.mark.parametrize("net", [0, -5000])
def test_a_business_started_in_a_scenario_owes_nothing_to_line_10(net):
    # A 20,000 profit: half the SE tax is 20,000 x .9235 x .153 / 2 =
    # 1,412.96, QBI 18,587.04, 20% = 3,717.41. The interest takes none.
    inputs = _no_business_return(net, 0)
    assert compute_scenario(inputs, {"self_employment_net": 20000 - net}, **_SEP_KW)["qbi_deduction"] == 3717.41


@pytest.mark.parametrize(("half", "rows"), [
    # Self-employment off Schedule C, with no owner row to say whose.
    (706.48, None),
    # A loss hides a spouse's profit, which a SEP may be deducted against.
    (0, {"primary": {"schedule_c_net_subject_to_se": 9000, "other_net_profit": 0, "line_8d_social_security_wages": 0},
         "spouse": {"schedule_c_net_subject_to_se": -9000, "other_net_profit": 0, "line_8d_social_security_wages": 0}})])
def test_a_zero_net_with_earnings_behind_it_leaves_the_split_unknown(half, rows):
    from agents.lib.tax_computations import _held_trade_deductions
    assert _held_trade_deductions(_no_business_return(0, half, rows), 2500, 0, 176100, None) is None


@pytest.mark.parametrize(("net", "status"), [(0, "Single"), (-5000, "Single"), (0, "MFJ")])
def test_an_se_deduction_nothing_recomputes_stays_on_line_10(net, status):
    # A partner's 7,000 half of SE tax, recorded with no owner rows and no
    # Schedule C profit: nothing prices it again, so taking it out of line 10
    # put the planning AGI 7,000 above line 11.
    result = {"meta": {"filing_status": status}, "schedule_c": {"line_31_net": net},
              "form_1040": {"line_1z_total_wages": 90000, "line_8_schedule1_other": 99000 + net,
                            "line_10_adjustments": 9500},
              "schedule_se": {"schedule_1_line_15_deductible_se_tax": 7000}}
    inputs = _baseline(result)
    assert compute_scenario(inputs, {}, **_SEP_KW)["agi"] == 90000 + 99000 + net - 9500
    # Owner rows do price it again.
    result["schedule_se"]["by_owner"] = {"primary": {
        "schedule_c_net_subject_to_se": 0, "other_net_profit": 99077.35, "line_8d_social_security_wages": 0}}
    assert _baseline(result)["held_adjustments"] == 2500


def test_health_premiums_that_use_up_the_profit_record_a_true_zero():
    # Schedule C 10,000, half the SE tax 706.48, premiums limited to
    # 9,293.52: QBI is 0 before and after a 40,000 conversion.
    result = {"meta": {"filing_status": "Single"}, "schedule_c": {"line_31_net": 10000},
              "form_1040": {"line_8_schedule1_other": 70000, "line_10_adjustments": 10000},
              "schedule_se": {"schedule_1_line_15_deductible_se_tax": 706.48},
              "form_8995_qbi": {"line_1_schedule_c_total_qbi": 0}}
    inputs = _baseline(result)
    for delta in ({}, {"ira_distribution": 40000}):
        assert compute_scenario(inputs, delta, **_SEP_KW)["qbi_deduction"] == 0


@pytest.mark.parametrize("own_qbi", [None, 60000, 95000])  # Unrecorded, and two no split of 18,000 gives.
@pytest.mark.parametrize("change", [
    {"ira_distribution": 40000}, {"ira_distribution": 1000},
    # Closing the business leaves no QBI, and takes away one the split sets.
    {"self_employment_net": -100000}])
def test_a_sep_split_nobody_recorded_refuses_every_change(own_qbi, change):
    inputs = _sep_return(own_qbi)
    # Asking to record a total that is there would send its owner in a circle.
    says = "nothing records" if own_qbi is None else "does not fit the return"
    with pytest.raises(ValueError, match=says) as refusal:
        compute_scenario(inputs, change, **_SEP_KW)
    assert "line_1_schedule_c_total_qbi" in str(refusal.value)
    with pytest.raises(ValueError):
        compute_scenario(inputs, change, **_SEP_KW)
    # The return itself is anchored to line 24, so it is no change to refuse.
    compute_scenario(inputs, {}, **_SEP_KW)


def test_an_unknown_split_with_no_business_on_either_side_prices():
    # A spouse's 9,000 loss offsets 9,000 of profit: no QBI before or after.
    inputs = _no_business_return(0, 0, {"primary": {
        "schedule_c_net_subject_to_se": 9000, "other_net_profit": 0, "line_8d_social_security_wages": 90000}})
    compute_scenario(inputs, {"ira_distribution": 1000}, **_SEP_KW)


@pytest.mark.parametrize("held", [7000, 3000])
def test_a_schedule_c_loss_is_no_deduction_held_on_line_10(held):
    # -5,000 on Schedule C and on its QBI row leaves nothing of an IRA
    # deduction to the business, whose loss was read as 5,000 of it.
    from agents.lib.tax_computations import _held_trade_deductions
    baseline = _no_business_return(-5000, 2826, {"primary": {
        "schedule_c_net_subject_to_se": -5000, "other_net_profit": 40000, "line_8d_social_security_wages": 0}})
    baseline["recorded_qbi"]["schedule_c_qbi"] = -5000
    assert _held_trade_deductions(baseline, held, 0, 176100, None) == 0.0


@pytest.mark.parametrize(("status", "line_4", "change", "saved"), [
    # Box 1 250,000 and 50,000 over the 200,000 threshold: a cut leaves box
    # 5, and a 10,000 raise adds 90.
    ("Single", None, -20000, 0.0), ("Single", None, 10000, 90.0),
    # 20,000 deferred, so box 5 is 270,000: same 90 on a raise.
    ("Single", 270000, -20000, 0.0), ("Single", 270000, 10000, 90.0),
    # Exempt pay puts box 5 at 195,000: 5,000 of the raise is over, 45.
    ("Single", 195000, 10000, 45.0),
    # 250,000 is the joint threshold; the whole raise is over it.
    ("MFJ", None, -20000, 0.0), ("MFJ", None, 10000, 90.0)])
def test_a_w2_only_wage_cut_claims_no_additional_medicare_saving(status, line_4, change, saved):
    result, profile, law = _roth_return("Single")
    profile["filing_status"] = result["meta"]["filing_status"] = status
    form = result["form_1040"]
    for key in ("line_1a_wages", "line_1z_total_wages"):
        if key in form:
            form[key] = 250000
    if line_4 is not None:
        result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": line_4}
    inputs = _baseline(result)
    assert inputs["wages"] == 250000
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000 if status == "Single" else 250000)
    before, after = (compute_scenario(inputs, d, **kw)["additional_medicare"] for d in ({}, {"wages": change}))
    assert round(after - before, 2) == saved
    # The same change in two steps, and then one the other way: a deferral on
    # a raise netted to a smaller raise, and showed a saving it does not bring.
    half = dict(inputs, wages=250000 + change / 2)
    assert compute_scenario(half, {"wages": change / 2}, **kw)["additional_medicare"] == after
    with pytest.raises(ValueError, match="Re-run from result.json"):
        compute_scenario(half, {"wages": -change}, **kw)


def test_a_w2_only_wage_cut_says_what_a_pay_cut_could_save():
    result, profile, law = _roth_return("Single")
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 250000}

    def render(deltas):
        return sc.render_markdown(sc.build_report(_booked(result), profile, law, 2026, "a", deltas, None,
                                                  datetime.date(2026, 12, 21)))
    text = render({"wages": -1000})
    assert "no Additional Medicare Tax saving is shown" in text
    # ss_wages refuses without owner rows, so the note must not offer it.
    assert "`ss_wages`" not in text and "`medicare_wages`" in text
    # Stated, there is nothing left to note, though 40,000 is still over.
    assert "no Additional Medicare Tax saving is shown" not in render({"wages": -10000, "medicare_wages": -10000})
    # A lost job, box 5 with it: 250,000 over the threshold no more.
    lost = {"wages": -165000, "medicare_wages": -250000}
    assert "no Additional Medicare Tax saving is shown" not in render(lost)
    assert _stack(result, profile, law, lost).scenario_outcome.additional_medicare == 0
    assert "no Additional Medicare Tax saving is shown" not in render({"wages": 1000})


@pytest.mark.parametrize(("rows", "change", "after"), [
    # Box 1 300,000 is box 5; 100,000 over 200,000 is 900. The job lost.
    (False, {"wages": -300000, "medicare_wages": -300000}, 0.0),
    # A 50,000 pay cut: 50,000 over, 450. A 50,000 deferral: 900.
    (False, {"wages": -50000, "medicare_wages": -50000}, 450.0),
    (False, {"wages": -50000, "medicare_wages": 0}, 900.0),
    # Owner rows: a 60,000 pay cut stays above the wage base, so box 3 does
    # not move, box 5 is 240,000, and 40,000 over is 360. The
    # 18,470 of SE earnings beside it are all over the threshold: 166.23.
    (True, {"wages": -60000, "ss_wages": 0, "medicare_wages": -60000}, 526.23)])
def test_a_stated_box_5_change_is_the_one_priced(rows, change, after):
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    if rows:
        case = _recorded_medicare(300000, 20000, 300000)
        # Without it the two readings part, and the refusal names the key.
        with pytest.raises(ValueError, match="medicare_wages"):
            compute_scenario(case, {"wages": -60000, "ss_wages": 0}, **kw)
    else:
        case = {"wages": 300000, "return_medicare": {"wages": 300000}}
        assert compute_scenario(case, {}, **kw)["additional_medicare"] == 900.0
    assert compute_scenario(case, change, **kw)["additional_medicare"] == after


@pytest.mark.parametrize("owner_rows", [True, False])
def test_form_8959_lines_1_to_3_stand_in_for_a_blank_line_4(owner_rows):
    # Box 1 165,000. Lines 1-3 add to 230,000: 30,000 over, 270, and a
    # 40,000 pay cut saves all of it. From box 1 it saved nothing.
    result, _, _ = _roth_return("Single")
    if owner_rows:
        result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0,
                                 "by_owner": _single_owner(165000, 165000, 0)["rows"]}
    form = {"line_1_medicare_wages": 225000, "line_2_unreported_tips": 5000, "line_3_form_8919_wages": 0,
            "line_4_total_medicare_wages": None}
    result["form_8959_additional_medicare"] = form
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    inputs = _baseline(result)
    assert compute_scenario(inputs, {}, **kw)["additional_medicare"] == 270.0
    cut = {"wages": -40000, "medicare_wages": -40000}
    assert compute_scenario(inputs, cut, **kw)["additional_medicare"] == 0.0
    # The template's zeros record nothing, and line 4 wins where it is there.
    source = "owner_se" if owner_rows else "return_medicare"
    result["form_8959_additional_medicare"] = dict(form, line_1_medicare_wages=0, line_2_unreported_tips=0)
    assert "medicare_wages" not in _baseline(result)[source]
    result["form_8959_additional_medicare"] = dict(form, line_4_total_medicare_wages=231000)
    assert _baseline(result)[source]["medicare_wages"] == 231000
    for bad in ("225,000", -1, True):
        result["form_8959_additional_medicare"] = dict(form, line_1_medicare_wages=bad)
        with pytest.raises(sc.ScenarioError, match="Form 8959 line 4"):
            _baseline(result)


@pytest.mark.parametrize("owner_rows", [True, False])
def test_a_lost_job_with_a_deferral_and_no_line_4_prices(owner_rows):
    # Box 1 150,000 and box 5 173,500, which no Form 8959 records: all of it
    # goes, and the tax is 0 rather than a refusal about line 4.
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    case = (_recorded_medicare(150000, 0) if owner_rows else
            {"wages": 150000, "return_medicare": {"wages": 150000}})
    out = compute_scenario(case, {"wages": -150000, "medicare_wages": -173500}, **kw)
    assert out["additional_medicare"] == 0.0


@pytest.mark.parametrize(("base", "step"), [
    ({"wages": 10000}, {"medicare_wages": -5000}), ({"medicare_wages": 0}, {"wages": 5000}),
    ({"medicare_wages": 0}, {"wages": -5000}),
    ({"medicare_wages": 0}, {"medicare_wages": 0})])
def test_a_stated_box_5_does_not_stack_on_another_wage_change(base, step):
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    case = {"wages": 300000 + base.pop("wages", 0), "return_medicare": {"wages": 300000}, **base}
    with pytest.raises(ValueError, match="Re-run from result.json"):
        compute_scenario(case, step, **kw)
    compute_scenario(case, {"ira_distribution": 1000}, **kw)


@pytest.mark.parametrize(("case", "change", "message"), [
    ({"wages": 300000, "return_medicare": {"wages": 300000, "medicare_wages": 300000}}, -300001, "below zero"),
    ({"wages": 300000}, -1000, "own wages"),
    ({"wages": 300000, "return_medicare": {"wages": 300000}, "no_threshold": True}, -1000, "/tax-setup"),
    ({"wages": 300000, "return_medicare": {"wages": 300000}}, float("nan"), "finite")])
def test_a_box_5_change_that_cannot_be_read_refuses(case, change, message):
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    if "no_threshold" in case:
        case = {key: value for key, value in case.items() if key != "no_threshold"}
        kw["addl_medicare_threshold"] = None
    with pytest.raises(ValueError, match=message):
        compute_scenario(case, {"medicare_wages": change}, **kw)


@pytest.mark.parametrize("change", [
    {"wages": 10000}, {"medicare_wages": 10000}, {"wages": 10000, "medicare_wages": 0},
    # SE earnings fill the threshold that is left over box 5.
    {"self_employment_net": 20000},
    # A cut from a box 5 that is too low can save more than shown.
    {"wages": -10000, "medicare_wages": -10000}])
@pytest.mark.parametrize("owner_rows", [True, False])
def test_a_raise_priced_from_box_1_says_box_5_can_be_higher(change, owner_rows):
    # Box 1 165,000 with a deferral in a higher box 5 can cross the 200,000
    # threshold where the box 1 reading does not.
    result, profile, law = _roth_return("Single")
    if owner_rows:
        result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0,
                                 "by_owner": _single_owner(165000, 165000, 0)["rows"]}

    def says(deltas):
        report = sc.build_report(_booked(result), profile, law, 2026, "a", deltas, None, datetime.date(2026, 12, 21))
        return "no Form 8959 line 4" in sc.render_markdown(report)
    assert says(change)
    assert not says({"ira_distribution": 10000}) and not says({"wages": -10000})
    assert not says({"self_employment_net": -10000})
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 188500}
    assert not says(change)


@pytest.mark.parametrize(("deltas", "says"), [
    # Box 5 190,000 + 20,000 is 10,000 over the threshold; + 5,000 is under.
    ({"wages": 20000}, True), ({"wages": 5000}, False), ({"wages": 20000, "medicare_wages": 0}, False),
    ({"wages": 20000, "medicare_wages": 20000}, False), ({"ira_distribution": 20000}, False)])
def test_a_raise_taxed_on_box_5_says_a_smaller_deferral_is_not(deltas, says):
    result, profile, law = _roth_return("Single")
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 190000}
    report = sc.build_report(_booked(result), profile, law, 2026, "a", deltas, None, datetime.date(2026, 12, 21))
    assert ("give `medicare_wages=0` to price one" in sc.render_markdown(report)) is says


def test_a_business_the_scenario_leaves_alone_brings_no_box_5_caveat():
    result, profile, law = _roth_return("Single")
    _legacy_schedule_c(result)
    report = sc.build_report(_booked(result), profile, law, 2026, "a", {"ira_distribution": 1000}, None,
                             datetime.date(2026, 12, 21))
    assert "no Form 8959 line 4" not in sc.render_markdown(report)


def test_form_8959_line_4_reaches_the_owner_rows():
    result, _, _ = _roth_return("Single")
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": 0,
                             "by_owner": _single_owner(165000, 165000, 0)["rows"]}
    assert "medicare_wages" not in _baseline(result)["owner_se"]
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 205000}
    assert _baseline(result)["owner_se"]["medicare_wages"] == 205000
    for bad in ("205,000", True, -1, float("nan")):
        result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": bad}
        with pytest.raises(sc.ScenarioError, match="Form 8959 line 4"):
            _baseline(result)


@pytest.mark.parametrize(("medicare_wages", "change", "before", "after"), [
    # Single, box 1 = box 3 = 150,000, Schedule C 40,000: 36,940 of SE
    # earnings. Form 8959 line 4 records 165,000 of box 5: Part I has no
    # excess, Part II taxes 36,940 - (200,000 - 165,000) = 1,940 x .009 =
    # 17.46. A 5,000 raise in box 1, 3 and 5: 6,940 x .009 = 62.46, +45.00.
    (165000, {"wages": 5000, "ss_wages": 5000}, 17.46, 62.46),
    (165000, {"wages": 5000}, 17.46, 62.46),
    # No line 4: box 1 is box 5, and 150,000 or 155,000 leaves 50,000 or
    # 45,000 of threshold over 36,940; nothing either way.
    (None, {"wages": 5000, "ss_wages": 5000}, 0.0, 0.0),
])
def test_additional_medicare_is_priced_from_the_recorded_box_5(
        medicare_wages, change, before, after):
    """Round 8: the readings check used line 4 but the tax read box 1, so a
    raise on a return over the threshold by line 4 reported no increase."""
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    case = _recorded_medicare(150000, 40000, medicare_wages)
    assert compute_scenario(case, {}, **kw)["additional_medicare"] == before
    assert compute_scenario(case, change, **kw)["additional_medicare"] == after


def test_a_recorded_box_5_below_box_1_is_the_one_read():
    """Box 1 260,000 with box 5 at 150,000 (Medicare-exempt pay): 150,000 +
    18,470 is under 200,000, so Form 8959 is 0, and a 5,000 deferral (box 5
    held or down 5,000) leaves it 0. On box 1 it read Part I 60,000 + Part
    II 18,470 = 78,470 x .009 = 706.23, and the readings 45.00 apart."""
    kw = dict(RATE_KW, ss_wage_base=176100, addl_medicare_threshold=200000)
    case = _recorded_medicare(260000, 20000, 150000)
    assert compute_scenario(case, {}, **kw)["additional_medicare"] == 0.0
    out = compute_scenario(case, {"wages": -5000, "ss_wages": 0}, **kw)
    assert out["additional_medicare"] == 0.0


def test_additional_medicare_reads_form_8959_line_4_in_the_report():
    """End to end, the first case above: SE earnings 36,940, room 176,100 -
    150,000 = 26,100 x .124 = 3,236.40 + 36,940 x .029 = 1,071.26, SE tax
    4,307.66, half 2,153.83."""
    result, profile, law = _roth_return("Single")
    _single_schedule_c(result, 150000, 40000, 2153.83)
    result["form_8959_additional_medicare"] = {"line_4_total_medicare_wages": 165000}
    report = _stack(result, profile, law, {"wages": 5000, "ss_wages": 5000})
    assert report.base_outcome.additional_medicare == 17.46
    assert report.scenario_outcome.additional_medicare == 62.46


def test_qbi_is_reduced_only_by_the_business_share_of_the_se_deduction():
    """Form 8995 reduces QBI by the SE deduction ATTRIBUTABLE to the trade,
    on a proportionate basis (Reg. §1.199A-3(b)(1)(vi)). Schedule C 50,000
    and 30,000 of other SE earnings (not QBI), no covered wages:
    80,000 x .9235 = 73,880; SS 9,161.12 + Medicare 2,142.52 = 11,303.64;
    half 5,651.82, of which 50/80 = 3,532.39 is the business's.
    QBI 20% x (50,000 - 3,532.39) = 9,293.52; the TI cap is 20% x
    (130,000 - 5,651.82 - 30,000) = 18,869.64. Line 10 keeps the whole half."""
    inputs = {"self_employment_net": 50000, "other_income": 30000, "taxable_interest": 50000,
              "owner_se": _single_owner(0, 0, 50000, other=30000)}
    out = compute_scenario(inputs, {}, ss_wage_base=176100, **RATE_KW)
    assert out["adjustments"] == 5651.82
    assert out["qbi_deduction"] == 9293.52


@pytest.mark.parametrize("bad", [["by_owner"], "by_owner"])
def test_a_malformed_schedule_se_refuses_before_rates_are_read(bad):
    result = json.loads((ROTH / "result.json").read_text())
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    result["schedule_se"] = bad
    with pytest.raises(sc.ScenarioError, match="Review Schedule SE"):
        sc._rate_kwargs(profile, law, "MFJ", result)
    with pytest.raises(sc.ScenarioError, match="Review Schedule SE"):
        sc.build_report(result, profile, law, 2026, "a", {"ira_distribution": 1000}, None,
                        datetime.date(2026, 12, 21))


def test_a_negative_schedule_se_deduction_refuses():
    """Half an SE tax is never negative. Line 10 of 1,000 less a recorded
    -600 held 1,600 of adjustments the return does not have, with or without
    a confirmed remainder (1,600 + -600 = 1,000 passes the reconciliation)."""
    result = json.loads((ROTH / "result.json").read_text())
    result["form_1040"].update(line_10_adjustments=1000)
    result["schedule_se"] = {"schedule_1_line_15_deductible_se_tax": -600}
    with pytest.raises(sc.ScenarioError, match="below zero"):
        sc.extract_baseline_inputs(result)
    result["schedule_se"]["inputs"] = {"adjustments_exclude_se_deduction": True,
                                       "remaining_adjustments": 1600}
    with pytest.raises(sc.ScenarioError, match="below zero"):
        sc.extract_baseline_inputs(result)


def _line_10_below_gross():
    """Wages 5,000 and nothing else; line 10 holds 7,000 (an HSA and an IRA
    deduction, say), so line 11 = 5,000 - 7,000 = -2,000."""
    result = json.loads((ROTH / "result.json").read_text())
    f = result["form_1040"]
    for key in ("line_2b_taxable_interest", "line_3a_qualified_dividends",
                "line_3b_ordinary_dividends", "line_7_capital_gain"):
        f[key] = 0
    result.pop("schedule_d")
    f.update(line_1a_wages=5000, line_1z_total_wages=5000, line_10_adjustments=7000,
             line_11_agi=-2000, line_24_total_tax=0)
    return result


def test_held_line_10_keeps_the_signed_agi():
    """Main held none of line 10, so its recompute sat at 5,000 and moved in
    full. Holding line 10 put it at -2,000, which the 0 floor read as 0: a
    3,000 distribution showed AGI 0 -> 1,000, and every frame carried line 11
    to -1,000 instead of 1,000. At 1,000 the 7.5% medical floor is 75, so a
    recorded 10,000 of expenses moves; at -1,000 it read as no move."""
    result = _line_10_below_gross()
    profile = json.loads((ROTH / "taxpayer_profile.json").read_text())
    law = json.loads((ROTH / "tax_law_2026.json").read_text())
    today = datetime.date(2026, 12, 21)
    r = sc.build_report(result, profile, law, 2026, "a", {"ira_distribution": 3000}, None, today)
    assert (r.base_outcome.agi, r.scenario_outcome.agi, r.diff.delta_agi) == (-2000, 1000, 3000)
    result["schedule_a"] = {"use_itemized": True, "medical_expenses": 10000}
    r = sc.build_report(result, profile, law, 2026, "a", {"ira_distribution": 3000}, None, today)
    assert r.medical_floor_may_move is True
    # Schedule A re-priced from recorded inputs (medical 20,000, mortgage
    # 20,000, line 12 = 40,000 at -2,000). At 58,000 the floor is 4,350:
    # 15,650 + 20,000 = 35,650 and taxable income 22,350. The floored frame
    # priced it at 56,000 (floor 4,200), taxable income 22,200.
    from agents.lib.tax_computations import compute_schedule_a
    sched = compute_schedule_a(-2000, "MFJ", 2026, 30000, 40400, medical_expenses=20000,
                               mortgage_interest=20000, top_bracket_income=0)
    result["schedule_a"] = sched
    result["form_1040"]["line_12_standard_deduction"] = sched["itemized_total"]
    r = sc.build_report(result, profile, law, 2026, "a", {"ira_distribution": 60000}, None, today)
    assert r.schedule_a_repriced
    assert r.scenario_outcome.taxable_income == 22350
    result["form_1040"]["line_12_standard_deduction"] = 30000
    # A binding charitable cap: -2,000 -> -1,000 keeps every cap at 0 and
    # prices; -2,000 -> 1,000 opens one and refuses.
    result["schedule_a"] = {"use_itemized": True, "charitable_carryforward": 500}
    sc.build_report(result, profile, law, 2026, "a", {"ira_distribution": 1000}, None, today)
    with pytest.raises(sc.ScenarioError, match="capped at a share of AGI"):
        sc.build_report(result, profile, law, 2026, "a", {"ira_distribution": 3000}, None, today)
