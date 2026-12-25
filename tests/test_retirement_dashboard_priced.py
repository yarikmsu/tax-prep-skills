"""The savings of /tax-retirement, worked out from a return or a saved projection.

The expected saving is always two whole projections, before and after the money is paid in."""
import copy
import dataclasses
import json

import pytest

from agents.lib import retirement_dashboard as rd
from agents.lib.projection.exposure import projected_result
from tests.test_ca_one_calculator import FAMILY
from tests.test_projected_baseline import DAY
from tests.test_projected_california import LAST, _law, _report
from tests.test_retirement_dashboard import _tax_law_2026

PROFILE = {**FAMILY, "tax_year": 2026, "flags": {
    **FAMILY["flags"], **dict.fromkeys(("age_50_plus_primary", "age_55_plus_primary", "age_60_63_primary"), False)}}
YTD = {"employee_401k": 0, "employer_match": 0, "ira_traditional": 0, "ira_roth": 0, "hsa_employee": 0, "hsa_employer": 0,
       "hsa_coverage": "family", "hsa_eligible_months": 12, "hsa_december_eligible": True, "after_tax_401k": 0,
       "plan_allows_after_tax_401k": False, "taxable_compensation": 62000}


def _limits():
    """The made-up law of the projection tests: 10% up to 20,000 and 20% over it, and California's own rates."""
    law, limits = _law(), _tax_law_2026()
    law["federal"].update({key: limits["federal"][key] for key in ("retirement_401k", "ira_limits", "hsa_limits")})
    return law | {key: limits[key] for key in ("retirement_conformity", "_sources")}


LAW = _limits()


def _start(**overrides):
    return projected_result(_report(LAW, wages=62000, profile=PROFILE, **overrides), PROFILE, LAST)


def _dashboard(start=None, magi=66900, law=LAW, profile=PROFILE, **ytd):
    return rd.price_dashboard(
        rd.build_dashboard(profile, {"tax_year": 2026, "retirement_ytd": {**YTD, **ytd}}, law, modified_agi=magi, tax_year=2026,
                           marginal_fed_rate=0, marginal_state_rate=0),
        start or _start(), profile, law, DAY)


def _saving(federal_only=0, **overrides):
    """Two whole projections. `federal_only` is a deduction that California does not allow."""
    before, state = _report(LAW, wages=62000, profile=PROFILE), _report(LAW, wages=62000, profile=PROFILE, **overrides)
    after = _report(LAW, wages=62000, profile=PROFILE, other_income=overrides.get("other_income", 0) - federal_only)
    return (round(before.federal.total_tax - after.federal.total_tax, 2), round(before.state.tax - state.state.tax, 2))


def test_each_account_saves_what_a_whole_new_projection_saves():
    rows = {a.name: a for a in _dashboard().accounts}
    job, ira, hsa = rows["401(k) employee"], rows["Traditional IRA"], rows["HSA"]
    assert (job.marginal_fed_saved, job.marginal_state_saved) == _saving(other_income=-23500)
    assert (ira.marginal_fed_saved, ira.marginal_state_saved) == _saving(other_income=-7000)
    assert (hsa.marginal_fed_saved, hsa.marginal_state_saved) == (_saving(federal_only=8550)[0], 0)
    # One rate for all 23,500 would say 4,700: some of it saves only 10%.
    assert 2350 < job.marginal_fed_saved < 4700


def test_the_total_is_a_run_of_its_own():
    """The accounts together reach into the lower rate, so they save less than the rows added up. The two IRAs share one limit."""
    report = _dashboard(employee_401k=10000)
    federal = _saving(other_income=-13500 - 7000 - 8550)[0]
    state = _saving(other_income=-13500 - 7000)[1]
    assert (report.total_potential_fed_saved, report.total_potential_state_saved) == (federal, state)
    assert federal < sum(a.marginal_fed_saved for a in report.accounts)


@pytest.mark.parametrize("status", ["Single", "HoH", "mfj"])
def test_the_profile_may_spell_its_status_any_way(status):
    profile, law, start = {**PROFILE, "filing_status": status}, copy.deepcopy(LAW), _start()
    law["federal"]["filing_statuses"].setdefault("hoh", law["federal"]["filing_statuses"]["mfj"])
    start["meta"]["filing_status"] = status
    assert _dashboard(start, law=law, profile=profile).total_potential_fed_saved > 0


def test_a_deferral_is_never_more_than_the_pay():
    """20,000 of pay and 60,000 of other income: the unused limit of 23,500 cannot all come out of pay."""
    def report(pay, other):
        return _report(LAW, wages=pay, profile=PROFILE, other_income=other)
    before = report(20000, 60000)
    start = projected_result(before, PROFILE, LAST)
    after = report(20000, 60000 - start["form_1040"]["line_1z_total_wages"])
    dashboard = _dashboard(start, magi=80000)
    job = next(a for a in dashboard.accounts if a.name == "401(k) employee")
    assert job.marginal_fed_saved == round(before.federal.total_tax - after.federal.total_tax, 2)
    assert job.marginal_state_saved == round(before.state.tax - after.state.tax, 2)
    assert "Pay limits a 401(k) deferral" in rd.render_markdown(dashboard)
    assert "Pay limits a 401(k) deferral" not in rd.render_markdown(_dashboard())
    # A high earner has a base row and a catch-up row, and both come out of the same pay.
    rows = [dataclasses.replace(job, name=name, annual_limit=15000) for name in ("401(k) employee (base)", "401(k) catch-up (Roth/pre-tax)")]
    both = rd.price_dashboard(dataclasses.replace(dashboard, accounts=rows), start, PROFILE, LAW, DAY)
    assert (both.total_potential_fed_saved, both.total_potential_state_saved) == (job.marginal_fed_saved, job.marginal_state_saved)


def test_a_start_with_the_minimum_tax_says_that_it_is_held():
    start = _start()
    assert "stays as it is" not in rd.render_markdown(_dashboard(start))
    form = start["form_1040"]
    form["line_17_schedule2_part1"] = 900
    form["line_24_total_tax"] += 900
    text = rd.render_markdown(_dashboard(start))
    assert "The $900 on Form 1040 line 17 stays as it is" in text
    assert "Not worked out again: the alternative minimum tax" in text


def test_only_the_deductible_part_of_an_ira_counts():
    covered = copy.deepcopy(PROFILE)
    covered["flags"]["has_employer_retirement_plan"] = True
    plain = rd.build_dashboard(covered, {"tax_year": 2026, "retirement_ytd": YTD}, LAW, modified_agi=136000, tax_year=2026,
                               marginal_fed_rate=0, marginal_state_rate=0)
    row = next(a for a in rd.price_dashboard(plain, _start(), covered, LAW, DAY).accounts if a.name == "Traditional IRA")
    assert row.marginal_fed_saved == _saving(other_income=-3500)[0]


def test_roth_money_and_a_full_account_save_nothing():
    roth = next(a for a in _dashboard().accounts if a.name == "Roth IRA")
    assert (roth.remaining, roth.marginal_fed_saved, roth.marginal_state_saved) == (7000, 0, 0)
    rows = {a.name: a for a in _dashboard(employee_401k=23500, ira_roth=7000).accounts}
    assert rows["401(k) employee"].marginal_fed_saved == rows["Roth IRA"].marginal_fed_saved == 0
    assert _dashboard(employee_401k=23500, ira_roth=7000, hsa_employee=8550).total_potential_fed_saved == 0


def test_the_page_says_how_it_was_worked_out():
    text = rd.render_markdown(_dashboard())
    assert "BASED ON A PROJECTION" in text.split("## Per-account")[0]
    assert "worked out from the start file" in text and "already counts" in text
    assert "stays inside the" not in text and "Marginal rates" not in text


def test_a_start_that_cannot_be_priced_stops():
    start = _start()
    start["meta"]["tax_year"] = 2025
    with pytest.raises(rd.RetirementError, match="TY2025"):
        _dashboard(start)
    start = _start()
    start["meta"]["filing_status"] = "Single"
    with pytest.raises(rd.RetirementError, match="filing status"):
        _dashboard(start)
    law = copy.deepcopy(LAW)
    law["federal"]["filing_statuses"]["mfj"]["brackets"] = []
    with pytest.raises(rd.RetirementError, match="start file"):
        _dashboard(law=law, start=_start())


def _run(tmp_path, *more):
    for name, data in (("taxpayer_profile", PROFILE), ("projection_inputs", {"tax_year": 2026, "retirement_ytd": YTD}),
                       ("tax_law_2026", LAW), ("start", _start())):
        (tmp_path / f"{name}.json").write_text(json.dumps(data))
    return rd._main(["--profile", "taxpayer_profile.json", "--inputs", "projection_inputs.json", "--tax-law", "tax_law_2026.json",
                     "--workspace", str(tmp_path), "--year", "2026", "--magi", "66900", *more])


def test_the_command_takes_a_start_or_both_rates(tmp_path, capsys):
    assert _run(tmp_path, "--start", "start.json", "--json") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["priced_from_start"] is True and out["marginal_fed_rate"] is None
    assert out["projected"]["as_of"] and any("minimum tax" in note for note in out["pricing_notes"])
    assert out["total_potential_fed_saved"] == _dashboard().total_potential_fed_saved
    for args in ((), ("--marginal-fed", "0.2"), ("--start", "start.json", "--marginal-fed", "0.2")):
        assert _run(tmp_path, *args) == 1
        assert "--start" in capsys.readouterr().err
    assert _run(tmp_path, "--marginal-fed", "0.2", "--marginal-state", "0", "--json") == 0
    assert json.loads(capsys.readouterr().out)["priced_from_start"] is False
