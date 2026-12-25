"""The projection's 20% business deduction over the income limit (IRC 199A(b)(2), (b)(3) and (d)(3), Form 8995-A).

The household: a joint return with 250,000 of wages and 100,000 of profit, whose owner has no wages of their own. The test law
gives a 30,000 standard deduction, and the 2026 phase-in range of a joint return is 150,000.

  SE tax        92,350 x 15.3% = 14,129.55, half 7,064.77 (off by a cent in the engine's rounding)
  before QBI    350,000 - 7,064.78 - 30,000 = 312,935.22
  the business  100,000 - 7,064.78 = 92,935.22, and 20% of it is 18,587.04
"""
import datetime

import pytest

from agents.lib import projection as P
from agents.lib.projection.exposure import projected_result
from agents.lib.projection.render import render_markdown
from agents.lib.scenario import extract_baseline_inputs, qbi_trade
from tests.test_projection import _Prior, _build_report, _proj, _profile_mfj, _tax_law_2026

NO_WAGES = {"w2_wages": 0, "ubia": 0, "is_sstb": False}
SERVICE = {**NO_WAGES, "is_sstb": True}


def _law(joint=200000, single=100000):
    law = _tax_law_2026()
    law["federal"]["qbi_threshold"] = {"single": single, "mfj": joint}
    law["federal"]["retirement_401k"] = {"elective_deferral": 24500, "catch_up_50_plus": 8000, "catch_up_60_63": 11250, "total_annual_limit": 72000}
    return law


def _priced(trade=None, joint=200000, **changes):
    income = {"wages": 250000, "medicare_wages": 250000, "self_employment_net": 100000, "business_owner_ss_wages": 0, **changes}
    return P.project_federal_tax(_proj(**income, qbi_trade=trade), _profile_mfj(), _law(joint))


def _report(trade=None, joint=200000):
    return _build_report(
        {"pay_frequency": "biweekly", "ytd": {"wages": 250000, "federal_withholding": 50000, "medicare_wages": 250000},
         "forecast_overrides": {"self_employment_net": 100000, "business_owner_ss_wages": 0, "qbi_trade": trade,
                                "last_year_capital_loss_short": 0, "last_year_capital_loss_long": 0, "social_security_benefits": 0},
         "estimated_payments_made": {}},
        _profile_mfj(), _law(joint), _Prior({"california_540": {"ca_total_tax": 5000}}), 2026, datetime.date(2026, 12, 31))


def test_a_business_with_no_wages_loses_the_share_of_the_range_that_is_used():
    """112,935.22 of the 150,000 is used, so 24.7098% of the 18,587.04 is left."""
    assert _priced(NO_WAGES).qbi_deduction == pytest.approx(4592.83, abs=0.02)


def test_a_service_business_loses_that_share_twice():
    """24.7098% of the income counts, and then 24.7098% of its deduction is left."""
    assert _priced(SERVICE).qbi_deduction == pytest.approx(1134.88, abs=0.02)


def test_wages_that_the_business_paid_keep_the_deduction():
    """Half of 50,000 is over the 18,587.04."""
    assert _priced({**NO_WAGES, "w2_wages": 50000}).qbi_deduction == pytest.approx(18587.04, abs=0.02)


def test_property_counts_beside_the_wages():
    """25% of 20,000 and 2.5% of 400,000 are 15,000: 18,587.04 less 75.2902% of the 3,587.04 over it."""
    assert _priced({**NO_WAGES, "w2_wages": 20000, "ubia": 400000}).qbi_deduction == pytest.approx(15886.35, abs=0.02)


def test_over_the_whole_range_nothing_is_left():
    assert _priced(NO_WAGES, joint=100000).qbi_deduction == 0


def test_under_the_limit_the_answer_changes_nothing():
    for trade in (None, NO_WAGES, SERVICE):
        priced = _priced(trade, joint=400000)
        assert priced.qbi_deduction == pytest.approx(18587.04, abs=0.02)


def test_over_the_limit_no_answer_is_refused():
    """The full deduction makes the payments too low, and the least one too high."""
    with pytest.raises(P.ProjectionError, match=r"\$200,000.*qbi_trade"):
        _priced()
    assert _priced(self_employment_net=0).qbi_deduction == 0


def test_a_profit_that_went_into_the_owners_plan_needs_no_answer():
    """20,000 x 92.35% x 15.3% is 2,825.91, half 1,412.95 or .96. The owner deferred the rest, so no business income is left."""
    paid = {"deferral": 18587.04, "catch_up": 0, "employer": 0, "deferrals_elsewhere": 0}
    assert _priced(self_employment_net=20000, solo_401k_paid=paid).qbi_deduction == 0


def test_an_answer_that_changes_nothing_is_not_asked_for():
    """The deduction is at most 20% of the income that is not a long-term gain. Here every dollar of it is."""
    gain = {"wages": 0, "medicare_wages": 0, "self_employment_net": 20000, "capital_gains_long": 500000}
    assert _priced(**gain).qbi_deduction == 0
    assert _priced({**NO_WAGES, "w2_wages": 1000000}, **gain).total_tax == _priced(**gain).total_tax


def test_the_report_names_the_answers_that_set_the_deduction():
    """At 0 the table has no row for it, so a wrong answer would not show."""
    text = render_markdown(_report(SERVICE, joint=100000))
    assert ("- **Business deduction:** The taxable income is over the limit of $100,000 for the 20% deduction (Form 8995-A). It uses your "
            "answers: wages the business paid $0, its property $0, a service business. The deduction is $0.") in text
    assert "property $400,000, not a service business. The deduction is $" in render_markdown(_report({**NO_WAGES, "ubia": 400000}))
    assert "Business deduction:" not in render_markdown(_report(SERVICE, joint=400000))
    assert _priced(joint=100000, self_employment_net=0).qbi_limit_note is None


@pytest.mark.parametrize("limit, said", [(None, "/tax-setup"), ("much", "qbi_threshold"), (0, "above 0.*/tax-setup"), (-1, "above 0")])
def test_a_business_needs_the_income_limit(limit, said):
    for trade in (None, SERVICE):
        with pytest.raises(P.ProjectionError, match=said):
            _priced(trade, joint=limit)
    assert _priced(joint=None, self_employment_net=0).qbi_deduction == 0


def test_a_limit_typed_as_text_is_read_as_a_number():
    assert _priced(NO_WAGES, joint="200000") == _priced(NO_WAGES)


def test_the_range_of_an_earlier_year_is_that_years():
    """The 2025 range is 100,000, all of it used by 112,935."""
    law = _law()
    law["tax_year"] = 2025
    proj = _proj(wages=250000, medicare_wages=250000, self_employment_net=100000, business_owner_ss_wages=0, qbi_trade=NO_WAGES)
    assert P.project_federal_tax(proj, _profile_mfj(), law, 2025).qbi_deduction == 0


def test_an_active_business_keeps_the_minimum_deduction():
    """IRC 199A(i): 400 in 2026, also where the income limit leaves nothing. A service business over the whole range does not qualify for it."""
    law = _law(joint=100000)
    law["federal"]["qbi_minimum"] = {"amount": 400, "income_threshold": 1000}
    active = {**_profile_mfj(), "flags": {"qbi_active_trade": True}}
    for trade, least in ((NO_WAGES, 400), (SERVICE, 0)):
        proj = _proj(wages=250000, medicare_wages=250000, self_employment_net=100000, business_owner_ss_wages=0, qbi_trade=trade)
        assert P.project_federal_tax(proj, active, law).qbi_deduction == least


def test_a_range_in_the_tax_law_file_wins_and_a_bad_one_is_refused():
    """A range of 1,129,352.20 is ten times the income over the limit, so 90% of the 18,587.04 is left."""
    law = _law()
    law["federal"]["qbi_phase_in_range"] = {"other": None, "mfj": 1129352.20}
    proj = _proj(wages=250000, medicare_wages=250000, self_employment_net=100000, business_owner_ss_wages=0, qbi_trade=NO_WAGES)
    assert P.project_federal_tax(proj, _profile_mfj(), law).qbi_deduction == pytest.approx(16728.34, abs=0.02)
    law["federal"]["qbi_phase_in_range"]["mfj"] = 0
    with pytest.raises(P.ProjectionError, match="qbi_phase_in_range"):
        P.project_federal_tax(proj, _profile_mfj(), law)


def test_a_single_owner_has_the_smaller_range():
    """The single range is 75,000. The income before this deduction is more than that over the limit."""
    single = {**_profile_mfj(), "filing_status": "Single"}
    proj = _proj(wages=120000, medicare_wages=120000, self_employment_net=100000, business_owner_ss_wages=None, qbi_trade=NO_WAGES)
    priced = P.project_federal_tax(proj, single, _law())
    before = priced.taxable_income + priced.qbi_deduction
    assert 175000 < before < 250000 and priced.qbi_deduction == 0


@pytest.mark.parametrize("answer", [
    0, [], "no", {}, {"w2_wages": 0, "ubia": 0}, {**NO_WAGES, "is_sstb": None}, {**NO_WAGES, "is_sstb": 0},
    {**NO_WAGES, "w2_wages": None}, {**NO_WAGES, "ubia": -1}, {**NO_WAGES, "w2_wages": float("nan")}, {**NO_WAGES, "wages": 1}], ids=str)
def test_an_answer_with_a_part_missing_is_refused(answer):
    with pytest.raises(P.ProjectionError, match="qbi_trade"):
        _report(answer)


def test_the_planners_start_from_an_answered_business():
    saved = projected_result(_report(SERVICE), _profile_mfj())
    assert qbi_trade(saved) == {"w2_wages": 0.0, "ubia": 0.0, "is_sstb": True}
    assert extract_baseline_inputs(saved)["held"]["qbi_trade"] == qbi_trade(saved)
    assert qbi_trade(projected_result(_report(joint=400000), _profile_mfj())) is None
