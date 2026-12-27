"""Last year's California return from the profile, where no archived return holds it."""
import datetime
import json

import pytest

from agents.lib import projection as P
from agents.lib import withholding as W
from agents.lib.projection import render
from tests import test_withholding
from tests.test_nc_pipeline import DAY as NC_DAY
from tests.test_nc_pipeline import _law as nc_law
from tests.test_nc_pipeline import _projection as nc_projection
from tests.test_nc_pipeline import _return as nc_return
from tests.test_projection import _Prior, _declared_standard, _profile_mfj, _tax_law_2026

FACTS = {"tax_year": 2025, "filed": True, "full_year": True, "tax": 1500, "agi": 90000, "withholding": 900, "confirmed": True,
         "filing_status": "MFJ"}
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
def test_after_a_wedding_the_archived_return_of_one_person_is_not_the_couples(run):
    """All of one person's 2,500 is not all of the couple's tax of last year. Form 2210 line 8 adds both returns."""
    def archive(status):
        return _Prior(ARCHIVE.result | {"meta": {"filing_status": status}})
    joint = _harbor(run(_profile_mfj(), archive("MFJ")))
    assert (joint.degraded, joint.prior_based) == (False, 2750)
    for status in ("Single", "HoH", "MFS", "QSS"):
        alone = _harbor(run(_profile_mfj(), archive(status)))
        assert alone.degraded and alone.prior_based is None and alone.required_annual > joint.required_annual, status
    assert _harbor(run(_with(FACTS), archive("Single"))).required_annual == 1500, "the couple's reviewed facts still count"


def _archived(meta=None, profile=None, california=None):
    prior = _Prior({"meta": {"filing_status": meta}, "california_540": ARCHIVE.result["california_540"] | {"ca_filing_status": california}})
    prior.profile = {"filing_status": profile}
    return prior


@pytest.mark.parametrize("prior, used", [
    (_archived(profile="Single"), False), (_archived(profile="MFJ"), True), (_archived(meta="MFJ", profile="Single"), True),
    (_archived(meta="MFJ", california="MFS"), False), (_archived(meta="Married Filing Jointly"), True),
    (_archived(meta="together"), False), (ARCHIVE, True)],
    ids=["only in the profile", "joint in the profile", "the return before the profile", "separate in California", "spelled out",
         "not readable", "named nowhere"])
def test_where_the_archived_status_is_read(prior, used):
    assert P.ca_prior_year(prior, None, 2026, "MFJ").tax == (2500 if used else None)


@BOTH
def test_the_report_tells_a_new_couple_to_add_both_returns(run):
    """The one return left out must not come back by hand: 300 of one spouse is not under the floor for both."""
    module = P if run is _projected else W
    text = " ".join(module.render_markdown(run(_profile_mfj(), _archived(meta="Single"))).split())
    assert "add both returns of last year" in text and "a couple that filed two returns last year adds both" in text


def test_new_york_leaves_one_persons_return_out():
    case = test_withholding.TestTheNewYorkTrueUp()
    section = {"new_york_it201": {"line_33_nyagi": 120000.0, "line_34_deduction": 16050.0, "line_60_total_taxes": 10000.0}}
    alone, joint = (_Prior(section | {"meta": {"filing_status": status}}) for status in ("Single", "MFJ"))
    assert case._build(prior=joint).ny.required_annual_payment == 10000
    assert case._build(prior=alone).ny.required_annual_payment == 18000, "90% of this year's 20,000"


def test_north_carolina_leaves_it_out_and_still_sees_that_tax_was_owed():
    def required(status, **answers):
        prior = _Prior(nc_return() | {"meta": {"filing_status": status}})
        prior.result["north_carolina_d400"]["line_17"] = 1000
        return W.build_nc_true_up(nc_return(), nc_projection(**answers), prior, "MFJ", NC_DAY, 7, 2025, nc_law()).required_annual_payment
    filed = {"nc_prior_year_return_filed_12_months_confirmed": True}
    assert (required("MFJ", **filed), required("Single", **filed)) == (1000, 1530)
    with pytest.raises(W.WithholdingError, match="contradicts"):
        required("Single", nc_prior_year_no_liability_confirmed=True)


def test_one_person_keeps_last_years_return_under_another_status():
    prior = _Prior(ARCHIVE.result | {"meta": {"filing_status": "Single"}})
    assert P.ca_prior_year(prior, None, 2026, "HoH").tax == 2500
    assert P.ca_prior_year(_Prior(ARCHIVE.result | {"meta": {"filing_status": "MFJ"}}), None, 2026, "Single").tax == 2500, "more, never less"


@BOTH
def test_a_confirmed_return_with_no_tax_asks_for_nothing(run):
    harbor = _harbor(run(_with(FACTS | {"tax": 0, "agi": 0})))
    assert (harbor.required_annual, harbor.shortfall, harbor.covered) == (0, 0, True)


@BOTH
@pytest.mark.parametrize("change", [
    {"confirmed": None}, {"confirmed": "true"}, {"filed": False}, {"full_year": None}, {"tax_year": 2024}, {"tax_year": None},
    {"tax_year": True}, {"filing_status": None}, {"filing_status": "MFS"}, {"filing_status": "MFS", "withholding": 1400}, {"filed": False, "withholding": None}, {"tax": None}, {"tax": -1}, {"tax": True}, {"tax": float("nan")}, {"agi": None}, {"agi": float("inf")},
], ids=str)
def test_an_open_or_wrong_fact_is_not_used(run, change):
    """Without the figure the report asks for more, never for less."""
    harbor = _harbor(run(_with(FACTS | change)))
    assert harbor.degraded and not harbor.prior_from_profile


@BOTH
@pytest.mark.parametrize("change", [
    {"withholding": 1000.01}, {"tax": 499.99, "withholding": None}, {"tax": 0, "withholding": 0},
    # The floor asks for no filed return, no 12 months and no AGI. Only the 100% test does.
    {"withholding": 1400, "filed": False}, {"withholding": 1400, "full_year": False}, {"withholding": 1400, "agi": None},
], ids=str)
def test_less_than_500_after_withholding_last_year_ends_the_question(run, change):
    """R&TC 19136(c)(2), the same test that compute_ca_5805 makes on the return."""
    said = run(_with(FACTS | change))
    harbor = _harbor(said)
    if {"filed", "full_year", "agi"} & set(change):
        assert (harbor.prior_based, harbor.required_annual) == (None, 0), "no 100% test without a filed return of 12 months"
    assert (harbor.shortfall, harbor.covered, harbor.degraded, harbor.prior_from_profile) == (0, True, False, True)
    assert all(voucher.amount == 0 for voucher in (said.ca_vouchers if run is _projected else said.ca.vouchers_penalty))


@BOTH
def test_500_after_withholding_is_not_under_the_floor(run):
    assert _harbor(run(_with(FACTS | {"withholding": 1000}))).shortfall > 0
    # An unknown withholding is not guessed.
    assert _harbor(run(_with(FACTS | {"withholding": None}))).shortfall > 0
    alone = P.ca_prior_year(None, _with(FACTS | {"withholding": 1200, "filed": False, "filing_status": "MFS"}), 2026, "MFS")
    assert alone.tax is None, "300 is over the 250 of a married person who files alone"
    assert P.ca_prior_year(None, _with(FACTS | {"withholding": 1251, "filed": False, "filing_status": "MFS"}), 2026, "MFS").tax == 1500


def test_a_married_person_who_files_alone_has_a_lower_floor():
    def shortfall(withheld):
        return P.compute_ca_safe_harbor(9000, 1500, 90000, 100000, "MFS", withholding=0, estimates_paid=0,
                                        profile_year=P.CaPriorYear(1500, 90000, withheld, True)).shortfall
    assert (shortfall(1250), shortfall(1250.01)) == (1650, 0), "110% above 75,000, until 250 is left"


def test_the_floor_holds_at_a_high_income_too():
    harbor = P.compute_ca_safe_harbor(90000, 1500, 90000, 2_000_000, "MFJ", withholding=0, estimates_paid=0,
                                      profile_year=P.CaPriorYear(1500, 90000, 1400, True))
    notes = "\n".join(render._ca_notes(harbor))
    assert harbor.shortfall == 0 and render._CA_PRIOR_PROFILE_FLOOR_NOTE in notes
    assert "Form 540 total tax is under" not in notes, "the total was 1,500: only the withholding brings it under"


@BOTH
@pytest.mark.parametrize("block", [None, [], "x", {}, {"prior_return": None}, {"prior_return": [1]}], ids=str)
def test_a_profile_without_the_facts_still_gives_a_report(run, block):
    assert P.ca_prior_year(None, [block], 2026, "MFJ").tax is None, "a profile that is no object"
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
    assert render._CA_EITHER_YEAR_FLOOR_NOTE not in said, "the profile has settled that half"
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
