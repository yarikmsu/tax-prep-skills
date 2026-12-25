"""What a projection leaves out, it says: Social Security benefits, and the child credit that comes back as a refund.

PolicyEngine US priced random households beside this projection on 2026-12-25. These two were the silent gaps."""
import dataclasses
import datetime

import pytest

from agents.lib import projection as P
from agents.lib.projection.exposure import projected_result
from tests.test_projected_baseline import _salt_law
from tests.test_projection import _build_report

CHILD = {"relationship": "child", "ctc_eligible": True, "dob": "2017-01-01"}


def _report(wages=60000, children=0, **overrides):
    """A couple's whole year of pay, with 5,000 withheld."""
    profile = {"filing_status": "MFJ", "dependents": [CHILD] * children}
    pay = {"wages": wages, "ss_wages": wages, "medicare_wages": wages, "federal_withholding": 5000}
    return _build_report({"pay_frequency": "biweekly", "ytd": pay, "forecast_overrides": overrides}, profile, _salt_law(), None, 2026,
                         datetime.date(2026, 12, 31)), profile


@pytest.mark.parametrize("answer", [{}, {"social_security_benefits": None}, {"social_security_benefits": 0}], ids=str)
def test_nothing_left_out_says_nothing(answer):
    report, _ = _report(**answer)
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
    [note] = P._left_out_notes(federal, {})
    assert "$400 more than the income tax" in note


def test_benefits_that_are_no_amount_are_refused():
    with pytest.raises(P.ProjectionError, match="social_security_benefits"):
        _report(social_security_benefits=-5)
