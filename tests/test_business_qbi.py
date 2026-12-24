"""Reprice reviewed trades with invented brackets and limits."""

import pytest

from agents.lib.tax_computations.federal.business_deductions import qbi
from tests.test_business_retirement import _source


def _case(*, status="MFJ", agi=75000, loss=0, profits=(10000,), dividends=0, gain=0, sstb=False, wages=0):
    law = {"tax_year": 2025, "federal": {"qbi_threshold": {"mfj": 100000, "single": 50000},
           "qbi_deduction_rate": .2, "qbi_phase_in_range": {"mfj": 50000, "other": 25000}}}
    activities = [dict(activity_id=str(i), line_31_net=profit, person="primary")
                  for i, profit in enumerate(profits)]
    trades = {row["activity_id"]: dict(person="primary", qualified=True, half_se_tax=0,
                                      w2_wages=wages, ubia=0, is_sstb=sstb) for row in activities}
    result = {"meta": {"tax_year": 2025}, "schedule_c": {"activities": activities},
              "qbi_inputs": dict(reviewed=True, ordinary_trades_only=True, trades=trades)}
    owner = dict(line_13_deductible_half=0, other_net_profit=0, approved_form_4361=False)
    records = [_source("div", "primary", ordinary_dividends=dividends, qbi_dividends=dividends)]
    profile = {"prior_year": {"qbi_loss_carryforward": loss}}
    return qbi(result, profile, law, records, {"by_owner": {"primary": owner}} if profits else None,
               {"line_11_agi": agi}, status, gain)


def test_net_trades_and_prior_losses_before_reit_component():
    # ($10k - $6k - $1k) × 20% plus $200 on dividends.
    assert _case(profits=(10000, -6000), loss=1000, dividends=1000)["line_15_qbi_deduction"] == 800
    paper = _case(profits=(10000, -6000), loss=5000, dividends=1000)
    assert paper["line_16_qbi_loss_carryforward"] == -1000
    assert paper["line_15_qbi_deduction"] == 200


def test_reit_only_and_preferential_income_cap():
    assert _case(profits=(), dividends=1000)["line_15_qbi_deduction"] == 200
    assert _case(agi=5000, gain=4500)["line_15_qbi_deduction"] == 100


@pytest.mark.parametrize(("agi", "expected"), [(100000, 2000), (125000, 500), (150000, 0)])
def test_sstb_phase_in(agi, expected):
    # Halfway, 50% of income remains and the zero wage limit phases in by 50%.
    paper = _case(agi=agi, sstb=True)
    line = "line_15_qbi_deduction" if agi == 100000 else "line_39_qbi_deduction"
    assert paper[line] == expected


def test_unsupported_schedule_c_netting_refuses():
    with pytest.raises(ValueError, match="netting"):
        _case(agi=125000, profits=(10000, -3000))


def test_qss_uses_nonjoint_threshold_and_phase_range():
    # Synthetic nonjoint threshold 50k, range 25k. At 75k the SSTB is excluded.
    assert _case(status="QSS", sstb=True)["line_39_qbi_deduction"] == 0
