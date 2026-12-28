"""Tests for the Roth conversion ladder — agents/lib/roth_ladder.py (backlog #6)."""
import dataclasses
import datetime
import json
import math
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib import roth_ladder as rl
from agents.lib import scenario
from agents.lib.tax_computations import scenario_net_investment_income
from tests.test_return_builder import _tied_schedule_c

FIX = Path(__file__).resolve().parent / "fixtures" / "roth"
REPO = Path(__file__).resolve().parent.parent
TODAY = datetime.date(2026, 5, 26)
_PREMIUM_FIXTURE = object()


def _load(name):
    return json.loads((FIX / name).read_text())


def _build(max_amount=100000, step=10000, name="roth-ladder", tax_law=None, *,
           result=None, profile=None, premium_law=_PREMIUM_FIXTURE, **kwargs):
    return rl.build_ladder(
        _load("result.json") if result is None else result,
        _load("taxpayer_profile.json") if profile is None else profile,
        tax_law if tax_law is not None else _load("tax_law_2026.json"),
        2026, max_amount=max_amount, step=step, name=name, today=TODAY,
        premium_law=_load("tax_law_2028.json") if premium_law is _PREMIUM_FIXTURE else premium_law,
        **kwargs)


def _ws(tmp_path):
    for f in ("result.json", "taxpayer_profile.json", "tax_law_2026.json"):
        shutil.copy(FIX / f, tmp_path / f)
    return tmp_path


# --------------------------------------------------------------------------
# parse_sweep
# --------------------------------------------------------------------------

def test_parse_sweep_basic_multiples():
    assert rl.parse_sweep(50000, 10000) == [0, 10000, 20000, 30000, 40000, 50000]


def test_parse_sweep_partial_final_rung():
    # max not a step multiple → append exact max as a final rung
    assert rl.parse_sweep(25000, 10000) == [0, 10000, 20000, 25000]


def test_parse_sweep_max_zero():
    assert rl.parse_sweep(0, 5000) == [0.0]


def test_parse_sweep_step_exceeds_max_raises():
    with pytest.raises(rl.RothLadderError, match="cannot exceed"):
        rl.parse_sweep(5000, 10000)


def test_parse_sweep_nonpositive_step_raises():
    with pytest.raises(rl.RothLadderError, match="positive"):
        rl.parse_sweep(50000, 0)


def test_parse_sweep_negative_max_raises():
    with pytest.raises(rl.RothLadderError, match="non-negative"):
        rl.parse_sweep(-1, 1000)


def test_parse_sweep_too_many_rungs_raises():
    with pytest.raises(rl.RothLadderError, match="limit"):
        rl.parse_sweep(100000, 1)  # 100001 rungs


def test_parse_sweep_bool_raises():
    with pytest.raises(rl.RothLadderError, match="numeric"):
        rl.parse_sweep(True, 1000)


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------

def test_net_investment_income():
    # interest 5000 + ord div 10000 + cap gain 20000 = 35000 (excludes wages/IRA)
    inputs = {"taxable_interest": 5000, "ordinary_dividends": 10000,
              "capital_gains": 20000, "wages": 165000, "ira_distribution": 99999}
    assert scenario_net_investment_income(inputs, {}, 3000) == 35000.00
    assert scenario_net_investment_income(inputs, {"short_term_gain": 400}, 3000) == 35400.00
    # A forecast year states its own figure, and 0 is one.
    assert scenario_net_investment_income(inputs, {"net_investment_income": 0}, 3000) == 0


def test_a_net_loss_lowers_investment_income_up_to_the_yearly_limit():
    # Form 8960 line 5a is Form 1040 line 7: 3,000 a year, 1,500 on a separate return.
    inputs = {"taxable_interest": 4000, "ordinary_dividends": 0, "capital_gains": -5000}
    assert scenario_net_investment_income(inputs, {}, 3000) == 1000.00
    assert scenario_net_investment_income(inputs, {}, 1500) == 2500.00


def test_irmaa_tiers_sorted():
    law = _load("tax_law_2026.json")
    law["federal"]["irmaa"]["tiers"]["mfj"].reverse()
    tiers = rl._irmaa_tiers(law, "MFJ")
    assert [t["magi_threshold"] for t in tiers] == [212000, 266000, 334000, 400000, 750000]


def test_irmaa_tiers_malformed_threshold_raises():
    law = _load("tax_law_2026.json")
    law["federal"]["irmaa"]["tiers"]["mfj"][1]["magi_threshold"] = "bad"
    with pytest.raises(rl.RothLadderError, match="magi_threshold"):
        rl._irmaa_tiers(law, "MFJ")


def test_irmaa_tiers_malformed_surcharge_raises():
    law = _load("tax_law_2026.json")
    del law["federal"]["irmaa"]["tiers"]["mfj"][1]["annual_surcharge_per_person"]
    with pytest.raises(rl.RothLadderError, match="annual_surcharge_per_person"):
        rl._irmaa_tiers(law, "MFJ")


def test_irmaa_tiers_empty_degrades():
    assert rl._irmaa_tiers({"federal": {"irmaa": {"tiers": {"mfj": []}}}}, "MFJ") == []
    assert rl._irmaa_tiers({}, "MFJ") == []


def test_irmaa_surcharge_picks_highest_crossed_tier():
    tiers = rl._irmaa_tiers(_load("tax_law_2026.json"), "MFJ")
    assert rl._irmaa_surcharge(200000, tiers) == 0.0
    assert rl._irmaa_surcharge(220000, tiers) == 1000.0
    assert rl._irmaa_surcharge(300000, tiers) == 2800.0


# 42 USC1395r(i)(3)(C)(i)(III) has five surcharge tiers. Synthetic surcharges
# pair with the CMS2026 printed single thresholds: strict lower, inclusive top.
_STATUTE_TIERS = [{"magi_threshold":t,"annual_surcharge_per_person":s} for t,s in
                 [(109000,1000),(137000,2000),(171000,2700),(205000,2800),(500000,3600)]]


def test_irmaa_lower_tiers_start_above_their_threshold():
    assert rl._irmaa_surcharge(109000, _STATUTE_TIERS) == 0.0
    assert rl._irmaa_surcharge(109000.01, _STATUTE_TIERS) == 1000.0
    assert rl._irmaa_surcharge(205000, _STATUTE_TIERS) == 2700.0
    assert rl._irmaa_surcharge(205000.01, _STATUTE_TIERS) == 2800.0


def test_irmaa_top_tier_starts_at_its_threshold():
    assert rl._irmaa_surcharge(499999.99, _STATUTE_TIERS) == 2800.0
    assert rl._irmaa_surcharge(500000, _STATUTE_TIERS) == 3600.0


@pytest.mark.parametrize("size",[1,2,3,4,6])
def test_irmaa_partial_or_extra_table_refuses_instead_of_promoting_last_row(size):
    law=_load("tax_law_2026.json")
    rows=law["federal"]["irmaa"]["tiers"]["mfj"]
    law["federal"]["irmaa"]["tiers"]["mfj"]=(rows*2)[:size]
    with pytest.raises(rl.RothLadderError,match="complete statutory"):
        rl._irmaa_tiers(law,"MFJ")


@pytest.mark.parametrize("bad",[True,None,math.nan,math.inf,-1,0,"1000",10**1000])
@pytest.mark.parametrize("field",["magi_threshold","annual_surcharge_per_person"])
def test_irmaa_rows_refuse_nonfinite_or_invalid_numbers(field,bad):
    law=_load("tax_law_2026.json")
    law["federal"]["irmaa"]["tiers"]["mfj"][1][field]=bad
    with pytest.raises(rl.RothLadderError):
        rl._irmaa_tiers(law,"MFJ")


def test_irmaa_legacy_first_dollar_and_duplicate_rows_refuse():
    law=_load("tax_law_2026.json")
    law["federal"]["irmaa"]["tiers"]["mfj"][0]["magi_threshold"]+=1
    with pytest.raises(rl.RothLadderError,match="first-dollar"):
        rl._irmaa_tiers(law,"MFJ")
    law=_load("tax_law_2026.json")
    law["federal"]["irmaa"]["tiers"]["mfj"][1]=law["federal"]["irmaa"]["tiers"]["mfj"][0].copy()
    with pytest.raises(rl.RothLadderError,match="duplicates"):
        rl._irmaa_tiers(law,"MFJ")


def test_qss_irmaa_uses_single_and_mfs_needs_evidence():
    law=_load("tax_law_2026.json")
    assert rl._irmaa_tiers(law,"QSS")[0]["magi_threshold"]==106000
    with pytest.raises(rl.RothLadderError,match="lived-apart"):
        rl._irmaa_tiers(law,"MFS")
    assert rl._irmaa_tiers(law,"MFS",lived_apart=True)==rl._irmaa_tiers(law,"SINGLE")


@pytest.mark.parametrize("year",[2018,2019])
def test_irmaa_frozen_half_thousand_boundaries_remain_valid(year):
    # CMS2018/2019 tables retain133500; statutory five-row/top-inclusive rule
    # starts2019. Premium surcharges are synthetic, not copied current law.
    thresholds=[85000,107000,133500,160000]+([500000] if year==2019 else [])
    rows=[{"magi_threshold":t,"annual_surcharge_per_person":1000*(i+1)} for i,t in enumerate(thresholds)]
    law={"tax_year":year,"federal":{"irmaa":{"tiers":{"single":rows}}}}
    tiers=rl._irmaa_tiers(law,"SINGLE")
    assert rl._irmaa_surcharge(133500,tiers,premium_year=year)==2000
    assert rl._irmaa_surcharge(133500.01,tiers,premium_year=year)==3000
    assert rl._irmaa_surcharge(thresholds[-1],tiers,premium_year=year)==(5000 if year==2019 else 3000)
    rows[2]["magi_threshold"]+=1
    with pytest.raises(rl.RothLadderError,match="first-dollar"):
        rl._irmaa_tiers(law,"SINGLE")


def test_irmaa_2018_cohabiting_mfs_has_one_strict_row():
    # CMS2018 MFS table: no surcharge at85K; one surcharge row strictly above.
    law={"tax_year":2018,"federal":{"irmaa":{"tiers":{"mfs":[
        {"magi_threshold":85000,"annual_surcharge_per_person":4000}]}}}}
    tiers=rl._irmaa_tiers(law,"MFS",lived_apart=False)
    assert rl._irmaa_surcharge(85000,tiers,separate=True,premium_year=2018)==0
    assert rl._irmaa_surcharge(85000.01,tiers,separate=True,premium_year=2018)==4000


def test_niit_params_full_then_binary_key():
    law = {"federal": {"niit": {"rate": 0.038, "threshold": {"single": 200000, "mfj": 250000}}}}
    assert scenario._niit_params(law, "MFJ") == (250000, 0.038)
    # HOH absent in map → falls back to binary 'single'
    assert scenario._niit_params(law, "HOH") == (200000, 0.038)


def test_niit_params_missing_threshold():
    assert scenario._niit_params({}, "MFJ") == (None, 0.038)


# --------------------------------------------------------------------------
# build_ladder — anchoring + sweep
# --------------------------------------------------------------------------

def test_zero_rung_equals_line_24():
    r = _build()
    assert r.rungs[0].amount == 0
    assert r.rungs[0].total_tax == 30000.00  # result.json line_24_total_tax
    assert r.rungs[0].cumulative_cost == 0.0
    assert r.rungs[0].marginal_rate is None
    assert r.anchor["line_24"] == 30000.00


def test_rung_count_and_amounts():
    r = _build(max_amount=100000, step=10000)
    assert [x.amount for x in r.rungs] == [0, 10000, 20000, 30000, 40000,
                                           50000, 60000, 70000, 80000, 90000, 100000]


def test_total_tax_monotonic_increasing():
    r = _build()
    totals = [x.total_tax for x in r.rungs]
    assert all(b >= a for a, b in zip(totals, totals[1:]))


def test_partial_final_rung_marginal_rate_uses_actual_delta():
    # --max not a step multiple → final rung delta is $5K, not the $10K step.
    # Marginal rate must divide by the real $5K spend, not the nominal step.
    r = _build(max_amount=25000, step=10000)
    assert [x.amount for x in r.rungs] == [0, 10000, 20000, 25000]
    last, prev = r.rungs[-1], r.rungs[-2]
    expected = round((last.total_tax - prev.total_tax) / (last.amount - prev.amount), 4)
    assert last.marginal_rate == expected
    # And it must be in a sane bracket range, not diluted by /step (the old bug → ~half).
    assert last.marginal_rate >= prev.marginal_rate - 0.0001


def test_cumulative_cost_tracks_total_minus_line24():
    r = _build()
    for rung in r.rungs:
        assert rung.cumulative_cost == round(rung.total_tax - 30000.00, 2)


def test_niit_addon_grows_after_threshold_and_caps_at_nii():
    r = _build(max_amount=100000, step=10000)
    by_amt = {x.amount: x for x in r.rungs}
    assert by_amt[40000].niit_addon == 0.0          # MAGI 210000 < 250000
    assert by_amt[60000].niit_addon == 380.00       # MAGI 260000: 3.8%×10000
    assert by_amt[70000].niit_addon == 760.00       # MAGI 270000: 3.8%×20000
    # NII is 35000, so the add-on caps once exposure hits 35000 (MAGI 285000).
    assert by_amt[90000].niit_addon == 1330.00      # 3.8%×35000
    assert by_amt[100000].niit_addon == 1330.00     # capped, no further growth


# --------------------------------------------------------------------------
# threshold flags
# --------------------------------------------------------------------------

def test_niit_onset_flag_at_first_crossing_only():
    r = _build()
    onset = [x for x in r.rungs if any("NIIT" in f for f in x.flags)]
    assert len(onset) == 1
    assert onset[0].amount == 50000  # MAGI 250000 >= threshold


def test_irmaa_tier_flags_at_both_crossings():
    r = _build()
    irmaa_amounts = [x.amount for x in r.rungs if any("IRMAA" in f for f in x.flags)]
    assert irmaa_amounts == [20000, 70000]  # MAGI 220000 (>212K), 270000 (>266K)


def test_irmaa_a_rung_exactly_on_a_lower_threshold_is_not_a_crossing():
    # The fixture's first MFJ tiers are 212K and 266K over a 200K baseline,
    # so the 12K rung lands on 212K exactly: "More than", so not yet charged.
    r = _build(max_amount=24000, step=12000)
    irmaa = [c for c in r.crossings if c.kind == "irmaa"]
    assert [(c.at_amount, c.magi) for c in irmaa] == [(24000, 224000)]
    assert "MAGI > $212,000" in irmaa[0].label


def test_irmaa_a_rung_exactly_on_the_top_threshold_is_a_crossing():
    # The complete fixture's top is750K:200K baseline+550K conversion reaches it.
    r = _build(max_amount=550000, step=110000)
    irmaa = [c for c in r.crossings if c.kind == "irmaa"]
    assert (irmaa[-1].at_amount,irmaa[-1].magi)==(550000,750000)
    assert "MAGI ≥ $750,000" in irmaa[-1].label


def test_ltcg_15_to_20_flag_but_not_0_to_15():
    # Baseline taxable income (170000) is already above the 0% ceiling (96000),
    # so 0%→15% is NOT a crossing; 15%→20% (200000) trips mid-sweep.
    r = _build()
    flags_flat = [f for x in r.rungs for f in x.flags]
    assert any("15%→20%" in f for f in flags_flat)
    assert not any("0%→15%" in f for f in flags_flat)
    bump = [x for x in r.rungs if any("15%→20%" in f for f in x.flags)][0]
    assert bump.amount == 40000  # taxable income 210000 > 200000


def test_crossings_summary_has_all_kinds():
    r = _build()
    kinds = {c.kind for c in r.crossings}
    assert kinds == {"irmaa", "ltcg_15_20", "niit"}


def test_irmaa_crossing_cost_is_incremental_over_previous_tier():
    # Two tiers crossed in the sweep: $1,000 then $2,800 cumulative. The crossings must
    # report the INCREMENT each ($1,000 then $1,800) so the list sums to the $2,800 total.
    r = _build()
    irmaa = [c for c in r.crossings if c.kind == "irmaa"]
    assert [c.est_annual_cost for c in irmaa] == [1000.00, 1800.00]


def test_irmaa_two_tiers_in_one_rung_still_incremental():
    # A single huge rung crosses both tiers at once; each still reports its increment.
    r = _build(max_amount=100000, step=100000)
    irmaa = [c for c in r.crossings if c.kind == "irmaa"]
    assert len(irmaa) == 2
    assert [c.est_annual_cost for c in irmaa] == [1000.00, 1800.00]
    assert sum(c.est_annual_cost for c in irmaa) == 2800.00  # total surcharge at top


def test_niit_onset_cost_is_full_exposure_not_zero():
    # Onset lands at the exact threshold (excess $0), but the reported cost must be the
    # fully-phased-in annual NIIT (3.8% × baseline NII = 0.038 × 35000 = 1330), not $0.
    r = _build()
    niit = [c for c in r.crossings if c.kind == "niit"]
    assert len(niit) == 1
    assert niit[0].est_annual_cost == 1330.00


def test_ltcg_crossings_have_no_dollar_cost():
    r = _build()
    for c in r.crossings:
        if c.kind.startswith("ltcg"):
            assert c.est_annual_cost is None


def test_modeled_flags_true_with_full_fixture():
    r = _build()
    assert r.niit_modeled is True
    assert r.irmaa_modeled is True


def test_niit_not_modeled_renders_banner():
    law = _load("tax_law_2026.json")
    law["federal"]["niit"]["threshold"] = {}
    r = _build(tax_law=law)
    assert r.niit_modeled is False
    md = rl.render_markdown(r)
    assert "NIIT NOT MODELED" in md


def test_irmaa_not_modeled_renders_banner():
    law = _load("tax_law_2028.json")
    law["federal"]["irmaa"]["tiers"]["mfj"] = []
    r = _build(premium_law=law)
    assert r.irmaa_modeled is False
    assert "IRMAA not modeled for premium year 2028" in rl.render_markdown(r)


def test_no_crossings_note_names_unmodeled_thresholds():
    # Tiny sweep that trips nothing + NIIT unmodeled → the "none tripped" line must say so.
    law = _load("tax_law_2026.json")
    law["federal"]["niit"]["threshold"] = {}
    law["federal"]["irmaa"]["tiers"]["mfj"] = []
    r = _build(max_amount=1000, step=1000, tax_law=law)
    md = rl.render_markdown(r)
    assert "not modeled" in md.lower()


# --------------------------------------------------------------------------
# graceful degradation
# --------------------------------------------------------------------------

def test_degrade_without_irmaa_tiers():
    r = _build(premium_law=None, medicare_enrollees=1, medicare_months=[12],
               medicare_parts_b_and_d_confirmed=True)
    assert not any(c.kind == "irmaa" for c in r.crossings)
    assert not any("IRMAA" in f for x in r.rungs for f in x.flags)
    assert all(rung.medicare_premium_cost is None for rung in r.rungs)
    assert r.rungs[0].medicare_magi == 200000
    md = rl.render_markdown(r)
    assert "IRMAA not modeled for premium year 2028" in md
    assert "premium cost are not checked" in md and "more than this ladder shows" in md


@pytest.mark.parametrize("months,first,later", [([12, 12], 3600, 5000), ([12, 6], 2700, 3750)])
def test_premium_year_prices_magi_with_exempt_interest_and_enrollment(months, first, later):
    result = _load("result.json")
    result["form_1040"]["line_2a_tax_exempt_interest"] = 60000
    report = _build(result=result, medicare_enrollees=2, medicare_months=months,
                    medicare_parts_b_and_d_confirmed=True)
    # SSA POMS HI 01101.010 adds line 2a and uses the income from two years earlier.
    # TY2026 baseline MAGI of $260,000 incurs $1,000 annually per beneficiary
    # under the synthetic 2028 table. First crossing adds $1,800 per full year.
    assert report.premium_year == 2028
    # Each crossing adds the step from the tier already reached: $1,000 at $0.
    assert [(c.at_amount, c.magi, c.est_annual_cost) for c in report.crossings
            if c.kind == "irmaa"] == [(10000, 270000, 1800), (80000, 340000, 700)]
    assert [report.rungs[i].medicare_premium_cost for i in (0, 1, 8)] == [0, first, later]
    assert report.rungs[1].medicare_magi == 270000
    md = rl.render_markdown(report)
    assert "Medicare premium cost (premium year 2028)" in md
    assert "est. +$1,800/yr per beneficiary" in md


def test_income_year_table_cannot_override_future_premium_year_thresholds():
    premium = _load("tax_law_2028.json")
    for tier in premium["federal"]["irmaa"]["tiers"]["mfj"]:
        tier["magi_threshold"] += 12000
    conversion = _load("tax_law_2026.json")
    for annual_block in (conversion["federal"]["irmaa"], {"tiers": None}, {}):
        conversion["federal"]["irmaa"] = annual_block
        report = _build(tax_law=conversion, premium_law=premium)
        assert [c.at_amount for c in report.crossings if c.kind == "irmaa"] == [30000, 80000]
        assert all(rung.medicare_premium_cost is None for rung in report.rungs)


@pytest.mark.parametrize("tax_year,lookback,match", [
    (2026, 2, "premium law tax_year"),
    (2028, 1, "two-year lookback"),
    (2028, 2.0, "two-year lookback"),
])
def test_premium_law_requires_the_right_year_and_lookback(tax_year, lookback, match):
    premium = _load("tax_law_2028.json")
    premium["tax_year"] = tax_year
    premium["federal"]["irmaa"]["lookback_years"] = lookback
    # Entered enrollment asks for a premium cost: an unusable cache refuses.
    with pytest.raises(rl.RothLadderError, match=match):
        _build(premium_law=premium, medicare_enrollees=1, medicare_months=[12],
               medicare_parts_b_and_d_confirmed=True)
    # Without it the ladder still runs, IRMAA unmodeled with the reason named.
    report = _build(premium_law=premium)
    assert not report.irmaa_modeled and match in report.irmaa_note
    assert not any(c.kind == "irmaa" for c in report.crossings)
    assert "IRMAA not modeled for premium year 2028" in rl.render_markdown(report)


def test_mfs_without_lived_apart_answer_refuses_only_when_medicare_is_priced():
    profile = {**_load("taxpayer_profile.json"), "filing_status": "MFS"}
    result = _load("result.json")
    result["meta"]["filing_status"] = "MFS"
    premium = _load("tax_law_2028.json")
    premium["federal"]["irmaa"]["tiers"]["mfs"] = [
        {"magi_threshold": 106000, "annual_surcharge_per_person": 3000},
        {"magi_threshold": 394000, "annual_surcharge_per_person": 3500}]
    law = _load("tax_law_2026.json")  # synthetic MFS rates: the single schedule
    law["federal"]["filing_statuses"]["mfs"] = law["federal"]["filing_statuses"]["single"]
    with pytest.raises(rl.RothLadderError, match="taxpayer_profile.json` needs `medicare_lived_apart"):
        _build(result=result, profile=profile, tax_law=law, premium_law=premium,
               medicare_enrollees=1, medicare_months=[12], medicare_parts_b_and_d_confirmed=True)
    report = _build(result=result, profile=profile, tax_law=law, premium_law=premium)
    assert not report.irmaa_modeled and "medicare_lived_apart_all_year" in report.irmaa_note
    # Living together, the separate-return table prices end to end: tier 1 at the
    # baseline, the inclusive top tier once MAGI reaches $394,000.
    profile["medicare_lived_apart_all_year"] = False
    result["form_1040"]["line_2a_tax_exempt_interest"] = 0
    # An unpublished table asks for nothing: IRMAA is unmodeled, not refused.
    profile_unanswered = {k: v for k, v in profile.items() if k != "medicare_lived_apart_all_year"}
    unpublished = _load("tax_law_2028.json")
    unpublished["federal"]["irmaa"]["tiers"] = {key: [] for key in ("single", "mfj", "mfs")}
    report = _build(result=result, profile=profile_unanswered, tax_law=law, premium_law=unpublished,
                    medicare_enrollees=1, medicare_months=[12], medicare_parts_b_and_d_confirmed=True)
    assert not report.irmaa_modeled and "medicare_lived_apart" not in report.irmaa_note
    # Living apart reads the unmarried table, so its figures alone need the answer.
    single_only = _load("tax_law_2028.json")
    tiers = single_only["federal"]["irmaa"]["tiers"]
    tiers["single"], tiers["mfs"] = tiers["mfj"], []
    with pytest.raises(rl.RothLadderError, match="needs `medicare_lived_apart_all_year`"):
        _build(result=result, profile=profile_unanswered, tax_law=law, premium_law=single_only,
               medicare_enrollees=1, medicare_months=[12], medicare_parts_b_and_d_confirmed=True)
    report = _build(max_amount=200000, step=50000, result=result, profile=profile, tax_law=law,
                    premium_law=premium, medicare_enrollees=1, medicare_months=[12],
                    medicare_parts_b_and_d_confirmed=True)
    assert [(c.at_amount, c.est_annual_cost) for c in report.crossings if c.kind == "irmaa"] == [
        (200000, 500)]
    assert [rung.medicare_premium_cost for rung in report.rungs] == [0, 0, 0, 0, 500]
    assert "MAGI ≥ $394,000" in rl.render_markdown(report)


def _with_adjustments(adjustments=20000):
    """The fixture with a non-SE line-10 adjustment, which the keystone holds."""
    result = _load("result.json")
    form = result["form_1040"]
    form["line_10_adjustments"] = adjustments
    form["line_11_agi"] -= adjustments
    form["line_2a_tax_exempt_interest"] = 0
    return result


def test_medicare_magi_starts_from_line_11_not_the_keystone_level():
    report = _build(result=_with_adjustments(), medicare_enrollees=2, medicare_months=[12, 12],
                    medicare_parts_b_and_d_confirmed=True)
    # Line 11 $180,000 against the synthetic 2028 MFJ tiers ($212,000, $266,000):
    # the first tier needs more than $32,000 converted, the second more than $86,000.
    assert report.rungs[0].medicare_magi == 180000
    assert [(c.at_amount, c.magi) for c in report.crossings if c.kind == "irmaa"] == [
        (40000, 220000), (90000, 270000)]
    assert [report.rungs[i].medicare_premium_cost for i in (2, 3, 4, 9)] == [0, 0, 2000, 5600]
    # Every crossing reports its MAGI in the same frame; this return has no line 2a.
    assert {c.kind for c in report.crossings} >= {"irmaa", "niit", "ltcg_15_20"}
    assert all(c.magi == 180000 + c.at_amount for c in report.crossings)


def test_niit_starts_from_line_11_not_the_keystone_level():
    report = _build(result=_with_adjustments())
    # MFJ threshold $250,000 from line 11 $180,000: onset at $70,000 converted, then
    # 3.8% of the excess, capped at baseline NII ($35,000).
    niit = [c for c in report.crossings if c.kind == "niit"]
    assert [(c.at_amount, c.magi) for c in niit] == [(70000, 250000)]
    assert [report.rungs[i].niit_addon for i in (6, 7, 8, 9)] == [0, 0, 380, 760]


def test_ltcg_zero_bracket_crossing_reports_magi_from_line_11():
    result = _with_adjustments()
    form = result["form_1040"]
    for key in ("line_1a_wages", "line_1z_total_wages", "line_11_agi"):
        form[key] -= 115000  # wages $50,000, line 11 $65,000
    report = _build(result=result)
    ltcg = [c for c in report.crossings if c.kind == "ltcg_0_15"]
    assert ltcg and all(c.magi == 65000 + c.at_amount for c in ltcg)


def test_niit_baseline_reads_line_11_where_the_keystone_is_over_the_threshold():
    law = _load("tax_law_2026.json")
    law["federal"]["niit"]["threshold"]["mfj"] = 190000  # synthetic
    report = _build(tax_law=law, max_amount=30000, result=_with_adjustments())
    # Line 11 $180,000 is under the threshold although the keystone's $200,000 is
    # over it, so the baseline owes no NIIT and the conversion owes all of it.
    assert [(c.at_amount, c.magi) for c in report.crossings if c.kind == "niit"] == [(10000, 190000)]
    assert [rung.niit_addon for rung in report.rungs] == [0, 0, 380, 760]


def test_missing_line_11_refuses():
    result = _load("result.json")
    del result["form_1040"]["line_11_agi"]
    with pytest.raises(rl.RothLadderError, match="line 11"):
        _build(result=result)


def test_unrecorded_line_2a_warns_or_refuses_when_medicare_is_priced():
    # Crossings only: a banner says the tiers can come sooner.
    md = rl.render_markdown(_build())
    assert "Tax-exempt interest not recorded" in md and "higher than shown" in md
    assert "excluded savings-bond interest (Form 8815)" in md
    # A premium cost to price: refuse rather than price MAGI without line 2a.
    enrolled = {"medicare_enrollees": 1, "medicare_months": [12],
                "medicare_parts_b_and_d_confirmed": True}
    with pytest.raises(rl.RothLadderError, match="line 2a must be recorded"):
        _build(**enrolled)
    result = _load("result.json")
    result["form_1040"]["line_2a_tax_exempt_interest"] = 0
    report = _build(result=result, **enrolled)
    assert report.medicare_magi_warning is None
    assert "Tax-exempt interest not recorded" not in rl.render_markdown(report)


def test_negative_line_2a_refuses():
    result = _load("result.json")
    result["form_1040"]["line_2a_tax_exempt_interest"] = -1
    with pytest.raises(rl.RothLadderError, match="line 2a tax-exempt interest must be nonnegative"):
        _build(result=result)


def test_a_held_line_10_deduction_moves_no_level_and_is_still_named():
    # An HSA or IRA deduction lowers the plan's AGI as it lowers line 11.
    report = _build(result=_with_adjustments())
    assert report.held_adjustments == 20000
    assert "Line 10 holds $20,000 beyond half the self-employment tax" in rl.render_markdown(report)


@pytest.mark.parametrize("line_11", [0, 180000, 220000])
def test_a_return_the_ladder_does_not_reproduce_is_refused(line_11):
    # The income lines add up to 200,000. A 0 is the template's placeholder.
    result = _load("result.json")
    result["form_1040"]["line_11_agi"] = line_11
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 11"):
        _build(result=result)


def test_held_line_10_reads_the_returns_own_record_when_schedule_se_has_one():
    # The keystone's half-SE can exceed the return's and hide a held deduction;
    # Schedule SE records line 10 without its own deduction.
    result = _load("result.json")
    result["schedule_se"] = {"inputs": {"remaining_adjustments": 700,
                                        "adjustments_exclude_se_deduction": True}}
    report = _build(result=result)
    assert report.held_adjustments == 700
    assert "Line 10 holds $700 beyond half the self-employment tax" in rl.render_markdown(report)
    result["schedule_se"]["inputs"]["adjustments_exclude_se_deduction"] = False
    assert _build(result=result).held_adjustments is None


def test_held_line_10_is_named_beside_a_business_loss():
    result = _load("result.json")
    result["form_1040"].update(line_8_schedule1_other=-7000, line_10_adjustments=7000,
                               line_11_agi=186000)
    result["schedule_c"] = _tied_schedule_c(-7000)
    result["schedule_1_other_income"] = {
        "computed_tax_year": result["meta"]["tax_year"], "schedule_c_excluded_from_remaining": True,
        "remaining_income_confirmed": True,
        "remaining_income": 0, "miscellaneous_other_income": 0, "gambling_income": 0,
        "schedule_1_line_3_business_income": -7000, "total": -7000,
    }
    report = _build(result=result)
    assert report.held_adjustments == 7000
    md = rl.render_markdown(report)
    assert "Line 10 holds $7,000 beyond half the self-employment tax" in md
    assert "The recompute's AGI is" not in md


def test_non_numeric_line_10_refuses():
    result = _load("result.json")
    result["form_1040"]["line_10_adjustments"] = "n/a"
    with pytest.raises(rl.ProjectionError, match="line 10"):
        _build(result=result)


def test_line_11_of_zero_after_adjustments_is_not_a_placeholder():
    report = _build(result=_with_adjustments(adjustments=200000))
    assert report.rungs[0].agi == 0


def test_loss_year_frame_counts_the_conversion_from_below_zero():
    result = _load("result.json")
    form = result["form_1040"]
    form.update(line_8_schedule1_other=-260000, line_11_agi=-60000, line_2a_tax_exempt_interest=0)
    report = _build(max_amount=400000, step=100000, result=result)
    # The keystone floors AGI at 0; the first $60,000 still moves AGI.
    assert [rung.medicare_magi for rung in report.rungs] == [-60000, 40000, 140000, 240000, 340000]
    # A placeholder 0 in that year would lift every rung by the loss.
    form["line_11_agi"] = 0
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 11"):
        _build(result=result)


def test_confirmed_niit_addbacks_price_niit_abroad_and_move_its_onset():
    abroad = {**_load("taxpayer_profile.json"), "flags": {"lives_abroad": True}}
    plain = _build(profile=abroad, niit_magi_addbacks=0)
    assert plain.niit_modeled and plain.niit_note is None
    onset = [(c.at_amount, c.magi) for c in plain.crossings if c.kind == "niit"]
    moved = _build(profile=abroad, niit_magi_addbacks=20000)
    assert onset == [(50000, 250000)]
    assert [(c.at_amount, c.magi) for c in moved.crossings if c.kind == "niit"] == [(30000, 250000)]
    # At a 40,000 conversion the added 20,000 puts MAGI 10,000 over: 3.8% of it.
    for report, addon in ((plain, 0), (moved, 380)):
        [rung] = [r for r in report.rungs if r.amount == 40000]
        assert rung.niit_addon == addon
        assert round(rung.fed_tax_anchored + addon, 2) == rung.total_tax
    # Addbacks that put the baseline over the threshold: no onset, and the
    # $0 rung adds nothing to line 24.
    over = _build(profile=abroad, niit_magi_addbacks=60000)
    assert [c for c in over.crossings if c.kind == "niit"] == []
    assert over.rungs[0].niit_addon == 0
    with pytest.raises(rl.RothLadderError, match="NIIT MAGI addbacks must be nonnegative"):
        _build(niit_magi_addbacks=-1)


@pytest.mark.parametrize("flags,address", [
    ({"moved_abroad_this_year": True}, None),
    ({"bona_fide_territory_resident": None}, {"state": "PR"}),
])
def test_excluded_income_reads_as_the_capability_gate_reads_it(flags, address):
    profile = {**_load("taxpayer_profile.json"), "flags": {"lives_abroad": False, **flags}}
    if address is not None:
        profile["address"] = address
    report = _build(profile=profile, medicare_enrollees=1, medicare_months=[12],
                    medicare_parts_b_and_d_confirmed=True)
    assert not report.irmaa_modeled
    assert all(rung.medicare_magi is None for rung in report.rungs)


def test_living_abroad_leaves_niit_unmodeled_with_its_reason():
    report = _build(profile={**_load("taxpayer_profile.json"), "flags": {"lives_abroad": True}})
    assert not report.niit_modeled and all(rung.niit_addon == 0 for rung in report.rungs)
    md = rl.render_markdown(report)
    assert "NIIT NOT MODELED" in md and "foreign earned income exclusion" in md
    moved = _build(profile={**_load("taxpayer_profile.json"),
                            "flags": {"moved_abroad_this_year": True}})
    assert not moved.niit_modeled


def test_a_claimed_foreign_exclusion_leaves_niit_and_medicare_unmodeled():
    report = _build(profile={**_load("taxpayer_profile.json"), "flags": {
        "lives_abroad": False, "claims_foreign_earned_income_exclusion": True}})
    assert report.niit_modeled is False and report.rungs[0].medicare_magi is None
    assert "claims the foreign earned income exclusion" in rl.render_markdown(report)


def test_unanswered_lives_abroad_reads_as_possibly_abroad():
    unanswered = {**_load("taxpayer_profile.json"), "flags": {}}
    report = _build(profile=unanswered)
    assert not report.irmaa_modeled and not report.niit_modeled
    assert all(rung.medicare_magi is None for rung in report.rungs)
    assert "does not answer `lives_abroad`" in rl.render_markdown(report)
    # With a beneficiary to price, one answer is needed instead.
    with pytest.raises(rl.RothLadderError, match="needs `flags.lives_abroad`"):
        _build(profile=unanswered, medicare_enrollees=1, medicare_months=[12],
               medicare_parts_b_and_d_confirmed=True)


def test_non_boolean_residency_flag_refuses():
    with pytest.raises(rl.RothLadderError, match="lives_abroad must be true/false"):
        _build(profile={**_load("taxpayer_profile.json"), "flags": {"lives_abroad": "true"}})


@pytest.mark.parametrize("kwargs,match", [
    ({"medicare_months": [12]}, "enrollee count"),
    ({"medicare_enrollees": 2, "medicare_months": [12],
      "medicare_parts_b_and_d_confirmed": True}, "months for each"),
    ({"medicare_enrollees": 1, "medicare_months": [12]}, "confirmed Part B and D"),
    ({"medicare_enrollees": 1, "medicare_months": [13],
      "medicare_parts_b_and_d_confirmed": True}, "enrollment months"),
])
def test_medical_enrollment_invalid_inputs_refuse(kwargs, match):
    with pytest.raises(rl.RothLadderError, match=match):
        _build(**kwargs)


def test_two_medicare_enrollees_require_a_joint_return():
    result = _load("result.json")
    result["meta"]["filing_status"] = "Single"
    with pytest.raises(rl.RothLadderError, match="Two beneficiaries require a joint"):
        _build(result=result, medicare_enrollees=2, medicare_months=[12, 12],
               medicare_parts_b_and_d_confirmed=True)


@pytest.mark.parametrize("flag", ["lives_abroad", "bona_fide_territory_resident"])
def test_unrecorded_foreign_and_territory_addbacks_leave_medicare_unmodeled(flag):
    report = _build(profile={**_load("taxpayer_profile.json"),
                             "flags": {"lives_abroad": False, flag: True}},
                    medicare_enrollees=1, medicare_months=[12], medicare_parts_b_and_d_confirmed=True)
    assert not report.irmaa_modeled
    assert not any(c.kind == "irmaa" for c in report.crossings)
    assert all(rung.medicare_magi is None and rung.medicare_premium_cost is None for rung in report.rungs)
    assert "excluded income" in rl.render_markdown(report)


@pytest.mark.parametrize("flags", [
    {"has_marketplace_insurance": True},
    # Someone else can enroll a member of the tax family: Form 8962 still applies.
    {"has_marketplace_insurance": False, "has_advance_premium_credit": True},
])
def test_marketplace_coverage_warns_about_unpriced_premium_tax_credit(flags):
    report = _build(profile={**_load("taxpayer_profile.json"),
                             "flags": {"lives_abroad": False, **flags}})
    md = rl.render_markdown(report)
    assert "Form 8962" in md and "credit is not repriced" in md
    assert "Form 8962" not in rl.render_markdown(_build())


def test_degrade_without_niit_threshold():
    law = _load("tax_law_2026.json")
    law["federal"]["niit"]["threshold"] = {}
    r = _build(tax_law=law)
    assert r.niit_threshold is None
    assert all(x.niit_addon == 0.0 for x in r.rungs)
    assert not any(c.kind == "niit" for c in r.crossings)


# --------------------------------------------------------------------------
# rendering + serialization
# --------------------------------------------------------------------------

def test_render_markdown_has_sections():
    md = rl.render_markdown(_build())
    for header in ("# Roth Conversion Ladder", "## Ladder", "## Threshold crossings",
                   "## Caveats", "Federal marginal rate"):
        assert header in md


def test_render_markdown_names_the_salt_phasedown_it_holds_fixed():
    """A conversion raises modified AGI, and for an itemizer above the
    §164(b)(7)(B) threshold that lowers the SALT cap the keystone holds at the
    baseline, so a rung can cost more than shown. Said while the phasedown
    runs, and only then."""
    r = _build()
    # The fixture has no Schedule A, and a conversion only raises AGI.
    assert r.salt_cap_may_move is False
    assert "SALT cap is held at the baseline" not in rl.render_markdown(r)
    # $280,000 added back carries the $0 rung to $480,000 of MAGI, under the
    # threshold, and the top rung past it.
    result = _load("result.json")
    result["schedule_a"] = {"use_itemized": True, "salt_before_cap": 30000,
                            "modified_agi": result["form_1040"]["line_11_agi"]
                            + 280000}
    r = rl.build_ladder(result, _load("taxpayer_profile.json"),
                        _load("tax_law_2026.json"), 2026, max_amount=100000,
                        step=10000, name="roth-ladder", today=TODAY)
    assert r.salt_cap_may_move is True
    assert rl._report_to_dict(r)["salt_cap_may_move"] is True
    assert "SALT cap is held at the baseline" in rl.render_markdown(r)
    assert "SALT cap is held at the baseline" not in rl.render_markdown(
        dataclasses.replace(r, salt_cap_may_move=False))


def test_report_to_dict_roundtrips_json():
    data = rl._report_to_dict(_build())
    assert data["schema"] == "tax-roth-ladder/v1"
    assert json.loads(json.dumps(data, default=str))["rungs"][0]["total_tax"] == 30000.00


# --------------------------------------------------------------------------
# write guard
# --------------------------------------------------------------------------

def test_save_writes_under_scenarios(tmp_path):
    out = rl.save_scenario(tmp_path, "roth-ladder", rl._report_to_dict(_build()))
    assert out.parent == (tmp_path / "scenarios").resolve()
    assert out.exists()
    assert oct(out.stat().st_mode)[-3:] == "600"


def test_save_rejects_traversal_name(tmp_path):
    with pytest.raises(rl.ScenarioError):
        rl.save_scenario(tmp_path, "../evil", rl._report_to_dict(_build()))


# --------------------------------------------------------------------------
# Form 8606 basis pro-rata (#7)
# --------------------------------------------------------------------------

def _build_basis(ira_basis=20000, ira_value=100000, max_amount=100000, step=10000):
    return rl.build_ladder(
        _load("result.json"), _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
        2026, max_amount=max_amount, step=step, name="roth-ladder", today=TODAY,
        ira_basis=ira_basis, ira_value=ira_value, ira_owner="primary")


def test_basis_not_modeled_without_value():
    # Profile has prior_year.ira_basis=20000, but no --ira-value → cannot pro-rate.
    r = _build_basis(ira_basis=None, ira_value=None)
    assert r.basis_modeled is False
    # Full conversion is taxable: taxable_conversion mirrors the gross amount.
    assert all(x.taxable_conversion == x.amount for x in r.rungs)


def test_basis_pro_rata_dilutes_taxable_conversion():
    # basis 20000 of a 100000 balance → 80% of each conversion is taxable.
    r = _build_basis(ira_basis=20000, ira_value=100000)
    assert r.basis_modeled is True
    assert r.ira_basis == 20000 and r.ira_value == 100000
    by_amt = {x.amount: x for x in r.rungs}
    assert by_amt[10000].taxable_conversion == 8000.00
    assert by_amt[50000].taxable_conversion == 40000.00
    # Every non-zero rung's taxable portion is strictly below the gross conversion.
    assert all(x.taxable_conversion < x.amount for x in r.rungs if x.amount > 0)


def test_basis_zero_rung_still_equals_line_24():
    # Anchoring invariant must survive basis modeling: $0 conversion → line 24 exactly.
    r = _build_basis()
    assert r.rungs[0].amount == 0
    assert r.rungs[0].taxable_conversion == 0.00
    assert r.rungs[0].total_tax == 30000.00


def test_basis_defaults_from_profile():
    # ira_basis omitted → pulled from profile prior_year.ira_basis (20000).
    r = _build_basis(ira_basis=None, ira_value=100000)
    assert r.basis_modeled is True
    assert r.ira_basis == 20000


def test_sweep_truncates_at_ira_balance():
    # --max past the $100K balance: the sweep is truncated AT the balance so every rung
    # is an achievable conversion. No rung exceeds B; final rung is flagged.
    r = _build_basis(ira_value=100000, max_amount=150000, step=50000)
    amounts = [x.amount for x in r.rungs]
    assert amounts == [0, 50000, 100000]  # 150000 dropped, no impossible conversion
    assert all(x.amount <= 100000 for x in r.rungs)
    flagged = [x for x in r.rungs if any("Convert no more than the IRAs hold" in f for f in x.flags)]
    assert len(flagged) == 1 and flagged[0].amount == 100000


def test_truncated_rung_marginal_rate_uses_real_delta():
    # $75K IRA swept in $50K steps to --max $100K → amounts truncated to [0, 50000, 75000].
    # The $50K→$75K rung must divide by the REAL $25K conversion, not the full $50K step
    # (the exact bug Codex flagged: capped rungs reporting halved marginal rate).
    r = _build_basis(ira_basis=0, ira_value=75000, max_amount=100000, step=50000)
    amounts = [x.amount for x in r.rungs]
    assert amounts == [0, 50000, 75000]
    rung_75k, rung_50k = r.rungs[-1], r.rungs[-2]
    real_delta = rung_75k.amount - rung_50k.amount  # 25000
    tax_delta = rung_75k.total_tax - rung_50k.total_tax
    assert rung_75k.marginal_rate == round(tax_delta / real_delta, 4)


def test_no_truncation_when_max_within_balance():
    # value (100K) >= max (50K): sweep doesn't reach balance, no truncation, no flag.
    r = _build_basis(ira_value=100000, max_amount=50000, step=25000)
    assert [x.amount for x in r.rungs] == [0, 25000, 50000]
    assert not any("Convert no more than the IRAs hold" in f for x in r.rungs for f in x.flags)


def test_basis_exceeds_value_is_fully_nontaxable():
    # Post-loss IRA: $30K basis in an IRA now worth $20K. basis > value is legitimate —
    # the ratio caps at 1.0, so every conversion (up to the $20K balance) is tax-free.
    r = _build_basis(ira_basis=30000, ira_value=20000, max_amount=20000, step=10000)
    assert r.basis_modeled is True
    assert all(x.taxable_conversion == 0.00 for x in r.rungs)
    # Tax-free → every rung stays at the baseline line 24.
    assert all(x.total_tax == 30000.00 for x in r.rungs)


def test_basis_exceeds_value_render_no_negative_fraction():
    # The "% taxable" note must floor at 0%, never show a negative fraction.
    md = rl.render_markdown(_build_basis(ira_basis=30000, ira_value=20000))
    assert "**0.0%** of each conversion is taxable" in md
    assert "-40" not in md and "−40" not in md


def test_negative_basis_raises():
    with pytest.raises(rl.RothLadderError, match="negative"):
        _build_basis(ira_basis=-5000, ira_value=100000)


def test_bool_basis_raises():
    with pytest.raises(rl.RothLadderError, match="bool"):
        _build_basis(ira_basis=True, ira_value=100000)


def test_non_numeric_value_raises():
    with pytest.raises(rl.RothLadderError, match="not numeric"):
        _build_basis(ira_basis=20000, ira_value="lots")


def test_render_shows_taxable_column_with_basis():
    md = rl.render_markdown(_build_basis())
    assert "Taxable convert" in md
    assert "Form 8606 pro-rata applied" in md


def test_render_notes_basis_not_modeled():
    md = rl.render_markdown(_build_basis(ira_basis=None, ira_value=None))
    assert "Basis not modeled" in md
    assert "Taxable convert" not in md  # column hidden when not modeled


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _cli(args, cwd):
    return subprocess.run([sys.executable, "-m", "agents.lib.roth_ladder", *args],
                          cwd=cwd, capture_output=True, text=True)


def test_cli_json_and_save(tmp_path):
    ws = _ws(tmp_path)
    p = _cli(["--result", "result.json", "--workspace", str(ws), "--year", "2026",
              "--max", "60000", "--step", "20000", "--today", "2026-05-26", "--json"], REPO)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["schema"] == "tax-roth-ladder/v1"
    assert out["rungs"][0]["total_tax"] == 30000.00
    assert (ws / "scenarios" / "roth-ladder.json").exists()


def test_cli_no_save(tmp_path):
    ws = _ws(tmp_path)
    p = _cli(["--result", "result.json", "--workspace", str(ws), "--year", "2026",
              "--max", "20000", "--step", "10000", "--no-save", "--json"], REPO)
    assert p.returncode == 0, p.stderr
    assert not (ws / "scenarios").exists()


def test_cli_reads_separate_premium_cache_and_prices_enrollment(tmp_path):
    ws = _ws(tmp_path)
    result = _load("result.json")
    result["form_1040"]["line_2a_tax_exempt_interest"] = 60000
    (ws / "result.json").write_text(json.dumps(result))
    shutil.copy(FIX / "tax_law_2028.json", ws)
    args = ["--result", "result.json", "--workspace", str(ws), "--year", "2026",
            "--max", "10000", "--step", "10000", "--medicare-enrollees", "2",
            "--medicare-months", "12,6", "--no-save", "--json"]
    unconfirmed = _cli(args, REPO)
    assert unconfirmed.returncode == 1 and "confirmed Part B and D" in unconfirmed.stderr
    output = _cli([*args, "--medicare-parts-b-and-d-confirmed"], REPO)
    assert output.returncode == 0, output.stderr
    report = json.loads(output.stdout)
    assert report["premium_year"] == 2028 and report["medicare_months"] == [12, 6]
    assert report["rungs"][1]["medicare_magi"] == 270000
    assert report["rungs"][1]["medicare_premium_cost"] == 2700


def test_explicit_zero_medicare_enrollees_prices_zero_premium_cost():
    report = _build(medicare_enrollees=0)
    assert report.medicare_months == []
    assert all(rung.medicare_premium_cost == 0 for rung in report.rungs)
    # The tier still shows; nobody enrolled pays its surcharge.
    irmaa = [c for c in report.crossings if c.kind == "irmaa"]
    assert irmaa and all(c.est_annual_cost is None for c in irmaa)
    md = rl.render_markdown(report)
    assert "IRMAA tier" in md and "/yr per beneficiary" not in md
    assert "Tax-exempt interest not recorded" not in md


def test_zero_medicare_enrollees_never_refuse_an_unusable_cache():
    premium = _load("tax_law_2028.json")
    premium["tax_year"] = 2026
    report = _build(premium_law=premium, medicare_enrollees=0)
    assert not report.irmaa_modeled
    assert all(rung.medicare_premium_cost == 0 for rung in report.rungs)


def test_2028_joint_top_tier_may_sit_on_a_half_thousand():
    premium = _load("tax_law_2028.json")
    premium["federal"]["irmaa"]["tiers"]["mfj"][-1]["magi_threshold"] = 750500
    result = _load("result.json")
    result["form_1040"]["line_2a_tax_exempt_interest"] = 0
    report = _build(max_amount=600000, step=50000, result=result, premium_law=premium)
    assert [c.at_amount for c in report.crossings if c.kind == "irmaa"][-1] == 600000
    assert "MAGI ≥ $750,500" in rl.render_markdown(report)


@pytest.mark.parametrize("status,enrollees,months,confirmed,match", [
    ("MFJ", 3, [12, 12, 12], True, "enrollee count"),
    ("MFJ", True, [12], True, "enrollee count"),
    ("Single", 1, [0], True, "months are outside"),
    ("Single", 1, [12.0], True, "months are outside"),
    ("Single", 1, ["12"], True, "months are outside"),
    ("Single", 1, (12,), True, "months for each"),
    ("Single", 1, [12], "yes", "confirmed Part B and D"),
])
def test_enrollment_validator_refuses_out_of_range_or_mistyped_values(
        status, enrollees, months, confirmed, match):
    from agents.lib.tax_computations.federal.irmaa import validate_irmaa_enrollment

    with pytest.raises(ValueError, match=match):
        validate_irmaa_enrollment(status, enrollees, months, confirmed)


@pytest.mark.parametrize("law,match", [
    ({"tax_year": 2028.0, "federal": {"irmaa": {"lookback_years": 2}}}, "tax_year"),
    ([], "separately fetched cache object"),
    ({"tax_year": 2028, "federal": []}, "two-year lookback"),
])
def test_premium_law_validator_refuses_mistyped_caches(law, match):
    from agents.lib.tax_computations.federal.irmaa import validate_irmaa_premium_law

    with pytest.raises(ValueError, match=match):
        validate_irmaa_premium_law(law, 2028)


def test_cli_unreadable_premium_cache_refuses_only_with_a_beneficiary(tmp_path):
    ws = _ws(tmp_path)
    (ws / "tax_law_2028.json").write_text("{bad")
    args = ["--result", "result.json", "--workspace", str(ws), "--year", "2026",
            "--max", "10000", "--step", "10000", "--no-save", "--json"]
    plain = _cli(args, REPO)
    assert plain.returncode == 0, plain.stderr
    assert "cannot be read" in json.loads(plain.stdout)["irmaa_note"]
    enrolled = _cli([*args, "--medicare-enrollees", "1", "--medicare-months", "12",
                     "--medicare-parts-b-and-d-confirmed"], REPO)
    assert enrolled.returncode == 1 and "cannot be read" in enrolled.stderr
    (ws / "tax_law_2028.json").write_bytes(b"\xff\xfe{")
    plain = _cli(args, REPO)
    assert plain.returncode == 0, plain.stderr
    assert "cannot be read" in json.loads(plain.stdout)["irmaa_note"]


@pytest.mark.parametrize("premium_law,profile_flags", [
    (None, {"lives_abroad": False}), (_PREMIUM_FIXTURE, {"lives_abroad": True})])
def test_zero_medicare_enrollees_cost_nothing_without_a_table(premium_law, profile_flags):
    # $10,000 crosses nothing, so the no-crossings note renders too.
    report = _build(max_amount=10000, premium_law=premium_law, medicare_enrollees=0,
                    profile={**_load("taxpayer_profile.json"), "flags": profile_flags})
    assert all(rung.medicare_premium_cost == 0 for rung in report.rungs)
    assert not report.crossings
    md = rl.render_markdown(report)
    assert "No one is enrolled in Medicare in premium year 2028" in md
    assert "IRMAA not modeled" not in md


@pytest.mark.parametrize("months", ["1_2", "１２", "+12", "12,"])
def test_cli_medicare_months_accepts_only_plain_digits(tmp_path, months):
    ws = _ws(tmp_path)
    p = _cli(["--result", "result.json", "--workspace", str(ws), "--year", "2026",
              "--medicare-enrollees", "1", "--medicare-months", months,
              "--medicare-parts-b-and-d-confirmed", "--no-save"], REPO)
    assert p.returncode == 2 and "whole month count" in p.stderr


def test_zero_medicare_enrollees_still_require_a_valid_filing_status():
    from agents.lib.tax_computations.federal.irmaa import validate_irmaa_enrollment

    with pytest.raises(ValueError, match="filing.?status"):
        validate_irmaa_enrollment("invalid", 0, [], False)


def test_cli_year_mismatch_errors(tmp_path):
    ws = _ws(tmp_path)
    p = _cli(["--result", "result.json", "--workspace", str(ws), "--year", "2025"], REPO)
    assert p.returncode == 1
    assert "TY2026" in p.stderr


def test_cli_bad_step_errors(tmp_path):
    ws = _ws(tmp_path)
    p = _cli(["--result", "result.json", "--workspace", str(ws), "--year", "2026",
              "--max", "1000", "--step", "5000"], REPO)
    assert p.returncode == 1
    assert "exceed" in p.stderr


def test_cli_basis_args(tmp_path):
    ws = _ws(tmp_path)
    p = _cli(["--result", "result.json", "--workspace", str(ws), "--year", "2026",
              "--max", "20000", "--step", "10000", "--ira-basis", "20000",
              "--ira-value", "100000", "--ira-owner", "primary", "--no-save", "--json"], REPO)
    assert p.returncode == 0, p.stderr
    out = json.loads(p.stdout)
    assert out["basis_modeled"] is True
    assert out["ira_basis"] == 20000 and out["ira_value"] == 100000
    by_amt = {x["amount"]: x for x in out["rungs"]}
    assert by_amt[10000]["taxable_conversion"] == 8000.00


def test_build_ladder_refuses_when_the_cg_limits_are_missing():
    """X2: the fixture return carries $8K qualified dividends and a $20K LTCG.
    With the limits unfetched, every rung used to be priced with that income
    at ordinary rates — a ladder whose marginal cost per dollar is wrong from
    rung one. The engine refuses; `_main` lists ValueError, so the CLI shows
    the `Error:` line rather than a traceback."""
    law = _load("tax_law_2026.json")
    del law["federal"]["capital_gains_rates"]
    with pytest.raises(ValueError, match="tax-setup"):
        _build(tax_law=law)


def test_the_ladder_prices_from_the_returns_line_12():
    """AA20. The first $10,000 rung on the fixture, whose $28,000 of qualified
    dividends and long-term gain stacks above ordinary income under a 0% limit
    of $96,000:
    - line 12 $30,000: ordinary taxable income $142,000 to $152,000 at 22% =
      $2,200, the preferential income already past the 0% limit;
    - line 12 $100,000: $72,000 to $82,000 at 12% = $1,200, and the rung
      pushes $10,000 of preferential income from 0% into 15% = $1,500, so
      $2,700.
    The direction is not one-way, which is why the position has to be the
    return's own."""
    def first_rung(line_12):
        result = _load("result.json")
        result["form_1040"]["line_12_standard_deduction"] = line_12
        return rl.build_ladder(
            result, _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
            2026, max_amount=10000, step=10000, name="roth-ladder",
            today=TODAY).rungs[1].cumulative_cost
    assert first_rung(30000) == 2200.0
    assert first_rung(100000) == 2700.0


def test_the_ladder_report_carries_the_medical_gate():
    # No Schedule A, and a conversion only raises AGI.
    assert _build().medical_floor_may_move is False
    result = _load("result.json")
    result["schedule_a"] = {"use_itemized": True, "medical_expenses": 20000}
    r = rl.build_ladder(result, _load("taxpayer_profile.json"),
                        _load("tax_law_2026.json"), 2026, max_amount=20000,
                        step=10000, name="roth-ladder", today=TODAY)
    assert r.medical_floor_may_move is True
    assert rl._report_to_dict(r)["medical_floor_may_move"] is True
    assert "medical-expense deduction is held" in rl.render_markdown(r)
    assert "the return's own line 12" in rl.render_markdown(r)


def test_the_ladder_refuses_a_capped_charitable_deduction():
    """Every rung above $0 raises AGI, which raises a binding charitable cap
    while the keystone holds the deduction: each rung's cost would read
    high."""
    result = _load("result.json")
    result["schedule_a"] = {"use_itemized": True, "charitable_carryforward": 5000}
    with pytest.raises(rl.ScenarioError, match="capped at a share of AGI"):
        rl.build_ladder(result, _load("taxpayer_profile.json"),
                        _load("tax_law_2026.json"), 2026, max_amount=10000,
                        step=10000, name="roth-ladder", today=TODAY)


def test_a_zero_only_ladder_does_not_move_a_capped_charitable_deduction():
    """Rung AGIs are cent-rounded, so the baseline they are measured from must
    be too: gross 201,000.01 less adjustments 70.65 is 200,929.36000000002
    unrounded, and that residue read as an AGI move at a $0 conversion."""
    result = _load("result.json")
    result["schedule_c"] = _tied_schedule_c(1000.01)
    # Built as the builder writes it: line 8 carries the profit once, on line 3.
    result["schedule_1_other_income"] = {
        "computed_tax_year": result["meta"]["tax_year"], "schedule_c_excluded_from_remaining": True,
        "remaining_income_confirmed": True,
        "remaining_income": 0, "miscellaneous_other_income": 0, "gambling_income": 0,
        "schedule_1_line_3_business_income": 1000.01, "total": 1000.01,
    }
    result["form_1040"].update(line_8_schedule1_other=1000.01, line_11_agi=200929.36)
    result["schedule_a"] = {"use_itemized": True, "charitable_carryforward": 5000}
    report = _build(max_amount=0, result=result)
    assert [rung.agi for rung in report.rungs] == [200929.36]
    assert report.medical_floor_may_move is False


@pytest.mark.parametrize("max_amount, moves", [(20000, False), (80000, True)])
def test_a_loss_year_medical_floor_holds_while_agi_stays_at_or_below_zero(max_amount, moves):
    """The medical floor is 7.5% of max(0, AGI): at or below zero it is 0
    whatever the unrecorded expenses, so a $20,000 conversion from -$60,000
    cannot move it. An $80,000 one ends at +$20,000, where it can."""
    result = _load("result.json")
    result["form_1040"].update(line_8_schedule1_other=-260000, line_11_agi=-60000,
                               line_2a_tax_exempt_interest=0)
    result["schedule_a"] = {"use_itemized": True}
    report = _build(max_amount=max_amount, step=max_amount, result=result)
    assert report.medical_floor_may_move is moves


def test_a_rung_reports_its_agi_in_the_returns_frame():
    """A recompute within $1 of line 11 is accepted, so a rung's AGI must be
    line 11 plus the conversion's move, the level IRMAA and NIIT read; the
    keystone's own level can sit up to $0.99 off and cross a premium tier."""
    result = _load("result.json")
    keystone = _build(max_amount=0, result=result).rungs[0].agi
    result["form_1040"]["line_11_agi"] = round(keystone - 0.40, 2)
    report = _build(max_amount=20000, step=10000, result=result)
    assert [rung.agi for rung in report.rungs] == [
        round(keystone - 0.40 + move, 2) for move in (0, 10000, 20000)]


def test_an_itemizer_with_recorded_inputs_is_repriced_per_rung():
    """AA23: each rung priced on Schedule A at its own AGI. Hand-computed,
    TY2026 MFJ at the fixture's AGI of $200,000: medical $30,000 over a 7.5%
    floor of $15,000 = $15,000, plus mortgage $20,000 = $35,000 itemized.
    Each $10,000 rung raises the floor by $750, so taxable income rises
    $10,750 a rung where held it rose $10,000."""
    from agents.lib.tax_computations import compute_schedule_a
    result = _load("result.json")
    sched = compute_schedule_a(200000, "MFJ", 2026, 30000, 40400,
                               medical_expenses=30000, mortgage_interest=20000,
                               top_bracket_income=0)
    assert sched["itemized_total"] == 35000.0
    result["schedule_a"] = sched
    result["form_1040"]["line_12_standard_deduction"] = 35000.0

    def ladder(r):
        return rl.build_ladder(r, _load("taxpayer_profile.json"),
                               _load("tax_law_2026.json"), 2026,
                               max_amount=20000, step=10000,
                               name="roth-ladder", today=TODAY)
    priced = ladder(result)
    steps = [round(b.taxable_income - a.taxable_income, 2)
             for a, b in zip(priced.rungs, priced.rungs[1:])]
    assert steps == [10750.0, 10750.0]
    assert priced.schedule_a_repriced is True
    assert (priced.medical_floor_may_move, priced.salt_cap_may_move) == (
        False, False)
    assert "re-priced at each AGI" in rl.render_markdown(priced)
    # What re-pricing does not reach is still said (AA23's bias review).
    assert "Schedule 1-A (line 13b) deductions" in rl.render_markdown(priced)
    assert "Taxable Social Security is recomputed" in rl.render_markdown(priced)
    assert rl._report_to_dict(priced)["schedule_a_repriced"] is True

    held = ladder(dict(result, schedule_a={k: v for k, v in sched.items()
                                           if k != "inputs"}))
    steps = [round(b.taxable_income - a.taxable_income, 2)
             for a, b in zip(held.rungs, held.rungs[1:])]
    assert steps == [10000.0, 10000.0]
    assert held.schedule_a_repriced is False
    assert held.medical_floor_may_move is True


def test_an_indexed_joint_top_tier_may_be_a_half_thousand_from_2028():
    # (i)(3)(C)(ii): the joint top is 150% of the indexed $500,000, which
    # (i)(5)(B) rounds to $1,000 first, so 513,000 gives 769,500. Surcharges
    # are synthetic. Lower tiers and a first-dollar +1 still refuse.
    rows=[{"magi_threshold":t,"annual_surcharge_per_person":1000*(i+1)}
          for i,t in enumerate([218000,274000,342000,410000,769500])]
    law={"tax_year":2028,"federal":{"irmaa":{"tiers":{"mfj":rows}}}}
    assert rl._irmaa_tiers(law,"MFJ")[-1]["magi_threshold"]==769500
    rows[1]["magi_threshold"]=274500
    with pytest.raises(rl.RothLadderError,match="first-dollar"):
        rl._irmaa_tiers(law,"MFJ")
    rows[1]["magi_threshold"]=274000
    rows[-1]["magi_threshold"]=769501
    with pytest.raises(rl.RothLadderError,match="first-dollar"):
        rl._irmaa_tiers(law,"MFJ")


def test_schedule_a_is_repriced_at_the_cent_rounded_return_agi(monkeypatch):
    """Schedule A reprices at the report's own cent-rounded AGI: a move from
    -1,000,000 to 200,000.60 is 200,000.59999999998 in floating point, and
    that residue can buy a one-cent medical deduction and flip the election."""
    from agents.lib import scenario
    from agents.lib.tax_computations import compute_schedule_a

    result = _load("result.json")
    sched = compute_schedule_a(-1000000, "MFJ", 2026, 30000, 40400,
                               medical_expenses=60000, mortgage_interest=20000,
                               top_bracket_income=0)
    result["schedule_a"] = sched
    result["form_1040"].update(line_8_schedule1_other=-1200000, line_11_agi=-1000000,
                               line_12_standard_deduction=sched["itemized_total"])
    seen = []
    real = scenario.rerun_schedule_a

    def spy(inputs, agi, **kwargs):
        seen.append(agi)
        return real(inputs, agi, **kwargs)
    monkeypatch.setattr(scenario, "rerun_schedule_a", spy)
    _build(max_amount=1200000.6, step=1200000.6, result=result)
    assert seen and all(agi == round(agi, 2) for agi in seen)


def test_loss_year_schedule_a_uses_full_conversion():
    from agents.lib.tax_computations import compute_schedule_a

    result = _load("result.json")
    sched = compute_schedule_a(-60000, "MFJ", 2026, 30000, 40400,
                               medical_expenses=60000, mortgage_interest=20000,
                               top_bracket_income=0)
    result["schedule_a"] = sched
    result["form_1040"].update(line_8_schedule1_other=-260000, line_11_agi=-60000,
                               line_12_standard_deduction=sched["itemized_total"])
    report = _build(max_amount=200000, step=200000, result=result)
    # $140k AGI less $20k interest and $49,500 medical after the $10,500 floor.
    assert report.schedule_a_repriced
    assert report.rungs[-1].taxable_income == 70500
    assert report.rungs[-1].cumulative_cost == 4623


@pytest.mark.parametrize("value, taxable", [
    (7500, 0.0),          # only the new payment: 7,500 / 7,500, nothing is taxed
    (7600, 98.68),        # it earned 100 before the conversion: 7,500 x (1 - 7,500 / 7,600)
    (100000, 6937.5),     # 92,500 of old pre-tax money beside it: 7,500 x 92.5%
])
def test_a_new_payment_converted_at_once_counts_in_value_and_basis(value, taxable):
    """Form 8606 lines 5 to 11. The guide said to give the balance of January 1, which has no part of the payment."""
    rung = _build_basis(ira_basis=7500, ira_value=value, max_amount=7500, step=7500).rungs[-1]
    assert rung.amount == 7500 and rung.taxable_conversion == pytest.approx(taxable, abs=0.05)


def test_the_guide_defines_the_value_of_the_iras_as_the_form_does():
    guide = (Path(__file__).resolve().parents[1] / ".agents/skills/tax-roth-convert/SKILL.md").read_text(encoding="utf-8")
    assert "beginning-of-year" not in guide and "lines 6 to 8" in guide and "backdoor Roth" in guide
    for rule in ("Never add money that left for a rollover", "will still come this year", "no more than these IRAs hold now", "belongs in the ladder of the new year"):
        assert rule in guide
