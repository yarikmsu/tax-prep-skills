"""One California calculation behind the return, the planners and the projection."""

import copy
import datetime
import json
from dataclasses import replace

import pytest

from agents.lib import projection as P
from agents.lib.return_builder import ca_exemption_counts
from agents.lib.tax_computations.state import ca, planning
from tests.test_ca_540_builder import inputs as return_inputs
from tests.test_generic_state_rules import law as generic_law
from tests.test_generic_state_rules import modifications
from tests.test_projection import _build_report, _declared_standard, _proj, _tax_law_2026
from tests.test_state_planning import case

STATUSES = ("single", "mfj", "mfs", "hoh", "qss")
FAMILY = {"filing_status": "MFJ", "address": {"state": "CA"},
          "dependents": [{"name": "Synthetic Child"}],
          "ca_exemptions": {"primary_can_be_claimed": False, "spouse_can_be_claimed": False,
                            "primary_blind": False, "spouse_blind": False},
          "flags": {"age_65_plus_primary": False, "age_65_plus_spouse": False, "ca_has_blind_exemption": False}}


def _exemptions(personal, dependent, threshold=500000):
    """Synthetic line 32 figures, not a filing year's."""
    return {"personal_exemption": {"amount": personal}, "dependent_exemption": {"amount": dependent},
            "exemption_phaseout": {"threshold": dict.fromkeys(STATUSES, threshold),
                                   "band": dict.fromkeys(STATUSES, 1000), "reduction_per_step": 10}}


def _law(own=None, **state):
    law = _tax_law_2026()
    law["state"].update(own or {}, **state)
    return law


def _last_year(own, year=2025, code="CA"):
    return {"tax_year": year, "state": {"code": code, "type": "graduated_income", **own}}


def _project(law, profile=FAMILY, wages=131000, status="MFJ", last_year=None):
    # 131,000 - 11,000 = 120,000; 1% x 20,000 + 5% x 100,000 = 5,200 before credits.
    return P.project_state_tax(_proj(wages=wages), None, law, status, resident_state="CA", profile=profile,
                               prior_tax_law=last_year)


def test_the_projection_counts_the_exemption_credits():
    # Two filers at 150 and one child at 400: 5,200 - 700.
    state = _project(_law(_exemptions(150, 400)))
    assert (state.taxable_income, state.exemption_credit, state.tax) == (120000, 700, 4500)
    assert state.exemption_note is None


def test_the_projection_shrinks_the_credit_over_its_income_limit():
    # 131,000 is 3 steps over 128,000: 30 less for each of three people.
    state = _project(_law(_exemptions(150, 400, threshold=128000)))
    assert (state.exemption_credit, state.tax) == (610, 4590)


def test_the_credit_limit_reads_federal_agi_not_californias():
    # 5,000 of California additions lift its AGI over 133,000; federal AGI stays 131,000.
    law = generic_law("modifications", modifications())
    law["state"].update(_exemptions(150, 400, threshold=133000))
    changed = replace(_proj(wages=131000),
                      state_modification_amounts={"bond_interest": 5000, "treasury_interest": 0})
    state = P.project_state_tax(changed, None, law, "MFJ", resident_state="CA", profile=FAMILY)
    assert (state.agi, state.exemption_credit, state.tax) == (136000, 700, 4750)


def test_blind_and_senior_filers_have_their_own_credits():
    older = {**FAMILY, "ca_exemptions": {**FAMILY["ca_exemptions"], "spouse_blind": True},
             "flags": {**FAMILY["flags"], "age_65_plus_primary": True, "ca_has_blind_exemption": True}}
    # Lines 7, 8 and 9: 2 + 1 + 1 at 150, and the child at 400.
    assert _project(_law(_exemptions(150, 400)), older).exemption_credit == 1000


def test_before_the_booklet_the_credit_is_the_one_form_540_es_names():
    # 2 x 140 + 390; the year's own amounts are out, its income limit is not.
    law = _law({**_exemptions(150, 400), "exemption_phaseout": None})
    state = _project(law, last_year=_last_year(_exemptions(140, 390)))
    assert (state.exemption_credit, state.tax) == (670, 4530)
    assert "Form 540-ES" in state.exemption_note
    assert "`state.exemption_phaseout` are in this year's tax-law file" in state.exemption_note, "a fetched amount alone is not used"


def test_the_years_own_credit_replaces_the_estimate():
    state = _project(_law(_exemptions(150, 400)), last_year=_last_year(_exemptions(140, 390)))
    assert (state.exemption_credit, state.exemption_note) == (700, None)


@pytest.mark.parametrize("last_year", [
    None, {}, _last_year(_exemptions(None, None)), _last_year(_exemptions(140, 390), year=2024),
    _last_year(_exemptions(140, 390), code="NY")])
def test_an_unfetched_credit_is_left_out_and_said(last_year):
    state = _project(_law(), last_year=last_year)
    assert (state.exemption_credit, state.tax) == (0, 5200)
    assert "reads high" in state.exemption_note and "last year's tax-law file" in state.exemption_note
    for figure in ("personal_exemption", "dependent_exemption", "exemption_phaseout"):
        assert f"`state.{figure}`" in state.exemption_note


def test_a_surviving_spouse_is_not_asked_about_the_late_spouse():
    # Line 7 is 2 for this status; the joint year's answers about the spouse no longer count.
    answers = {**FAMILY["ca_exemptions"], "spouse_can_be_claimed": None, "spouse_blind": True}
    alone = {**FAMILY, "filing_status": "QSS", "ca_exemptions": answers,
             "flags": {**FAMILY["flags"], "age_65_plus_spouse": True}}
    assert _project(_law(_exemptions(150, 400)), alone, status="QSS").exemption_credit == 700
    assert ca_exemption_counts(alone, "QSS")[0] == {"personal": 2, "blind": 0, "senior": 0, "dependent": 1}


GOOD = json.dumps(_last_year(_exemptions(140, 390))).encode()
OTHER = json.dumps(_last_year(_exemptions(100, 200))).encode()
UNFETCHED = json.dumps(_last_year(_exemptions(None, None))).encode()


@pytest.mark.parametrize("archived,open_copy,credit", [
    (None, GOOD, 670), (GOOD, None, 670), (GOOD, OTHER, 670),
    # A file with no usable credit gives way to the other copy ...
    (UNFETCHED, GOOD, 670), (b"{", GOOD, 670), (b"[]", GOOD, 670),
    # ... and an unreadable one costs the credit, not the report.
    (None, b"{", 0), (None, b"\xff\xfe", 0), (None, None, 0)])
def test_the_command_reads_last_years_law_file(tmp_path, capsys, archived, open_copy, credit):
    files = {"projection_inputs.json": _declared_standard({"tax_year": 2026, "pay_frequency": "biweekly",
                                                           "ytd": {"wages": 65500, "federal_withholding": 0, "state_withholding": 0}}),
             "taxpayer_profile.json": {**FAMILY, "tax_year": 2026}, "tax_law_2026.json": _law(),
             "archive/2025/result.json": {"meta": {"tax_year": 2025}},
             "archive/2025/taxpayer_profile.json": {**FAMILY, "tax_year": 2025}}
    (tmp_path / "archive" / "2025").mkdir(parents=True)
    for name, data in files.items():
        (tmp_path / name).write_text(json.dumps(data))
    for folder, data in (("archive/2025", archived), (".", open_copy)):
        if data is not None:
            (tmp_path / folder / "tax_law_2025.json").write_bytes(data)
    command = ["--inputs", str(tmp_path / "projection_inputs.json"), "--workspace", str(tmp_path), "--year", "2026",
               "--as-of", "07-02", "--today", "2026-07-02", "--json"]
    assert P._main(command) == 0
    assert json.loads(capsys.readouterr().out)["state"]["exemption_credit"] == credit


def test_a_profile_that_contradicts_itself_on_blindness_gives_no_credit():
    # The return refuses this profile; the projection leaves the credit out.
    profile = {**FAMILY, "ca_exemptions": {**FAMILY["ca_exemptions"], "primary_blind": True}}
    state = _project(_law(_exemptions(150, 400)), profile)
    assert (state.exemption_credit, state.tax) == (0, 5200)
    assert "ca_has_blind_exemption" in state.exemption_note


@pytest.mark.parametrize("profile", [None, {**FAMILY, "ca_exemptions": {**FAMILY["ca_exemptions"], "spouse_can_be_claimed": None}}])
def test_an_unanswered_head_count_gives_no_credit(profile):
    state = _project(_law(_exemptions(150, 400)), profile)
    assert (state.exemption_credit, state.tax) == (0, 5200)
    assert "reads high" in state.exemption_note
    if profile:
        assert "spouse_can_be_claimed" in state.exemption_note


def test_the_projection_reads_the_fetched_tax_table():
    table = {"max_taxable_income": 150000,
             "rows": [{"min": 119950, "max": 120050, "tax": dict.fromkeys(STATUSES, 5201)}]}
    assert _project(_law(_exemptions(150, 400), tax_table=table)).tax == 4501
    # No row for this income: the rate schedule prices it.
    assert _project(_law(_exemptions(150, 400), tax_table=table), wages=132000).tax == 4550


def test_the_credit_never_makes_the_tax_negative():
    # 12,000 - 11,000 = 1,000 at 1% is 10, less than the 700 credit.
    state = _project(_law(_exemptions(150, 400)), wages=12000)
    assert state.tax == 0


@pytest.mark.parametrize("damaged", [{"personal_exemption": 158}, {"exemption_phaseout": [1]}])
def test_a_damaged_credit_is_left_out(damaged):
    state = _project(_law({**_exemptions(150, 400), **damaged}))
    assert (state.exemption_credit, state.tax) == (0, 5200) and "reads high" in state.exemption_note


def report(law):
    return _build_report({"pay_frequency": "biweekly", "ytd": {"wages": 65500}}, FAMILY, law, None,
                         2026, datetime.date(2026, 7, 2))


@pytest.mark.parametrize("damaged", [
    {"mental_health_surcharge": {"rate": 1.5, "threshold": 1000000}},
    {"brackets": {k: [{"rate": 0.05, "min": 0, "max": 20000}] for k in "xyz"}}])
def test_damaged_california_law_leaves_only_california_out(damaged):
    out = report(_law(_exemptions(150, 400), **damaged))
    assert out.state is None and out.federal.total_tax > 0
    assert "Refresh California" in out.state_unsupported_note and "No California balance" in out.state_unsupported_note


def test_the_report_shows_the_credit_and_the_note():
    counted = report(_law(_exemptions(150, 400)))
    assert "| State (CA) exemption credits | ($700) |" in P.render_markdown(counted)
    assert P._report_to_dict(counted)["state"]["exemption_credit"] == 700
    left_out = report(_law())
    assert left_out.state.exemption_note in P.render_markdown(left_out)
    assert left_out.state.tax - counted.state.tax == 700


def _the_return():
    return ca.compute_ca_540(**return_inputs())["line_64"]


def _a_planner():
    result, law = case("CA")
    return planning._ca(60000, 0, result["state_planning_inputs"], law["state"], "mfj", 2025)["total_tax"]


def _the_projection():
    return _project(_law(_exemptions(150, 400))).tax


@pytest.mark.parametrize("tax", [_the_return, _a_planner, _the_projection])
def test_every_california_tax_comes_from_one_function(monkeypatch, tax):
    before, real = tax(), ca.ca_income_tax

    def dearer(*args, **kwargs):
        lines = copy.deepcopy(real(*args, **kwargs))
        lines["line_33"] += 100
        lines["line_62"] += 10
        return lines

    monkeypatch.setattr(ca, "ca_income_tax", dearer)
    monkeypatch.setattr(planning, "ca_income_tax", dearer)
    assert round(tax() - before, 2) == 110


def test_a_return_and_an_estimate_agree_once_the_year_is_fetched():
    state = return_inputs()["state_law"]
    figures = dict(personal_count=2, dependent_count=1)
    for taxable in (0, 9000, 10000, 10001, 90000, 1500000):
        args = (taxable, taxable + 10000, "MFJ", state)
        assert ca.ca_income_tax(*args, **figures) == ca.ca_income_tax(*args, **figures, estimate=True)


@pytest.mark.parametrize("missing", [
    {"exemption_phaseout": None}, {"tax_table": None}, {"mental_health_surcharge": None},
    {"mental_health_surcharge": {"rate": None, "threshold": 1000000}}])
def test_a_return_still_refuses_an_unfetched_figure(missing):
    state = {**return_inputs()["state_law"], **missing}
    with pytest.raises(ValueError):
        ca.ca_income_tax(5000, 15000, "Single", state, personal_count=1, dependent_count=0)
