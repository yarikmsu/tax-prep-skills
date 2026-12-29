"""Tests for the tax-loss harvesting scanner — agents/lib/loss_harvest.py (backlog #4)."""
import dataclasses
import datetime
import itertools
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from agents.lib import loss_harvest as lh
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ny_fixtures import ny_state_cache  # noqa: E402

FIX = Path(__file__).resolve().parent / "fixtures" / "harvest"
REPO = Path(__file__).resolve().parent.parent
TODAY = datetime.date(2026, 12, 15)


def _load(name):
    return json.loads((FIX / name).read_text())


def _build(holdings=None, tax_law=None, name="harvest", profile=None, today=TODAY):
    return lh.build_harvest(
        _load("result.json"),
        profile if profile is not None else _load("taxpayer_profile.json"),
        tax_law if tax_law is not None else _load("tax_law_2026.json"),
        holdings if holdings is not None else _load("holdings.json"),
        2026, name=name, today=today,
    )


def _fl_resident_profile():
    # Round-22 P2: the affirmative "$0 — correct and complete" claim now
    # requires the FULL residence chain (known resident + code-matching
    # type-none cache) — the default fixture profile has no address, which
    # deliberately degrades instead of affirming.
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    return profile


def _ws(tmp_path):
    for f in ("result.json", "taxpayer_profile.json", "tax_law_2026.json", "holdings.json"):
        shutil.copy(FIX / f, tmp_path / f)
    return tmp_path


# --------------------------------------------------------------------------
# holding-period and wash-sale primitives
# --------------------------------------------------------------------------

def test_holding_period_long_over_one_year():
    assert lh.derive_holding_period(
        datetime.date(2024, 1, 15), datetime.date(2026, 12, 15)) == "long"


def test_holding_period_short_under_one_year():
    assert lh.derive_holding_period(
        datetime.date(2026, 6, 1), datetime.date(2026, 12, 15)) == "short"


def test_holding_period_exact_365_days_is_short():
    # IRS rule: must hold MORE than one year — exactly 365 days is short-term.
    acq = datetime.date(2025, 12, 15)
    sell = datetime.date(2026, 12, 15)
    assert lh.derive_holding_period(acq, sell) == "short"


def _scan_across_a_leap_day(as_of, lots, txns=()):
    result, law = _load("result.json"), _load("tax_law_2026.json")
    result["meta"]["tax_year"] = law["tax_year"] = 2025
    holdings = _holdings_with(lots, list(txns))
    holdings.update(as_of=as_of, planned_purchases_through="2025-06-30")
    holdings["transaction_coverage"].update({"from": "2024-12-01", "through": "2025-06-30"})
    return lh.build_harvest(result, _load("taxpayer_profile.json"), law, holdings, 2025, name="leap",
                            today=datetime.date.fromisoformat(as_of))


def test_a_sale_one_year_after_a_purchase_is_short_term_across_a_leap_day():
    # Bought 2024-01-15: 366 days to 2025-01-15, and one year. The $2,000 comes off short-term
    # gains taxed at 24% (480), not off long-term gains at 15% (300); both also save 3.8% NIIT (76).
    lot = dict(_losing_lot("A", "VTI", "2024-01-15", 100))
    on_the_day, day_after = (_scan_across_a_leap_day(day, [lot]) for day in ("2025-01-15", "2025-01-16"))
    assert (on_the_day.st_loss_harvested, on_the_day.lt_loss_harvested) == (2000, 0)
    assert (day_after.st_loss_harvested, day_after.lt_loss_harvested) == (0, 2000)
    assert (on_the_day.fed_savings, day_after.fed_savings) == (556, 376)
    assert [report.lots[0].holding_period for report in (on_the_day, day_after)] == ["short", "long"]
    assert (on_the_day.sale_valid_through, day_after.sale_valid_through) == ("2025-01-15", "2025-05-31")


def test_holding_period_one_day_past_year_is_long():
    acq = datetime.date(2025, 12, 14)
    sell = datetime.date(2026, 12, 15)
    assert lh.derive_holding_period(acq, sell) == "long"


import math


def test_wash_sale_within_30_days_past_returns_qty_and_reason():
    # No quantity given → +inf pool (full-block fallback for sparse data).
    txns = [{"ticker": "TSLA", "date": "2026-12-01", "kind": "buy"}]
    qty, reasons = lh.check_wash_sale("TSLA", txns, TODAY)
    assert math.isinf(qty)
    assert any("TSLA" in r and "2026-12-01" in r for r in reasons)


def test_wash_sale_aggregates_quantity_when_provided():
    # Two same-ticker buys inside the window sum into one replacement pool.
    txns = [
        {"ticker": "AAPL", "date": "2026-12-01", "kind": "buy", "quantity": 3},
        {"ticker": "AAPL", "date": "2026-12-10", "kind": "buy", "quantity": 2},
    ]
    qty, reasons = lh.check_wash_sale("AAPL", txns, TODAY)
    assert qty == 5
    assert len(reasons) == 2


def test_wash_sale_within_30_days_future():
    # A buy planned 21 days AFTER the sale also poisons the loss (§1091 is bilateral).
    txns = [{"ticker": "META", "date": "2027-01-05", "kind": "buy", "quantity": 2}]
    qty, reasons = lh.check_wash_sale("META", txns, TODAY)
    assert qty == 2 and any("2027-01-05" in r for r in reasons)


def test_wash_sale_outside_window():
    txns = [{"ticker": "AAPL", "date": "2026-11-10", "kind": "buy", "quantity": 5}]
    qty, reasons = lh.check_wash_sale("AAPL", txns, TODAY)
    assert qty == 0 and reasons == []


def test_wash_sale_ignores_sells():
    txns = [{"ticker": "TSLA", "date": "2026-12-01", "kind": "sell", "quantity": 100}]
    qty, _ = lh.check_wash_sale("TSLA", txns, TODAY)
    assert qty == 0


def test_wash_sale_case_insensitive_ticker():
    txns = [{"ticker": "tsla", "date": "2026-12-01", "kind": "buy", "quantity": 5}]
    qty, _ = lh.check_wash_sale("TSLA", txns, TODAY)
    assert qty == 5


def test_wash_sale_pools_across_accounts():
    # Spousal / cross-account same-ticker buys sum into one replacement pool.
    txns = [
        {"ticker": "TSLA", "account": "Spouse Schwab",
         "date": "2026-12-01", "kind": "buy", "quantity": 3},
        {"ticker": "TSLA", "account": "My Roth IRA",
         "date": "2026-12-05", "kind": "buy", "quantity": 4},
    ]
    qty, _ = lh.check_wash_sale("TSLA", txns, TODAY)
    assert qty == 7


def test_wash_sale_rejects_negative_quantity():
    txns = [{"ticker": "X", "date": "2026-12-01", "kind": "buy", "quantity": -1}]
    with pytest.raises(lh.LossHarvestError, match="invalid quantity"):
        lh.check_wash_sale("X", txns, TODAY)


def test_wash_sale_rejects_bool_quantity():
    # Bool is never a valid amount (mirrors the keystones).
    txns = [{"ticker": "X", "date": "2026-12-01", "kind": "buy", "quantity": True}]
    with pytest.raises(lh.LossHarvestError, match="numeric"):
        lh.check_wash_sale("X", txns, TODAY)


def test_wash_sale_ignores_zero_quantity_buys():
    # Per §1091 ("stock or securities acquired"), a 0-share buy isn't an
    # acquisition. Don't pollute the pool or the reasons list.
    txns = [
        {"ticker": "X", "date": "2026-12-01", "kind": "buy", "quantity": 0},
        {"ticker": "X", "date": "2026-12-05", "kind": "buy", "quantity": 3},
    ]
    qty, reasons = lh.check_wash_sale("X", txns, TODAY)
    assert qty == 3
    # Only the real 3-share buy is in reasons; the 0-qty buy is skipped.
    assert len(reasons) == 1
    assert "qty 3" in reasons[0]


# --------------------------------------------------------------------------
# parse_holdings — input validation
# --------------------------------------------------------------------------

def test_parse_holdings_rejects_negative_quantity():
    bad = {"lots": [{"id": "x", "ticker": "X", "account": "A",
                     "acquired": "2024-01-01", "quantity": -1,
                     "cost_basis": 100, "current_value": 50, "tax_advantaged": False}]}
    with pytest.raises(lh.LossHarvestError, match="quantity"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_rejects_zero_quantity():
    # A closed/empty lot (qty=0) would otherwise enter the harvest plan with
    # `unrealized_loss = basis - value` and inflate fed_savings for shares the
    # taxpayer no longer owns. Must be rejected at parse time.
    bad = {"lots": [{"id": "ghost", "ticker": "X", "account": "A",
                     "acquired": "2024-01-01", "quantity": 0,
                     "cost_basis": 10000, "current_value": 5000, "tax_advantaged": False}]}
    with pytest.raises(lh.LossHarvestError, match="must be > 0"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_allows_zero_cost_basis():
    # Legitimate: gift shares, employer match (basis 0 is acceptable).
    ok = {"lots": [{"id": "g", "ticker": "X", "account": "A",
                    "acquired": "2024-01-01", "quantity": 10,
                    "cost_basis": 0, "current_value": 500, "tax_advantaged": False}]}
    lots, _, _ = lh.parse_holdings(ok, today=TODAY)
    assert lots[0].unrealized_loss == 0  # this lot is a gain, not a loss


def test_parse_holdings_allows_zero_current_value():
    # Legitimate: worthless security harvest (§165(g)).
    ok = {"lots": [{"id": "w", "ticker": "BUST", "account": "A",
                    "acquired": "2024-01-01", "quantity": 100,
                    "cost_basis": 5000, "current_value": 0, "tax_advantaged": False}]}
    lots, _, _ = lh.parse_holdings(ok, today=TODAY)
    assert lots[0].unrealized_loss == 5000


def test_parse_holdings_rejects_negative_basis():
    bad = {"lots": [{"id": "x", "ticker": "X", "account": "A",
                     "acquired": "2024-01-01", "quantity": 1,
                     "cost_basis": -100, "current_value": 50, "tax_advantaged": False}]}
    with pytest.raises(lh.LossHarvestError, match="basis"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_rejects_malformed_date():
    bad = {"lots": [{"id": "x", "ticker": "X", "account": "A",
                     "acquired": "not-a-date", "quantity": 1,
                     "cost_basis": 100, "current_value": 50, "tax_advantaged": False}]}
    with pytest.raises(lh.LossHarvestError, match="acquired"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_rejects_future_acquired_date():
    bad = {"lots": [{"id": "x", "ticker": "X", "account": "A",
                     "acquired": "2030-01-01", "quantity": 1,
                     "cost_basis": 100, "current_value": 50, "tax_advantaged": False}]}
    with pytest.raises(lh.LossHarvestError, match="future"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_requires_unique_lot_ids():
    bad = {"lots": [
        {"id": "dup", "ticker": "A", "account": "A", "acquired": "2024-01-01",
         "quantity": 1, "cost_basis": 100, "current_value": 50, "tax_advantaged": False},
        {"id": "dup", "ticker": "B", "account": "A", "acquired": "2024-01-01",
         "quantity": 1, "cost_basis": 100, "current_value": 50, "tax_advantaged": False},
    ]}
    with pytest.raises(lh.LossHarvestError, match="unique"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_empty_lots_raises():
    with pytest.raises(lh.LossHarvestError, match="at least one lot"):
        lh.parse_holdings({"lots": []}, today=TODAY)


# Codex P2: parse-boundary symmetry — each txn must be a JSON object so a
# hand-edited malformed entry produces a clean LossHarvestError, not an
# uncaught AttributeError deep in _apply_wash_sale_prorate.

def _valid_lot():
    return {"id": "L", "ticker": "X", "account": "A",
            "acquired": "2024-01-01", "quantity": 10,
            "cost_basis": 100, "current_value": 50, "tax_advantaged": False}


def test_parse_holdings_rejects_string_transaction():
    bad = {"lots": [_valid_lot()],
           "recent_transactions": ["buy ABC 10"]}
    with pytest.raises(lh.LossHarvestError,
                       match="recent_transactions\\[0\\].*JSON object"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_rejects_null_transaction():
    bad = {"lots": [_valid_lot()],
           "recent_transactions": [None]}
    with pytest.raises(lh.LossHarvestError,
                       match="recent_transactions\\[0\\].*JSON object"):
        lh.parse_holdings(bad, today=TODAY)


def test_parse_holdings_rejects_mixed_list_with_invalid_entry():
    # First two valid, third is a list (not a dict). The index in the error
    # message must identify exactly which entry failed.
    bad = {"lots": [_valid_lot()],
           "recent_transactions": [
               {"ticker": "X", "account": "A", "date": "2026-12-01",
                "kind": "buy", "quantity": 5},
               {"ticker": "Y", "account": "A", "date": "2026-12-02",
                "kind": "buy", "quantity": 3},
               ["not", "a", "dict"],
           ]}
    with pytest.raises(lh.LossHarvestError,
                       match="recent_transactions\\[2\\].*JSON object"):
        lh.parse_holdings(bad, today=TODAY)


# --------------------------------------------------------------------------
# build_harvest — end-to-end against the fixture
# --------------------------------------------------------------------------

def test_build_harvest_returns_report_with_schema_and_anchor():
    r = _build()
    assert r.schema == "tax-harvest/v1"
    assert r.tax_year == 2026
    # Anchor's line_24 must match the real result.json line 24 EXACTLY (the contract
    # shared with /tax-scenario and /tax-roth-convert — federal savings is a Δ around
    # the real number).
    assert r.anchor["line_24"] == 50000.0
    assert r.baseline_fed_tax == 50000.0


def test_build_harvest_separates_clear_partial_and_tax_advantaged():
    # Under v1.5 (share-prorated + tax-advantaged exclusion):
    #  - L1, L2 in taxable Schwab Brokerage → clear, fully eligible.
    #  - L4 TSLA (taxable): 5-share spouse wash buy vs 20 lot → partial 25%.
    #  - L5 META (Fidelity IRA): tax-advantaged → EXCLUDED from harvest
    #    regardless of any wash-sale signal (no §165 deductible loss to disallow,
    #    so the matcher leaves status="clear" and allowed_loss = unrealized_loss).
    r = _build()
    ids = {l.id: l for l in r.lots}

    # L1 (LT $1500), L2 (ST $2500) — taxable, clear, fully eligible.
    assert ids["L1"].wash_sale_status == "clear"
    assert ids["L1"].tax_advantaged is False
    assert ids["L1"].allowed_loss == 1500
    assert ids["L2"].tax_advantaged is False
    assert ids["L2"].allowed_loss == 2500

    # L3 is a GAIN, no harvest action.
    assert ids["L3"].unrealized_loss == 0
    assert ids["L3"].id not in r.eligible_lot_ids

    # L4 TSLA taxable: 5-share spouse wash buy vs 20 lot → 25% disallowed,
    # allowed $2250. status=partial → ELIGIBLE.
    assert ids["L4"].wash_sale_status == "partial"
    assert ids["L4"].tax_advantaged is False
    assert ids["L4"].disallowed_loss == 750
    assert ids["L4"].allowed_loss == 2250
    assert "L4" in r.eligible_lot_ids

    # L5 META Fidelity IRA: tax-advantaged. Status stays "clear" because the
    # matcher skips proration for non-deductible losses. NOT in eligible.
    assert ids["L5"].tax_advantaged is True
    assert ids["L5"].wash_sale_status == "clear"
    assert ids["L5"].disallowed_loss == 0
    assert "L5" not in r.eligible_lot_ids


def test_build_harvest_aggregates_only_taxable_allowed_losses():
    # ST=$2500 (L2 clear); LT=$1500 (L1 clear) + $2250 (L4 partial)
    # = $3750 LT. Total $6250 — L5's $1500 IRA loss is NOT included.
    r = _build()
    assert r.st_loss_harvested == 2500
    assert r.lt_loss_harvested == 3750
    assert r.total_loss_harvested == 6250


def test_build_harvest_wash_blocked_loss_excludes_tax_advantaged():
    # wash_sale_blocked_loss is just L4's $750 disallowed slice now.
    # L5's $1500 is reported under tax_advantaged_loss instead.
    r = _build()
    assert r.wash_sale_blocked_loss == 750
    assert r.tax_advantaged_loss == 1500
    # Reconciliation invariant: total_loss + blocked + tax_advantaged =
    # all unrealized losses across L1+L2+L4+L5 (L3 is a gain).
    assert (r.total_loss_harvested
            + r.wash_sale_blocked_loss
            + r.tax_advantaged_loss) == 8500


def test_build_harvest_schedule_d_netting_with_tax_advantaged_excluded():
    r = _build()
    # baseline ST gain 3000 - 2500 = 500
    # baseline LT gain 15000 - 3750 = 11250 (L5's $1500 is NOT harvested)
    assert r.new_net_st_gain == 500
    assert r.new_net_lt_gain == 11250
    assert r.capital_loss_used_against_ordinary == 0
    assert r.capital_loss_carryforward == 0


def test_build_harvest_federal_savings_is_positive_and_anchored():
    r = _build()
    assert 0 < r.fed_savings < r.total_loss_harvested
    # harvested_fed_tax == line_24 - fed_savings within the anchor (rounding)
    assert abs(r.baseline_fed_tax - r.harvested_fed_tax - r.fed_savings) < 0.01


def test_build_harvest_federal_savings_reasonable_magnitude():
    # Regular-tax relief: 24% × $2500 ST + 15% × $3750 LT ≈ $1,162.50.
    # NIIT relief: fixture is MFJ at AGI $276K (above $250K threshold). MAGI excess
    # drops $26K → $19,750, NIIT base drops from $26K to $19,750, surtax drops
    # ~$237.50. Total fed_savings ≈ $1,400.
    r = _build()
    assert 1300 <= r.fed_savings <= 1500


def test_build_harvest_state_savings_uses_ca_marginal_rate():
    # CA top bracket at federal-taxable-income ~$246K is 9.3% (141,212–721,318).
    # State savings ≈ 9.3% × $6250 = $581.25; QDCG can shift TI delta a touch.
    r = _build()
    assert r.state_modeled is True
    assert r.state_mtr == 0.093
    assert 520 <= r.state_savings <= 640


def test_build_harvest_total_savings_sums_components():
    r = _build()
    assert abs(r.total_savings - (r.fed_savings + r.state_savings)) < 0.01


def test_build_harvest_state_not_modeled_when_brackets_empty():
    law = _load("tax_law_2026.json")
    law["state"] = {"name": "TX", "brackets": []}  # no income tax
    r = _build(tax_law=law)
    assert r.state_modeled is False
    assert r.state_mtr is None
    assert r.state_savings == 0
    assert r.total_savings == r.fed_savings


def test_build_harvest_lots_sorted_by_value_descending():
    # L5 META is now tax_advantaged → excluded entirely. Eligible order is:
    #   L2 (ST $2500, 33.3%)   → $832
    #   L4 (LT-partial $2250)  → $547
    #   L1 (LT $1500, 24.3%)   → $364
    r = _build()
    eligible_in_order = [l for l in r.lots if l.id in r.eligible_lot_ids]
    assert [l.id for l in eligible_in_order] == ["L2", "L4", "L1"]


# --------------------------------------------------------------------------
# CG-threshold guard (the v1.5 fix for Codex P2: refuse to compute when
# capital_gains_rates is incomplete and preferential income would be silently
# priced at ordinary rates, INFLATING fed_savings)
# --------------------------------------------------------------------------

def test_build_harvest_raises_when_cg_rates_missing_and_lt_cap_gain_present():
    # Fixture baseline has $15K LT cap gain. Stripping capital_gains_rates means
    # the keystone would silently price it at 24% ordinary instead of 15% LTCG,
    # inflating fed_savings by ~$337 on this fixture. The scanner refuses.
    law = _load("tax_law_2026.json")
    law["federal"].pop("capital_gains_rates", None)
    with pytest.raises(lh.LossHarvestError,
                       match="capital_gains_rates|/tax-setup"):
        _build(tax_law=law)


def test_build_harvest_raises_when_only_zero_pct_limit_missing():
    # Either threshold missing trips the guard — partial tax_law is still wrong.
    law = _load("tax_law_2026.json")
    law["federal"]["capital_gains_rates"].pop("zero_pct_limit", None)
    with pytest.raises(lh.LossHarvestError, match="zero_pct_limit"):
        _build(tax_law=law)


def test_build_harvest_raises_when_only_fifteen_pct_limit_missing():
    law = _load("tax_law_2026.json")
    law["federal"]["capital_gains_rates"].pop("fifteen_pct_limit", None)
    with pytest.raises(lh.LossHarvestError, match="fifteen_pct_limit"):
        _build(tax_law=law)


def test_build_harvest_raises_when_only_qualified_div_present_and_cg_missing():
    # Even with NO LT cap gain, qualified dividends alone trigger the QDCG
    # worksheet and would be mispriced at ordinary rates. Guard must fire.
    res = _load("result.json")
    _set_line_7(res, 0)
    res["form_1040"]["line_3a_qualified_dividends"] = 8000  # still positive
    res["schedule_d"] = {
        "part_i_short_term": {"line_7_net_short_term": 0},
        "part_ii_long_term": {"line_15_net_long_term": 0},
        "line_16_combined": 0,
    }
    law = _load("tax_law_2026.json")
    law["federal"].pop("capital_gains_rates", None)
    with pytest.raises(lh.LossHarvestError, match="qualified dividends|preferential"):
        lh.build_harvest(res, _load("taxpayer_profile.json"), law,
                         _load("holdings.json"), 2026, name="x", today=TODAY)


def test_build_harvest_allows_missing_cg_when_no_preferential_income():
    # Wages + interest + ST-only lots (no LT cap gain, no qualified div).
    # No preferential income → keystone never enters QDCG worksheet → CG
    # thresholds genuinely don't matter → guard MUST allow the run.
    res = _load("result.json")
    res["form_1040"]["line_3a_qualified_dividends"] = 0
    _set_line_7(res, 0)
    res["schedule_d"] = {
        "part_i_short_term": {"line_7_net_short_term": 0},
        "part_ii_long_term": {"line_15_net_long_term": 0},
        "line_16_combined": 0,
    }
    h = _holdings_with([{"id": "ST", "ticker": "X", "account": "A",
                         "acquired": "2026-06-01", "quantity": 10,  # short-term lot
                         "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}])
    law = _load("tax_law_2026.json")
    law["federal"].pop("capital_gains_rates", None)
    # Must succeed — no exception. Returns a real report.
    r = lh.build_harvest(res, _load("taxpayer_profile.json"), law, h, 2026,
                         name="no-pref", today=TODAY)
    assert r.total_loss_harvested == 500
    assert r.fed_savings >= 0


# --------------------------------------------------------------------------
# NIIT relief (§1411) layered outside the keystone (the v1.5 fix for Codex P2)
# --------------------------------------------------------------------------

def test_build_harvest_niit_modeled_when_threshold_present():
    r = _build()  # fixture tax_law has federal.niit.threshold populated
    assert r.niit_modeled is True
    assert r.baseline_niit > 0
    assert r.niit_relief > 0
    assert r.harvested_niit < r.baseline_niit


def test_build_harvest_niit_relief_quantified_for_fixture():
    # MFJ, keystone-computed AGI $276K above $250K threshold:
    #   baseline NII = interest $2K + dividends $6K + Schedule D line 16 $18K
    #     ($3K short, $15K long) = $26K, and MAGI excess = $26K → NIIT $988
    #   the harvest takes $2,500 off the short gain and $3,750 off the long one:
    #     NII = MAGI excess = $19,750 → NIIT $750.50
    #   relief = 3.8% of the $6,250 loss = $237.50
    r = _build()
    assert (r.baseline_niit, r.harvested_niit, r.niit_relief) == (988.00, 750.50, 237.50)


def test_a_net_loss_lowers_investment_income_by_the_yearly_limit():
    # $8,000 of interest and dividends, AGI far above the $250,000 limit. The
    # $6,250 loss is allowed up to $3,000 (Form 8960 line 5a is Form 1040 line
    # 7): 3.8% of $8,000 = $304 falls to 3.8% of $5,000 = $190.
    result = _load("result.json")
    result["form_1040"].update(line_1a_wages=300000, line_1z_total_wages=300000,
                               line_7_capital_gain=0, line_11_agi=308000)
    result["schedule_d"] = {"part_i_short_term": {"line_7_net_short_term": 0},
                            "part_ii_long_term": {"line_15_net_long_term": 0}, "line_16_combined": 0}
    r = lh.build_harvest(result, _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
                         _load("holdings.json"), 2026, name="harvest", today=TODAY)
    assert r.total_loss_harvested == 6250
    assert (r.baseline_niit, r.harvested_niit) == (304.00, 190.00)


def test_build_harvest_fed_savings_includes_niit_relief():
    # Anchor invariant + NIIT layering: fed_savings should equal
    # (line24 - harvested_anchored), and harvested_anchored should incorporate
    # the NIIT delta. So fed_savings ≈ regular_relief + niit_relief.
    r = _build()
    regular_relief = r.fed_savings - r.niit_relief
    # Sanity bounds on the regular-tax-only component
    assert 1000 <= regular_relief <= 1300


def test_build_harvest_no_niit_relief_below_threshold():
    # Lower-income fixture: synthesize a low-AGI result and verify NIIT is $0
    # both baseline and harvested (below $250K MFJ threshold).
    res = _load("result.json")
    res["form_1040"]["line_1a_wages"] = 80000
    res["form_1040"]["line_1z_total_wages"] = 80000
    res["form_1040"]["line_11_agi"] = 106000   # well under $250K
    res["form_1040"]["line_24_total_tax"] = 6000
    r = lh.build_harvest(
        res, _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
        _load("holdings.json"), 2026, name="low-income", today=TODAY)
    assert r.niit_modeled is True  # threshold is in tax_law
    assert r.baseline_niit == 0
    assert r.harvested_niit == 0
    assert r.niit_relief == 0


def test_build_harvest_niit_not_modeled_when_threshold_missing():
    # tax_law without niit.threshold → compute_niit returns 0; relief is 0;
    # niit_modeled is False so the renderer shows a banner.
    law = _load("tax_law_2026.json")
    law["federal"].pop("niit", None)
    r = _build(tax_law=law)
    assert r.niit_modeled is False
    assert r.baseline_niit == 0
    assert r.harvested_niit == 0
    assert r.niit_relief == 0


def test_build_harvest_anchor_invariant_with_niit_modeled():
    # No eligible losses → harvested_anchored MUST equal line_24 EXACTLY,
    # even when NIIT layering is wired in. NIIT delta is 0 in this case.
    h = {"as_of": "2026-12-15",
         "lots": [{"id": "g", "ticker": "X", "account": "A",
                   "acquired": "2024-01-01", "quantity": 10,
                   "cost_basis": 100, "current_value": 500, "tax_advantaged": False}]}  # gain, not loss
    r = _build(holdings=h)
    assert r.total_loss_harvested == 0
    assert r.harvested_fed_tax == r.baseline_fed_tax  # == line_24
    assert r.fed_savings == 0
    assert r.harvested_niit == r.baseline_niit  # no marginal effect


def test_render_markdown_names_the_salt_phasedown_it_holds_fixed():
    """A harvest lowers modified AGI, and for an itemizer above the
    §164(b)(7)(B) threshold that raises the SALT cap the keystone holds at the
    baseline, so the harvest can save more than shown. Said while the
    phasedown runs, and only then."""
    r = _build()
    # No Schedule A, and a harvest lowers AGI: not known, so said.
    assert r.salt_cap_may_move is True
    assert lh._report_to_dict(r)["salt_cap_may_move"] is True
    assert "SALT cap is held at the baseline" in lh.render_markdown(r)
    assert "SALT cap is held at the baseline" not in lh.render_markdown(
        dataclasses.replace(r, salt_cap_may_move=False))
    # An itemizer whose MAGI stays far under the threshold: the cap is whole
    # before and after, so there is nothing to say.
    result = _load("result.json")
    agi = result["form_1040"]["line_11_agi"]
    result["schedule_a"] = {"use_itemized": True, "salt_before_cap": 30000,
                            "modified_agi": agi}
    r = lh.build_harvest(result, _load("taxpayer_profile.json"),
                         _load("tax_law_2026.json"), _load("holdings.json"),
                         2026, name="harvest", today=TODAY)
    assert r.salt_cap_may_move is False


def test_render_markdown_says_what_the_niit_relief_counts():
    # The note still told the reader to add 3.8% of the short-term losses, which
    # the relief in the table now holds.
    md = lh.render_markdown(_build())
    assert "understate by" not in md and "NOT added back" not in md
    assert "short-term gains included, a net loss up to the yearly limit" in md
    assert "excludes foreign earned income" in md


def test_render_markdown_splits_fed_savings_when_niit_relief_present():
    r = _build()
    md = lh.render_markdown(r)
    assert "Federal regular-tax relief" in md
    assert "NIIT relief" in md
    assert "Federal tax savings (total)" in md


def test_render_markdown_collapses_fed_savings_when_no_niit_relief():
    # Below-threshold taxpayer → no NIIT relief → single "Federal tax savings" row.
    # extract_baseline_inputs reads wages from line_1z_total_wages, so we must
    # drop the wages too (not just line_11_agi) to push keystone AGI under $250K.
    res = _load("result.json")
    res["form_1040"]["line_1a_wages"] = 80000
    res["form_1040"]["line_1z_total_wages"] = 80000
    res["form_1040"]["line_11_agi"] = 106000
    res["form_1040"]["line_24_total_tax"] = 6000
    r = lh.build_harvest(
        res, _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
        _load("holdings.json"), 2026, name="low", today=TODAY)
    assert r.niit_relief == 0  # sanity: below threshold, no relief
    md = lh.render_markdown(r)
    # The table row split is what we're checking — the caveats section ALSO
    # mentions "NIIT relief" when explaining the concept, so use the table-row
    # marker as the precise signal.
    assert "Federal NIIT relief (§1411" not in md
    assert "Federal regular-tax relief" not in md
    assert "Federal tax savings" in md  # collapsed row still present
    # And the warning banner should not show (threshold IS in tax_law)
    assert "NIIT NOT MODELED" not in md


def test_render_markdown_shows_niit_banner_when_not_modeled():
    law = _load("tax_law_2026.json")
    law["federal"].pop("niit", None)
    r = _build(tax_law=law)
    md = lh.render_markdown(r)
    assert "NIIT NOT MODELED" in md


# --------------------------------------------------------------------------
# Share-level wash-sale proration (the v1.5 fix for Codex P2)
# --------------------------------------------------------------------------

def _holdings_with(lots, txns=None):
    # Proration tests state complete history for every account they name, so
    # what they measure is the matcher, not AA127's hold for missing history.
    accounts = sorted({l["account"] for l in lots}
                      | {t["account"] for t in (txns or []) if t.get("account")})
    return {"as_of": "2026-12-15", "lots": lots,
            "recent_transactions": (txns or []),
            "transaction_coverage": {"accounts": accounts, "from": "2026-11-15",
                                     "through": "2026-12-15"}}


def test_proration_1_share_drip_against_100_share_lot():
    # DRIP buys 1 share of VTSAX inside the window; user wants to harvest the
    # 100-share losing lot. §1091 should disallow 1% of the loss only.
    h = _holdings_with(
        lots=[{"id": "BIG", "ticker": "VTSAX", "account": "A",
               "acquired": "2024-01-01", "quantity": 100,
               "cost_basis": 12000, "current_value": 10000, "tax_advantaged": False}],   # loss $2000
        txns=[{"ticker": "VTSAX", "account": "DRIP",
               "date": "2026-12-01", "kind": "buy", "quantity": 1}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["BIG"]
    # disallowed = (1/100) × $2000 = $20; allowed = $1980
    assert lot.wash_sale_status == "partial"
    assert lot.disallowed_loss == 20
    assert lot.allowed_loss == 1980
    assert "BIG" in r.eligible_lot_ids


def test_proration_exact_match_quantity_fully_blocks():
    # When replacement_qty == lot.quantity, 100% of the loss is disallowed.
    h = _holdings_with(
        lots=[{"id": "X", "ticker": "ABC", "account": "A",
               "acquired": "2024-01-01", "quantity": 50,
               "cost_basis": 5000, "current_value": 3000, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-10", "kind": "buy", "quantity": 50}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["X"]
    assert lot.wash_sale_status == "fully_blocked"
    assert lot.disallowed_loss == 2000
    assert lot.allowed_loss == 0
    assert lot.wash_sale_blocked is True
    assert "X" not in r.eligible_lot_ids


def test_proration_oversize_replacement_still_full_block():
    # Replacement qty > lot.quantity → capped at lot.quantity (matched=quantity);
    # no double-disallowance.
    h = _holdings_with(
        lots=[{"id": "X", "ticker": "ABC", "account": "A",
               "acquired": "2024-01-01", "quantity": 50,
               "cost_basis": 5000, "current_value": 3000, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-10", "kind": "buy", "quantity": 200}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["X"]
    assert lot.wash_sale_status == "fully_blocked"
    assert lot.disallowed_loss == 2000  # capped at full loss; not 4x


def test_proration_missing_quantity_treated_as_inf_full_block():
    # Sparse data fallback: a buy without 'quantity' is +inf in the pool.
    h = _holdings_with(
        lots=[{"id": "X", "ticker": "ABC", "account": "A",
               "acquired": "2024-01-01", "quantity": 50,
               "cost_basis": 5000, "current_value": 3000, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-10", "kind": "buy"}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["X"]
    assert lot.wash_sale_status == "fully_blocked"
    assert lot.disallowed_loss == 2000


def test_proration_fifo_match_across_two_losing_lots():
    # 50-share replacement pool against two losing lots of the same ticker:
    # 30 shares (older, sold first under FIFO) + 80 shares (newer).
    # FIFO consumes: 30 from lot A (fully blocks $900), 20 from lot B (partial 25%).
    h = _holdings_with(
        lots=[
            {"id": "A", "ticker": "ABC", "account": "A",
             "acquired": "2020-01-01", "quantity": 30,
             "cost_basis": 3000, "current_value": 2100, "tax_advantaged": False},  # loss $900, LT
            {"id": "B", "ticker": "ABC", "account": "A",
             "acquired": "2025-01-01", "quantity": 80,
             "cost_basis": 8000, "current_value": 6000, "tax_advantaged": False},  # loss $2000, ST
        ],
        txns=[{"ticker": "ABC", "date": "2026-12-10", "kind": "buy", "quantity": 50}],
    )
    r = _build(holdings={**h, "planned_sales": ["A", "B"]})
    ids = {l.id: l for l in r.lots}
    assert ids["A"].wash_sale_status == "fully_blocked"
    assert ids["A"].disallowed_loss == 900
    # B is partial: 20/80 = 25% matched
    assert ids["B"].wash_sale_status == "partial"
    assert ids["B"].disallowed_loss == 500   # 0.25 * $2000
    assert ids["B"].allowed_loss == 1500


def test_proration_no_double_counting_with_multiple_lots_same_ticker():
    # v1 BUG (now fixed): two losing TSLA lots would each see the same 5-share
    # buy and each be fully-blocked, double-counting the disallowance. The fix
    # aggregates the pool ONCE per ticker and distributes it FIFO.
    h = _holdings_with(
        lots=[
            {"id": "old", "ticker": "TSLA", "account": "A",
             "acquired": "2022-01-01", "quantity": 3,
             "cost_basis": 1500, "current_value": 1000, "tax_advantaged": False},   # loss $500, qty 3
            {"id": "new", "ticker": "TSLA", "account": "A",
             "acquired": "2025-01-01", "quantity": 100,
             "cost_basis": 30000, "current_value": 25000, "tax_advantaged": False}, # loss $5000, qty 100
        ],
        txns=[{"ticker": "TSLA", "date": "2026-12-01", "kind": "buy", "quantity": 5}],
    )
    h["planned_sales"] = ["old", "new"]
    r = _build(holdings=h)
    ids = {l.id: l for l in r.lots}
    # FIFO: 3 shares match against `old` first (fully blocks it), 2 left over
    # match against `new` (2/100 = 2% disallowance).
    assert ids["old"].wash_sale_status == "fully_blocked"
    assert ids["old"].disallowed_loss == 500
    assert ids["new"].wash_sale_status == "partial"
    assert ids["new"].disallowed_loss == 100  # 0.02 * $5000


# --------------------------------------------------------------------------
# Tax-advantaged-account handling (the v1.5 fix for Codex P1, Rev. Rul. 2008-5)
# --------------------------------------------------------------------------

@pytest.mark.parametrize("flag", [{}, {"tax_advantaged": None}])
def test_parse_holdings_requires_tax_advantaged(flag):
    # Account type is unknown even though the buy and the Roth lot share a key.
    # Assuming taxable would both offer the Roth loss and hide its purchase.
    h = _holdings_with(
        lots=[{"id": "roth", "ticker": "X", "account": "Roth",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1100, "current_value": 100, **flag}],
        txns=[{"ticker": "X", "account": "Roth", "date": "2026-12-01",
               "quantity": 10, "account_type": None}],
    )
    with pytest.raises(lh.LossHarvestError, match="lot roth.*tax_advantaged.*boolean"):
        _build(holdings=h)


def test_parse_holdings_rejects_non_bool_tax_advantaged():
    # A truthy string like "yes" must NOT silently become True (or False via
    # Python falsiness on empty string) — this field gates phantom-savings.
    bad = {"lots": [{"id": "x", "ticker": "X", "account": "A",
                     "acquired": "2024-01-01", "quantity": 10,
                     "cost_basis": 100, "current_value": 50,
                     "tax_advantaged": "yes"}]}
    with pytest.raises(lh.LossHarvestError, match="boolean"):
        lh.parse_holdings(bad, today=TODAY)


def test_tax_advantaged_lot_excluded_from_eligible():
    # An IRA lot at a clean unrealized loss (no wash signal) is STILL excluded.
    # The exclusion is unconditional, not contingent on §1091.
    h = _holdings_with(
        lots=[
            {"id": "ira", "ticker": "XYZ", "account": "My Roth IRA",
             "acquired": "2024-01-01", "quantity": 50,
             "cost_basis": 10000, "current_value": 7000,
             "tax_advantaged": True},
            {"id": "tax", "ticker": "ABC", "account": "Schwab",
             "acquired": "2024-01-01", "quantity": 50,
             "cost_basis": 5000, "current_value": 3000, "tax_advantaged": False},  # control: taxable, eligible
        ],
    )
    r = _build(holdings=h)
    assert "ira" not in r.eligible_lot_ids
    assert "tax" in r.eligible_lot_ids
    # The IRA's $3000 loss is accounted for under tax_advantaged_loss, not
    # silently dropped.
    assert r.tax_advantaged_loss == 3000
    assert r.total_loss_harvested == 2000  # only the taxable ABC lot


def test_wash_sale_basis_plan_separates_taxable_and_ira_replacements():
    h = _holdings_with(
        lots=[{"id": "sale", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-02", "quantity": 2,
               "account": "Retirement", "account_type": "ira", "owner_is_taxpayer": True},
              {"ticker": "ABC", "date": "2026-12-01", "quantity": 3,
               "account": "Broker", "account_type": "taxable", "cost_basis": 240}])
    before = json.loads(json.dumps(h))
    r = _build(holdings=h)
    lot = next(l for l in r.lots if l.id == "sale")
    # $500 / 10 shares = $50 loss/share; 3 taxable shares defer $150,
    # 2 IRA shares permanently lose $100. Current allowed loss stays $250.
    assert (lot.disallowed_loss, lot.allowed_loss) == (250, 250)
    taxable, ira = lot.wash_sale_adjustments
    assert taxable["replacement_purchase_index"] == 1  # earlier buy matched first
    assert taxable["basis_increase"] == 150
    assert taxable["matched_basis_before"] == 240
    assert taxable["matched_basis_after"] == 390
    assert ira["basis_increase"] == 0 and ira["permanent_loss"] == 100
    assert all(a["complete"] for a in lot.wash_sale_adjustments)
    assert h == before
    md = lh.render_markdown(r)
    assert "replacement basis plan" in md
    assert "| Wash-sale loss deferred into replacement basis | $150 |" in md
    assert "| Loss this plan loses for good (an IRA bought the replacement) | $100 |" in md
    assert r.effects["replacement_basis"] == {
        "deferred": 150, "permanent": 100, "unresolved": 0,
    }
    assert lh._report_to_dict(r)["lots"][0]["wash_sale_adjustments"]


def test_replacement_effects_only_count_scheduled_sales():
    report = _build()
    assert report.effects["replacement_basis"] == {
        "deferred": 0, "permanent": 0, "unresolved": 750,
    }
    assert "| Wash-sale loss with unresolved replacement basis | $750 |" in (
        lh.render_markdown(report))

    holdings = _holdings_with(
        lots=[{"id": "blocked", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-01", "quantity": 10,
               "account": "Broker", "account_type": "taxable", "cost_basis": 600}])
    blocked = _build(holdings=holdings)
    assert blocked.wash_sale_blocked_loss == 500
    assert blocked.eligible_lot_ids == []
    assert blocked.effects["replacement_basis"] == {
        "deferred": 0, "permanent": 0, "unresolved": 0,
    }
    assert "blocked (not sold by this plan)" in lh.render_markdown(blocked)


def test_basis_plan_consumes_replacement_shares_once_across_lots():
    h = _holdings_with(
        lots=[{"id": "first", "ticker": "ABC", "account": "Broker",
               "acquired": "2023-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False},
              {"id": "second", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 2000, "current_value": 1000, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-01", "quantity": 15,
               "account_type": "taxable", "cost_basis": 1200}])
    h["planned_sales"] = ["first", "second"]
    r = _build(holdings=h)
    plans = {l.id: l.wash_sale_adjustments[0] for l in r.lots}
    # First 10 shares defer $500; next 5 defer $500. The $1,200 purchase
    # basis splits $800/$400, so matched bases become $1,300/$900.
    assert plans["first"]["matched_basis_after"] == 1300
    assert plans["second"]["matched_basis_after"] == 900
    assert sum(a["matched_quantity"] for a in plans.values()) == 15
    assert sum(a["basis_increase"] for a in plans.values()) == 1000


@pytest.mark.parametrize("kind,quantity", [(None, 5), ("taxable", None),
                                        ("other_tax_advantaged", 5), ("ira", 5)])
def test_missing_replacement_facts_never_claim_future_basis(kind, quantity):
    h = _holdings_with(
        lots=[{"id": "sale", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-01", "quantity": quantity,
               "account_type": kind}])
    r = _build(holdings=h)
    a = r.lots[0].wash_sale_adjustments[0]
    assert a["basis_increase"] is None and a["permanent_loss"] is None
    assert not a["complete"]
    assert "Replacement basis is unresolved" in lh.render_markdown(r)


def test_basis_plan_conserves_cents_across_replacement_purchases():
    h = _holdings_with(
        lots=[{"id": "sale", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 3,
               "cost_basis": 1, "current_value": 0, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": f"2026-12-0{day}", "quantity": 1,
               "account_type": "taxable"} for day in (1, 2, 3)])
    a = _build(holdings=h).lots[0].wash_sale_adjustments
    # Three shares divide a $1 disallowance: carry the rounding cent rather
    # than independently rounding thirds and dropping a cent.
    assert [p["basis_increase"] for p in a] == [.33, .34, .33]


@pytest.mark.parametrize("field,value", [("account_type", "guessed"),
                                        ("cost_basis", True), ("cost_basis", -1),
                                        ("cost_basis", float("nan")),
                                        ("cost_basis", float("inf"))])
def test_invalid_replacement_basis_metadata_refuses(field, value):
    h = _holdings_with(
        lots=[{"id": "sale", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-01", "quantity": 5,
               field: value}])
    with pytest.raises(lh.LossHarvestError):
        _build(holdings=h)


def test_replacement_classification_must_agree_with_the_listed_account():
    h = _holdings_with(
        lots=[{"id": "sale", "ticker": "ABC", "account": "Broker",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-01", "quantity": 5,
               "account": "Broker", "account_type": "ira"}])
    with pytest.raises(lh.LossHarvestError, match="conflicts"):
        _build(holdings=h)


def test_tax_advantaged_lot_excluded_even_with_wash_signal():
    # A wash buy of the same IRA-held ticker does NOT bring the IRA lot into
    # blocked or eligible — it stays "clear" because the loss isn't deductible
    # to begin with (no §1091 disallowance is meaningful).
    h = _holdings_with(
        lots=[{"id": "ira", "ticker": "XYZ", "account": "Trad IRA",
               "acquired": "2024-01-01", "quantity": 50,
               "cost_basis": 10000, "current_value": 7000,
               "tax_advantaged": True}],
        txns=[{"ticker": "XYZ", "date": "2026-12-01", "kind": "buy",
               "quantity": 10}],
    )
    r = _build(holdings=h)
    ids = {l.id: l for l in r.lots}
    assert ids["ira"].wash_sale_status == "clear"
    assert ids["ira"].disallowed_loss == 0
    assert r.wash_sale_blocked_loss == 0
    # The full IRA loss flows to tax_advantaged_loss.
    assert r.tax_advantaged_loss == 3000


def test_rev_rul_2008_5_ira_buy_poisons_taxable_harvest():
    # Rev. Rul. 2008-5: a buy in an IRA within ±30 days of a taxable sale at
    # a loss IS a wash sale (even though the IRA's own losses aren't deductible).
    # The pool must include IRA buys; the disallowance applies to the TAXABLE lot.
    h = _holdings_with(
        lots=[{"id": "tax", "ticker": "ZZZ", "account": "Schwab",
               "acquired": "2024-01-01", "quantity": 20,
               "cost_basis": 4000, "current_value": 2000, "tax_advantaged": False}],   # $2000 LT loss, taxable
        txns=[
            # IRA buy of 5 shares 10d before the harvest — STILL trips §1091
            # on the taxable lot per Rev. Rul. 2008-5.
            {"ticker": "ZZZ", "account": "Vanguard IRA",
             "date": "2026-12-05", "kind": "buy", "quantity": 5},
        ],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["tax"]
    # 5/20 = 25% matched → disallowed $500; allowed $1500. Partial → eligible.
    assert lot.wash_sale_status == "partial"
    assert lot.disallowed_loss == 500
    assert lot.allowed_loss == 1500
    assert "tax" in r.eligible_lot_ids


def test_render_markdown_includes_tax_advantaged_section_when_present():
    r = _build()  # fixture has L5 in Fidelity IRA
    md = lh.render_markdown(r)
    assert "Tax-advantaged account positions" in md
    assert "no deductible loss" in md
    assert "META" in md
    assert "Fidelity IRA" in md


def test_render_markdown_omits_tax_advantaged_section_when_no_such_lots():
    # All-taxable holdings → the tax-advantaged section should not appear at all.
    h = _holdings_with(
        lots=[{"id": "x", "ticker": "X", "account": "Schwab",
               "acquired": "2024-01-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 500, "tax_advantaged": False}],
    )
    r = _build(holdings=h)
    md = lh.render_markdown(r)
    assert "Tax-advantaged account positions" not in md


# --------------------------------------------------------------------------
# Lot-aware pool aggregation (v1.5 fix for Codex P2: a lot's own acquisition
# is NOT a replacement for the lot itself — the shares being sold can't be
# their own §1091 replacement)
# --------------------------------------------------------------------------

def test_self_acquisition_in_window_not_counted_as_replacement():
    # The textbook simple harvest: buy 10 ABC on 12-01 in Schwab, harvest on 12-15.
    # The brokerage CSV's record of the 12-01 buy (same account) must NOT block
    # the lot — those 10 shares ARE the lot being sold.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
               "kind": "buy", "quantity": 10}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "clear"
    assert lot.disallowed_loss == 0
    assert lot.allowed_loss == 300
    assert "A" in r.eligible_lot_ids


def test_buy_qty_exceeds_lot_qty_excess_blocks():
    # 15-share buy on 12-01 in Schwab: lot A=10 (harvest) + B=5 (held at gain),
    # both in Schwab. The 5 excess shares ARE replacements for A's sale.
    h = _holdings_with(
        lots=[
            {"id": "A", "ticker": "ABC", "account": "Schwab",
             "acquired": "2026-12-01", "quantity": 10,
             "cost_basis": 1000, "current_value": 700, "tax_advantaged": False},
            {"id": "B", "ticker": "ABC", "account": "Schwab",
             "acquired": "2026-12-01", "quantity": 5,
             "cost_basis": 500, "current_value": 600, "tax_advantaged": False},  # at a GAIN, still held
        ],
        txns=[{"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
               "kind": "buy", "quantity": 15}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "partial"
    assert lot.disallowed_loss == 150  # 50% of $300
    assert lot.allowed_loss == 150


def test_separate_post_acquisition_buy_still_blocks():
    # Both buys in Schwab: lot's own 10-share buy + separate 3-share buy 7 days
    # later. Lot is partial-blocked by the 3 genuine replacement shares.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 10},
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-08",
             "kind": "buy", "quantity": 3},
        ],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "partial"
    assert lot.disallowed_loss == 90   # 30% of $300
    assert lot.allowed_loss == 210


def test_inf_qty_buy_matching_lot_acquisition_assumed_self():
    # Sparse-data heuristic, NARROWED by account match: a qty-less buy whose
    # (date, ticker, account) matches a harvest lot's acquisition is assumed
    # to BE that lot's acquisition (contribution 0).
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "account": "Schwab",
               "date": "2026-12-01", "kind": "buy"}],  # qty None
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "clear"
    assert lot.allowed_loss == 300


def test_inf_qty_buy_not_matching_lot_still_full_blocks():
    # Quantity-less buy whose date does NOT match any harvest lot — genuine
    # unknown replacement. Stays inf → full block.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2024-01-01", "quantity": 10,  # OUT of window
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "account": "Schwab",
               "date": "2026-12-05", "kind": "buy"}],  # qty None
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "fully_blocked"


def test_self_acquisition_does_not_exclude_other_tickers():
    # Per-(ticker, date, account): a buy of DEF on the same date+account as
    # ABC lot's acquisition still blocks DEF lots normally.
    h = _holdings_with(
        lots=[
            {"id": "A", "ticker": "ABC", "account": "Schwab",
             "acquired": "2026-12-01", "quantity": 10,
             "cost_basis": 1000, "current_value": 700, "tax_advantaged": False},
            {"id": "D", "ticker": "DEF", "account": "Schwab",
             "acquired": "2020-01-01", "quantity": 5,  # acquired out of window
             "cost_basis": 1000, "current_value": 700, "tax_advantaged": False},
        ],
        txns=[
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 10},
            {"ticker": "DEF", "account": "Schwab", "date": "2026-12-05",
             "kind": "buy", "quantity": 5},  # genuine replacement for D
        ],
    )
    r = _build(holdings=h)
    ids = {l.id: l for l in r.lots}
    assert ids["A"].wash_sale_status == "clear"   # self-acquisition excluded
    assert ids["D"].wash_sale_status == "fully_blocked"  # 5/5 = 100% blocked


def test_tax_advantaged_lot_does_not_earn_self_acquisition_exclusion():
    # IRA buy with matching account as IRA lot, but IRA lot is tax_advantaged
    # → excluded from own_qty filter. Buy fully contributes to pool against
    # the taxable lot (Rev. Rul. 2008-5: IRA buys ARE replacements for taxable).
    h = _holdings_with(
        lots=[
            {"id": "ira", "ticker": "ABC", "account": "Fidelity IRA",
             "acquired": "2026-12-01", "quantity": 5,
             "cost_basis": 500, "current_value": 300,
             "tax_advantaged": True},
            {"id": "tax", "ticker": "ABC", "account": "Schwab",
             "acquired": "2024-01-01", "quantity": 10,   # acquired out of window
             "cost_basis": 1000, "current_value": 700, "tax_advantaged": False},
        ],
        txns=[{"ticker": "ABC", "account": "Fidelity IRA",
               "date": "2026-12-01", "kind": "buy", "quantity": 5}],
    )
    r = _build(holdings=h)
    ids = {l.id: l for l in r.lots}
    assert ids["tax"].wash_sale_status == "partial"
    assert ids["tax"].disallowed_loss == 150  # 50% of $300


# --- Account-aware self-exclusion (v1.5 fix for Codex P1) ---

def test_cross_account_buy_on_same_date_does_not_earn_self_exclusion():
    # Codex's canonical P1 case: taxable lot in Schwab + spouse buy of 5 ABC
    # on the SAME day in Spouse Schwab. The spouse buy is a GENUINE §1091
    # replacement (Rev. Rul. 2008-5 + spousal-account rules); it MUST NOT be
    # absorbed by the taxable lot's own-acquisition exclusion.
    h = _holdings_with(
        lots=[{"id": "tax", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 10},  # taxable lot's own
            {"ticker": "ABC", "account": "Spouse Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 5},   # cross-account replacement
        ],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["tax"]
    # Schwab buy excluded (matches account); spouse 5 shares are the genuine
    # replacement → 5/10 = 50% disallowed.
    assert lot.wash_sale_status == "partial"
    assert lot.disallowed_loss == 150  # 50% of $300
    assert lot.allowed_loss == 150


def test_inf_qty_cross_account_buy_stays_full_block():
    # Qty-less buy in a DIFFERENT account on the same date as a Schwab lot's
    # acquisition must NOT trigger the sparse-data self heuristic — the
    # heuristic is scoped to same-account buys.
    h = _holdings_with(
        lots=[{"id": "tax", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "account": "Spouse Schwab",
               "date": "2026-12-01", "kind": "buy"}],  # qty None
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["tax"]
    assert lot.wash_sale_status == "fully_blocked"


def test_buy_without_account_does_not_earn_self_exclusion():
    # The schema requires non-empty `account` on lots, so a buy txn without an
    # `account` field can NEVER be matched to a lot for self-exclusion (lot
    # account != "" by construction). Conservative behavior: buy fully
    # contributes to the pool, blocking the lot. Users wanting self-exclusion
    # MUST record account on buy txns — brokerage CSV exports always have it.
    # This direction is correct per the bias-direction taxonomy: an unmatched
    # buy that's actually self over-blocks (under-recommends, recoverable);
    # an unmatched buy that's a real cross-account replacement correctly blocks.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-01",
               "kind": "buy", "quantity": 10}],  # no account field
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "fully_blocked"
    assert lot.disallowed_loss == 300


# --- Budget consumption across same-(date, account) buys (v1.5 fix for Codex P2#10) ---

def test_same_date_split_fill_consumes_budget_once():
    # Codex's canonical case: lot's own 10-share buy + a separate same-day
    # 5-share buy in the same account. Pre-fix both buys independently
    # subtracted the full 10-share lot quantity → pool=0 → false-clear.
    # Post-fix: budget=10 consumed by the 10-share buy → 5-share buy now
    # contributes its full quantity → 50% disallowed.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 10},  # lot's own acquisition
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 5},   # separate same-day replacement
        ],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "partial"
    assert lot.disallowed_loss == 150  # 50% of $300
    assert lot.allowed_loss == 150


def test_same_date_known_then_inf_blocks_fully():
    # When known-qty buys exhaust the budget, a same-group qty-less buy
    # is a genuine unknown-qty replacement → full block. Order-independent
    # because group is sorted qty-known-first.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 10},
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy"},  # qty unknown
        ],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "fully_blocked"


def test_same_date_inf_beside_a_known_buy_is_an_unknown_replacement():
    # Budget 10, a known buy of 5, then a quantity-less buy. Filling the rest
    # of the budget with it guessed which buy was the lot: beside an older lot,
    # the known buy's shares were the replacement and the plan over-stated.
    # The quantity is the filer's to supply.
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy", "quantity": 5},
            {"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
             "kind": "buy"},  # qty unknown
        ],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "fully_blocked" and "qty unknown" in lot.wash_sale_reason
    h["recent_transactions"][1]["quantity"] = 5
    assert {l.id: l for l in _build(holdings=h).lots}["A"].wash_sale_status == "clear"


def test_one_purchase_can_link_shares_to_two_sold_lots():
    # A's ten shares match B's five and the five unmatched shares in this buy.
    # When B sells, its own five shares are excluded and A's match the sale.
    h = _holdings_with(
        lots=[
            {"id": "A", "ticker": "ABC", "account": "Schwab",
             "acquired": "2026-12-01", "quantity": 10,
             "cost_basis": 1000, "current_value": 700, "tax_advantaged": False},  # loss $300
            {"id": "B", "ticker": "ABC", "account": "Schwab",
             "acquired": "2026-12-01", "quantity": 5,
             "cost_basis": 500, "current_value": 350, "tax_advantaged": False},   # loss $150
        ],
        txns=[{"ticker": "ABC", "account": "Schwab", "date": "2026-12-01",
               "kind": "buy", "quantity": 20}],  # 15 self + 5 replacement
    )
    r = _build(holdings={**h, "planned_sales": ["B", "A"]})
    ids = {l.id: l for l in r.lots}
    assert r.planned_sale_lot_ids == ["A", "B"]
    assert ids["A"].disallowed_loss == 300
    assert ids["B"].basis_received == 150 and ids["B"].disallowed_loss == 300
    # A and B were acquired the same day, so either may be sold first, and the
    # order decides which loss is deferred into a known basis: none is certain.
    assert r.effects["replacement_basis"] == {"deferred": 0, "permanent": 0, "unresolved": 450}
    assert r.total_loss_harvested == 0


def test_account_match_case_insensitive():
    # Schwab Brokerage vs schwab brokerage should be treated as the same
    # account for self-exclusion purposes (strip+lowercase normalization).
    h = _holdings_with(
        lots=[{"id": "A", "ticker": "ABC", "account": "Schwab Brokerage",
               "acquired": "2026-12-01", "quantity": 10,
               "cost_basis": 1000, "current_value": 700, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "account": "  schwab brokerage  ",
               "date": "2026-12-01", "kind": "buy", "quantity": 10}],
    )
    r = _build(holdings=h)
    lot = {l.id: l for l in r.lots}["A"]
    assert lot.wash_sale_status == "clear"


def test_a_fully_blocked_lot_leaves_replacement_shares_for_a_later_lots_sale():
    h = _holdings_with(
        lots=[
            {"id": "first",  "ticker": "ZZZ", "account": "A",
             "acquired": "2020-01-01", "quantity": 10,
             "cost_basis": 1000, "current_value": 500, "tax_advantaged": False},
            {"id": "second", "ticker": "ZZZ", "account": "A",
             "acquired": "2025-01-01", "quantity": 10,
             "cost_basis": 1000, "current_value": 500, "tax_advantaged": False},
        ],
        # 10-share replacement pool exactly absorbed by the first lot.
        txns=[{"ticker": "ZZZ", "date": "2026-12-10", "kind": "buy", "quantity": 10}],
    )
    r = _build(holdings=h)
    ids = {l.id: l for l in r.lots}
    # The first sale takes all ten shares and stays in the plan for that, so
    # the second is clear; dropped, it would leave them to block the second.
    assert ids["first"].wash_sale_status == "fully_blocked"
    assert ids["second"].wash_sale_status == "clear" and ids["second"].sell_with == ["first"]
    assert r.planned_sale_lot_ids == ["first", "second"] and r.eligible_lot_ids == ["second"]
    assert r.total_loss_harvested == 500 and r.unverified_loss == 0


def test_build_harvest_excludes_gains_from_eligible_set():
    r = _build()
    # L3 is the only gain lot
    assert "L3" not in r.eligible_lot_ids


def test_build_harvest_zero_eligible_when_no_losses():
    # All gains, no losses
    h = {
        "as_of": "2026-12-15",
        "lots": [{"id": "G1", "ticker": "X", "account": "A",
                  "acquired": "2024-01-01", "quantity": 10,
                  "cost_basis": 100, "current_value": 500, "tax_advantaged": False}],
    }
    r = _build(holdings=h)
    assert r.total_loss_harvested == 0
    assert r.fed_savings == 0
    assert r.state_savings == 0
    assert r.eligible_lot_ids == []


def test_build_harvest_loss_exceeds_gains_triggers_3k_cap_and_carryforward():
    # No baseline gains — synthesize a result.json fixture with zero Sched D.
    h = _holdings_with([{"id": "BIG", "ticker": "ZZZ", "account": "A",
                         "acquired": "2020-01-01", "quantity": 100,
                         "cost_basis": 60000, "current_value": 50000, "tax_advantaged": False}])  # LT loss 10000
    res = _load("result.json")
    _set_line_7(res, 0)
    res["schedule_d"] = {
        "part_i_short_term": {"line_7_net_short_term": 0},
        "part_ii_long_term": {"line_15_net_long_term": 0},
        "line_16_combined": 0,
    }
    r = lh.build_harvest(
        res, _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
        h, 2026, name="cap-test", today=TODAY)
    # Net loss 10000: $3000 used against ordinary, $7000 carries forward
    assert r.capital_loss_used_against_ordinary == 3000
    assert r.capital_loss_carryforward == 7000
    assert r.effects["carryforward"]["after"] == {
        "short_term": 0, "long_term": 7000, "total": 7000}


def test_build_harvest_mfs_uses_1500_loss_cap():
    h = _holdings_with([{"id": "BIG", "ticker": "ZZZ", "account": "A",
                         "acquired": "2020-01-01", "quantity": 100,
                         "cost_basis": 60000, "current_value": 50000,
                         "tax_advantaged": False, "owner": "taxpayer"}])
    res = _load("result.json")
    res["meta"]["filing_status"] = "MFS"
    _set_line_7(res, 0)
    res["schedule_d"] = {
        "part_i_short_term": {"line_7_net_short_term": 0},
        "part_ii_long_term": {"line_15_net_long_term": 0},
        "line_16_combined": 0,
    }
    profile = _load("taxpayer_profile.json")
    profile["filing_status"] = "MFS"
    law = _load("tax_law_2026.json")
    r = lh.build_harvest(res, profile, law, h, 2026, name="mfs-cap", today=TODAY)
    assert r.capital_loss_used_against_ordinary == 1500
    assert r.capital_loss_carryforward == 8500
    assert r.effects["carryforward"]["after"] == {
        "short_term": 0, "long_term": 8500, "total": 8500}


def _set_line_7(res, gain):
    """Line 7, with line 11 moved by as much: a plan refuses a return whose lines disagree."""
    form = res["form_1040"]
    form["line_11_agi"] += gain - form["line_7_capital_gain"]
    form["line_7_capital_gain"] = gain


def _carryover_build(schedule_d, line_7, *, agi=None, deductions=30000, standard=30000):
    res = _load("result.json")
    _set_line_7(res, line_7)
    if agi is not None:
        res["form_1040"]["line_11_agi"] = agi
    res["form_1040"]["line_12_standard_deduction"] = standard
    if deductions is not None:
        res["form_1040"]["line_14_total_deductions"] = deductions
    if schedule_d is None:
        del res["schedule_d"]
    else:
        res["schedule_d"] = schedule_d
    return lh.build_harvest(
        res, _load("taxpayer_profile.json"), _load("tax_law_2026.json"),
        _load("holdings.json"), 2026, name="carryforward", today=TODAY)


def _by_term(short_term, long_term):
    return {"part_i_short_term": {"line_7_net_short_term": short_term},
            "part_ii_long_term": {"line_15_net_long_term": long_term},
            "line_16_combined": short_term + long_term}


def test_harvest_separates_existing_carryover_from_this_years_effects():
    report = _carryover_build(_by_term(-10000, 0), -3000)
    effects = lh._report_to_dict(report)["effects"]
    assert effects["current_year"] == {"federal": 0, "state": 0, "total": 0}
    assert effects["carryforward"] == {
        "baseline": {"short_term": 7000, "long_term": 0, "total": 7000},
        "after": {"short_term": 9500, "long_term": 3750, "total": 13250},
        "added": {"short_term": 2500, "long_term": 3750, "total": 6250},
        "lower_bound": False, "lower_bound_reasons": [], "gains_source": "by_term",
    }
    assert report.capital_loss_carryforward == 13250
    md = lh.render_markdown(report)
    assert "| **Total savings this year** | **$0** |" in md
    assert "| Capital-loss deduction (Schedule D line 21) | $3,000 | $3,000 |" in md
    assert "| Capital-loss carryforward added | $6,250 |" in md
    assert "| Short-term capital-loss carryforward added | $2,500 |" in md
    assert "| Long-term capital-loss carryforward added | $3,750 |" in md
    assert "lower bounds" not in md


def test_carryforward_flags_taxable_income_floored_only_after_harvest():
    # The keystone's taxable income is 2,000 before the harvest and floors at 0
    # after it (true -1,000), so the worksheet uses less than the 3,000 cap.
    report = _carryover_build(_by_term(2000, 0), 2000, agi=260000,
                              deductions=258000, standard=258000)
    carryforward = report.effects["carryforward"]
    assert carryforward["lower_bound"] is True
    assert carryforward["after"] == {"short_term": 0, "long_term": 1250, "total": 1250}
    # The floor can move the deduction between terms, so only the total is a bound.
    assert carryforward["added"] == {"short_term": None, "long_term": None, "total": 1250}
    md = lh.render_markdown(report)
    assert "carryforward figures are lower bounds" in md
    assert "| Capital-loss carryforward added | $1,250 |" in md
    assert "Short-term capital-loss carryforward added" not in md


def test_carryforward_flags_a_negative_return_taxable_income():
    # The keystone omits line-10 adjustments, so its taxable income stays
    # positive while the return's line 11 less line 14 is below zero.
    report = _carryover_build(_by_term(-10000, 0), -3000, deductions=258000)
    carryforward = report.effects["carryforward"]
    assert carryforward["lower_bound"] is True
    assert carryforward["added"] == {"short_term": None, "long_term": None, "total": 6250}
    assert "carryforward figures are lower bounds" in lh.render_markdown(report)


@pytest.mark.parametrize("deductions", [None, 0])  # Absent, or the template's underived 0.
def test_carryforward_flags_a_return_without_line_14(deductions):
    report = _carryover_build(_by_term(-10000, 0), -3000, deductions=deductions)
    assert report.effects["carryforward"]["lower_bound_reasons"] == ["taxable_income"]


def test_carryforward_has_no_bound_without_a_capital_loss():
    report = _carryover_build(_by_term(20000, 0), 20000, agi=278000,
                              deductions=None, standard=300000)
    carryforward = report.effects["carryforward"]
    assert carryforward["lower_bound"] is False
    assert carryforward["after"] == {"short_term": 0, "long_term": 0, "total": 0}
    assert "lower bounds" not in lh.render_markdown(report)


def test_carryforward_has_no_term_split_without_schedule_d_detail():
    report = _carryover_build({"line_16_combined": -20000}, -3000)
    carryforward = report.effects["carryforward"]
    assert carryforward == {
        "baseline": {"short_term": None, "long_term": None, "total": 17000},
        "after": {"short_term": None, "long_term": None, "total": 23250},
        "added": {"short_term": None, "long_term": None, "total": 6250},
        "lower_bound": False, "lower_bound_reasons": [], "gains_source": "line_16",
    }
    md = lh.render_markdown(report)
    assert "not split by term" in md
    assert "Short-term capital-loss carryforward added" not in md


def test_carryforward_from_a_capped_line_7_is_a_lower_bound():
    report = _carryover_build(None, -3000)
    carryforward = report.effects["carryforward"]
    assert carryforward["lower_bound"] is True
    assert carryforward["after"] == {"short_term": None, "long_term": None, "total": 6250}
    assert carryforward["lower_bound_reasons"] == ["line_7_capped"]
    assert "Form 1040 line 7 caps" in lh.render_markdown(report)


def test_an_uncapped_line_7_loss_is_not_a_lower_bound():
    report = _carryover_build(None, -2000)
    carryforward = report.effects["carryforward"]
    assert carryforward["lower_bound"] is False
    assert carryforward["after"] == {"short_term": None, "long_term": None, "total": 5250}
    assert "lower bounds" not in lh.render_markdown(report)


def test_no_term_note_without_a_carryforward():
    report = _carryover_build(None, 20000, agi=278000)
    assert report.effects["carryforward"]["after"]["total"] == 0
    assert "not split by term" not in lh.render_markdown(report)


@pytest.mark.parametrize("schedule_d, line_7", [
    ({"line_16_combined": 0}, 0), (None, 0),
    # Blank nets over a sale: a PFIC return is one the builder does not check.
    ({"part_i_short_term": {"line_1a_1099b_box_a": {"proceeds": 1000, "cost": 10000}}}, 0),
    ({"part_ii_long_term": {"line_14_prior_year_carryover": -9000}}, 0)])
def test_a_zero_combined_baseline_is_not_split_by_term(schedule_d, line_7):
    # ST +10,000 and LT -10,000 also net to zero, so the split stays unknown.
    report = _carryover_build(schedule_d, line_7)
    carryforward = report.effects["carryforward"]
    assert carryforward["added"] == {"short_term": None, "long_term": None, "total": 3250}
    assert "not split by term" in lh.render_markdown(report)


def test_the_blank_template_schedule_d_is_no_activity():
    # The template ships blank nets, and the builder leaves them on a return
    # with no sale. An amount on line 7 beside them came from somewhere else.
    template = Path(lh.__file__).parents[1] / "templates" / "result_template.json"
    schedule_d = json.loads(template.read_text())["schedule_d"]
    report = _carryover_build(schedule_d, 0)
    assert "not split by term" not in lh.render_markdown(report)
    added = report.effects["carryforward"]["added"]
    assert added["short_term"] + added["long_term"] == added["total"] == 3250
    with pytest.raises(lh.ScenarioError, match="does not reproduce this return.*line 11"):
        _carryover_build(schedule_d, -2000)


def test_a_short_term_loss_lowers_the_investment_tax():
    # 20,000 of short-term gain at an income far over the limit, less a 5,000
    # short-term loss: 3.8% of the 5,000.
    res = _load("result.json")
    res["schedule_d"] = _by_term(20000, 0)
    _set_line_7(res, 20000)
    res["form_1040"]["line_1z_total_wages"] += 200000
    res["form_1040"]["line_11_agi"] += 200000
    holdings = _holdings_with([{"id": "ST", "ticker": "X", "account": "A", "acquired": "2026-06-01", "quantity": 10,
                                "cost_basis": 6000, "current_value": 1000, "tax_advantaged": False}])
    report = lh.build_harvest(res, _load("taxpayer_profile.json"), _load("tax_law_2026.json"), holdings, 2026,
                              name="short", today=TODAY)
    assert report.niit_relief == 190


@pytest.mark.parametrize("part", ["part_i_short_term", "part_ii_long_term"])
def test_schedule_d_with_one_term_is_refused(part):
    schedule_d = _by_term(-10000, 0)
    del schedule_d[part]
    with pytest.raises(lh.LossHarvestError, match="line 7 and line 15"):
        _carryover_build(schedule_d, -3000)


# --------------------------------------------------------------------------
# guards
# --------------------------------------------------------------------------

def test_build_harvest_rejects_wrong_tax_year():
    # Year mismatch is caught by the reused scenario.read_tax_year guard.
    from agents.lib import scenario as scn
    res = _load("result.json")
    res["meta"]["tax_year"] = 2025
    with pytest.raises((lh.LossHarvestError, scn.ScenarioError), match="2025"):
        lh.build_harvest(res, _load("taxpayer_profile.json"),
                         _load("tax_law_2026.json"), _load("holdings.json"),
                         2026, name="x", today=TODAY)


def test_build_harvest_rejects_missing_line_24():
    from agents.lib import scenario as scn
    res = _load("result.json")
    del res["form_1040"]["line_24_total_tax"]
    with pytest.raises((lh.LossHarvestError, scn.ScenarioError),
                       match="line_24|run /tax-compute"):
        lh.build_harvest(res, _load("taxpayer_profile.json"),
                         _load("tax_law_2026.json"), _load("holdings.json"),
                         2026, name="x", today=TODAY)


def test_build_harvest_rejects_invalid_name():
    with pytest.raises(Exception):  # ScenarioError or LossHarvestError
        lh.build_harvest(_load("result.json"), _load("taxpayer_profile.json"),
                         _load("tax_law_2026.json"), _load("holdings.json"),
                         2026, name="../bad", today=TODAY)


# --------------------------------------------------------------------------
# markdown rendering
# --------------------------------------------------------------------------

def test_render_markdown_includes_key_sections():
    r = _build()
    md = lh.render_markdown(r)
    assert "# Tax-Loss Harvest" in md
    assert "harvest" in md.lower()
    assert "Wash sale" in md or "Wash-sale" in md
    assert "Bottom line" in md
    assert "Caveats" in md


def test_render_markdown_warns_when_state_not_modeled():
    law = _load("tax_law_2026.json")
    law["state"] = {"brackets": []}
    r = _build(tax_law=law)
    md = lh.render_markdown(r)
    assert "state" in md.lower()
    assert "not modeled" in md.lower()


def test_render_markdown_flags_wash_blocked_lots():
    r = _build()
    md = lh.render_markdown(r)
    # The blocked lots should be visible to the user as a discrete section / row
    assert "TSLA" in md
    assert "META" in md


# --------------------------------------------------------------------------
# CLI integration
# --------------------------------------------------------------------------

def test_cli_writes_scenario_and_chmod_600(tmp_path):
    ws = _ws(tmp_path)
    out = subprocess.run(
    # `sys.executable`, never a bare "python3" off PATH. The engine refuses
    # to import on an interpreter that is not the workspace venv, so a PATH
    # lookup made these pass or fail on whether the shell had been
    # activated: ten of them failed under `.venv/bin/python -m pytest` on a
    # tree that was green under an activated shell.
        [sys.executable, "-m", "agents.lib.loss_harvest",
         "--result", "result.json", "--workspace", str(ws),
         "--year", "2026", "--holdings", "holdings.json",
         "--name", "cli-test", "--today", "2026-12-15", "--json"],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert out.returncode == 0, out.stderr
    payload = json.loads(out.stdout)
    assert payload["schema"] == "tax-harvest/v1"
    saved = ws / "scenarios" / "cli-test.json"
    assert saved.exists()
    mode = saved.stat().st_mode & 0o777
    assert mode == 0o600


def test_cli_refuses_path_traversal_name(tmp_path):
    ws = _ws(tmp_path)
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.loss_harvest",
         "--result", "result.json", "--workspace", str(ws),
         "--year", "2026", "--holdings", "holdings.json",
         "--name", "../escape", "--today", "2026-12-15"],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert out.returncode != 0
    assert "Invalid" in out.stderr or "name" in out.stderr.lower()


def test_cli_no_save_skips_write(tmp_path):
    ws = _ws(tmp_path)
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.loss_harvest",
         "--result", "result.json", "--workspace", str(ws),
         "--year", "2026", "--holdings", "holdings.json",
         "--name", "no-save-test", "--no-save", "--today", "2026-12-15"],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert out.returncode == 0, out.stderr
    assert not (ws / "scenarios" / "no-save-test.json").exists()


def test_cli_markdown_output(tmp_path):
    ws = _ws(tmp_path)
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.loss_harvest",
         "--result", "result.json", "--workspace", str(ws),
         "--year", "2026", "--holdings", "holdings.json",
         "--name", "md-test", "--today", "2026-12-15"],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert out.returncode == 0, out.stderr
    assert "# Tax-Loss Harvest" in out.stdout


def test_cli_rejects_bad_year(tmp_path):
    ws = _ws(tmp_path)
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.loss_harvest",
         "--result", "result.json", "--workspace", str(ws),
         "--year", "abc", "--holdings", "holdings.json",
         "--today", "2026-12-15"],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert out.returncode != 0


def test_cli_rejects_holdings_outside_workspace(tmp_path):
    ws = _ws(tmp_path)
    out = subprocess.run(
        [sys.executable, "-m", "agents.lib.loss_harvest",
         "--result", "result.json", "--workspace", str(ws),
         "--year", "2026", "--holdings", "/etc/passwd",
         "--today", "2026-12-15"],
        capture_output=True, text=True, cwd=str(REPO),
    )
    assert out.returncode != 0


def test_render_surfaces_1091d_basis_shift_for_fully_blocked():
    """O3: a fully wash-sale-blocked lot's render must say the disallowed loss
    is DEFERRED (added to replacement-share basis per §1091(d), holding period
    tacks per §1223), not lost — with the IRA permanent-loss exception."""
    h = _holdings_with(
        lots=[{"id": "X", "ticker": "ABC", "account": "A",
               "acquired": "2024-01-01", "quantity": 50,
               "cost_basis": 5000, "current_value": 3000, "tax_advantaged": False}],
        txns=[{"ticker": "ABC", "date": "2026-12-10", "kind": "buy", "quantity": 50}],
    )
    md = lh.render_markdown(_build(holdings=h))
    assert "DEFERRED, not lost" in md
    assert "§1091(d)" in md
    assert "§1223" in md
    assert "31 days or more after the last purchase" in md and "Do not sell X on 2026-12-15 before you know" in md
    h["recent_transactions"][0]["account_type"] = "taxable"
    assert "gone for good" not in lh.render_markdown(_build(holdings=h))
    h = _holdings_with(lots=h["lots"], txns=[h["recent_transactions"][0] | {"account": "Roth", "account_type": "ira", "owner_is_taxpayer": True}])
    assert "Do not sell X on 2026-12-15: an IRA bought the replacement, so the loss would be gone for good" in lh.render_markdown(_build(holdings=h))
    assert "PERMANENTLY lost" in md  # the IRA exception


# --------------------------------------------------------------------------
# state_no_income_tax — type-aware harvest banner (no-tax != not-fetched)
# --------------------------------------------------------------------------

class TestStateNoIncomeTaxHelper:
    def test_type_none_is_true(self):
        from agents.lib.loss_harvest import state_no_income_tax
        assert state_no_income_tax({"state": {"type": "none"}}) is True

    def test_missing_type_is_false(self):
        # Absence of the discriminator must NOT read as "no tax" — every
        # pre-existing cache lacks the field.
        from agents.lib.loss_harvest import state_no_income_tax
        assert state_no_income_tax({"state": {"brackets": []}}) is False
        assert state_no_income_tax({"state": {}}) is False
        assert state_no_income_tax({}) is False

    def test_graduated_income_is_false(self):
        from agents.lib.loss_harvest import state_no_income_tax
        assert state_no_income_tax({"state": {"type": "graduated_income"}}) is False


def test_render_markdown_shows_no_income_tax_banner():
    # Round-22 P2: reaching the affirmative banner requires the full
    # residence chain — FL resident + code-matching type-none cache.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    r = _build(tax_law=law, profile=_fl_resident_profile())
    md = lh.render_markdown(r)
    assert "no individual income tax" in md
    assert "correct and complete" in md
    assert "State savings not modeled" not in md


def test_report_to_dict_serializes_state_no_income_tax():
    # FL-type law: the JSON artifact must carry the discriminator so a
    # JSON-only consumer (not just the rendered markdown) can distinguish
    # "no income tax, correctly $0" from "state data never fetched".
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    r = _build(tax_law=law, profile=_fl_resident_profile())
    d = lh._report_to_dict(r)
    assert "state_no_income_tax" in d
    assert d["state_no_income_tax"] is True

    # Absent type (pre-existing unfetched cache) must serialize False.
    r2 = _build()  # default fixture tax_law has no "type" key
    d2 = lh._report_to_dict(r2)
    assert "state_no_income_tax" in d2
    assert d2["state_no_income_tax"] is False


def test_render_markdown_bottom_line_no_income_tax_suffix():
    # Round-22 P2: full residence chain needed for the affirmative suffix.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    r = _build(tax_law=law, profile=_fl_resident_profile())
    md = lh.render_markdown(r)
    assert "(not modeled)" not in md
    assert "(no state income tax)" in md


def test_render_markdown_bottom_line_still_shows_not_modeled_when_unfetched():
    # Regression guard: an unfetched (brackets-empty, no type) cache must
    # keep the original "(not modeled)" bottom-line suffix.
    law = _load("tax_law_2026.json")
    law["state"] = {"brackets": []}
    r = _build(tax_law=law)
    md = lh.render_markdown(r)
    assert "(not modeled)" in md
    assert "(no state income tax)" not in md


# --------------------------------------------------------------------------
# round-6 P2: state_no_income_tax cross-checked against resident state
# --------------------------------------------------------------------------

def test_state_no_income_tax_false_on_known_mismatch():
    # A stale FL type="none" cache left beside a CA taxpayer's workspace
    # must NOT claim "$0 — correct and complete": the flag stays False and
    # a loud state_cache_mismatch note appears instead.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "CA"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="mismatch",
                         today=TODAY)
    assert r.state_no_income_tax is False
    assert r.state_cache_mismatch is not None
    assert "FL" in r.state_cache_mismatch and "CA" in r.state_cache_mismatch
    md = lh.render_markdown(r)
    assert "State cache mismatch" in md
    assert "correct and complete" not in md
    d = lh._report_to_dict(r)
    assert d["state_no_income_tax"] is False
    assert d["state_cache_mismatch"] == r.state_cache_mismatch


def test_state_no_income_tax_true_when_cache_matches_resident():
    # Regression: FL taxpayer + matching FL type="none" cache still gets the
    # true no-tax banner, with no mismatch note.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="match",
                         today=TODAY)
    assert r.state_no_income_tax is True
    assert r.state_cache_mismatch is None
    md = lh.render_markdown(r)
    assert "correct and complete" in md
    assert "State cache mismatch" not in md


def test_state_marginal_rate_ignores_leftover_brackets_when_type_none():
    # Codex round-12 P1 (projection's project_state_tax twin): check_
    # freshness (round 11) flags a type-none cache carrying real leftover
    # brackets as a contradiction, but this function reads the cache
    # directly and never calls check_freshness — a code: "FL", type: "none"
    # cache with leftover CA brackets must NOT have _ordinary_marginal_rate
    # derive a rate from them. type == "none" wins unconditionally.
    from agents.lib.loss_harvest import _state_marginal_rate
    law = {"state": {"type": "none", "code": "FL",
                     "brackets": [{"rate": 0.093, "min": 0, "max": None}]}}
    modeled, rate = _state_marginal_rate(law, "MFJ", 100000)
    assert modeled is False
    assert rate is None


def test_state_marginal_rate_ignores_leftover_brackets_when_type_graduated_income():
    # Codex round-15 P2: the INVERSE contradiction — a code that IS a
    # legitimate no-tax state (FL) but typed "graduated_income" while
    # retaining real leftover brackets must not have this function derive
    # a rate from them either. Round-12 only guarded the type == "none"
    # direction.
    from agents.lib.loss_harvest import _state_marginal_rate
    law = {"tax_year": 2026, "state": {"type": "graduated_income", "code": "FL",
                                       "brackets": [{"rate": 0.093, "min": 0, "max": None}]}}
    modeled, rate = _state_marginal_rate(law, "MFJ", 100000)
    assert modeled is False
    assert rate is None


def test_resolve_state_no_income_tax_inverse_contradiction_is_mismatch():
    # End-to-end companion via the resolver: code says FL (legitimate
    # no-tax) but type says graduated_income with real brackets -> must
    # surface a loud mismatch, not a silent no_income_tax=False/None.
    from agents.lib.loss_harvest import _resolve_state_no_income_tax
    law = {"tax_year": 2026, "state": {"type": "graduated_income", "code": "FL",
                                       "brackets": [{"rate": 0.093, "min": 0, "max": None}]}}
    no_income_tax, mismatch = _resolve_state_no_income_tax(law, "FL", 2026)
    assert no_income_tax is False
    assert mismatch is not None
    assert "FL" in mismatch


def test_build_harvest_fl_with_leftover_brackets_stays_no_income_tax():
    # End-to-end companion: build_harvest must still resolve to "$0 —
    # correct and complete" (a legitimate FL no-tax code/year combo), not
    # fabricated state savings from the contradictory leftover brackets.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL",
                    "brackets": [{"rate": 0.093, "min": 0, "max": None}],
                    "standard_deduction": {"mfj": 11080}}
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="flleftover",
                         today=TODAY)
    assert r.state_modeled is False
    assert r.state_no_income_tax is True
    assert r.state_cache_mismatch is None
    assert r.state_mtr is None
    md = lh.render_markdown(r)
    assert "correct and complete" in md
    assert "State cache mismatch" not in md


def test_resolve_state_no_income_tax_malformed_code_is_mismatch():
    # Codex round-14 P2 (projection's twin fix): a PRESENT-but-INVALID
    # state.code ("FLA") must not collapse to the same "unknown, safe to
    # let brackets through" None a genuinely ABSENT code produces.
    from agents.lib.loss_harvest import _resolve_state_no_income_tax
    law = {"tax_year": 2026, "state": {
        "code": "FLA", "brackets": [{"rate": 0.093, "min": 0, "max": None}]}}
    no_income_tax, mismatch = _resolve_state_no_income_tax(law, "FL", 2026)
    assert no_income_tax is False
    assert mismatch is not None
    assert "FLA" in mismatch


def test_resolve_state_no_income_tax_explicit_null_code_is_mismatch():
    # Codex round-15 P2: an EXPLICIT "code": null (key present, value None)
    # must not collapse to the same "absent, safe to let brackets through"
    # path a genuinely code-less legacy cache gets.
    from agents.lib.loss_harvest import _resolve_state_no_income_tax
    law = {"tax_year": 2026, "state": {
        "code": None, "brackets": [{"rate": 0.093, "min": 0, "max": None}]}}
    no_income_tax, mismatch = _resolve_state_no_income_tax(law, "FL", 2026)
    assert no_income_tax is False
    assert mismatch is not None


def test_build_harvest_malformed_cache_code_surfaces_mismatch():
    # End-to-end companion: build_harvest must NOT fabricate state harvest
    # savings from CA's real brackets under a "FLA"-corrupted code — the
    # cache-code-mismatch check must fire before _state_marginal_rate runs.
    law = _load("tax_law_2026.json")  # real CA graduated brackets
    law["state"]["code"] = "FLA"
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="malformedcode",
                         today=TODAY)
    assert r.state_modeled is False
    assert r.state_no_income_tax is False
    assert r.state_cache_mismatch is not None
    assert "FLA" in r.state_cache_mismatch
    md = lh.render_markdown(r)
    assert "correct and complete" not in md


def test_state_no_income_tax_unknown_resident_degrades_not_affirms():
    # Codex round-22 P2 (REPLACES the pre-round-22 "legacy cache-only"
    # behavior this test used to pin): "$0 — correct and complete" is an
    # affirmative claim about the TAXPAYER's state, and with no
    # address.state there is no one to attribute the cache's type-none
    # declaration to — a stale FL cache beside a profile whose address
    # block was lost must NOT produce the confident claim (the taxpayer
    # may live in CA). Mirrors projection._resolve_state_no_income_tax,
    # which returns (False, None, None) in the same scenario. The degrade
    # stays QUIET (no mismatch warning) — a missing address is not
    # evidence of cache corruption.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    profile = _load("taxpayer_profile.json")
    assert profile.get("address") is None  # fixture precondition
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="unknown",
                         today=TODAY)
    assert r.state_no_income_tax is False
    assert r.state_cache_mismatch is None
    md = lh.render_markdown(r)
    assert "correct and complete" not in md
    assert "State cache mismatch" not in md


def test_build_harvest_year_mismatch_hard_errors():
    # Round-9 P2 introduced this check inside _resolve_state_no_income_tax;
    # round-11 P2 found that _rate_kwargs/compute_scenario already consume
    # the (possibly wrong-year) cache's FEDERAL brackets/thresholds before
    # that check ever runs, so fed_savings would be silently wrong while
    # only a STATE-labeled warning appeared. build_harvest now hard-errors
    # on a tax_year mismatch immediately after read_tax_year, before any
    # rate derivation — e.g. a tax_law_2026.json body that actually says
    # "tax_year": 2020 must not silently price a TY2026 harvest off 2020
    # rates.
    law = _load("tax_law_2026.json")
    law["tax_year"] = 2020
    law["state"] = {"type": "none", "code": "FL"}
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    with pytest.raises(lh.LossHarvestError, match="tax_year"):
        lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="yearmismatch",
                         today=TODAY)


def test_build_harvest_year_mismatch_hard_errors_unknown_resident():
    # The resident-unknown branch inside _resolve_state_no_income_tax
    # normally trusts cache_says_none on its own (legacy behavior) — but
    # build_harvest's top-level guard fires before that function is ever
    # reached, regardless of whether the resident state is known.
    law = _load("tax_law_2026.json")
    law["tax_year"] = 2020
    law["state"] = {"type": "none", "code": "FL"}
    profile = _load("taxpayer_profile.json")
    assert profile.get("address") is None  # fixture precondition
    with pytest.raises(lh.LossHarvestError, match="tax_year"):
        lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="yearmismatch2",
                         today=TODAY)


def test_build_harvest_missing_tax_year_hard_errors():
    law = _load("tax_law_2026.json")
    del law["tax_year"]
    law["state"] = {"type": "none", "code": "FL"}
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    with pytest.raises(lh.LossHarvestError, match="tax_year"):
        lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="notaxyear",
                         today=TODAY)


def test_state_no_income_tax_false_on_corrupted_ca_none_type():
    # Codex round-10 P2 (projection's twin fix): a same-year, code-matching
    # CA cache with a corrupted "type": "none" must not claim "$0 —
    # correct and complete" — CA is graduated_income, never "none".
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "CA"}
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "CA"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="canonetype",
                         today=TODAY)
    assert r.state_no_income_tax is False
    assert r.state_cache_mismatch is not None
    md = lh.render_markdown(r)
    assert "correct and complete" not in md


def test_state_no_income_tax_false_on_corrupted_none_type_unknown_resident():
    # The type-validity guard must fire even when the resident state is
    # unknown — that branch otherwise trusts cache_says_none on its own.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "CA"}
    profile = _load("taxpayer_profile.json")
    assert profile.get("address") is None  # fixture precondition
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="canonetype2",
                         today=TODAY)
    assert r.state_no_income_tax is False
    assert r.state_cache_mismatch is not None


# --------------------------------------------------------------------------
# round-7 P1: a known state-cache mismatch must zero state savings entirely,
# not just flip the flag next to stale dollars.
# --------------------------------------------------------------------------

def test_state_cache_mismatch_zeroes_state_savings_not_just_flag():
    # Round-6 recorded state_cache_mismatch as a warning, but
    # _state_marginal_rate/state_savings had ALREADY consumed the stale
    # brackets before that check ran: an FL resident with a leftover CA
    # cache (real graduated brackets, not a type="none" stub) showed real
    # CA dollars in state_savings/total_savings sitting right next to the
    # mismatch warning. The cache-vs-resident check must run BEFORE any
    # state-rate derivation so a known mismatch forces state_modeled=False,
    # state_mtr=None, state_savings=0.0 — total_savings = fed only.
    law = _load("tax_law_2026.json")  # real CA graduated brackets
    law["state"]["code"] = "CA"
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="mismatch-brackets",
                         today=TODAY)
    assert r.state_cache_mismatch is not None
    assert "CA" in r.state_cache_mismatch and "FL" in r.state_cache_mismatch
    assert r.state_modeled is False
    assert r.state_mtr is None
    assert r.state_savings == 0.0
    assert r.total_savings == r.fed_savings
    md = lh.render_markdown(r)
    assert "State cache mismatch" in md
    assert "correct and complete" not in md


def test_state_cache_match_with_real_brackets_still_prices_savings():
    # Regression: a MATCHING cache (same real CA brackets, resident is CA)
    # must be entirely unaffected by the round-7 reordering — state savings
    # still prices from the cache as before.
    law = _load("tax_law_2026.json")
    law["state"]["code"] = "CA"
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "CA"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="match-brackets",
                         today=TODAY)
    assert r.state_cache_mismatch is None
    assert r.state_modeled is True
    assert r.state_mtr == 0.093
    assert 520 <= r.state_savings <= 640


# --------------------------------------------------------------------------
# round-7 P2: a code-less none-cache no longer affirms for a KNOWN resident.
# --------------------------------------------------------------------------

def test_state_no_income_tax_known_resident_codeless_cache_stays_unaffirmed():
    # A KNOWN resident (FL) paired with a type="none" cache that lacks a
    # `code` field is fresh evidence the cache can't be verified against —
    # projection.py already requires a resolvable code before the
    # affirmative "$0 — correct and complete" claim; loss_harvest's
    # fallthrough previously affirmed anyway. The flag must stay False (the
    # ordinary "not modeled" banner), with no fabricated mismatch warning
    # either (there's nothing concrete to accuse the cache of).
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none"}  # no "code" key
    profile = _load("taxpayer_profile.json")
    profile["address"] = {"state": "FL"}
    r = lh.build_harvest(_load("result.json"), profile, law,
                         _load("holdings.json"), 2026, name="codeless",
                         today=TODAY)
    assert r.state_no_income_tax is False
    assert r.state_cache_mismatch is None
    assert r.state_modeled is False
    assert r.state_savings == 0.0
    md = lh.render_markdown(r)
    assert "correct and complete" not in md
    assert "State cache mismatch" not in md
    assert "State savings not modeled" in md


def test_an_unfetched_california_cache_keeps_the_federal_harvest():
    from agents.lib.tax_law_fetcher import create_state_template
    law = _load("tax_law_2026.json")
    law["state"] = create_state_template("CA", 2026)
    r = lh.build_harvest(_load("result.json"), _load("taxpayer_profile.json"), law,
                         _load("holdings.json"), 2026, name="unfetched", today=TODAY)
    assert r.state_modeled is False and r.state_savings == 0.0
    assert "State savings not modeled" in lh.render_markdown(r)


@pytest.mark.parametrize("stale", [
    {"brackets": [{"rate": .093, "min": 0, "max": None}]},  # The flat list older caches hold.
    {"brackets": {"x": [{"rate": .093, "min": 0, "max": None}], "y": [], "z": []}}])
def test_an_old_or_half_fetched_california_cache_keeps_the_federal_harvest(stale):
    # Leaving the state out under-states the benefit, so it degrades: the
    # federal figures match an unfetched cache's and the report says why.
    from agents.lib.tax_law_fetcher import create_state_template
    law = _load("tax_law_2026.json")
    law["state"] = create_state_template("CA", 2026)

    def run():
        return lh.build_harvest(_load("result.json"), _load("taxpayer_profile.json"), law,
                                _load("holdings.json"), 2026, name="stale", today=TODAY)
    unfetched = run()
    law["state"].update(stale, bracket_schedule_by_status={})
    r = run()
    assert (r.state_modeled, r.state_savings, r.total_savings) == (False, 0.0, unfetched.total_savings)
    assert "Refresh California" in lh.render_markdown(r)


def test_a_flat_list_that_names_no_state_is_not_priced_for_a_californian():
    # It may be Schedule X, which over-states a couple's state savings.
    law, profile = _load("tax_law_2026.json"), _load("taxpayer_profile.json")
    law["state"] = {"type": "graduated_income", "brackets": [{"rate": .093, "min": 0, "max": None}]}
    profile["address"] = {"state": "CA"}
    r = lh.build_harvest(_load("result.json"), profile, law, _load("holdings.json"), 2026, name="nameless", today=TODAY)
    assert (r.state_modeled, r.state_savings) == (False, 0.0)
    assert "Refresh California" in lh.render_markdown(r)


def test_a_corrupt_cache_of_another_state_still_stops_the_harvest():
    law = _load("tax_law_2026.json")
    law["state"] = {"code": "NC", "type": "graduated_income", "brackets": "0.0425"}
    with pytest.raises(ValueError, match="corrupted"):
        lh.build_harvest(_load("result.json"), _load("taxpayer_profile.json"), law,
                         _load("holdings.json"), 2026, name="corrupt", today=TODAY)


def test_state_marginal_rate_refuses_tn_hall_cache():
    # Codex round-23 P2 (projection.project_state_tax's twin): a pre-2021
    # TN cache carries the Hall-tax rate as brackets, but the Hall tax
    # applied ONLY to interest and dividends — applying its rate to
    # harvested capital losses would fabricate state savings Tennessee law
    # never offered. TN never gets generic bracket math here.
    from agents.lib.loss_harvest import _state_marginal_rate
    law = {"tax_year": 2020,
           "state": {"type": "graduated_income", "code": "TN",
                     "brackets": [{"rate": 0.01, "min": 0, "max": None}]}}
    modeled, rate = _state_marginal_rate(law, "MFJ", 100000)
    assert modeled is False
    assert rate is None


def test_harvest_nonresident_flag_degrades_completeness_claim():
    # Codex round-23 P2: with flags.has_nonresident_source_income set, the
    # resident-state no-tax fact still holds but "complete" does NOT — the
    # source state's unmodeled tax can change both the value and ranking
    # of harvested lots. The banner must degrade and the exposure surface.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    profile = _fl_resident_profile()
    profile.setdefault("flags", {})["has_nonresident_source_income"] = True
    r = _build(tax_law=law, profile=profile)
    assert r.state_no_income_tax is True
    assert r.nonresident_income_warning is not None
    md = lh.render_markdown(r)
    assert "correct and complete" not in md
    assert "NOT the complete picture" in md
    assert "Nonresident income exposure" in md
    d = lh._report_to_dict(r)
    assert d["nonresident_income_warning"] == r.nonresident_income_warning


def test_harvest_nonresident_flag_absent_keeps_complete_claim():
    # Advisory read: an absent flag reads False — the affirmative claim is
    # unchanged for a taxpayer who never answered the screening question.
    law = _load("tax_law_2026.json")
    law["state"] = {"type": "none", "code": "FL"}
    r = _build(tax_law=law, profile=_fl_resident_profile())
    assert r.nonresident_income_warning is None
    md = lh.render_markdown(r)
    assert "correct and complete" in md
    assert "Nonresident income exposure" not in md


class TestAStateWhoseBracketsAreKeyedByRateSchedule:
    """The harvest twin of projection's fix. `state.brackets` is a flat list
    for California and a dict of §601 rate schedules for New York, and a
    non-empty dict is truthy — so `_ordinary_marginal_rate` used to be handed
    the schedule KEYS and raise `AttributeError: 'str' object has no attribute
    'get'` from inside the rate loop."""

    def _law(self, **state_over):
        return {"tax_year": 2026, "state": ny_state_cache(**state_over)}

    def test_the_rate_comes_back_instead_of_an_exception(self):
        """190,000 of taxable income sits in schedule (a)'s 161,550-323,200
        band, IT-201-I (2025) p.33: 6%."""
        modeled, rate = lh._state_marginal_rate(self._law(), "MFJ", 190000)
        assert (modeled, rate) == (True, 0.06)

    def test_the_schedule_follows_the_filing_status(self):
        """The same income, two statuses, two schedules. At 100,000 a single
        filer is in (c)'s 80,650-215,400 band at 6%; a married couple is still
        in (a)'s 27,900-161,550 band at 5.5%. This function took a
        `filing_status` it never read until now, which is exactly how one
        schedule could have stood in for three."""
        law = self._law()
        assert lh._state_marginal_rate(law, "MFJ", 100000)[1] == 0.055
        assert lh._state_marginal_rate(law, "Single", 100000)[1] == 0.06

    def test_an_unfetched_schedule_stays_not_modeled(self):
        law = self._law(brackets={"a": [], "b": [], "c": []})
        assert lh._state_marginal_rate(law, "MFJ", 100000) == (False, None)

    def test_a_recapture_state_says_its_rate_is_only_a_floor(self):
        """Inside the phase-in band and above the top of it, a harvested
        dollar saves MORE than the schedule's marginal rate. Under-stating a
        BENEFIT is the degrade direction, so the figure stands — but it is
        labelled, because a planner who reads it as the answer leaves real
        savings on the table."""
        law = json.loads((FIX / "tax_law_2026.json").read_text())
        law["state"] = ny_state_cache()
        profile = {**_load("taxpayer_profile.json"),
                   "address": {"state": "NY"}}
        r = _build(tax_law=law, profile=profile)
        assert r.state_modeled
        assert r.state_rate_floor_note and "floor" in r.state_rate_floor_note
        assert "State rate is a floor" in lh.render_markdown(r)

    def test_a_state_with_no_recapture_carries_no_such_note(self):
        """California's cache has no recapture block, and a note that fires
        on every state is one nobody reads."""
        r = _build()
        assert r.state_rate_floor_note is None
        assert "State rate is a floor" not in lh.render_markdown(r)


def test_the_harvest_prices_from_the_returns_line_12():
    """AA20. The fixture harvest takes $2,500 of short-term loss off ordinary
    income, $3,750 of long-term loss at 15% ($562.50) and $237.50 of NIIT:
    - line 12 $30,000: taxable income $246,000, the 24% bracket, $600;
      $1,400 in all;
    - line 12 $150,000: $126,000, the 22% bracket, $550; $1,350.
    On the cache's standard deduction that itemizer's saving read $50 high,
    the direction AGENTS.md §4 makes a hard error."""
    def savings(line_12):
        result = _load("result.json")
        result["form_1040"]["line_12_standard_deduction"] = line_12
        return lh.build_harvest(result, _load("taxpayer_profile.json"),
                                _load("tax_law_2026.json"),
                                _load("holdings.json"), 2026, name="harvest",
                                today=TODAY).fed_savings
    assert savings(30000) == 1400.0
    assert savings(150000) == 1350.0


def test_the_harvest_report_carries_the_medical_gate():
    # No Schedule A, and a harvest lowers AGI: not known, so said.
    r = _build()
    assert r.medical_floor_may_move is True
    assert lh._report_to_dict(r)["medical_floor_may_move"] is True
    assert "medical-expense deduction is held" in lh.render_markdown(r)
    assert "the return's own line 12" in lh.render_markdown(r)
    # $1,000 of expenses under a floor of about $20,000 before and after.
    result = _load("result.json")
    result["schedule_a"] = {"use_itemized": True, "medical_expenses": 1000}
    r = lh.build_harvest(result, _load("taxpayer_profile.json"),
                         _load("tax_law_2026.json"), _load("holdings.json"),
                         2026, name="harvest", today=TODAY)
    assert r.medical_floor_may_move is False


def test_the_harvest_refuses_a_capped_charitable_deduction():
    """A harvest lowers AGI, which lowers a binding charitable cap while the
    keystone holds the deduction: the saving would read high."""
    result = _load("result.json")
    result["schedule_a"] = {"use_itemized": True, "charitable_carryforward": 5000}
    with pytest.raises(lh.ScenarioError, match="capped at a share of AGI"):
        lh.build_harvest(result, _load("taxpayer_profile.json"),
                         _load("tax_law_2026.json"), _load("holdings.json"),
                         2026, name="harvest", today=TODAY)


def test_an_itemizer_with_recorded_inputs_is_repriced_at_the_harvested_agi():
    """AA23: the federal side priced on Schedule A at the harvested AGI. A
    harvest LOWERS AGI, which lowers the 7.5% medical floor and raises the
    deduction, so it saves MORE than the held figure showed — the
    under-statement the medical-floor caveat used to disclose."""
    from agents.lib.tax_computations import compute_schedule_a
    result = _load("result.json")
    agi = result["form_1040"]["line_11_agi"]
    sched = compute_schedule_a(agi, "MFJ", 2026, 30000, 40400,
                               medical_expenses=40000, mortgage_interest=20000,
                               top_bracket_income=0)
    result["schedule_a"] = sched
    result["form_1040"]["line_12_standard_deduction"] = sched["itemized_total"]

    def harvest(r):
        return lh.build_harvest(r, _load("taxpayer_profile.json"),
                                _load("tax_law_2026.json"),
                                _load("holdings.json"), 2026, name="harvest",
                                today=TODAY)
    priced = harvest(result)
    held = harvest(dict(result, schedule_a={k: v for k, v in sched.items()
                                            if k != "inputs"}))
    assert priced.schedule_a_repriced is True and held.schedule_a_repriced is False
    assert priced.medical_floor_may_move is False and held.medical_floor_may_move
    assert priced.fed_savings > held.fed_savings
    assert "Schedule 1-A (line 13b) deductions" in lh.render_markdown(priced)
    if priced.state_modeled:
        assert "state estimate keeps the held deduction" in lh.render_markdown(
            priced)
    assert lh._report_to_dict(priced)["schedule_a_repriced"] is True
    # The state estimate stays on the held federal taxable-income change.
    assert priced.state_savings == held.state_savings


# --------------------------------------------------------------------------
# AA127: no lot reads as clear without confirmed transaction history
# --------------------------------------------------------------------------
#
# Fixture losses, by hand: L1 VTSAX $1,500 (LT), L2 AAPL $2,500 (ST), L4 TSLA
# $3,000 (LT; the spouse's 5-share buy disallows 5/20 of it, $750), L5 META
# $1,500 inside an IRA (never deductible). $8,500 unrealized in all.
_TAXABLE_LOSERS = {"L1", "L2", "L4"}

def _without_coverage():
    h = _load("holdings.json")
    h.pop("transaction_coverage", None)
    return h


def test_missing_history_holds_every_taxable_loss_back():
    # The reproduced finding: with no history the scanner read every lot as
    # clear, printed "Wash-sale disallowed | $0" and counted the whole loss.
    h = _without_coverage()
    h.pop("recent_transactions")
    r = _build(holdings=h)
    assert r.eligible_lot_ids == []
    assert r.total_loss_harvested == 0
    assert r.total_savings == 0
    assert r.unverified_loss == 7000.0          # 1,500 + 2,500 + 3,000
    assert {l.id for l in r.lots if l.history_gap} == _TAXABLE_LOSERS
    # The reason names the fix: the missing statement, not a missing account.
    assert all("no transaction_coverage" in l.history_gap
               for l in r.lots if l.history_gap)


def test_listed_buys_still_disallow_while_the_rest_is_held_back():
    r = _build(holdings=_without_coverage())
    tsla = next(l for l in r.lots if l.id == "L4")
    assert tsla.disallowed_loss == 750.0
    assert r.wash_sale_blocked_loss == 750.0
    assert r.unverified_loss == 6250.0          # 1,500 + 2,500 + (3,000 - 750)
    assert r.total_savings == 0
    # Every loss lands in exactly one bucket.
    assert round(r.total_loss_harvested + r.wash_sale_blocked_loss
                 + r.tax_advantaged_loss + r.unverified_loss, 2) == 8500.0


def test_confirmed_history_restores_the_plan():
    r = _build()
    assert set(r.eligible_lot_ids) == _TAXABLE_LOSERS
    assert r.unverified_loss == 0
    assert all(l.history_gap is None for l in r.lots)


def test_confirmed_empty_history_clears_lots():
    # An explicit "no buys in the window" is a decision; an absent list is not.
    h = _load("holdings.json")
    h["recent_transactions"] = []
    r = _build(holdings=h)
    assert set(r.eligible_lot_ids) == _TAXABLE_LOSERS
    assert r.wash_sale_blocked_loss == 0
    assert r.unverified_loss == 0


@pytest.mark.parametrize("field,value,gap", [
    ("from", "2026-11-16", "starts 2026-11-16"),    # one day short of as_of - 30
    ("through", "2026-12-14", "ends 2026-12-14"),   # stops before the sale date
])
def test_history_that_misses_the_window_holds_lots_back(field, value, gap):
    h = _load("holdings.json")
    h["transaction_coverage"][field] = value
    r = _build(holdings=h)
    assert r.eligible_lot_ids == []
    assert all(gap in l.history_gap for l in r.lots if l.id in _TAXABLE_LOSERS)


def test_history_through_today_covers_a_planned_sale():
    # A sale planned for 12-15 and checked on 12-01 cannot attest the future:
    # history through today is the most it can hold.
    h = _load("holdings.json")
    h["transaction_coverage"]["through"] = "2026-12-01"
    r = _build(holdings=h, today=datetime.date(2026, 12, 1))
    assert set(r.eligible_lot_ids) == _TAXABLE_LOSERS


def test_a_lot_in_an_account_the_history_omits_is_held_back():
    h = _load("holdings.json")
    h["transaction_coverage"]["accounts"] = ["Spouse Schwab", "Fidelity IRA"]
    r = _build(holdings=h)
    assert r.eligible_lot_ids == []
    assert "Schwab Brokerage" in next(l for l in r.lots if l.id == "L1").history_gap


def test_coverage_accounts_match_like_transaction_accounts():
    h = _load("holdings.json")
    h["transaction_coverage"]["accounts"] = ["  schwab BROKERAGE ", "spouse schwab",
                                             "FIDELITY IRA"]
    assert set(_build(holdings=h).eligible_lot_ids) == _TAXABLE_LOSERS


@pytest.mark.parametrize("coverage,match", [
    ("all accounts", "transaction_coverage must be a JSON object"),
    ({"from": "2026-11-15", "through": "2026-12-15"}, "transaction_coverage.accounts"),
    ({"accounts": [], "from": "2026-11-15", "through": "2026-12-15"},
     "transaction_coverage.accounts"),
    ({"accounts": ["A", " "], "from": "2026-11-15", "through": "2026-12-15"},
     "transaction_coverage.accounts"),
    ({"accounts": ["A"], "from": "2026-11-15"}, "transaction_coverage.through"),
    ({"accounts": ["A"], "from": "11/15/2026", "through": "2026-12-15"},
     "transaction_coverage.from"),
    ({"accounts": ["A"], "from": "2026-12-20", "through": "2026-12-15"},
     "transaction_coverage.from is after"),
])
def test_malformed_coverage_is_refused(coverage, match):
    h = _load("holdings.json")
    h["transaction_coverage"] = coverage
    with pytest.raises(lh.LossHarvestError, match=match):
        _build(holdings=h)


def test_report_says_the_history_is_missing():
    md = lh.render_markdown(_build(holdings=_without_coverage()))
    assert "Wash-sale history not confirmed" in md
    assert "| Held back: wash-sale history not confirmed | $6,250 |" in md
    assert "| Total unrealized losses (all lots) | $8,500 |" in md
    assert "nothing to harvest" not in md


def test_json_carries_the_held_back_loss_and_the_coverage():
    data = lh._report_to_dict(_build(holdings=_without_coverage()))
    assert data["unverified_loss"] == 6250.0
    assert data["transaction_coverage"] is None
    assert lh._report_to_dict(_build())["transaction_coverage"] == {
        "accounts": ["Schwab Brokerage", "Spouse Schwab", "Fidelity IRA"],
        "from": "2026-11-15", "through": "2026-12-15"}


def test_history_that_omits_an_account_the_file_names_holds_every_lot_back():
    # §1091 reaches every account at once: naming the lots' own account is not
    # enough when the file's own buys and lots show accounts the statement omits
    # (the spouse's brokerage, the IRA).
    h = _load("holdings.json")
    h["transaction_coverage"]["accounts"] = ["Schwab Brokerage"]
    r = _build(holdings=h)
    assert r.eligible_lot_ids == []
    assert r.total_savings == 0
    gap = next(l for l in r.lots if l.id == "L1").history_gap
    assert "Spouse Schwab" in gap and "Fidelity IRA" in gap


def test_a_statement_without_a_transaction_list_holds_lots_back():
    # A missing list beside a coverage statement is not "no purchases".
    h = _load("holdings.json")
    del h["recent_transactions"]
    r = _build(holdings=h)
    assert r.eligible_lot_ids == []
    assert "recent_transactions" in next(l for l in r.lots if l.id == "L1").history_gap


@pytest.mark.parametrize("value", [{}, False, "", 0])
def test_a_transaction_list_that_is_not_a_list_is_refused(value):
    h = _load("holdings.json")
    h["recent_transactions"] = value
    with pytest.raises(lh.LossHarvestError, match="'recent_transactions' must be a list"):
        _build(holdings=h)


def _with_lot_bought_in_window(listed):
    # L6: 10 VTSAX bought 2026-12-01 in the window, at a gain. It is a
    # replacement purchase for L1's loss whether or not its buy is listed.
    h = _load("holdings.json")
    h["lots"].append({"id": "L6", "ticker": "VTSAX", "account": "Schwab Brokerage",
                      "acquired": "2026-12-01", "quantity": 10,
                      "cost_basis": 1000, "current_value": 1100, "tax_advantaged": False})
    if listed:
        h["recent_transactions"].append({"ticker": "VTSAX", "account": "Schwab Brokerage",
                                         "date": "2026-12-01", "kind": "buy", "quantity": 10})
    return h


def test_a_lot_bought_in_the_window_without_its_buy_holds_lots_back():
    r = _build(holdings=_with_lot_bought_in_window(listed=False))
    assert r.eligible_lot_ids == []
    assert "L6" in next(l for l in r.lots if l.id == "L1").history_gap


def test_a_lot_bought_in_the_window_with_its_buy_listed_is_matched():
    r = _build(holdings=_with_lot_bought_in_window(listed=True))
    l1 = next(l for l in r.lots if l.id == "L1")
    assert l1.history_gap is None
    assert l1.disallowed_loss == 150.0          # 10 of 100 shares × 1,500


@pytest.mark.parametrize("through,cleared", [("2026-12-01", False), ("2026-12-20", True)])
def test_a_past_sale_needs_history_through_what_is_knowable(through, cleared):
    # Sale on 12-01, checked on 12-20: purchases 12-02..12-20 have happened and
    # fall inside the 30 days after the sale, so the history must reach today.
    h = _load("holdings.json")
    h["as_of"] = "2026-12-01"
    h["transaction_coverage"].update({"from": "2026-11-01", "through": through})
    r = _build(holdings=h, today=datetime.date(2026, 12, 20))
    assert bool(r.eligible_lot_ids) is cleared


def test_the_banner_names_what_is_wrong_with_a_stated_history():
    h = _load("holdings.json")
    h["transaction_coverage"]["accounts"] = ["Schwab Brokerage", "Fidelity IRA"]
    md = lh.render_markdown(_build(holdings=h))
    banner = next(line for line in md.splitlines() if "history not confirmed —" in line)
    assert "Spouse Schwab is not in transaction_coverage.accounts" in banner
    assert "Add `transaction_coverage`" not in banner


def _cross_ticker_holdings():
    return _holdings_with(
        lots=[{"id": "fund", "ticker": "VTSAX", "account": "Brokerage",
               "acquired": "2024-01-01", "quantity": 100,
               "cost_basis": 12000, "current_value": 10000, "tax_advantaged": False}],
        txns=[{"ticker": "VTI", "account": "Spouse Plan", "date": "2026-12-01",
               "quantity": 25}],
    )


def _review_pair(ticker, other_ticker, classification):
    return {"ticker": ticker, "other_ticker": other_ticker, "classification": classification}


def test_cross_ticker_unreviewed_buy_holds_loss_and_names_the_purchase():
    holdings = _cross_ticker_holdings()
    report = _build(holdings=holdings)
    assert report.eligible_lot_ids == []
    assert report.unverified_loss == 2000
    assert report.total_savings == 0
    assert report.wash_sale_blocked_loss == 0
    md = lh.render_markdown(report)
    assert "Wash-sale review incomplete" in md
    row = next(line for line in md.splitlines() if line.startswith("| fund | VTSAX |"))
    assert "buy of VTI on 2026-12-01" in row
    assert "Spouse Plan" in row
    with pytest.raises(lh.LossHarvestError, match="needs a reviewed wash_sale_classifications"):
        lh.check_wash_sale("VTSAX", holdings["recent_transactions"], TODAY)


def test_unreviewed_cross_ticker_buy_holds_only_the_loss_left_after_matching():
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"].append(
        {"ticker": "VTSAX", "account": "Spouse Plan", "date": "2026-12-01", "quantity": 10},
    )
    # Ten same-ticker shares disallow $200 of the $2,000 loss. The unrelated
    # decision is still open, so the other $1,800 cannot enter the estimate.
    report = _build(holdings=holdings)
    assert report.wash_sale_blocked_loss == 200
    assert report.unverified_loss == 1800
    assert report.eligible_lot_ids == []


@pytest.mark.parametrize("classification,disallowed", [("not_identical", 0), ("identical", 500)])
def test_cross_ticker_review_drives_the_prorated_loss(classification, disallowed):
    holdings = _cross_ticker_holdings()
    holdings["wash_sale_classifications"] = [_review_pair(" vti ", "vtsax", classification)]
    report = _build(holdings=holdings)
    assert report.unverified_loss == 0
    assert report.eligible_lot_ids == ["fund"]
    # The 25-share purchase is 25% of the 100-share lot's $2,000 loss.
    assert report.wash_sale_blocked_loss == disallowed
    assert report.total_loss_harvested == 2000 - disallowed
    if disallowed:
        assert report.lots[0].wash_sale_adjustments[0]["replacement_ticker"] == "VTI"
    decisions = lh._wash_sale_classifications(holdings)
    qty, _ = lh.check_wash_sale("VTSAX", holdings["recent_transactions"], TODAY,
                               classifications=decisions)
    assert qty == (25 if disallowed else 0)


@pytest.mark.parametrize("date,held", [("2026-11-15", True), ("2026-11-14", False),
                                      ("2027-01-14", True), ("2027-01-15", False)])
def test_cross_ticker_buy_review_observes_both_window_boundaries(date, held):
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"][0]["date"] = date
    assert _build(holdings=holdings).unverified_loss == (2000 if held else 0)


def test_employer_stock_vest_in_plan_account_uses_same_ticker_pool():
    holdings = _cross_ticker_holdings()
    holdings["lots"][0]["ticker"] = "EMPLOYER"
    holdings["recent_transactions"][0].update(ticker="EMPLOYER", kind="buy",
                                             account_type="other_tax_advantaged")
    report = _build(holdings=holdings)
    assert report.wash_sale_blocked_loss == 500
    assert report.total_loss_harvested == 1500
    assert report.unverified_loss == 0


@pytest.mark.parametrize("rows", [
    None, "identical", [{"ticker": "VTI", "other_ticker": "VTSAX"}],
    [_review_pair("VTI", "VTSAX", "different")],
    [_review_pair("VTI", " vti ", "identical")],
    [_review_pair("VTI", "VTSAX", "identical"), _review_pair("vtsax", "vti", "not_identical")],
    [{**_review_pair("VTI", "VTSAX", "identical"), "note": "reviewed"}],
    ["VTI/VTSAX identical"],
])
def test_malformed_wash_sale_classification_refused(rows):
    holdings = _cross_ticker_holdings()
    holdings["wash_sale_classifications"] = rows
    with pytest.raises(lh.LossHarvestError, match="wash_sale_classifications"):
        _build(holdings=holdings)


def test_reviewed_purchase_shares_are_only_allocated_once_across_tickers():
    holdings = _cross_ticker_holdings()
    holdings["lots"].append({**holdings["lots"][0], "id": "etf", "ticker": "VTI",
                              "acquired": "2025-01-01"})
    holdings["wash_sale_classifications"] = [_review_pair("VTSAX", "VTI", "identical")]
    report = _build(holdings=holdings)
    assert report.wash_sale_blocked_loss == 500
    assert report.total_loss_harvested == 3500
    assert report.unverified_loss == 0
    assert {lot.id: lot.sell_with for lot in report.lots} == {"fund": [], "etf": ["fund"]}


def test_reviewed_buy_matched_to_a_blocked_other_ticker_cannot_clear_a_sale():
    holdings = _cross_ticker_holdings()
    holdings["lots"].append({**holdings["lots"][0], "id": "etf", "ticker": "VTI",
                              "acquired": "2020-01-01", "quantity": 25})
    holdings["wash_sale_classifications"] = [_review_pair("VTSAX", "VTI", "identical")]
    report = _build(holdings=holdings)
    # The VTI purchase replaces the older VTI sale, which stays in the plan.
    assert report.wash_sale_blocked_loss == 2000
    assert report.unverified_loss == 0
    assert report.planned_sale_lot_ids == ["etf", "fund"] and report.eligible_lot_ids == ["fund"]


def _losing_lot(lot_id, ticker, acquired, quantity, account="Brokerage"):
    # $20 of loss per share.
    return {"id": lot_id, "ticker": ticker, "account": account, "acquired": acquired,
            "quantity": quantity, "cost_basis": 120 * quantity, "current_value": 100 * quantity, "tax_advantaged": False}


def _in_window_buy(ticker, quantity, account="Spouse Plan", date="2026-12-01"):
    return {"ticker": ticker, "account": account, "date": date, "quantity": quantity}


def _scan(lots, txns, pairs=()):
    holdings = _holdings_with(lots=lots, txns=txns)
    holdings["wash_sale_classifications"] = [_review_pair(*pair) for pair in pairs]
    report = _build(holdings=holdings)
    return report, {lot.id: lot for lot in report.lots}


def _scan_mfs(lots, txns=()):
    result = _load("result.json")
    result["meta"]["filing_status"] = "MFS"
    profile = _load("taxpayer_profile.json")
    profile["filing_status"] = "MFS"
    return lh.build_harvest(result, profile, _load("tax_law_2026.json"),
                            _holdings_with(lots, list(txns)), 2026, name="mfs", today=TODAY)


@pytest.mark.parametrize("owner", [{}, {"owner": None}, {"owner": "joint"}])
def test_mfs_requires_lot_owner(owner):
    lot = _losing_lot("S1", "VTI", "2025-03-01", 50, "Spouse Schwab")
    with pytest.raises(lh.LossHarvestError, match="lot S1.*owner.*taxpayer.*spouse"):
        _scan_mfs([{**lot, **owner}])


def test_mfs_excludes_spouse_losses_but_keeps_spouse_replacement_purchases():
    lots = [dict(_losing_lot("T1", "VTI", "2025-03-01", 50), owner="taxpayer"),
            dict(_losing_lot("S1", "VTI", "2026-12-01", 50, "Spouse Schwab"), owner="spouse"),
            dict(_losing_lot("S2", "VTI", "2025-03-01", 5, "Spouse IRA"),
                 owner="spouse", tax_advantaged=True)]
    buy = _in_window_buy("VTI", 50, account="Spouse Schwab")
    report = _scan_mfs(lots, [buy])
    assert report.eligible_lot_ids == []
    assert report.fed_savings == 0
    assert report.wash_sale_blocked_loss == 1000
    assert report.spouse_loss == 1100
    assert report.tax_advantaged_loss == 0
    assert lh._report_to_dict(report)["spouse_loss"] == 1100
    markdown = lh.render_markdown(report)
    assert "Spouse's lots excluded from this return | $1,100 |" in markdown
    assert "Total unrealized losses (all lots) | $2,100 |" in markdown


@pytest.mark.parametrize("owner", [None, False])
def test_mfs_does_not_use_an_ambiguous_or_spouse_purchase_as_own(owner):
    lots = [dict(_losing_lot("T1", "VTI", "2025-03-01", 50), owner="taxpayer"),
            dict(_losing_lot("T2", "VTI", "2026-12-01", 5), owner="taxpayer"),
            dict(_losing_lot("S1", "VTI", "2026-12-01", 50), owner="spouse")]
    buy = dict(_in_window_buy("VTI", 50, account="Brokerage"), owner_is_taxpayer=owner)
    report = _scan_mfs(lots, [buy])
    assert next(lot for lot in report.lots if lot.id == "T1").disallowed_loss == 1000
    # Under MFS the purchase is not linked to the spouse's lot, so the basis
    # plan leaves the disallowed loss unresolved rather than in S1's basis.
    t1 = next(lot for lot in report.lots if lot.id == "T1")
    assert [a["replacement_lot_id"] for a in t1.wash_sale_adjustments] == [None]
    assert t1.wash_sale_adjustments[0]["basis_increase"] is None


@pytest.mark.parametrize("quantity", [None, 100])
def test_buy_matching_a_losing_and_a_gaining_lot_blocks_the_old_loss(quantity):
    lots = [dict(_losing_lot("X", "VTI", "2025-03-01", 50), cost_basis=8000),
            _losing_lot("L1", "VTI", "2026-12-01", 10),
            dict(_losing_lot("L2", "VTI", "2026-12-01", 90), cost_basis=8000)]
    report, by_id = _scan(lots, [_in_window_buy("VTI", quantity, account="Brokerage")])
    assert by_id["X"].disallowed_loss == 3000
    assert report.total_loss_harvested == 0


def test_same_day_lots_are_priced_at_the_lowest_order_in_both_file_orders():
    a = dict(_losing_lot("A", "VTI", "2024-01-01", 10), cost_basis=1010)
    b = dict(_losing_lot("B", "VTI", "2024-01-01", 10, "Other"), cost_basis=2000)
    for lots in ([a, b], [b, a]):
        report, by_id = _scan(lots, [_in_window_buy("VTI", 5)])
        assert by_id["B"].disallowed_loss == 500
        assert report.total_loss_harvested == 510
        assert "can be sold in any order" in lh.render_markdown(report)


def test_a_fully_blocked_earlier_sale_stays_to_keep_a_reviewed_purchase_off_the_later():
    report, lots = _scan([_losing_lot("A", "VTSAX", "2023-01-01", 10),
                          _losing_lot("B", "VTSAX", "2024-01-01", 100)],
                         [_in_window_buy("VTI", 10)], [("VTSAX", "VTI", "identical")])
    assert lots["A"].wash_sale_status == "fully_blocked"
    assert lots["B"].disallowed_loss == 0
    assert report.planned_sale_lot_ids == ["A", "B"] and report.total_loss_harvested == 2000


def test_a_purchase_matched_across_tickers_stays_on_the_earlier_sale_it_replaces():
    report, lots = _scan([_losing_lot("A", "VTSAX", "2023-01-01", 10),
                          _losing_lot("B", "VTI", "2024-01-01", 100)],
                         [_in_window_buy("VTI", 10)], [("VTSAX", "VTI", "identical")])
    assert lots["B"].disallowed_loss == 0
    assert report.planned_sale_lot_ids == ["A", "B"] and report.total_loss_harvested == 2000


def test_reviewed_identity_changes_which_lot_matches_the_purchase_first():
    # The same 100 replacement shares match A instead of B when the tickers
    # are substantially identical and both sales are executed in order.
    lots = [{"id": "A", "ticker": "VTSAX", "account": "Brokerage", "acquired": "2020-01-01",
             "quantity": 200, "cost_basis": 2200, "current_value": 2000, "tax_advantaged": False},
            {"id": "B", "ticker": "VTI", "account": "Brokerage", "acquired": "2024-01-01",
             "quantity": 100, "cost_basis": 15000, "current_value": 10000, "tax_advantaged": False}]
    harvested = {decision: _scan(lots, [_in_window_buy("VTI", 100)],
                                 [("VTSAX", "VTI", decision)])[0].total_loss_harvested
                 for decision in ("not_identical", "identical")}
    assert harvested == {"not_identical": 200, "identical": 5100}


def test_the_order_of_purchases_in_the_file_does_not_change_the_harvest():
    lots = [_losing_lot("old", "VTSAX", "2022-06-01", 10),
            _losing_lot("new", "VTSAX", "2024-01-01", 100)]
    same, cross = _in_window_buy("VTSAX", 20), _in_window_buy("VTI", 5)
    results = []
    for txns in ([cross, same], [same, cross]):
        report, _ = _scan(lots, txns, [("VTSAX", "VTI", "identical")])
        results.append((report.eligible_lot_ids, report.total_loss_harvested,
                        report.unverified_loss))
    # The older sale takes 10 of the 25 shares and stays in the plan; the
    # other 15 replace the newer lot.
    assert results[0] == results[1] == (["new"], 1700, 0)


def test_a_held_lot_frees_its_purchase_for_a_later_lot():
    # Lot A is held for its unreviewed ABC purchase and is not sold, so the ten
    # VTSAX shares it absorbed may replace the VTI lot instead.
    report, lots = _scan([_losing_lot("A", "VTSAX", "2023-01-01", 100),
                          _losing_lot("B", "VTI", "2024-01-01", 100)],
                         [_in_window_buy("VTSAX", 10), _in_window_buy("ABC", 5)],
                         [("VTSAX", "VTI", "identical"), ("VTI", "ABC", "not_identical")])
    assert lots["A"].held_back
    assert lots["B"].disallowed_loss == 200
    assert report.eligible_lot_ids == ["B"]


def test_an_identical_purchase_passes_basis_to_the_later_sale():
    report, lots = _scan([_losing_lot("fund", "VTSAX", "2024-01-01", 100),
                     _losing_lot("etf", "VTI", "2026-12-01", 25)],
                    [_in_window_buy("VTI", 30, account="Brokerage")],
                    [("VTSAX", "VTI", "identical")])
    assert lots["fund"].disallowed_loss == 600
    assert lots["etf"].basis_received == 500 and lots["etf"].sell_with == ["fund"]
    assert report.effects["replacement_basis"] == {"deferred": 0, "permanent": 0, "unresolved": 100}


@pytest.mark.parametrize("field,value", [
    ("quantity", float("inf")), ("quantity", float("nan")), ("quantity", "inf"),
    ("quantity", 10 ** 400), ("cost_basis", float("nan")), ("current_value", float("inf")),
])
def test_non_finite_lot_numbers_refused(field, value):
    holdings = _cross_ticker_holdings()
    holdings["lots"][0][field] = value
    with pytest.raises(lh.LossHarvestError, match="must be a finite number"):
        _build(holdings=holdings)


@pytest.mark.parametrize("quantity", [float("nan"), float("inf"), "inf", 10 ** 400])
def test_non_finite_replacement_quantity_refused(quantity):
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"][0]["quantity"] = quantity
    with pytest.raises(lh.LossHarvestError, match=r"recent_transactions\[0\].*quantity"):
        _build(holdings=holdings)


def test_in_window_buy_without_a_ticker_refused():
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"][0]["ticker"] = " "
    with pytest.raises(lh.LossHarvestError, match=r"recent_transactions\[0\]"):
        _build(holdings=holdings)


@pytest.mark.parametrize("kind", ["reinvest", "drip", "", 1])
def test_unknown_transaction_kind_refused(kind):
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"][0]["kind"] = kind
    with pytest.raises(lh.LossHarvestError, match="kind must be buy or sell"):
        _build(holdings=holdings)


def test_a_transaction_kind_is_read_whatever_its_case_and_spacing():
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"][0].update(ticker="VTSAX", kind=" Buy ")
    assert _build(holdings=holdings).wash_sale_blocked_loss == 500


def test_unreviewed_pair_error_masks_an_identifier_shaped_ticker():
    # Nine digits, built here so the committed text holds no identifier shape.
    ticker = "1234" + "56789"
    with pytest.raises(lh.LossHarvestError) as exc:
        lh.check_wash_sale(ticker, [_in_window_buy("VTI", 5)], TODAY)
    assert ticker not in str(exc.value)


def test_each_hold_banner_states_the_loss_its_own_reason_holds():
    holdings = _holdings_with(lots=[_losing_lot("A", "VTSAX", "2023-01-01", 100),
                                    _losing_lot("B", "AAPL", "2023-01-01", 100)],
                              txns=[_in_window_buy("VTI", 10)])
    holdings["wash_sale_classifications"] = [_review_pair("AAPL", "VTI", "not_identical"),
                                             _review_pair("AAPL", "VTSAX", "not_identical")]
    holdings["transaction_coverage"]["from"] = "2026-11-20"
    md = lh.render_markdown(_build(holdings=holdings))
    assert "Wash-sale history not confirmed — $4,000 of losses held back" in md
    assert "Wash-sale review incomplete — $2,000 of losses held back" in md
    assert "are not in the plan or the savings until `holdings.json` fixes that" in md
    assert "## Held back for wash-sale review" in md


def test_held_table_escapes_labels_and_keeps_the_holding_period():
    report, _ = _scan([_losing_lot("A", "VTSAX", "2023-01-01", 100, account="Joint | Spouse")],
                      [_in_window_buy("VTI", 10, account="Plan | Spouse")])
    row = next(line for line in lh.render_markdown(report).splitlines()
               if line.startswith("| A | VTSAX |"))
    assert r"Joint \| Spouse" in row and r"Plan \| Spouse" in row
    # Six cells: every unescaped pipe is a column boundary.
    assert row.replace(r"\|", "").count("|") == 7
    assert "| LONG |" in row


def test_the_basis_plan_names_the_replacement_ticker():
    holdings = _cross_ticker_holdings()
    holdings["wash_sale_classifications"] = [_review_pair("VTSAX", "VTI", "identical")]
    md = lh.render_markdown(_build(holdings=holdings))
    assert "| Losing lot | Replacement ticker |" in md
    assert any(line.startswith("| fund | VTI | 2026-12-01 |") for line in md.splitlines())


def test_an_unknown_kind_is_refused_outside_the_window_too():
    # The file is checked as a whole: a row the window does not reach today
    # reaches it on the next run with a later as_of.
    holdings = _cross_ticker_holdings()
    holdings["recent_transactions"].append({"ticker": "VTI", "account": "Spouse Plan",
                                            "date": "2025-06-01", "kind": "reinvest"})
    del holdings["transaction_coverage"]  # the coverage check reads kinds too
    with pytest.raises(lh.LossHarvestError, match=r"recent_transactions\[1\] kind"):
        _build(holdings=holdings)


def _scan_as(status, lots, txns=(), *, state=None, pairs=()):
    result, profile = _load("result.json"), _load("taxpayer_profile.json")
    result["meta"]["filing_status"] = profile["filing_status"] = status
    if state is not None:
        profile["address"] = {"state": state}
    holdings = _holdings_with(lots, list(txns))
    holdings["wash_sale_classifications"] = [_review_pair(*pair) for pair in pairs]
    return lh.build_harvest(result, profile, _load("tax_law_2026.json"), holdings, 2026,
                            name="status", today=TODAY)


def _owned(lot_id, owner, acquired="2025-03-01", account="Brokerage", quantity=50):
    return dict(_losing_lot(lot_id, "VTI", acquired, quantity, account), owner=owner)


@pytest.mark.parametrize("status", ["mfs", " MFS ", "Mfs"])
def test_a_separate_return_is_read_in_any_spelling(status):
    """The rates canonicalised "mfs" to the $1,500 cap while the spouse rule
    compared the raw string, so the spouse's loss doubled the harvest."""
    report = _scan_as(status, [_owned("T1", "taxpayer"), _owned("S1", "spouse", account="Spouse")])
    assert report.eligible_lot_ids == ["T1"] and report.spouse_loss == 1000
    with pytest.raises(lh.LossHarvestError, match="lot T1.*owner"):
        _scan_as(status, [_losing_lot("T1", "VTI", "2025-03-01", 50)])


@pytest.mark.parametrize("status,counted", [("HoH", False), ("Single", False), ("QSS", False),
                                            ("MFJ", True)])
def test_only_a_joint_return_counts_the_spouses_lots(status, counted):
    report = _scan_as(status, [_owned("T1", "taxpayer"), _owned("S1", "spouse", account="Spouse")])
    assert ("S1" in report.eligible_lot_ids) is counted
    assert report.spouse_loss == (0 if counted else 1000)
    # Other statuses may still omit owner; only a separate return requires it.
    assert _scan_as(status, [_losing_lot("T1", "VTI", "2025-03-01", 50)]).eligible_lot_ids == ["T1"]


def test_a_spouses_lot_earns_no_own_purchase_exclusion():
    """A spouse's lot at the buy's key cannot make the buy the taxpayer's own
    acquisition, even with the buy marked as the taxpayer's."""
    buy = dict(_in_window_buy("VTI", 50, account="Joint"), owner_is_taxpayer=True)
    report = _scan_as("MFS", [_owned("T1", "taxpayer"),
                              _owned("S1", "spouse", acquired="2026-12-01", account="Joint")], [buy])
    assert report.eligible_lot_ids == [] and report.wash_sale_blocked_loss == 1000


def test_a_spouses_tax_advantaged_lot_is_not_listed_as_the_filers():
    lots = [_owned("T1", "taxpayer"),
            dict(_owned("S2", "spouse", account="Spouse IRA"), tax_advantaged=True)]
    md = lh.render_markdown(_scan_as("MFS", lots))
    assert "## Tax-advantaged account positions" not in md


@pytest.mark.parametrize("order", [("A2", "B"), ("B", "A2")])
def test_a_tie_in_acquisition_date_does_not_depend_on_file_order(order):
    lots = {"A2": _losing_lot("A2", "VTI", "2024-01-01", 10),
            "B": _losing_lot("B", "VTI", "2024-01-01", 20)}
    report, by_id = _scan([lots[lot_id] for lot_id in order], [_in_window_buy("VTI", 10)])
    # Either lot may be sold first; the ten shares replace ten of the thirty.
    assert report.total_loss_harvested == 400 and report.unverified_loss == 0


def test_the_sale_order_and_no_lot_message_are_stated_together():
    lots = [_losing_lot("A", "VTI", "2024-01-01", 10),
            dict(_losing_lot("B", "VTI", "2024-01-01", 10, "Other"), cost_basis=11000, current_value=1000)]
    md = lh.render_markdown(_scan(lots, [_in_window_buy("VTI", 20)])[0])
    assert "No eligible losing lots" in md
    assert "Lots acquired on the same date can be sold in any order" in md


def test_the_caveats_explain_the_own_purchase_quantity_hold():
    held = _scan([_losing_lot("A", "VTI", "2024-01-01", 10)], [_in_window_buy("VTI", None)])[0]
    assert "holds the sale of each lot there its owner may hold" in lh.render_markdown(held)


def _cautions(report):
    return lh.render_markdown(report).split("## Caveats")[1]


def test_a_caution_stands_only_where_it_can_matter():
    """One sale with nothing in its way brought about 25 cautions, most about other people's cases."""
    one = _scan([_losing_lot("A", "VTI", "2024-01-01", 10)], [])[0]
    bought = _scan([_losing_lot("A", "VTI", "2024-01-01", 10)], [_in_window_buy("VTI", 4)])[0]
    in_a_401k = _scan([_losing_lot("A", "VTI", "2024-01-01", 10),  # at a gain, so it is in no table
                       _losing_lot("I", "BND", "2024-01-01", 10, "401(k)") | {"tax_advantaged": True, "current_value": 5000}], [])[0]
    for text, shown in (("Wash-sale matching uses the plan's sale order", bought), ("Basis can follow a later sale", bought), ("Holding days carried over", bought),
                        ("lots are excluded from harvest", in_a_401k)):
        assert text in _cautions(shown) and text not in _cautions(one), text
    # What every seller must still know, whatever the plan.
    for text in ("A purchase inside an IRA, a 401(k) or an HSA counts too", "Different tickers require", "Accounts are pooled", "do not buy VTI", "TRADE dates",
                 "earned income credit", "planning estimate"):
        assert text in _cautions(one), text


def test_the_yearly_limit_and_the_investment_tax_are_explained_only_when_they_count():
    small, large = (dataclasses.replace(_build(), capital_loss_carryforward=left, niit_relief=relief, baseline_niit=relief)
                    for left, relief in ((0.0, 0.0), (900.0, 40.0)))
    assert "moves to next year's Schedule D" in _cautions(large) and "moves to next year's" not in _cautions(small)
    assert "gets relief" in _cautions(large) and "changes nothing here" in _cautions(small)
    held = dataclasses.replace(small, baseline_niit=700.0)  # no sale is priced yet, and the person pays this tax
    assert "gets relief" in _cautions(held) and "changes nothing here" not in _cautions(held)
    assert "NIIT" not in _cautions(dataclasses.replace(small, niit_modeled=False)), "the page already says that it is not modeled"


def test_a_plan_is_not_called_the_real_return():
    report = _build()
    assert "your real `result.json` line 24" in lh.render_markdown(report)
    planned = lh.render_markdown(dataclasses.replace(report, projected={"as_of": "2026-12-15", "notes": []}))
    assert "anchored** to your projection's line 24 (" in planned and "your real" not in planned


def test_an_unsold_lots_own_purchase_replaces_an_older_lot():
    """A sale of OLD alone defers its loss into the kept NEW lot."""
    old = dict(_losing_lot("OLD", "VTI", "2020-01-01", 10, "B"), cost_basis=2000, current_value=1000)
    new = dict(_losing_lot("NEW", "VTI", "2026-12-05", 10, "A"), cost_basis=1010, current_value=1000)
    txns = [_in_window_buy("VTI", 10, account="A", date="2026-12-05")]
    holdings = _holdings_with([old, new], txns)
    holdings["wash_sale_classifications"] = [_review_pair("VTI", "VOO", "identical")]
    report = _build(holdings={**holdings, "planned_sales": ["OLD"]})
    assert report.planned_sale_lot_ids == ["OLD"]
    assert report.eligible_lot_ids == [] and report.total_savings == 0
    assert report.unplanned_loss == 10
    assert report.effects["replacement_basis"] == {"deferred": 1000, "permanent": 0, "unresolved": 0}


@pytest.mark.parametrize("key", ["planned_sale", "transactions", "asof", "transaction_coverag"])
def test_a_misspelled_top_level_key_is_refused(key):
    """Read as absent, a misspelled sale set priced every lot and a misspelled
    transaction list held every lot back as if no history were given."""
    holdings = {**_holdings_with([_losing_lot("L1", "VTI", "2025-03-01", 10)]), key: []}
    with pytest.raises(lh.LossHarvestError) as error:
        _build(holdings=holdings)
    # The allowed names only: the file's own key is never echoed.
    assert str(error.value) == ("holdings.json top level has keys the tax-harvest schema does "
                                f"not define; allowed: {', '.join(sorted(lh.HOLDINGS_KEYS))}")


def test_a_misspelled_lot_owner_is_refused():
    """On a head-of-household return `"Owner": "spouse"` read as no owner, so the
    spouse's loss entered the harvest and the savings."""
    lot = dict(_losing_lot("S1", "VTI", "2025-03-01", 50, "Spouse"), Owner="spouse")
    with pytest.raises(lh.LossHarvestError, match=r"lot #0 has keys.*owner"):
        _scan_as("HOH", [lot])
    del lot["Owner"]
    lot["owner"] = "spouse"
    report = _scan_as("HOH", [lot])
    assert report.total_loss_harvested == 0 and report.spouse_loss == 1000


def test_a_misspelled_transaction_key_is_refused():
    """`owner_is_tax_payer: false` read as no owner, so the spouse's same-day buy
    passed as the taxpayer lot's own acquisition and the lot cleared."""
    lot = _owned("T1", "taxpayer", acquired="2026-11-20", account="Joint", quantity=10)
    buy = dict(_in_window_buy("VTI", 10, account="Joint", date="2026-11-20"),
               owner_is_tax_payer=False)
    with pytest.raises(lh.LossHarvestError, match=r"recent_transactions\[0\] has keys"):
        _scan_as("MFJ", [lot], [buy])
    buy["owner_is_taxpayer"] = buy.pop("owner_is_tax_payer")
    report = _scan_as("MFJ", [lot], [buy])
    assert report.lots[0].wash_sale_status == "fully_blocked" and report.total_loss_harvested == 0


def test_the_key_sets_match_the_documented_schema():
    """An allowed key nothing reads would let its misspelling pass again."""
    source = Path(lh.__file__).read_text()
    for key in lh.HOLDINGS_KEYS | lh.LOT_KEYS | lh.TXN_KEYS - {"amount"}:
        assert source.count(f'"{key}"') >= 2, key   # the set, and a reader
    skill = (Path(__file__).parents[1] / ".agents/skills/tax-harvest/SKILL.md").read_text()
    example = json.loads(skill.split("```json\n", 1)[1].split("```", 1)[0])
    lot_keys = {key for lot in example["lots"] for key in lot}
    txn_keys = {key for txn in example["recent_transactions"] for key in txn}
    assert example.keys() <= lh.HOLDINGS_KEYS and lot_keys <= lh.LOT_KEYS
    assert txn_keys <= lh.TXN_KEYS
    documented = example.keys() | lot_keys | txn_keys
    for key in (lh.HOLDINGS_KEYS | lh.LOT_KEYS | lh.TXN_KEYS) - documented:
        assert re.search(rf"`(holdings\.)?{key}\b", skill), key


@pytest.mark.parametrize("sale_plan", [{}, {"planned_sales": ["NEW"]}])
def test_a_lone_own_purchase_needs_its_quantity_before_the_lot_can_sell(sale_plan):
    lot = dict(_losing_lot("NEW", "VTI", "2026-11-20", 10, "B"),
               cost_basis=2000, current_value=1000)
    buy = _in_window_buy("VTI", None, account="B", date="2026-11-20")
    holdings = {**_holdings_with([lot], [buy]), **sale_plan}

    report = _build(holdings=holdings)
    assert report.unverified_loss == 1000
    assert report.eligible_lot_ids == [] and report.total_savings == 0
    assert "quantity" in " ".join(report.lots[0].classification_gaps)
    assert "a missing acquisition quantity" in lh.render_markdown(report)

    buy["quantity"] = 10
    report = _build(holdings=holdings)
    assert report.unverified_loss == 0 and report.total_loss_harvested == 1000

    buy["quantity"] = 20
    report = _build(holdings=holdings)
    assert report.unverified_loss == 0 and report.wash_sale_blocked_loss == 1000


def test_a_shared_own_purchase_needs_its_quantity_before_its_lots_can_sell():
    """Beside a second same-day lot the purchase with no quantity fully blocked
    both lots, its own included, instead of asking for the quantity."""
    lots = [dict(_losing_lot("NEW", "VTI", "2026-11-20", 10, "B"), cost_basis=2000, current_value=1000),
            dict(_losing_lot("NEW2", "VTI", "2026-11-20", 5, "B"), cost_basis=1000, current_value=500)]
    buy = _in_window_buy("VTI", None, account="B", date="2026-11-20")
    report = _build(holdings=_holdings_with(lots, [buy]))
    assert report.wash_sale_blocked_loss == 0 and report.unverified_loss == 1500
    assert all("Record the quantity" in " ".join(lot.classification_gaps) for lot in report.lots)

    buy["quantity"] = 15
    report = _build(holdings=_holdings_with(lots, [buy]))
    assert report.unverified_loss == 0
    assert not any("Record the quantity" in " ".join(lot.classification_gaps) for lot in report.lots)


def test_a_purchase_another_owner_made_is_no_lots_acquisition():
    """The spouse's buy with no quantity cannot have acquired the taxpayer's lot,
    so it replaces the lot's shares rather than holding the sale."""
    lot = dict(_owned("T1", "taxpayer", acquired="2026-11-20", account="Joint", quantity=10))
    buy = dict(_in_window_buy("VTI", None, account="Joint", date="2026-11-20"),
               owner_is_taxpayer=False)
    report = _scan_as("MFJ", [lot], [buy])
    assert report.lots[0].wash_sale_status == "fully_blocked" and report.unverified_loss == 0


def test_a_lot_bought_in_the_same_purchase_is_replaced_by_its_unsold_sibling():
    first = dict(_losing_lot("L0", "VOO", "2026-12-01", 20, "B"), cost_basis=2020, current_value=2000)
    second = dict(_losing_lot("L1", "VOO", "2026-12-01", 20, "B"), cost_basis=4000, current_value=2000)
    txns = [_in_window_buy("VOO", 40, account="B"), _in_window_buy("VTI", 10, account="A"),
            _in_window_buy("VOO", 3, account="C")]
    report, by_id = _scan([first, second], txns, [("VTI", "VOO", "identical")])
    assert report.eligible_lot_ids == []
    assert {lot.wash_sale_status for lot in by_id.values()} == {"fully_blocked"}


def test_history_must_list_every_share_bought_in_the_window():
    """A 10-share buy beside 60 shares bought that day (the taxpayer's 10 and
    the spouse's 50) cleared the lot the unlisted 50 replace."""
    lots = [_owned("T1", "taxpayer"),
            _owned("T2", "taxpayer", acquired="2026-12-01", account="Joint", quantity=10),
            _owned("S1", "spouse", acquired="2026-12-01", account="Joint", quantity=50)]
    buy = dict(_in_window_buy("VTI", 10, account="Joint"), owner_is_taxpayer=True)
    report = _scan_as("MFS", lots, [buy])
    assert report.eligible_lot_ids == []
    assert all("lists fewer shares" in (lot.history_gap or "") for lot in report.lots if lot.held_back)
    report = _scan_as("MFS", lots, [buy, dict(_in_window_buy("VTI", 50, account="Joint"),
                                               owner_is_taxpayer=False)])
    assert not any(lot.history_gap for lot in report.lots)


@pytest.mark.parametrize("status,state,refused", [("MFS", "CA", True), ("MFS", "WA", True),
                                                  ("MFJ", "CA", False), ("MFS", "NY", False)])
def test_a_separate_return_in_a_community_property_state_is_refused(status, state, refused):
    lots = [_owned("T1", "taxpayer")]
    if refused:
        with pytest.raises(lh.LossHarvestError, match="Form 8958"):
            _scan_as(status, lots, state=state)
    else:
        _scan_as(status, lots, state=state)


def test_a_quantity_less_buy_beside_a_known_one_does_not_clear_an_older_lot():
    """The 11-20 rows were the lot's 20 shares, unrecorded, and 2.5 shares sold
    since: the 2.5 replace the old lot, which the guess showed clear."""
    old = _losing_lot("O", "VTI", "2020-01-01", 10)
    new = _losing_lot("N", "VTI", "2026-11-20", 20, "B")
    txns = [dict(_in_window_buy("VTI", None, account="B", date="2026-11-20")),
            _in_window_buy("VTI", 2.5, account="B", date="2026-11-20")]
    report, by_id = _scan([old, new], txns)
    assert "O" not in report.eligible_lot_ids


def test_the_form_8958_manifest_rule_reads_the_domicile_the_harvest_refusal_reads():
    # One predicate drives both, so the return's Form 8958 line and the
    # harvest refusal cannot disagree about the same profile.
    from agents.lib import capabilities

    profile = {"tax_year": 2025, "filing_status": "MFS", "address": {"state": "NY"},
               "residency": {"domicile_state": "CA"},
               "flags": {flag: False for flag in capabilities._REQUIRED_GATE_FLAGS}}
    profile["flags"].update({rule.flag: False for rule in capabilities.RULES if rule.state == "NY"})
    assert capabilities.in_community_property_state(profile)
    assert "community_property_mfs" in [f.rule_id for f in capabilities.evaluate(profile).manual]


def test_a_community_property_domicile_is_refused_whatever_the_mailing_address():
    """Domicile governs community property (Publication 555); a California
    domicile with a New York mailbox was counted whole."""
    result, profile = _load("result.json"), _load("taxpayer_profile.json")
    result["meta"]["filing_status"] = profile["filing_status"] = "MFS"
    profile["address"] = {"state": "NY"}
    profile["residency"] = {"domicile_state": "CA"}
    with pytest.raises(lh.LossHarvestError, match="Form 8958"):
        lh.build_harvest(result, profile, _load("tax_law_2026.json"),
                         _holdings_with([_owned("T1", "taxpayer")]), 2026, name="cp", today=TODAY)


# --------------------------------------------------------------------------
# AA127 step 3a: the sale the plan assumes
# --------------------------------------------------------------------------
#
# The figures price a sale on `as_of`. A later sale can bring a listed
# purchase inside its 30 days, turn a short-term lot long-term, or land in
# the next tax year, so the report dates the sale it priced. A later sale
# is cleared only as far as the file lists planned purchases and confirms
# its history.

def _with_buy(holdings, ticker, date, quantity=100, account="Schwab Brokerage"):
    holdings["recent_transactions"].append({"ticker": ticker, "account": account,
                                            "date": date, "kind": "buy", "quantity": quantity})
    return holdings


def _planned(holdings, through="2027-01-30"):
    # Planned purchases listed through 01-30 reach 30 days past any sale this year.
    holdings["planned_purchases_through"] = through
    return holdings


def test_the_report_dates_the_sale_and_the_window_after_it():
    r = _build(holdings=_planned(_load("holdings.json")))
    assert (r.as_of, r.as_of_source) == ("2026-12-15", "holdings")
    assert r.window_closes == "2027-01-14"      # as_of + 30, the last day a purchase replaces the sale
    assert r.sale_valid_through == "2026-12-31"
    assert r.no_buy_tickers == ["AAPL", "TSLA", "VTSAX"]
    assert {key: lh._report_to_dict(r)[key] for key in
            ("as_of_source", "planned_purchases_through", "window_closes", "no_buy_tickers",
             "sale_valid_through")} == {
        "as_of_source": "holdings", "planned_purchases_through": "2027-01-30",
        "window_closes": "2027-01-14", "no_buy_tickers": ["AAPL", "TSLA", "VTSAX"],
        "sale_valid_through": "2026-12-31"}
    md = lh.render_markdown(r)
    assert "- Sale (trade) date: **2026-12-15**, from `holdings.json` `as_of`" in md
    assert "- Planned purchases listed through: **2027-01-30**" in md
    assert "These figures hold for a sale from 2026-12-15 through **2026-12-31**" in md
    # Pub. 550: substantially identical securities, a fully taxable trade and
    # options count, a controlled corporation's buy too, and the window runs 30
    # days BEFORE a later trade date as well as after it, so it starts today.
    assert ("- From today until 30 days after your trade date (2027-01-14 for a sale on "
            "2026-12-15), do not buy AAPL, TSLA, VTSAX, or any substantially identical "
            "security, or acquire one in a fully taxable trade, or a contract or option to "
            "buy one, in any account the file pools: your IRAs, your spouse's accounts and a "
            "corporation you control included.") in md
    assert "After the sale, do not buy" not in md
    assert "for 31 days" not in md


@pytest.mark.parametrize("ticker,through", [
    ("VTSAX", "2026-12-20"),   # a sale after 12-20 has the 01-20 purchase inside its 30 days
    ("XYZ", "2026-12-20"),     # unreviewed against the lots sold: it may replace them
    ("META", "2026-12-31"),    # reviewed not_identical to all three
])
def test_a_later_listed_purchase_ends_the_dates_the_figures_hold_for(ticker, through):
    r = _build(holdings=_with_buy(_planned(_load("holdings.json")), ticker, "2027-01-20"))
    assert r.total_savings == 1981.25           # outside a 12-15 sale's window: no figure moves
    assert r.sale_valid_through == through


def test_a_purchase_on_the_day_the_window_closes_is_priced_not_dated():
    # Inside the sale's 30 days, so the figures already count it.
    r = _build(holdings=_with_buy(_planned(_load("holdings.json")), "VTSAX", "2027-01-14",
                                  quantity=10))
    assert next(l for l in r.lots if l.id == "L1").disallowed_loss == 150.0   # 10/100 × 1,500
    assert r.sale_valid_through == "2026-12-31"


def test_the_no_buy_list_adds_each_ticker_reviewed_identical_to_a_sold_lot():
    h = _load("holdings.json")
    h["wash_sale_classifications"] += [
        _review_pair("VTI", "VTSAX", "identical"),     # the sold ticker second in the pair
        _review_pair("AAPL", "AAPLX", "identical"),    # and first
        _review_pair("NVDA", "QQQ", "identical"),      # NVDA is at a gain: not sold
    ]
    assert _build(holdings=h).no_buy_tickers == ["AAPL", "AAPLX", "TSLA", "VTI", "VTSAX"]


def test_a_short_term_lot_dates_the_plan_to_its_last_short_term_day():
    h = _load("holdings.json")
    next(lot for lot in h["lots"] if lot["id"] == "L2")["acquired"] = "2025-12-20"
    r = _build(holdings=_planned(h))
    assert "L2" in r.eligible_lot_ids
    assert r.sale_valid_through == "2026-12-20"
    acquired = datetime.date(2025, 12, 20)
    assert lh.derive_holding_period(acquired, datetime.date(2026, 12, 20)) == "short"  # 365 days
    assert lh.derive_holding_period(acquired, datetime.date(2026, 12, 21)) == "long"   # 366


def _sale_on_today():
    # No as_of, so the sale is today's; a VTSAX purchase is listed for 2027-01-05.
    h = _load("holdings.json")
    h.pop("as_of")
    h["transaction_coverage"].update({"from": "2026-11-01", "through": "2026-12-01"})
    return _with_buy(h, "VTSAX", "2027-01-05")


def test_an_omitted_as_of_is_dated_from_today():
    today = datetime.date(2026, 12, 1)
    r = _build(holdings=_sale_on_today(), today=today)
    assert (r.as_of, r.as_of_source) == ("2026-12-01", "today")
    assert r.total_savings == 1981.25           # L1 reads clear for a sale on 12-01
    assert r.sale_valid_through == "2026-12-01"   # no planned purchases stated: that sale only
    planned = _build(holdings=_planned(_sale_on_today()), today=today)
    assert planned.sale_valid_through == "2026-12-05"   # the 01-05 purchase replaces one after 12-05
    later = _build(holdings={**_sale_on_today(), "as_of": "2026-12-20"}, today=today)
    assert later.total_savings == 1559.75       # as it does on 12-20, blocking L1
    assert "from today's date" in lh.render_markdown(r)


@pytest.mark.parametrize("as_of,lots,today,source", [
    ("2027-01-04", None, TODAY, "holdings"),
    ("2025-12-31", [_losing_lot("Y1", "VTI", "2025-06-01", 10)], TODAY, "holdings"),
    (None, None, datetime.date(2027, 1, 2), "today"),
])
def test_a_sale_outside_the_tax_year_is_refused(as_of, lots, today, source):
    # The loss belongs to the year of the trade date: priced on TY2026, a
    # 2027-01-04 sale of the fixture saved $2,097.
    h = _load("holdings.json") if lots is None else _holdings_with(lots)
    if as_of is None:
        h.pop("as_of")
    else:
        h["as_of"] = as_of
    sale = as_of or today.isoformat()
    match = (f"as_of {sale} \\(today; holdings.json gives none\\) is outside tax year 2026"
             if source == "today" else f"as_of {sale} is outside tax year 2026")
    with pytest.raises(lh.LossHarvestError, match=match):
        _build(holdings=h, today=today)


def _old_and_new(new_value, fills=(100,), additional_buys=()):
    # NEW's own listed purchase falls inside OLD's 30 days.
    old = dict(_losing_lot("OLD", "VTI", "2025-01-10", 100), cost_basis=12000, current_value=10000)
    new = dict(_losing_lot("NEW", "VTI", "2026-12-01", 100), cost_basis=11000,
               current_value=new_value)
    buys = [_in_window_buy("VTI", fill, account="Brokerage") for fill in fills]
    return _scan([old, new], [*buys, *additional_buys])


@pytest.mark.parametrize("fills", [(100,), (60, 40)])   # one order, or split fills
def test_a_fully_matched_sale_can_transfer_its_basis_to_a_later_planned_sale(fills):
    report, by_id = _old_and_new(10000, fills)
    assert by_id["OLD"].sell_with == []
    assert by_id["NEW"].sell_with == ["OLD"]
    assert report.planned_sale_lot_ids == ["OLD", "NEW"]
    assert report.eligible_lot_ids == ["NEW"]
    assert (by_id["OLD"].allowed_loss, by_id["NEW"].allowed_loss) == (0, 3000)
    assert (report.st_loss_harvested, report.lt_loss_harvested) == (0, 3000)
    assert report.wash_sale_blocked_loss == 0
    assert report.total_savings == 843
    rows = lh.render_markdown(report).splitlines()
    assert any(row.startswith("| Lot |") and row.endswith("| Sell with |") for row in rows)
    assert any(row.startswith("| OLD |") and row.endswith("| — |") for row in rows)
    assert any(row.startswith("| NEW |") and row.endswith("| OLD |") for row in rows)
    assert any(row.startswith("_**Sell with:**") for row in rows)
    assert {lot["id"]: lot["sell_with"] for lot in lh._report_to_dict(report)["lots"]} == {
        "OLD": [], "NEW": ["OLD"]}


@pytest.mark.parametrize("buy_date,st_loss,lt_loss", [
    ("2026-12-05", 0, 1500),
    ("2026-11-25", 500, 1500),
])
def test_external_purchase_matches_in_order_with_a_later_sale_receiving_basis(buy_date, st_loss, lt_loss):
    additional_buys = [dict(_in_window_buy("VTI", 50, account="Other", date=buy_date),
                           account_type="taxable")]
    report, lots = _old_and_new(10000, additional_buys=additional_buys)
    assert report.planned_sale_lot_ids == ["OLD", "NEW"]
    assert lots["NEW"].short_term_loss == st_loss
    assert lots["NEW"].long_term_loss == lt_loss
    assert report.total_loss_harvested == st_loss + lt_loss
    assert report.effects["replacement_basis"] == {
        "deferred": 3000 - st_loss - lt_loss, "permanent": 0, "unresolved": 0,
    }


def test_a_purchase_whose_lot_is_not_sold_blocks_the_older_lot_as_on_main():
    report, by_id = _old_and_new(12000)         # NEW at a gain: not sold, so it replaces OLD
    assert by_id["OLD"].wash_sale_status == "fully_blocked"
    assert by_id["OLD"].disallowed_loss == 2000
    assert by_id["OLD"].sell_with == []
    assert report.eligible_lot_ids == []
    md = lh.render_markdown(report)
    assert report.no_buy_tickers == [] and "do not buy" not in md   # nothing is sold
    assert "_**Sell with:**" not in md


@pytest.mark.parametrize("value", [None, "L1", {"L1": True}, [False], [" "],
                                  ["L1", " L1 "], ["missing"], ["L3"]])
def test_planned_sales_refuses_missing_duplicate_or_ineligible_lots(value):
    with pytest.raises(lh.LossHarvestError, match="planned_sales"):
        _build(holdings={**_load("holdings.json"), "planned_sales": value})


def test_an_empty_planned_sales_list_prices_keeping_every_lot():
    report = _build(holdings={**_load("holdings.json"), "planned_sales": []})
    assert report.planned_sale_lot_ids == report.eligible_lot_ids == []
    assert report.total_savings == 0
    assert report.unplanned_loss == 7000


def test_an_explicit_plan_is_held_when_one_sale_needs_classification():
    lots = [_losing_lot("A", "VTSAX", "2023-01-01", 100),
            _losing_lot("B", "VTI", "2024-01-01", 100)]
    holdings = _holdings_with(lots, [_in_window_buy("VTI", 10)])
    report = _build(holdings={**holdings, "planned_sales": ["A", "B"]})
    assert report.planned_sale_lot_ids == []
    assert report.unverified_loss == 3800
    assert any("entire planned_sales set" in note
               for lot in report.lots for note in lot.classification_gaps)


def test_a_replacement_sold_earlier_stays_deferred():
    lots = [_losing_lot("A", "VTI", "2026-12-01", 10, "First"),
            _losing_lot("B", "VTI", "2026-12-03", 10, "Later")]
    buys = [_in_window_buy("VTI", 10, "First", "2026-12-01"),
            _in_window_buy("VTI", 10, "Later", "2026-12-03")]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["A", "B"]})
    earlier, later = report.lots
    assert earlier.wash_sale_adjustments[0]["applied_to_later_sale"] is True
    assert later.wash_sale_adjustments[0]["replacement_lot_id"] == "A"
    assert later.wash_sale_adjustments[0]["applied_to_later_sale"] is False
    assert report.total_loss_harvested == 0
    assert report.effects["replacement_basis"] == {"deferred": 400, "permanent": 0, "unresolved": 0}


@pytest.mark.parametrize("ira_account", ["IRA", "Vanguard IRA"])
def test_same_day_purchases_take_the_order_that_allows_the_least_loss(ira_account):
    # Both buys are dated 2026-12-01 and the file has no time of day. If M's
    # own purchase came first, A's $1,000 moves into M, and the IRA shares then
    # disallow all $2,000 of M. If the IRA buy came first, A's $1,000 is lost
    # and M is clear. Sorting by account name used to pick the second order
    # for "IRA" and the first for "Vanguard IRA".
    lots = [_losing_lot("A", "VTI", "2024-01-02", 50), _losing_lot("M", "VTI", "2026-12-01", 50, "Schwab")]
    buys = [dict(_in_window_buy("VTI", 50, "Schwab"), account_type="taxable"),
            dict(_in_window_buy("VTI", 50, ira_account), account_type="ira", owner_is_taxpayer=True)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["A", "M"]})
    assert report.total_loss_harvested == 0
    # Lost $2,000 in one order, $1,000 in the other: only $1,000 is certain.
    assert report.effects["replacement_basis"] == {"deferred": 0, "permanent": 1000, "unresolved": 1000}
    assert report.replacement_basis_by_order
    assert "decides which replacement takes the disallowed loss" in lh.render_markdown(report)


def test_too_many_same_day_purchase_orders_hold_every_sale():
    lots = [_losing_lot("A", "VTI", "2024-01-02", 50)]
    buys = [dict(_in_window_buy("VTI", 1, f"Account {index}"), account_type="taxable")
            for index in range(7)]
    report, by_id = _scan(lots, buys)
    assert report.total_loss_harvested == 0 and report.unverified_loss == 860
    assert lh.SAME_DAY_ORDER_LIMIT_GAP in by_id["A"].classification_gaps


def test_purchase_orders_times_sale_orders_past_the_limit_hold_every_sale():
    # Five purchase classes (120 orders) times the four same-day sales the
    # purchases reach (24 orders) is 2,880, past the limit, though each alone
    # is under it.
    lots = [_losing_lot("A", "VTI", "2024-01-02", 50),
            *(_losing_lot(f"N{index}", "VTI", "2026-12-01", 5) for index in range(4))]
    buys = [_in_window_buy("VTI", 20, "Brokerage"),
            *(dict(_in_window_buy("VTI", 1, f"Account {index}"), account_type="taxable")
              for index in range(4))]
    report, by_id = _scan(lots, buys)
    assert report.total_loss_harvested == 0
    assert lh.SAME_DAY_ORDER_LIMIT_GAP in by_id["A"].classification_gaps


def test_same_day_dividend_lots_that_meet_no_replacement_are_not_reordered():
    # Five quarters of dividends reinvested the same day in three accounts:
    # 6**5 orders of sale. The window's purchases reach only the oldest
    # quarter's shares, so only that quarter's order is priced, not held.
    lots = [dict(_losing_lot(f"Q{quarter}A{account}", "VTI",
                             (datetime.date(2024, 1, 2) + datetime.timedelta(days=91 * quarter)).isoformat(),
                             2, f"Acct{account}"), cost_basis=240)
            for quarter in range(5) for account in range(3)]
    buys = [dict(_in_window_buy("VTI", 1, f"Acct{account}"), account_type="taxable")
            for account in range(3)]
    report, _ = _scan(lots, buys)
    assert len(report.planned_sale_lot_ids) == 15 and report.unverified_loss == 0
    assert report.total_loss_harvested == 15 * 40 - 3 * 20


def test_seven_lots_acquired_the_same_day_are_past_the_order_limit():
    # The 34 shares bought reach all seven lots, so their 5,040 orders of
    # sale all matter: too many to price, so every sale is held.
    lots = [_losing_lot(f"S{index}", "VTI", "2024-01-02", 5, f"Account {index}")
            for index in range(7)]
    report, by_id = _scan(lots, [_in_window_buy("VTI", 34, "Ext")])
    assert report.total_loss_harvested == 0
    assert lh.SAME_DAY_ORDER_LIMIT_GAP in by_id["S0"].classification_gaps


def test_unplanned_same_day_lots_do_not_count_toward_the_order_limit():
    # Seven lots bought the same day, but the plan sells one: only its place
    # can vary, so it is priced rather than held at 5,040 orders.
    lots = [_losing_lot(f"S{index}", "VTI", "2024-01-02", 5, f"Account {index}")
            for index in range(7)]
    report = _build(holdings={**_holdings_with(lots, [_in_window_buy("VTI", 34, "Ext")]),
                              "planned_sales": ["S0"]})
    assert report.planned_sale_lot_ids == ["S0"] and report.unverified_loss == 0


def test_same_day_buys_at_different_costs_state_no_matched_basis():
    # A 5-share sale meets the $200-a-share buy or the $50 one depending on
    # which came first, so neither basis before and after is stated.
    lots = [dict(_losing_lot("L", "VTI", "2024-01-01", 5), cost_basis=550, current_value=500)]
    buys = [dict(_in_window_buy("VTI", 5, "Brokerage"), account_type="taxable", cost_basis=1000),
            dict(_in_window_buy("VTI", 10, "Brokerage"), account_type="taxable", cost_basis=500)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["L"]})
    adjustments = next(lot for lot in report.lots if lot.id == "L").wash_sale_adjustments
    assert report.purchase_order_matters
    assert {(a["matched_basis_before"], a["matched_basis_after"]) for a in adjustments} == {(None, None)}


@pytest.mark.parametrize("buys", [[20], [10, 10]])
def test_a_sale_taking_part_of_shares_a_later_sale_partly_owns_is_held(buys):
    # The 20 shares bought on 11-20 are A's ten and ten no listed lot holds.
    # S1 takes ten of them: A's ($450 allowed in all) or the others ($60),
    # or a mix, so which is not settled and S1 is held, not priced at $450.
    lots = [dict(_losing_lot("S1", "VTI", "2025-01-10", 10), cost_basis=1400, current_value=1000),
            dict(_losing_lot("S2", "VTI", "2025-06-02", 10), cost_basis=1010, current_value=1000),
            dict(_losing_lot("A", "VTI", "2026-11-20", 10), cost_basis=1050, current_value=1000)]
    report, by_id = _scan(lots, [_in_window_buy("VTI", quantity, "Brokerage", "2026-11-20")
                                 for quantity in buys])
    assert lh.KEY_SHARES_GAP in by_id["S1"].classification_gaps
    assert report.total_loss_harvested <= 60


def test_same_day_buys_of_tickers_not_identical_are_not_reordered():
    # A robo account buys seven funds the same day. Reviewed not identical,
    # none can replace another's sale: one order, not 5,040.
    funds = ["VTI", "VXUS", "BND", "VEA", "VWO", "VNQ", "SCHD"]
    lots = [dict(_losing_lot(fund, fund, "2026-03-02", 10, "Robo"), cost_basis=1100, current_value=1000)
            for fund in funds]
    buys = [_in_window_buy(fund, 1, "Robo", "2026-11-16") for fund in funds]
    pairs = [(fund, other, "not_identical") for index, fund in enumerate(funds)
             for other in funds[index + 1:]]
    report, _ = _scan(lots, buys, pairs)
    assert len(report.planned_sale_lot_ids) == 7 and report.total_loss_harvested == 630


def test_only_the_planned_sales_decide_which_purchase_orders_matter():
    # Seven same-day VTI buys in seven accounts have 5,040 orders, but the
    # plan sells only the XYZ lot, which none of them can replace.
    lots = [_losing_lot("X", "XYZ", "2024-01-02", 10),
            *(_losing_lot(f"V{index}", "VTI", "2024-01-02", 1, f"Account {index}")
              for index in range(7))]
    buys = [dict(_in_window_buy("VTI", 1, f"Account {index}"), account_type="taxable")
            for index in range(7)]
    holdings = {**_holdings_with(lots, buys), "planned_sales": ["X"],
                "wash_sale_classifications": [_review_pair("XYZ", "VTI", "not_identical")]}
    report = _build(holdings=holdings)
    assert report.planned_sale_lot_ids == ["X"] and report.total_loss_harvested == 200


def test_a_hold_for_order_states_its_reason_and_the_limit_hold_its_own():
    lots = [_losing_lot("A", "VTI", "2024-01-02", 50)]
    buys = [dict(_in_window_buy("VTI", 1, f"Account {index}"), account_type="taxable")
            for index in range(7)]
    md = lh.render_markdown(_scan(lots, buys)[0])
    assert lh.SAME_DAY_ORDER_LIMIT_GAP in md and "more such orders than the scanner prices" in md


def test_a_same_day_lot_that_takes_nothing_is_still_tried_first():
    # A is sold first by loss per share and takes the 10 shares, $400
    # deferred. U sold first takes them instead, $100 deferred: only $100 is
    # certain to be deferred, and the figures hold for the modeled day.
    lots = [dict(_losing_lot("A", "VTI", "2024-01-10", 10), cost_basis=1400, current_value=1000),
            dict(_losing_lot("U", "VTI", "2024-01-10", 10, "Other"), cost_basis=1100, current_value=1000)]
    buys = [dict(_in_window_buy("VTI", 10, "Ext"), account_type="taxable")]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["A", "U"]})
    assert report.effects["replacement_basis"]["deferred"] == 100
    assert report.purchase_order_matters


def test_shares_bought_beside_another_owners_lot_hold_the_sale_that_meets_them():
    # Joint account, same day: the spouse's lot and a purchase with no owner.
    # Which shares the older sale meets is not settled, so it is held.
    lots = [dict(_losing_lot("T1", "VTI", "2024-01-02", 10), owner="taxpayer"),
            dict(_losing_lot("S1", "VTI", "2026-12-01", 5, "Joint"), owner="spouse"),
            dict(_losing_lot("T2", "VTI", "2026-12-01", 5, "Joint"), owner="taxpayer")]
    buys = [_in_window_buy("VTI", 15, "Joint")]
    report, by_id = _scan(lots, buys)
    assert lh.OWNER_KEY_GAP in by_id["T1"].classification_gaps
    assert "T1" not in report.planned_sale_lot_ids


def test_unrelated_same_day_purchases_do_not_count_toward_the_order_limit():
    lots = [_losing_lot("A", "VTI", "2024-01-02", 50)]
    buys = [dict(_in_window_buy("AAPL", 1, f"Account {index}"), account_type="taxable")
            for index in range(7)]
    report, _ = _scan(lots, buys, [("VTI", "AAPL", "not_identical")])
    assert report.total_loss_harvested == 1000 and report.unverified_loss == 0


def _same_day_lots(*lots):
    return [dict(_losing_lot(lot_id, "VTI", acquired, quantity, lot_id), cost_basis=basis)
            for lot_id, acquired, quantity, basis in lots]


def test_an_order_lower_in_total_but_higher_long_term_holds_the_plan():
    # Lot 2's purchase first: $300 allowed, all long-term. The Taxable buy
    # first: $320, $150 short-term and $170 long-term. Less in total is not
    # less saved: Washington taxes only long-term gain, and 15% long-term
    # gain can sit beside a 12% ordinary bracket.
    lots = [dict(_losing_lot("0", "VTI", "2025-03-01", 2, "0"), cost_basis=240),
            dict(_losing_lot("1", "VTI", "2025-01-15", 2, "1"), cost_basis=500),
            dict(_losing_lot("2", "VTI", "2026-12-01", 2, "2"), cost_basis=500)]
    buys = [_in_window_buy("VTI", 2, "2"),
            dict(_in_window_buy("VTI", 3, "Taxable"), account_type="taxable", owner_is_taxpayer=True)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["0", "1", "2"]})
    assert report.total_loss_harvested == 0 and report.planned_sale_lot_ids == []
    assert all(lh.SAME_DAY_ORDER_GAP in lot.classification_gaps for lot in report.lots)


@pytest.mark.parametrize("taxable,ira", [("Fidelity", "Fidelity IRA"), ("Vanguard", "Alpha IRA")])
def test_the_deferred_and_permanent_split_does_not_follow_account_names(taxable, ira):
    # The 15 shares meet 20 bought the same day: 10 go to whichever purchase
    # came first and 5 to the other, so $1,000 / $500 either way round.
    lots = [dict(_losing_lot("L", "VTI", "2024-01-01", 15), cost_basis=3000, current_value=1500)]
    buys = [dict(_in_window_buy("VTI", 10, taxable), account_type="taxable"),
            dict(_in_window_buy("VTI", 10, ira), account_type="ira", owner_is_taxpayer=True)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["L"]})
    assert report.effects["replacement_basis"] == {"deferred": 500, "permanent": 500, "unresolved": 500}


def test_a_default_plan_is_compared_across_orders_as_the_set_it_sells():
    # Lot 0 sold first meets lot 1's purchase in one order and the Taxable
    # buy in the other, and the two orders' own plans differ. The plan sells
    # lot 1 alone, which allows $162 in either order, so it is priced.
    lots = [dict(_losing_lot("0", "VTI", "2024-01-15", 3, "0"), cost_basis=359),
            dict(_losing_lot("1", "VTI", "2026-11-24", 4, "1"), cost_basis=616)]
    buys = [_in_window_buy("VTI", 4, "1", "2026-11-24"),
            dict(_in_window_buy("VTI", 1, "Taxable", "2026-11-24"), account_type="taxable",
                 owner_is_taxpayer=True)]
    report, _ = _scan(lots, buys)
    assert report.planned_sale_lot_ids == ["1"]
    assert (report.total_loss_harvested, report.st_loss_harvested) == (162, 162)


def test_an_order_dependent_plan_holds_only_for_the_modeled_sale_date():
    # Which same-day purchase takes the loss is unknown; on a later date
    # another order's tacked holding period can cross a year, so the figures
    # hold for as_of alone, and the share-by-share table says it is one order.
    lots = [dict(_losing_lot("L", "VTI", "2024-01-01", 15), cost_basis=3000, current_value=1500)]
    buys = [dict(_in_window_buy("VTI", 10, "Fidelity"), account_type="taxable"),
            dict(_in_window_buy("VTI", 10, "Fidelity IRA"), account_type="ira", owner_is_taxpayer=True)]
    holdings = _planned({**_holdings_with(lots, buys), "planned_sales": ["L"]})
    holdings["transaction_coverage"]["through"] = "2027-01-30"
    report = _build(holdings=holdings)
    assert report.purchase_order_matters and report.sale_valid_through == "2026-12-15"
    assert "**⚠ Same-day purchase order:**" in lh.render_markdown(report)


def test_the_rounding_allowance_counts_only_the_lots_sold():
    # Five cents between the two orders is a real difference even in a file
    # with ten other lots; the allowance is a cent a sold lot, not a lot held.
    lots = [dict(_losing_lot("L", "VTI", "2024-01-01", 15), cost_basis=1500.15, current_value=1500),
            *(dict(_losing_lot(f"G{index}", "AAPL", "2024-01-01", 1), cost_basis=50)
              for index in range(10))]
    buys = [dict(_in_window_buy("VTI", 10, "Fidelity"), account_type="taxable"),
            dict(_in_window_buy("VTI", 10, "Fidelity IRA"), account_type="ira", owner_is_taxpayer=True)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["L"]})
    assert report.effects["replacement_basis"] == {"deferred": 0.05, "permanent": 0.05, "unresolved": 0.05}


def test_lots_bought_the_same_day_in_one_account_hold_a_sale_taking_part_of_them():
    # The two 12-01 fills bought L1 and L2. B's sale takes ten of the twenty
    # shares: L1's ($400 allowed) or L2's ($150), or a mix, so the plan is held.
    lots = [dict(_losing_lot("B", "VTI", "2024-06-01", 10), cost_basis=800, current_value=500),
            dict(_losing_lot("A", "VTI", "2025-06-01", 10), cost_basis=550, current_value=500),
            dict(_losing_lot("L1", "VTI", "2026-12-01", 10), cost_basis=600, current_value=500),
            dict(_losing_lot("L2", "VTI", "2026-12-01", 10), cost_basis=450, current_value=500)]
    buys = [dict(_in_window_buy("VTI", 10, "Brokerage"), cost_basis=600),
            dict(_in_window_buy("VTI", 10, "Brokerage"), cost_basis=450)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["B", "A", "L1"]})
    by_id = {lot.id: lot for lot in report.lots}
    assert report.planned_sale_lot_ids == [] and lh.KEY_SHARES_GAP in by_id["B"].classification_gaps


def test_lots_acquired_the_same_day_are_sold_in_the_order_that_allows_less():
    # Regulation §1.1091-1(b) matches loss shares by acquisition date, so the
    # two lots bought on 12-01 are tied. Lot 1 sold first loses its loss to
    # the IRA's 11-24 shares and leaves $49 of lot 0 allowed; lot 0 sold
    # first meets the IRA shares and then lot 1's, and nothing is allowed.
    lots = [dict(_losing_lot("0", "VTI", "2026-12-01", 3, "0"), cost_basis=447),
            dict(_losing_lot("1", "VTI", "2026-12-01", 2, "1"), cost_basis=481)]
    buys = [_in_window_buy("VTI", 3, "0"), _in_window_buy("VTI", 2, "1"),
            dict(_in_window_buy("VTI", 2, "IRA", "2026-11-24"), account_type="ira",
                 owner_is_taxpayer=True)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["0", "1"]})
    assert report.total_loss_harvested == 0


def test_a_same_day_sale_order_that_moves_less_loss_into_a_later_sale_is_used():
    # A and B were acquired the same day. A first: A's $100 passes into Y
    # through P1 and B's half on P2 is deferred: $135 allowed. B first: B's
    # $50 passes into Y and A's half on P2 is deferred: $110 allowed.
    lots = [dict(_losing_lot("A", "VTI", "2024-01-10", 10, "Brk1"), cost_basis=1100, current_value=1000),
            dict(_losing_lot("B", "VTI", "2024-01-10", 10, "Brk2"), cost_basis=1050, current_value=1000),
            dict(_losing_lot("Y", "VTI", "2026-11-20", 10, "Brk3"), cost_basis=1010, current_value=1000),
            dict(_losing_lot("Z", "VTI", "2026-11-25", 5, "Brk4"), cost_basis=400, current_value=500)]
    buys = [_in_window_buy("VTI", 10, "Brk3", "2026-11-20"), _in_window_buy("VTI", 5, "Brk4", "2026-11-25")]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["A", "B", "Y"]})
    assert report.total_loss_harvested == 110


def test_a_cent_of_rounding_between_orders_is_not_a_different_split():
    # Lot 0's $197 splits into thirds that round to $65.67 or $65.66 by
    # position; the orders agree, so nothing is left unresolved.
    lots = [dict(_losing_lot("0", "VTI", "2024-01-15", 3, "0"), cost_basis=497),
            dict(_losing_lot("1", "VTI", "2026-12-01", 1, "1"), cost_basis=296)]
    buys = [_in_window_buy("VTI", 1, "1"),
            dict(_in_window_buy("VTI", 1, "IRA"), account_type="ira", owner_is_taxpayer=True)]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["0", "1"]})
    assert report.effects["replacement_basis"] == {"deferred": 0, "permanent": 65.67, "unresolved": 0}
    assert not report.replacement_basis_by_order


def test_same_day_orders_that_conflict_hold_every_sale():
    # One order allows $560, all long-term; the other $380, $200 of it
    # short-term. Either could save less, so neither is priced.
    lots = _same_day_lots(("0", "2026-12-01", 1, 300), ("1", "2025-01-15", 2, 400),
                          ("2", "2026-12-01", 2, 360))
    buys = [_in_window_buy("VTI", 1, "0"), _in_window_buy("VTI", 2, "2")]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["0", "1", "2"]})
    assert report.total_loss_harvested == 0 and report.planned_sale_lot_ids == []
    assert all(lh.SAME_DAY_ORDER_GAP in lot.classification_gaps for lot in report.lots)


def test_a_lot_whose_slices_part_ways_holds_an_explicit_plan():
    # N2 holds 50 shares carrying OLD1's basis ($30 a share) and 30 carrying
    # N1's ($40). The later buy replaces 30 of them, but the shares of one
    # purchase share a date, so which 30 is not settled: $300 or $400.
    lots = [_losing_lot("OLD1", "VTI", "2024-01-01", 100),
            dict(_losing_lot("N1", "VTI", "2026-12-01", 50, "A"), cost_basis=5500),
            dict(_losing_lot("N2", "VTI", "2026-12-05", 80, "B"), cost_basis=8800)]
    buys = [_in_window_buy("VTI", 50, "A"), _in_window_buy("VTI", 80, "B", "2026-12-05"),
            dict(_in_window_buy("VTI", 30, "Ext", "2026-12-20"), account_type="taxable")]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["OLD1", "N1", "N2"]})
    by_id = {lot.id: lot for lot in report.lots}
    assert report.planned_sale_lot_ids == [] and report.total_loss_harvested == 0
    assert lh.SLICE_GAP in by_id["N2"].classification_gaps


def test_a_default_plan_drops_the_sales_that_leave_a_lot_unsettled():
    # Sold with L1, L2's shares carrying L1's basis ($45, long-term) and its
    # own ($40, short-term) part ways at the IRA buy: which 10 it takes is
    # not settled. Sold alone, L2 loses 10 of its own shares to the IRA.
    lots = [dict(_losing_lot("L1", "VTI", "2024-06-03", 10), cost_basis=1050, current_value=1000),
            dict(_losing_lot("L2", "VTI", "2026-12-08", 100, "B"), cost_basis=14000, current_value=10000)]
    buys = [_in_window_buy("VTI", 100, "B", "2026-12-08"),
            dict(_in_window_buy("VTI", 10, "IRA", "2026-12-10"), account_type="ira", owner_is_taxpayer=True)]
    report, _ = _scan(lots, buys)
    assert report.planned_sale_lot_ids == ["L2"]
    assert (report.st_loss_harvested, report.lt_loss_harvested) == (3600, 0)
    # L1 is kept out with its reason, not silently.
    l1 = next(lot for lot in report.lots if lot.id == "L1")
    assert l1.classification_gaps[0].startswith("Sold with lot L2")
    assert "Sold with lot L2, this sale passes basis" in lh.render_markdown(report)
    explicit = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["L1", "L2"]})
    by_id = {lot.id: lot for lot in explicit.lots}
    assert explicit.planned_sale_lot_ids == [] and lh.SLICE_GAP in by_id["L2"].classification_gaps
    assert "entire planned_sales set" in by_id["L1"].classification_gaps[0]


def test_two_sales_passing_basis_into_one_lot_fill_its_shares_in_turn():
    lots = [_losing_lot("S1", "VTI", "2024-01-01", 5),
            dict(_losing_lot("S2", "VTI", "2026-02-01", 5), cost_basis=1000, current_value=500),
            _losing_lot("T", "VTI", "2026-12-01", 10, "T")]
    buys = [_in_window_buy("VTI", 10, "T"),
            dict(_in_window_buy("VTI", 10, "Ext", "2026-12-20"), account_type="taxable")]
    report = _build(holdings={**_holdings_with(lots, buys), "planned_sales": ["S1", "S2", "T"]})
    by_id = {lot.id: lot for lot in report.lots}
    assert by_id["T"].basis_received == 600 and by_id["T"].allowed_loss == 0
    assert report.total_loss_harvested == 0


@pytest.mark.parametrize("acquired,term", [("2025-12-25", "short"), ("2025-12-24", "long")])
def test_a_tacked_holding_period_is_long_term_only_past_one_year(acquired, term):
    # 355 or 356 days held, plus the 10 days the replacement lot has been held.
    lots = [_losing_lot("S", "VTI", acquired, 10), _losing_lot("T", "VTI", "2026-12-05", 10, "T")]
    report, by_id = _scan(lots, [_in_window_buy("VTI", 10, "T", "2026-12-05")])
    assert report.planned_sale_lot_ids == ["S", "T"]
    expected = {"short": (400, 0), "long": (0, 400)}[term]
    assert (by_id["T"].short_term_loss, by_id["T"].long_term_loss) == expected


def test_carried_days_are_counted_and_not_put_across_a_leap_day():
    # 352 days and 14 days, and no February 29 in either: more than one year. Moved back 366
    # days from the sale they would cross one and read as short-term, a larger saving.
    report = _scan_across_a_leap_day("2025-02-20", [_losing_lot("S", "VTI", "2024-03-05", 10), _losing_lot("T", "VTI", "2025-02-06", 10, "T")],
                                     [_in_window_buy("VTI", 10, "T", "2025-02-06")])
    assert report.planned_sale_lot_ids == ["S", "T"]
    assert (report.st_loss_harvested, report.lt_loss_harvested) == (0, 400)


def test_a_matched_purchase_ends_the_dates_the_figures_hold_for():
    # The 11-20 purchase stops replacing a sale after 12-20.
    holdings = _planned(_holdings_with([_losing_lot("A", "VTI", "2024-01-01", 10)],
                                       [_in_window_buy("VTI", 2, "Ext", "2026-11-20")]))
    holdings["transaction_coverage"]["through"] = "2027-01-30"
    report = _build(holdings=holdings)
    assert report.total_loss_harvested == 160 and report.sale_valid_through == "2026-12-20"


def test_a_basis_transfer_holds_the_figures_to_the_modeled_sale_date():
    holdings = _planned(_holdings_with(
        [_losing_lot("S", "VTI", "2024-01-01", 10), _losing_lot("T", "VTI", "2026-12-05", 10, "T")],
        [_in_window_buy("VTI", 10, "T", "2026-12-05")]))
    holdings["transaction_coverage"]["through"] = "2027-01-30"
    report = _build(holdings=holdings)
    assert report.planned_sale_lot_ids == ["S", "T"] and report.sale_valid_through == "2026-12-15"


def test_an_earlier_purchase_can_redirect_basis_into_the_later_sale():
    # Without the early buy, A's $5 goes into D and B's $500 stays in the
    # external replacement. With it, A's $5 goes to the early purchase,
    # B's $500 goes into D, and the later buy replaces $50 of C instead.
    lots = [
        dict(_losing_lot("A", "VTI", "2021-01-01", 5, "A"), cost_basis=505),
        dict(_losing_lot("B", "VTI", "2022-01-01", 5, "B"), cost_basis=1000),
        dict(_losing_lot("C", "VTI", "2023-01-01", 10, "C"), cost_basis=1100),
        dict(_losing_lot("D", "VTI", "2026-12-01", 5, "D"), cost_basis=550),
    ]
    buys = [_in_window_buy("VTI", 5, "D", "2026-12-01"),
            _in_window_buy("VTI", 5, "External", "2026-12-02")]
    early = _in_window_buy("VTI", 5, "External", "2026-11-25")
    reports = [
        _build(holdings={**_holdings_with(lots, transactions), "planned_sales": list("ABCD")})
        for transactions in (buys, [*buys, early])
    ]
    assert [report.total_loss_harvested for report in reports] == [155, 600]


def test_small_plans_reconcile_and_ignore_file_order():
    rng = random.Random(12704)
    dates = ("2024-01-15", "2025-01-15", "2026-11-24", "2026-12-01")
    buy_kinds = (("Taxable", "taxable"), ("IRA", "ira"), ("Unreviewed", None))
    for _ in range(250):
        lots, purchases = [], []
        for index in range(rng.randint(1, 4)):
            date, quantity = rng.choice(dates), rng.randint(1, 20) / 4
            lot = _losing_lot(str(index), "VTI", date, quantity, str(index))
            lot["cost_basis"] = lot["current_value"] + rng.randint(1, 500) / 100
            lots.append(lot)
            if date.startswith("2026"):
                purchases.append(_in_window_buy("VTI", quantity, str(index), date))
        for _ in range(rng.randrange(4)):
            account, account_type = rng.choice(buy_kinds)
            purchases.append(dict(
                _in_window_buy("VTI", rng.randint(1, 20) / 4, account, rng.choice(dates[2:])),
                account_type=account_type, owner_is_taxpayer=True))
        holdings = _holdings_with(lots, purchases)
        if rng.choice((True, False)):
            holdings["planned_sales"] = [lot["id"] for lot in lots if rng.choice((True, False))]
        report = _build(holdings=holdings)
        reorder = _build(holdings={
            **holdings, "lots": lots[::-1], "recent_transactions": purchases[::-1],
        })
        assert report.planned_sale_lot_ids == reorder.planned_sale_lot_ids
        assert report.effects == reorder.effects
        effects = report.effects["replacement_basis"]
        assert round(sum(effects.values()) + report.total_loss_harvested, 2) == round(
            sum(lot.unrealized_loss for lot in report.lots if lot.id in report.planned_sale_lot_ids), 2)
        assert round(sum(lot.unrealized_loss for lot in report.lots), 2) == round(
            report.total_loss_harvested + report.wash_sale_blocked_loss + report.unplanned_loss
            + report.unverified_loss, 2)


def test_an_added_purchase_can_only_reduce_losses_without_basis_transfers():
    rng = random.Random(1091)
    for _ in range(250):
        lots = [_losing_lot(str(i), "VTI", f"202{i}-01-01", rng.randint(1, 10))
                for i in range(rng.randint(1, 4))]
        sales = [lot["id"] for lot in lots]
        buys = [_in_window_buy("VTI", rng.randint(1, 20), "External")]
        extra = _in_window_buy("VTI", rng.randint(1, 20), "External", "2026-12-02")
        before, after = (
            _build(holdings={**_holdings_with(lots, history), "planned_sales": sales})
            for history in (buys, [*buys, extra])
        )
        assert after.total_loss_harvested <= before.total_loss_harvested


def test_reviewed_identical_lots_only_replace_the_number_of_shares_bought():
    lots = [_losing_lot("A1", "VTI", "2026-12-01", 100, "A"),
            dict(_losing_lot("B1", "VTSAX", "2026-12-03", 10, "B"), cost_basis=1100)]
    buys = [_in_window_buy("VTI", 100, "A", "2026-12-01"),
            _in_window_buy("VTSAX", 10, "B", "2026-12-03")]
    report, by_id = _scan(lots, buys, [("VTI", "VTSAX", "identical")])
    assert by_id["A1"].allowed_loss == 1800
    assert by_id["B1"].wash_sale_status == "fully_blocked"
    assert report.planned_sale_lot_ids == ["A1"]
    assert report.effects["replacement_basis"] == {"deferred": 200, "permanent": 0, "unresolved": 0}


# Review round 1: what the entry left out.

@pytest.mark.parametrize("statement", [{}, {"planned_purchases_through": None}])
def test_without_planned_purchases_the_figures_hold_only_for_the_sale_date(statement):
    # The interview asked only for purchases in the 30 days after the as_of
    # sale, so an absent statement is not "nothing planned".
    r = _build(holdings={**_load("holdings.json"), **statement})
    assert r.planned_purchases_through is None
    assert r.sale_valid_through == "2026-12-15"
    md = lh.render_markdown(r)
    assert "- Planned purchases listed through: not stated" in md
    assert "These figures hold for a sale on **2026-12-15** only" in md
    # What clearing 12-31 missed: sold then, L1 meets a VTSAX buy on 01-20.
    later = _with_buy({**_load("holdings.json"), "as_of": "2026-12-31"}, "VTSAX", "2027-01-20")
    assert _build(holdings=later).total_savings == 1559.75


@pytest.mark.parametrize("through,valid", [
    ("2026-12-15", "2026-12-15"),   # the sale date itself: nothing later is cleared
    ("2027-01-14", "2026-12-15"),   # window_closes: still only the as_of sale
    ("2027-01-20", "2026-12-21"),   # a 12-21 sale's 30 days end on 01-20
    ("2027-01-30", "2026-12-31"),
    ("2027-02-28", "2026-12-31"),   # December 31 still ends the tax year
])
def test_planned_purchases_clear_sales_up_to_30_days_before_they_end(through, valid):
    r = _build(holdings=_planned(_load("holdings.json"), through))
    assert r.planned_purchases_through == through
    assert r.sale_valid_through == valid


@pytest.mark.parametrize("value,match", [
    ("2026-12-14", "planned_purchases_through 2026-12-14 is before as_of 2026-12-15"),
    ("01/30/2027", "planned_purchases_through date '01/30/2027' is not a valid"),
    (True, "planned_purchases_through date must be YYYY-MM-DD"),
])
def test_a_malformed_planned_purchases_date_is_refused(value, match):
    with pytest.raises(lh.LossHarvestError, match=match):
        _build(holdings=_planned(_load("holdings.json"), value))


def test_an_expired_planned_purchases_date_names_today_as_the_sale_date():
    # With no as_of in the file the sale date is today, and the refusal says so.
    holdings = _planned(_load("holdings.json"), "2026-12-14")
    holdings.pop("as_of")
    with pytest.raises(lh.LossHarvestError, match=r"before as_of 2026-12-15 \(today; holdings.json gives none\)"):
        _build(holdings=holdings, today=datetime.date(2026, 12, 15))


def _stale_sale(through):
    # One VTI lot sold on 11-01, scanned on 12-15; history from 10-02.
    h = _holdings_with([_losing_lot("A", "VTI", "2024-01-10", 100)])
    h.update(as_of="2026-11-01", planned_purchases_through="2027-01-30")
    h["transaction_coverage"].update({"from": "2026-10-02", "through": through})
    return h


@pytest.mark.parametrize("through,valid", [
    ("2026-12-01", "2026-11-01"),   # exactly what an 11-01 sale needs
    ("2026-12-05", "2026-11-05"),
    ("2026-12-15", "2026-12-31"),   # through today: any later sale is confirmed
])
def test_the_dates_stop_where_the_history_stops_confirming_a_sale(through, valid):
    r = _build(holdings=_stale_sale(through))
    assert r.eligible_lot_ids == ["A"]
    assert r.sale_valid_through == valid

    def history_gap(as_of):
        return _build(holdings={**_stale_sale(through), "as_of": as_of}).lots[0].history_gap

    # The history gate itself accepts the date and refuses the day after.
    assert history_gap(valid) is None
    if valid != "2026-12-31":
        next_day = datetime.date.fromisoformat(valid) + datetime.timedelta(days=1)
        assert history_gap(next_day.isoformat()) is not None


def test_history_that_does_not_confirm_the_sale_clears_no_later_one():
    r = _build(holdings=_planned(_without_coverage()))
    assert r.eligible_lot_ids == []
    assert r.sale_valid_through == "2026-12-15"


def test_lots_bought_in_one_purchase_each_receive_only_their_share_of_basis():
    a = _losing_lot("A", "VTI", "2026-12-01", 50)
    b = dict(_losing_lot("B", "VTI", "2026-12-01", 50), cost_basis=5500, current_value=5000)
    buy = [_in_window_buy("VTI", 100, account="Brokerage")]
    report, by_id = _scan([a, b], buy)
    assert report.planned_sale_lot_ids == []
    assert all(lot.wash_sale_blocked for lot in by_id.values())
    _, kept = _scan([a, dict(b, cost_basis=4500)], buy)     # B kept, at a gain
    assert kept["A"].wash_sale_status == "fully_blocked"
    old = _losing_lot("OLD", "VTI", "2025-01-10", 100)
    report, by_id = _scan([old, a, b], buy)
    assert report.planned_sale_lot_ids == ["OLD", "A", "B"]
    assert by_id["A"].basis_received == by_id["B"].basis_received == 1000
    assert report.lt_loss_harvested == 3500


def test_a_lot_cleared_because_an_earlier_lot_took_the_purchase_is_sold_with_it():
    # The spouse's 100 shares replace OLD1's sale first; kept, OLD1 leaves
    # them to replace OLD2's.
    spouse = [_in_window_buy("VTI", 100, account="Spouse")]
    old1 = _losing_lot("OLD1", "VTI", "2024-01-10", 200)
    old2 = _losing_lot("OLD2", "VTI", "2024-06-10", 100)
    report, by_id = _scan([old1, old2], spouse)
    assert (by_id["OLD1"].wash_sale_status, by_id["OLD2"].wash_sale_status) == ("partial", "clear")
    assert by_id["OLD2"].sell_with == ["OLD1"]
    assert by_id["OLD1"].sell_with == []
    assert report.total_savings == 1124.0       # main's figures
    _, kept = _scan([dict(old1, current_value=26000), old2], spouse)   # OLD1 at a gain
    assert kept["OLD2"].wash_sale_status == "fully_blocked"


# --------------------------------------------------------------------------
# Company shares that vest near the sale: the old ones and the new ones sold together
# --------------------------------------------------------------------------

def _after_a_vest(new_value=16000, vested=80, plan=("OLD", "NEW"), txns=None, **new):
    """60 shares with a loss of 3,000, and `vested` new ones that came in the day before the sale at 200 each."""
    account = {"ticker": "ACMW", "account": "A", "tax_advantaged": False}
    lots = [{"id": "OLD", "acquired": "2026-09-21", "quantity": 60, "cost_basis": 15000, "current_value": 12000, **account},
            {"id": "NEW", "acquired": "2026-12-14", "quantity": vested, "cost_basis": 200 * vested, "current_value": new_value, **account, **new}]
    vest = {"ticker": "ACMW", "account": "A", "date": "2026-12-14", "kind": "buy", "quantity": vested, "account_type": "taxable",
            "cost_basis": 200 * vested}
    held = _holdings_with(lots, [vest, *(txns or [])])
    return held if plan is None else {**held, "planned_sales": list(plan)}


def test_new_shares_at_their_cost_can_be_sold_with_the_old_ones():
    """The loss moves into the cost of the new shares, 80 x 200 + 3,000, and their sale at 16,000 brings it."""
    report = _build(holdings=_after_a_vest())
    assert (report.st_loss_harvested, report.lt_loss_harvested) == (3000, 0)
    assert report.wash_sale_blocked_loss == 0
    assert report.planned_sale_lot_ids == ["OLD", "NEW"]
    assert report.no_buy_tickers == ["ACMW"]
    alone = _build(holdings=_after_a_vest(plan=["OLD"]))
    assert (alone.total_loss_harvested, alone.wash_sale_blocked_loss) == (0, 3000)
    page = lh.render_markdown(report)
    assert "Positions at a gain" not in page and "| NEW |" in page


def test_only_a_named_lot_at_its_cost_is_sold():
    report = _build(holdings=_after_a_vest(plan=None))
    assert report.planned_sale_lot_ids == [] and report.wash_sale_blocked_loss == 3000


def test_fewer_new_shares_take_their_part_of_the_loss_and_give_it_back():
    report = _build(holdings=_after_a_vest(new_value=4000, vested=20))
    assert report.st_loss_harvested == 3000
    assert {lot.id: lot.allowed_loss for lot in report.lots} == {"OLD": 2000, "NEW": 1000}


def test_a_purchase_after_the_sale_holds_the_plan():
    """20 more shares within 30 days take a part of the loss, and no rule says which part."""
    later = {"ticker": "ACMW", "account": "A", "date": "2027-01-04", "kind": "buy", "quantity": 20, "account_type": "taxable", "cost_basis": 4000}
    report = _build(holdings=_after_a_vest(txns=[later]))
    assert (report.total_loss_harvested, report.wash_sale_blocked_loss, report.planned_sale_lot_ids) == (0, 3000, [])
    page = lh.render_markdown(report)
    assert lh.SLICE_GAP in page and "the plan is held back" in page, "the reason stands at the new shares"
    assert "Positions at a gain" not in page and "sell all of them, old and new" not in page, "both are named already"


@pytest.mark.parametrize("holdings", [_after_a_vest(new_value=16000.01), _after_a_vest(new_value=16800), _after_a_vest(tax_advantaged=True)],
                         ids=["a cent above", "a gain", "in an IRA"])
def test_a_lot_with_a_gain_or_in_an_ira_is_not_priced(holdings):
    with pytest.raises(lh.LossHarvestError, match="at a gain|taxable"):
        _build(holdings=holdings)


def test_a_separate_return_does_not_sell_the_shares_of_the_spouse():
    holdings = _after_a_vest(owner="spouse")
    holdings["lots"][0]["owner"] = "taxpayer"
    holdings["recent_transactions"][0]["owner_is_taxpayer"] = False
    result = _load("result.json")
    result["meta"]["filing_status"] = "MFS"
    profile = {**_load("taxpayer_profile.json"), "filing_status": "MFS"}
    with pytest.raises(lh.LossHarvestError, match="taxable lots on this return"):
        lh.build_harvest(result, profile, _load("tax_law_2026.json"), holdings, 2026, name="mfs", today=TODAY)


def test_the_page_says_when_the_new_shares_can_free_the_loss():
    holdings = _after_a_vest(plan=None)
    assert "sell all of them, old and new, this year" in lh.render_markdown(_build(holdings=holdings))
    for account in ({"account_type": "ira", "owner_is_taxpayer": True}, {"account_type": "other_tax_advantaged"}):
        vest = {**holdings["recent_transactions"][0], "account": "Other", **account}
        page = lh.render_markdown(_build(holdings={**_holdings_with(holdings["lots"][:1], [vest])}))
        assert "Fully wash-sale blocked" in page and "old and new" not in page, "a sale there frees nothing"


@pytest.mark.parametrize("vest, old, separate", [
    ({"date": "2027-01-05"}, {}, False), ({"date": "2026-12-01"}, {"acquired": "2026-12-05"}, False),
    ({"owner_is_taxpayer": False}, {"owner": "taxpayer"}, True)], ids=["next year", "before the old ones", "the spouse on a separate return"])
def test_no_hint_where_the_loss_cannot_come_back(vest, old, separate):
    holdings = _after_a_vest(plan=None)
    lot = {**holdings["lots"][0], **old}
    bought = {**holdings["recent_transactions"][0], "account": "Other", **vest}
    own = {**lot, "account": "A", "id": "OWN"}
    txns = [bought] if lot["acquired"] < "2026-11-15" else [bought, {**bought, "account": "A", "date": lot["acquired"], "quantity": 60}]
    result, profile = _load("result.json"), _load("taxpayer_profile.json")
    if separate:
        result["meta"]["filing_status"] = profile["filing_status"] = "MFS"
    page = lh.render_markdown(lh.build_harvest(result, profile, _load("tax_law_2026.json"), _holdings_with([own], txns), 2026, name="n", today=TODAY))
    assert "Fully wash-sale blocked" in page and "old and new" not in page


@pytest.mark.parametrize("status", ["Single", "MFJ", "HOH"])
def test_the_hint_does_not_need_an_owner(status):
    result, profile = _load("result.json"), _load("taxpayer_profile.json")
    result["meta"]["filing_status"] = profile["filing_status"] = status
    law = _load("tax_law_2026.json")
    law["federal"]["filing_statuses"].setdefault(status.lower(), law["federal"]["filing_statuses"]["single"])
    report = lh.build_harvest(result, profile, law, _after_a_vest(plan=None), 2026, name="n", today=TODAY)
    assert "Lots OLD, if you can sell the replacement shares too" in lh.render_markdown(report)


def test_the_shares_without_a_loss_leave_the_new_ones_to_a_later_sale():
    """N0 and N2 came in on one day. Which of them has the loss of OLD is not settled, so no part of it is shown as sure."""
    rows = [("OLD", "2026-09-21", 40, 11000), ("N0", "2026-12-06", 40, 8000), ("N1", "2026-12-09", 40, 8000), ("N2", "2026-12-06", 20, 4600)]
    lots = [{"id": name, "ticker": "ACMW", "account": name, "acquired": day, "quantity": quantity, "cost_basis": cost,
             "current_value": 200 * quantity, "tax_advantaged": False} for name, day, quantity, cost in rows]
    bought = [{"ticker": "ACMW", "account": name, "date": day, "kind": "buy", "quantity": quantity, "account_type": "taxable", "cost_basis": 200 * quantity}
              for name, day, quantity, _ in rows[1:]]
    report = _build(holdings={**_holdings_with(lots, bought), "planned_sales": [row[0] for row in rows]})
    assert report.total_loss_harvested == 0


def test_a_lot_with_no_loss_needs_no_review():
    """An open question about another security does not concern a lot that has nothing to disallow."""
    holdings = _after_a_vest(plan=["OLD"])
    del holdings["lots"][1]
    fund = {"ticker": "BND", "account": "A", "date": "2026-12-01", "kind": "buy", "quantity": 5, "account_type": "taxable", "cost_basis": 500}
    flat = {"id": "FLAT", "ticker": "XYZ", "account": "A", "tax_advantaged": False, "acquired": "2025-02-03", "quantity": 10, "cost_basis": 900,
            "current_value": 900}
    holdings.update(lots=[*holdings["lots"], flat], recent_transactions=[fund], wash_sale_classifications=[_review_pair("ACMW", "BND", "not_identical")])
    for plan in (["OLD"], ["OLD", "FLAT"]):
        assert _build(holdings={**holdings, "planned_sales": plan}).total_loss_harvested == 3000


@pytest.mark.parametrize("acquired", ["2026-08-03", "2026-09-21", "2026-10-05"], ids=["older", "same day", "newer"])
def test_a_lot_with_no_loss_takes_no_new_shares(acquired):
    """The 60 shares that are bought and kept block the loss, whatever else is sold beside it."""
    lots = [{"id": "FLAT", "acquired": acquired, "quantity": 60, "cost_basis": 12000, "current_value": 12000},
            {"id": "LOSS", "acquired": "2026-09-21", "quantity": 60, "cost_basis": 15000, "current_value": 12000}]
    lots = [{"ticker": "ACMW", "account": name, "tax_advantaged": False, **lot} for name, lot in zip("AB", lots)]
    bought = {"ticker": "ACMW", "account": "A", "date": "2026-12-14", "kind": "buy", "quantity": 60, "account_type": "taxable", "cost_basis": 12000}
    for plan in (["LOSS"], ["FLAT", "LOSS"]):
        report = _build(holdings={**_holdings_with(lots, [bought]), "planned_sales": plan})
        assert (report.total_loss_harvested, report.wash_sale_blocked_loss, report.total_savings) == (0, 3000, 0)


def _free_days(lots, txns, pairs=(), as_of="2026-12-15", today=None, **more):
    """The days of the first lot, and the page."""
    holdings = _holdings_with(lots=lots, txns=txns) | {"wash_sale_classifications": [_review_pair(*pair) for pair in pairs], "as_of": as_of} | more
    holdings["transaction_coverage"] = {**holdings["transaction_coverage"], "from": "2026-10-01"}
    report = _build(holdings=holdings, today=today or datetime.date.fromisoformat(as_of))
    assert report.free_from == lh._report_to_dict(report)["free_from"]
    days = report.free_from.get(lots[0]["id"])
    return (days["first"], days["last"]) if days else None, lh.render_markdown(report)


@pytest.mark.parametrize("as_of, purchases, pairs, first, last", [
    ("2026-12-15", [("VTI", "2026-11-20")], (), "2026-12-21", None),
    ("2026-12-15", [("VTI", "2026-11-27")], (), "2026-12-28", None),
    ("2026-12-15", [("VTI", "2026-12-01")], (), "2027-01-04", None),  # the 31st day is New Year's Day, a Friday
    ("2026-12-15", [("VTI", "2026-12-10")], (), "2027-01-11", None),  # and here a Sunday
    # A planned purchase replaces a sale up to 30 days before it, so the free days end.
    ("2026-11-25", [("VTI", "2026-11-20"), ("VTI", "2027-01-25")], (), "2026-12-21", "2026-12-24"),  # the market is closed on Christmas
    ("2026-11-25", [("VTI", "2026-11-20"), ("VTI", "2027-01-20")], (), "2027-02-22", None),
    ("2026-12-15", [("VTI", "2026-11-20"), ("ITOT", "2026-12-05")], [("VTI", "ITOT", "identical")], "2027-01-05", None),
    ("2026-12-15", [("VTI", "2026-11-20"), ("AGG", "2026-12-05")], [("VTI", "AGG", "not_identical")], "2026-12-21", None),
])
def test_a_blocked_lot_names_the_days_when_its_sale_is_free(as_of, purchases, pairs, first, last):
    """The page said "31 days or more after the last purchase", and left the date to the reader in the last week of the year."""
    days, page = _free_days([_losing_lot("A", "VTI", "2024-01-01", 10)], [_in_window_buy(ticker, 10, date=date) for ticker, date in purchases], pairs, as_of)
    assert days == (first, last) and "This counts" not in page
    assert f"**A: the first day to sell is {first}{f', and the last is {last}' if last else ''}** by the" in page
    assert "do not take the day beside it: write the next open day in `as_of` and run this again" in page
    assert ("The loss then counts for 2027, not for 2026." in page) is ("The loss then counts" in page) is (first > "2026-12-31")


def test_the_free_days_come_from_the_matcher_itself():
    """A second, simpler matcher disagreed with it on each of these."""
    lot, ira = _losing_lot("B", "VTI", "2026-12-08", 10), _in_window_buy("VTI", 10, date="2026-11-20")
    own = _in_window_buy("VTI", 10, "Brokerage", "2026-12-08")
    assert _free_days([lot], [ira, own])[0] == ("2026-12-21", None), "its own purchase does not replace it"
    assert _free_days([lot], [ira, own | {"quantity": "10"}])[0] == ("2026-12-21", None), "a quantity can be text"
    assert _free_days([lot], [own, own])[0] == ("2027-01-08", None), "two orders of one day are 20 shares"
    assert _free_days([lot], [ira, own, _in_window_buy("VTI", 0, date="2026-12-14")])[0] == ("2026-12-21", None), "nothing was bought"


def test_no_day_is_named_without_the_history():
    lot, buy = _losing_lot("A", "VTI", "2024-01-01", 10), _in_window_buy("VTI", 10, date="2026-11-27")
    coverage = _holdings_with(lots=[lot], txns=[buy])["transaction_coverage"]
    days, page = _free_days([lot], [buy], as_of="2026-12-27", transaction_coverage=coverage | {"through": "2026-12-10"})
    assert days is None and "the first day to sell is" not in page and "31 days or more after the last purchase" in page


def test_an_unreviewed_later_purchase_is_named_beside_the_day():
    lot = _losing_lot("A", "VTI", "2024-01-01", 10)
    days, page = _free_days([lot], [_in_window_buy("VTI", 10, date="2026-11-20"), _in_window_buy("CORP", 10, date="2027-01-15")], as_of="2026-12-01")
    assert days == ("2027-02-16", None), page  # the 15th is a holiday
    assert "This counts CORP as a replacement. If it is not substantially identical to VTI" in page


def test_no_order_of_a_days_purchases_changes_the_free_day():
    """The page names the day from one order of the purchases. All 720 orders of six purchases took 91 seconds for 40 lots."""
    rng, as_of, seen = random.Random(1091), datetime.date(2026, 12, 15), set()
    for _ in range(150):
        accounts = ["Brokerage", "Joint", "Traditional IRA"]
        lots = [_losing_lot(f"L{number}", rng.choice(["VTI", "ITOT"]), rng.choice(["2024-01-01", "2026-12-08"]), rng.choice([5, 10]), rng.choice(accounts[:2]))
                for number in range(2)]
        day = rng.choice(["2026-12-08", "2026-11-16"])
        txns = [_in_window_buy(rng.choice(["VTI", "ITOT", "AGG"]), rng.choice([5, 10, None]), rng.choice(accounts), day) for _ in range(3)]
        pairs = [("VTI", "ITOT", "identical"), ("VTI", "AGG", "not_identical"), ("ITOT", "AGG", rng.choice(["identical", "not_identical"]))]
        holdings = _holdings_with(lots, txns) | {"wash_sale_classifications": [_review_pair(*pair) for pair in pairs]}
        holdings["transaction_coverage"]["from"] = "2026-10-01"
        (parsed, _, _), decisions = lh.parse_holdings(holdings, today=as_of), lh._wash_sale_classifications(holdings)
        for lot in parsed:
            days = [lh._free_sale_days(lot, parsed, list(order), as_of, holdings, spouse_excluded=False) for order in itertools.permutations(txns)]
            assert all(found == days[0] for found in days), (lots, txns)
            planner = next((sale for sale in (as_of + datetime.timedelta(days=number) for number in range(45)) if lh._market_open(sale) and _planner_frees(
                lot, parsed, txns, sale, decisions, holdings)), None)
            assert (days[0] and days[0]["first"]) == (planner and planner.isoformat()), (lots, txns)
            seen.add(days[0] and days[0]["first"])
    assert len(seen) > 2


def _planner_frees(lot, lots, txns, sale, decisions, holdings):
    """The planner's own answer for a sale of this lot alone, over every order of the purchases."""
    plan = lh._apply_wash_sale_prorate(lots, txns, sale, decisions, holdings | {"planned_sales": [lot.id]},
                                        lh._coverage_gap(lh.parse_transaction_coverage(holdings), lots, txns, True, sale, datetime.date(2026, 12, 15)))
    return lot.id in plan.sales and not next(other for other in plan.lots if other.id == lot.id).wash_sale_adjustments


def test_the_days_start_today():
    """A file from November named days that had passed, and a plan for December 31 hid that today was free."""
    lot, bought = _losing_lot("A", "VTI", "2024-01-01", 10), [_in_window_buy("VTI", 10, date=date) for date in ("2026-11-20", "2027-01-25")]
    coverage = _holdings_with([lot], bought)["transaction_coverage"] | {"from": "2026-10-01", "through": "2026-12-28"}
    days, _ = _free_days([lot], bought, as_of="2026-11-25", today=datetime.date(2026, 12, 28), transaction_coverage=coverage)
    assert days == ("2027-02-25", None)
    days, _ = _free_days([lot], [_in_window_buy("VTI", 10, date="2026-12-28")], as_of="2026-12-31", today=datetime.date(2026, 11, 25))
    assert days == ("2026-11-25", "2026-11-27")


@pytest.mark.parametrize("through, planned, warning", [
    (None, [], "**A sale is free only if nobody buys VTI"), ("2027-01-19", [], "**A sale is free only if nobody buys VTI"),
    ("2027-01-20", [], "**A sale after 2026-12-21 is free only if nobody buys VTI"),
    ("2027-01-22", ["2027-01-25"], "**A sale after 2026-12-23 is free only"), ("2027-01-23", ["2027-01-25"], None)])
def test_a_day_that_a_new_purchase_can_spoil_says_so(through, planned, warning):
    more = {"planned_purchases_through": through} if through else {}
    days, page = _free_days([_losing_lot("A", "VTI", "2024-01-01", 10)], [_in_window_buy("VTI", 10, date=date) for date in ("2026-11-20", *planned)], **more)
    assert days == ("2026-12-21", "2026-12-24" if planned else None)
    assert (warning in page) if warning else ("is free only if" not in page)


def test_the_page_names_the_year_of_a_sale_outside_the_tax_year():
    lot, bought = _losing_lot("A", "VTI", "2024-01-01", 10), [_in_window_buy("VTI", 10, "Roth", "2026-12-28") | {"account_type": "ira", "owner_is_taxpayer": True}]
    days, page = _free_days([lot], bought, as_of="2026-12-31", today=datetime.date(2026, 11, 25))
    assert days == ("2026-11-25", "2026-11-27") and "Do not sell A on 2026-12-31" in page and "then counts for" not in page and "after December 31 counts" not in page
    line = lh._free_sale_line(lh.parse_holdings(_holdings_with([lot]), today=datetime.date(2026, 12, 15))[0][0], dataclasses.replace(
        _build(holdings=_holdings_with([lot])), tax_year=2027, free_from={"A": {"first": "2026-12-28", "last": "2026-12-28", "unreviewed": [], "confirmed": None}}))
    assert "The loss then counts for 2026, not for 2027." in line


@pytest.mark.parametrize("planned, said", [([], True), (["2027-02-10"], True), (["2027-01-25"], False)])
def test_the_page_says_when_later_free_days_belong_to_the_next_year(planned, said):
    """Free from December 21: without an end, through January 8, and through December 24."""
    days, page = _free_days([_losing_lot("A", "VTI", "2024-01-01", 10)], [_in_window_buy("VTI", 10, date=date) for date in ("2026-11-20", *planned)])
    assert days[0] == "2026-12-21"
    assert ("A sale after December 31 counts for the next year." in page) is said


def test_the_free_days_need_history_only_for_themselves():
    """History from November 15 confirms December 21, not today."""
    lot, buy = _losing_lot("A", "VTI", "2024-01-01", 10), _in_window_buy("VTI", 10, date="2026-11-20")
    coverage = _holdings_with([lot], [buy])["transaction_coverage"] | {"through": "2026-12-01"}
    assert _free_days([lot], [buy], today=datetime.date(2026, 12, 1), transaction_coverage=coverage)[0] == ("2026-12-21", None)


@pytest.mark.parametrize("day, is_open", [
    ("2027-12-31", True), ("2026-12-24", True), ("2026-12-25", False), ("2027-01-01", False), ("2027-01-18", False), ("2026-11-11", True), ("2026-10-12", True),
    ("2026-11-26", False), ("2027-04-16", True), ("2026-07-03", False), ("2026-12-26", False), ("2027-06-18", False),
    # Good Friday, by the calendar of the exchange: https://www.nyse.com/markets/hours-calendars
    ("2026-04-03", False), ("2027-03-26", False), ("2028-04-14", False), ("2027-03-25", True), ("2027-03-29", True), ("2028-04-17", True)])
def test_the_days_of_an_open_market(day, is_open):
    assert lh._market_open(datetime.date.fromisoformat(day)) is is_open


@pytest.mark.parametrize("april, first", [("2027-04-26", "2027-05-27"), ("2027-04-29", "2027-03-29")])
def test_a_closed_day_between_two_purchases_is_no_day_to_sell(april, first):
    """March 26, 2027 is free of both purchases, and it is Good Friday. The open days beside it are free only by the later second one."""
    lot = _losing_lot("A", "VTI", "2024-01-02", 10)
    days, page = _free_days([lot], [_in_window_buy("VTI", 10, date=date) for date in ("2026-12-28", "2027-02-23", april)])
    assert days[0] == first and "2027-03-26" not in page


@pytest.mark.parametrize("later", [{"date": "9999-12-31"}, {"date": "2206-01-20"}, {"date": "2027-02-01", "ticker": None}, {"date": "2027-02-01", "quantity": "many"}])
def test_a_later_row_that_is_wrong_stops_no_report(later):
    lot = _losing_lot("A", "VTI", "2024-01-01", 10)
    days, page = _free_days([lot], [_in_window_buy("VTI", 10, date="2026-11-20"), _in_window_buy("VTI", 10) | later])
    assert "Fully wash-sale blocked lots" in page and days in (None, ("2026-12-21", None), ("2026-12-21", "2026-12-31"))


def test_a_lot_with_the_loss_of_another_names_no_day():
    """It stands at its cost, so alone it has nothing to block."""
    lots = [_losing_lot("A", "VTI", "2024-01-01", 10), _losing_lot("B", "VTI", "2026-12-08", 10) | {"cost_basis": 1000}]
    bought = [_in_window_buy("VTI", 10, "Brokerage", "2026-12-08"), _in_window_buy("VTI", 10, "Traditional IRA", "2026-12-10"), _in_window_buy("CORP", 5, date="2026-12-09")]
    holdings = _holdings_with(lots, bought) | {"planned_sales": ["A", "B"], "wash_sale_classifications": []}
    holdings["transaction_coverage"]["from"] = "2026-10-01"
    report = _build(holdings=holdings)
    assert {lot.id: lot.wash_sale_status for lot in report.lots}["B"] == "fully_blocked" and "B" not in report.free_from


def test_a_lot_has_no_free_day_before_it_is_bought():
    lot, own = _losing_lot("A", "VTI", "2026-12-08", 10), _in_window_buy("VTI", 10, "Brokerage", "2026-12-08")
    days, _ = _free_days([lot], [own, _in_window_buy("VTI", 10, date="2026-12-10")], as_of="2026-12-15", today=datetime.date(2026, 11, 2))
    assert days == ("2027-01-11", None)


def test_the_guide_takes_the_free_day_from_the_report():
    """It told the agent to add 31 days by hand, which knows no planned purchase and no market holiday."""
    guide = (Path(__file__).resolve().parents[1] / ".agents/skills/tax-harvest/SKILL.md").read_text(encoding="utf-8")
    assert "the first day to sell" in guide and "31 days after the last purchase" not in guide


def test_a_loss_that_an_ira_takes_for_good_is_not_called_deferred():
    """The page said in bold "DEFERRED, not lost" right below "gone for good"."""
    lots = [_losing_lot("A", "VTI", "2024-01-01", 10), _losing_lot("B", "ABC", "2024-01-01", 10)]
    ira = _in_window_buy("VTI", 10, "Roth", "2026-12-01") | {"account_type": "ira", "owner_is_taxpayer": True}
    page = _free_days(lots[:1], [ira])[1]
    assert "gone for good" in page and "DEFERRED, not lost" not in page
    page = _free_days(lots, [ira, _in_window_buy("ABC", 10, date="2026-12-01")])[1]
    assert "Do not sell A on" in page and "DEFERRED, not lost" in page
    half = [ira | {"quantity": 5}, _in_window_buy("VTI", 5, date="2026-12-02")]
    assert "DEFERRED, not lost" in _free_days(lots[:1], half)[1]


OPEN = "Do not sell {} on 2026-12-15 before you know which purchase takes the loss"
OWN_IRA = {"account_type": "ira", "owner_is_taxpayer": True}


def _bought(shares, date, account="Broker", **kind):
    return _in_window_buy("VTI", shares, account, date) | (kind or {"account_type": "taxable", "cost_basis": 900})


@pytest.mark.parametrize("ira, broker", [("Aira", "Broker"), ("Zira", "Broker")])
@pytest.mark.parametrize("kind", [OWN_IRA, {"account_type": "roth_ira", "owner_is_taxpayer": True}, {"account_type": "ira", "owner_is_taxpayer": False},
                                  {"account_type": "ira"}, {"account_type": "other_tax_advantaged"}, {"account_type": None}])
def test_a_purchase_that_can_be_an_iras_is_warned_about_in_every_order(ira, broker, kind):
    """The names of the accounts and the order of the rows decided if the page said "do not sell"."""
    lot, taxable, other = _losing_lot("A", "VTI", "2024-01-01", 10), _bought(10, "2026-12-01", broker), _bought(10, "2026-12-01", ira, **kind)
    assert "sell all of them, old and new" in _free_days([lot], [taxable])[1] and "Do not sell" not in _free_days([lot], [taxable])[1]
    for buys in ([other, taxable], [taxable, other]):
        page = _free_days([lot], buys)[1]
        assert OPEN.format("A") in page and "DEFERRED, not lost" in page and "sell all of them, old and new" not in page


def test_an_ira_purchase_that_another_sale_leaves_to_a_lot_is_warned_about():
    """Alone, each lot meets a taxable purchase. Sold after the others, it meets the one of the IRA."""
    older = _losing_lot("P", "VTI", "2023-01-01", 10)
    for ira in ("Roth", "ZRoth"):
        lots = [older, _losing_lot("A", "VTI", "2024-01-01", 10)]
        buys = [_bought(10, "2026-12-01"), _bought(10, "2026-12-02", "Schwab"), _bought(10, "2026-12-02", ira, **OWN_IRA)]
        assert OPEN.format("P, A") in lh.render_markdown(_build(holdings=_holdings_with(lots, buys) | {"as_of": "2026-12-15"}))


def test_who_bought_decides_if_a_loss_can_be_gone_for_good():
    def takes(*buys, lots=(), pairs=()):
        holdings = _holdings_with([_losing_lot("A", "VTI", "2024-01-01", 10), *lots], list(buys)) | {
            "as_of": "2026-12-15", "wash_sale_classifications": [_review_pair(*pair) for pair in pairs]}
        report = _build(holdings=holdings)
        assert report.ira_takes == lh._report_to_dict(report)["ira_takes"]
        return report.ira_takes["A"]
    roth, broker = _bought(10, "2026-12-01", "Roth", **OWN_IRA), _bought(10, "2026-12-01")
    assert takes(roth) == takes(roth, _bought(10, "2026-12-03", "Roth2", **OWN_IRA)) == "all" and takes(broker) == "none"
    assert takes(roth, _bought(10, "2026-12-02")) == "open"
    assert takes(roth | {"owner_is_taxpayer": False}) == "open", "Rev. Rul. 2008-5 names only the seller's own IRA"
    # An account that holds a taxable lot is taxable, and a purchase of another fund replaces nothing.
    untyped = _in_window_buy("VTI", 10, "Broker", "2026-12-01")
    assert takes(untyped) == "open" and takes(untyped, lots=[_losing_lot("B", "ABC", "2024-01-01", 10) | {"account": "Broker"}]) == "none"
    assert takes(untyped, lots=[_losing_lot("B", "ABC", "2024-01-01", 10) | {"account": "Broker", "tax_advantaged": True}]) == "open"
    assert takes(broker, _in_window_buy("ABC", 10, "Roth", "2026-12-01") | OWN_IRA, pairs=[("VTI", "ABC", "not_identical")]) == "none"
