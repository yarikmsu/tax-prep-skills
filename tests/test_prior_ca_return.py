"""Last year's California return from the profile, where no archived return holds it."""
import datetime
import json

import pytest

from agents.lib import projection as P
from agents.lib import withholding as W
from agents.lib.projection import render
from tests.test_projection import _Prior, _declared_standard, _profile_mfj, _tax_law_2026

FACTS = {"tax_year": 2025, "filed": True, "full_year": True, "tax": 1500, "agi": 90000, "withholding": 1400, "confirmed": True}
ARCHIVE = _Prior({"california_540": {"ca_total_tax": 2500, "ca_agi": 200000}})


def _with(facts):
    return _profile_mfj() | {"ca_5805": {"prior_return": facts}}


def _projected(profile, prior=None):
    inputs = {"pay_frequency": "biweekly", "ytd": {"wages": 90000, "state_withholding": 500}}
    return P.build_report(_declared_standard(inputs), profile | {"address": {"state": "CA"}}, _tax_law_2026(), prior, 2026, datetime.date(2026, 7, 2))


def _withheld(profile, prior=None):
    result = {"meta": {"tax_year": 2026, "filing_status": "MFJ"}, "form_1040": {"line_24_total_tax": 20000},
              "california_540": {"ca_total_tax": 9000, "ca_agi": 180000}}
    inputs = {"pay_frequency": "biweekly", "ytd": {"federal_withholding": 9000, "state_withholding": 500}}
    return W.build_report(result, inputs, prior, 2026, datetime.date(2026, 7, 2), profile=profile)


def _harbor(report):
    return report.ca_safe_harbor if isinstance(report, P.ProjectionReport) else report.ca.safe_harbor


BOTH = pytest.mark.parametrize("run", [_projected, _withheld], ids=["projection", "withholding"])


@BOTH
def test_the_reviewed_return_of_last_year_sets_the_payment(run):
    """All of last year's 1,500 is less than 90% of this year's tax."""
    without, with_it = _harbor(run(_profile_mfj())), _harbor(run(_with(FACTS)))
    assert without.degraded and without.required_annual > 1500
    assert (with_it.degraded, with_it.prior_based, with_it.required_annual) == (False, 1500, 1500)
    assert _harbor(run(_with(FACTS | {"agi": 150001}))).required_annual == 1650, "110% above 150,000"


@BOTH
def test_a_confirmed_return_with_no_tax_asks_for_nothing(run):
    harbor = _harbor(run(_with(FACTS | {"tax": 0, "agi": 0})))
    assert (harbor.required_annual, harbor.shortfall, harbor.covered) == (0, 0, True)


@BOTH
@pytest.mark.parametrize("change", [
    {"confirmed": None}, {"confirmed": "true"}, {"filed": False}, {"full_year": None}, {"tax_year": 2024}, {"tax_year": None},
    {"tax_year": True}, {"tax": None}, {"tax": -1}, {"tax": True}, {"tax": float("nan")}, {"agi": None}, {"agi": float("inf")},
], ids=str)
def test_an_open_or_wrong_fact_is_not_used(run, change):
    """Without the figure the report asks for more, never for less."""
    harbor = _harbor(run(_with(FACTS | change)))
    assert harbor.degraded and not harbor.prior_from_profile


@BOTH
@pytest.mark.parametrize("block", [None, [], "x", {}, {"prior_return": None}, {"prior_return": [1]}], ids=str)
def test_a_profile_without_the_facts_still_gives_a_report(run, block):
    assert _harbor(run(_profile_mfj() | {"ca_5805": block})).degraded


@BOTH
def test_the_archived_return_comes_first(run):
    harbor = _harbor(run(_with(FACTS), ARCHIVE))
    assert harbor.prior_tax == 2500 and not harbor.prior_from_profile
    # An archive without a California return leaves the profile to answer.
    assert _harbor(run(_with(FACTS), _Prior({}))).prior_from_profile


@BOTH
def test_the_report_says_where_the_figure_comes_from(run):
    text = {P.ProjectionReport: P.render_markdown, W.TrueUpReport: W.render_markdown}
    said = run(_with(FACTS))
    said = text[type(said)](said)
    assert "`ca_5805.prior_return`" in said and render._CA_PRIOR_TAX_UNNETTED_NOTE not in said
    assert "prior return IS present" not in said, "no archive is there"
    assert "precondition of a filed 12-month" not in said, "the profile confirmed it"
    missing = run(_profile_mfj())
    missing = text[type(missing)](missing)
    assert "`ca_5805.prior_return`" in missing and "ONLY route" not in missing, "the way to give the figure is named"


def test_the_withholding_command_reads_the_profile(tmp_path, capsys):
    for name, value in (("result.json", {"meta": {"tax_year": 2026, "filing_status": "MFJ"}, "form_1040": {"line_24_total_tax": 20000},
                                         "california_540": {"ca_total_tax": 9000, "ca_agi": 180000}}),
                        ("projection_inputs.json", {"pay_frequency": "biweekly", "ytd": {"federal_withholding": 9000, "state_withholding": 500}})):
        (tmp_path / name).write_text(json.dumps(value), encoding="utf-8")
    command = ["--result", "result.json", "--inputs", "projection_inputs.json", "--workspace", str(tmp_path), "--year", "2026",
               "--as-of", "07-02", "--today", "2026-07-02", "--json"]
    assert W._main(command) == 0
    assert json.loads(capsys.readouterr().out)["ca"]["safe_harbor"]["required_annual"] == 8100
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(_with(FACTS)), encoding="utf-8")
    assert W._main(command) == 0
    assert json.loads(capsys.readouterr().out)["ca"]["safe_harbor"]["required_annual"] == 1500
