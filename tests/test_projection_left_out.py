"""What a projection leaves out, it says: Social Security benefits, and the child credit that comes back as a refund.

PolicyEngine US priced random households beside this projection on 2026-12-25. These two were the silent gaps."""
import dataclasses
import datetime

import pytest

from agents.lib import projection as P
from agents.lib.projection.exposure import projected_result
from tests.test_projected_baseline import _salt_law
from tests.test_projection import _build_report
from tests.test_projection_states import build

NO_BENEFITS = {"social_security_benefits": 0}
CHILD = {"relationship": "child", "ctc_eligible": True, "dob": "2017-01-01"}


def _report(wages=60000, children=0, **overrides):
    """A couple's whole year of pay, with 5,000 withheld. No benefits, unless a test says so."""
    overrides = {"social_security_benefits": 0, **overrides}
    profile = {"filing_status": "MFJ", "dependents": [CHILD] * children}
    pay = {"wages": wages, "ss_wages": wages, "medicare_wages": wages, "federal_withholding": 5000}
    return _build_report({"pay_frequency": "biweekly", "ytd": pay, "forecast_overrides": overrides}, profile, _salt_law(), None, 2026,
                         datetime.date(2026, 12, 31)), profile


def test_a_question_that_nobody_answered_is_said():
    [note] = _report(social_security_benefits=None)[0].left_out_notes
    assert "Not answered" in note and "social_security_benefits" in note and "too low" in note


def test_nothing_left_out_says_nothing():
    report, _ = _report()
    assert report.left_out_notes == [] and "Social Security benefits" not in P.render_markdown(report)


def test_benefits_are_not_dropped_without_a_word():
    report, _ = _report(social_security_benefits=30000)
    assert report.federal.agi == 60000, "the projection does not add them"
    [note] = report.left_out_notes
    assert "$30,000" in note and "$25,500" in note and "too low" in note  # 85% of 30,000
    top = P.render_markdown(report).split("## Assumptions")[0]
    assert f"> **{note}**" in top
    assert P._report_to_dict(report)["left_out_notes"] == [note]


def test_a_child_credit_larger_than_the_tax_is_not_lost_without_a_word():
    """The made-up law: 60,000 less 30,000 is 30,000, and 20,000 of it at 10% and 10,000 at 20% are 4,000. Three children are 6,000."""
    report, profile = _report(children=3)
    assert (report.federal.tax_before_credits, report.federal.ctc, report.federal.total_tax) == (4000, 6000, 0)
    [note] = report.left_out_notes
    assert "$2,000" in note and "Schedule 8812" in note and "too low" in note
    # A plan that starts from this projection carries the warning.
    assert note in projected_result(report, profile)["meta"]["projection_notes"]


@pytest.mark.parametrize("wages, said", [(69995, True), (70000, False), (70100, False)])
def test_a_child_credit_that_the_tax_takes_whole_says_nothing(wages, said):
    """The tax on 40,000 is 6,000, the same as the credit of three children."""
    assert bool(_report(wages=wages, children=3)[0].left_out_notes) is said


def test_a_foreign_tax_credit_uses_the_tax_first():
    federal = dataclasses.replace(_report(wages=70000, children=3)[0].federal, foreign_tax_credit=400)
    [note] = P._left_out_notes(federal, NO_BENEFITS)
    assert "$400 more than the income tax" in note


def test_the_child_credit_pays_the_alternative_minimum_tax_too():
    """4,000 of regular tax and 2,000 of AMT take the 6,000 whole; 1,500 of AMT leaves 500."""
    federal = _report(children=3)[0].federal
    assert P._left_out_notes(dataclasses.replace(federal, amt=2000.0), NO_BENEFITS) == []
    [note] = P._left_out_notes(dataclasses.replace(federal, amt=1500.0), NO_BENEFITS)
    assert "$500 more than the income tax" in note


@pytest.mark.parametrize("benefits", [20000, None])
@pytest.mark.parametrize("taxable, said", [(10000, False), (0, True)])
def test_benefits_that_a_reviewed_state_forecast_counts_are_not_called_missing(taxable, said, benefits):
    _, inputs, profile, law = build("NC")
    inputs["ytd"]["wages"] = 50000 * P.elapsed_fraction(datetime.date(2025, 7, 1))
    inputs["forecast_overrides"].update(other_income=10000, social_security_benefits=benefits)
    forecast = inputs["state_projection"]
    forecast["taxable_social_security"] = forecast["nc"]["schedule_s"]["taxable_social_security"] = taxable
    report = P.build_report(inputs, profile, law, None, 2025, datetime.date(2025, 7, 1))
    assert report.state is not None, report.state_unsupported_note
    assert any("social security" in note.lower() for note in report.left_out_notes) is said


def test_a_state_forecast_that_stops_proves_nothing_about_the_benefits():
    """The amount is more than all the other income, so nobody checked it."""
    _, inputs, profile, law = build("NC")
    inputs["forecast_overrides"]["social_security_benefits"] = 20000
    inputs["state_projection"]["taxable_social_security"] = 10000
    report = P.build_report(inputs, profile, law, None, 2025, datetime.date(2025, 7, 1))
    assert report.state is None and any("SOCIAL SECURITY" in note for note in report.left_out_notes)


def test_benefits_that_are_no_amount_are_refused():
    with pytest.raises(P.ProjectionError, match="social_security_benefits"):
        _report(social_security_benefits=-5)


OLDER = {"relationship": "child", "ctc_eligible": False, "dob": "2008-01-01"}


def _older(dependents, wages=70000, phase_out_start=None):
    law = _salt_law()
    if phase_out_start:
        law["federal"]["child_tax_credit"]["phase_out_start"]["mfj"] = phase_out_start
    pay = {"wages": wages, "ss_wages": wages, "medicare_wages": wages, "federal_withholding": 5000}
    return _build_report({"pay_frequency": "biweekly", "ytd": pay, "forecast_overrides": NO_BENEFITS},
                         {"filing_status": "MFJ", "dependents": dependents}, law, None, 2026, datetime.date(2026, 12, 31))


def test_an_older_dependent_brings_500():
    """The tax on 40,000 is 6,000. One child is 2,000 and one 18-year-old 500."""
    alone, both = _older([OLDER]).federal, _older([CHILD, OLDER]).federal
    assert (alone.ctc, alone.total_tax) == (500, 5500)
    assert (both.ctc, both.total_tax, both.balance) == (2500, 3500, -1500)
    assert "Credit for children and other dependents" in P.render_markdown(_older([OLDER]))


def test_the_500_shrinks_with_income_beside_the_child_credit():
    # 70,000 is 3,000 over the limit: 3 x 50 off the 2,500.
    assert _older([CHILD, OLDER], phase_out_start=67000).federal.ctc == 2350


def test_a_dependent_with_no_answer_brings_nothing():
    assert _older([{"relationship": "child", "dob": "2008-01-01"}]).federal.ctc == 0


def test_an_unused_500_promises_no_refund():
    """Income under the deduction: no tax, and Schedule 8812 refunds nothing without a child under 17."""
    assert _older([OLDER], wages=20000).left_out_notes == []
    [note] = _older([CHILD, OLDER], wages=20000).left_out_notes
    assert "$2,500 more than the income tax" in note


def test_a_missing_limit_stops_an_older_dependent_too():
    law = _salt_law()
    law["federal"]["child_tax_credit"]["phase_out_start"]["mfj"] = None
    pay = {"wages": 70000, "ss_wages": 70000, "medicare_wages": 70000}
    with pytest.raises(P.ProjectionError, match="phase_out_start"):
        _build_report({"pay_frequency": "biweekly", "ytd": pay, "forecast_overrides": NO_BENEFITS},
                      {"filing_status": "MFJ", "dependents": [OLDER]}, law, None, 2026, datetime.date(2026, 12, 31))
