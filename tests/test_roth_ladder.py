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
    assert rl._net_investment_income(inputs) == 35000.00


def test_net_investment_income_loss_floored():
    inputs = {"taxable_interest": 1000, "ordinary_dividends": 0, "capital_gains": -5000}
    assert rl._net_investment_income(inputs) == 1000.00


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
    assert rl._niit_params(law, "MFJ") == (250000, 0.038)
    # HOH absent in map → falls back to binary 'single'
    assert rl._niit_params(law, "HOH") == (200000, 0.038)


def test_niit_params_missing_threshold():
    assert rl._niit_params({}, "MFJ") == (None, 0.038)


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
    assert "IRMAA not modeled for premium year 2028" in rl.render_markdown(r)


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
    assert [(c.at_amount, c.magi) for c in report.crossings if c.kind == "irmaa"] == [
        (10000, 270000), (80000, 340000)]
    assert [report.rungs[i].medicare_premium_cost for i in (0, 1, 8)] == [0, first, later]
    assert report.rungs[1].medicare_magi == 270000
    assert "Medicare premium cost (premium year 2028)" in rl.render_markdown(report)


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
    with pytest.raises(rl.RothLadderError, match=match):
        _build(premium_law=premium)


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
    report = _build(profile={**_load("taxpayer_profile.json"), "flags": {flag: True}},
                    medicare_enrollees=1, medicare_months=[12], medicare_parts_b_and_d_confirmed=True)
    assert not report.irmaa_modeled
    assert not any(c.kind == "irmaa" for c in report.crossings)
    assert all(rung.medicare_magi is None and rung.medicare_premium_cost is None for rung in report.rungs)
    assert "excluded income" in rl.render_markdown(report)


def test_marketplace_coverage_warns_about_unpriced_premium_tax_credit():
    report = _build(profile={**_load("taxpayer_profile.json"), "flags": {"has_marketplace_insurance": True}})
    md = rl.render_markdown(report)
    assert "Form 8962" in md and "credit is not repriced" in md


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
    flagged = [x for x in r.rungs if any("Full IRA balance" in f for f in x.flags)]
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
    assert not any("Full IRA balance" in f for x in r.rungs for f in x.flags)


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
