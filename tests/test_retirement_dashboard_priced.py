"""The savings of /tax-retirement, worked out from a return or a saved projection.

The expected saving is always two whole projections, before and after the money is paid in."""
import copy
import dataclasses
import datetime
import json
from pathlib import Path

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
       "plan_allows_after_tax_401k": False, "taxable_compensation": 70000}


def _limits():
    """The made-up law of the projection tests: 10% up to 20,000 and 20% over it, and California's own rates."""
    law, limits = _law(), _tax_law_2026()
    law["federal"].update({key: limits["federal"][key] for key in ("retirement_401k", "ira_limits", "hsa_limits")})
    return law | {key: limits[key] for key in ("retirement_conformity", "_sources")}


LAW = _limits()


def _start(**overrides):
    return projected_result(_report(LAW, wages=62000, profile=PROFILE, **overrides), PROFILE, LAST)


def _dashboard(start=None, magi=66900, law=LAW, profile=PROFILE, today=DAY, **ytd):
    return rd.price_dashboard(
        rd.build_dashboard(profile, {"tax_year": 2026, "retirement_ytd": {**YTD, **ytd}}, law, modified_agi=magi, tax_year=2026,
                           marginal_fed_rate=0, marginal_state_rate=0),
        start or _start(), profile, law, today)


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


def _rows(report):
    return {a.name: a for a in report.accounts}


def _job(amount):
    return _saving(other_income=-amount)


def _priced(row):
    return (row.marginal_fed_saved, row.marginal_state_saved)


def test_a_joint_deferral_comes_out_of_the_own_pay():
    """The start has the pay of both spouses, and only the primary's own pay can go into the primary's 401(k)."""
    report = _dashboard(taxable_compensation=10000, spouse_taxable_compensation=52000)
    assert _priced(_rows(report)["401(k) employee"]) == _job(10000)
    assert "Pay limits a 401(k) deferral" in rd.render_markdown(report)
    with pytest.raises(rd.RetirementError, match="taxable_compensation"):
        _dashboard(taxable_compensation=None)


def test_a_business_profit_is_not_pay():
    start = _start(self_employment_net=30000, business_owner_ss_wages=0)
    report = _dashboard(start, taxable_compensation=35000)
    counted = start["form_1040"]["line_8_schedule1_other"]
    assert f"{35000 - counted:,.0f} of own pay" in rd.render_markdown(report)


def test_the_money_for_an_ira_must_be_earned_and_still_there():
    """All of the pay goes into the 401(k), so nothing earned is left for an IRA beside it."""
    alone = _dashboard(taxable_compensation=15000, spouse_taxable_compensation=0, hsa_employee=8550)
    rows = _rows(alone)
    assert _priced(rows["Traditional IRA"]) == _saving(other_income=-7000)
    assert (alone.total_potential_fed_saved, alone.total_potential_state_saved) == _job(15000)
    assert "An IRA needs earned money" in rd.render_markdown(alone)
    part = _dashboard(taxable_compensation=15000, spouse_taxable_compensation=3000, hsa_employee=8550)
    assert part.total_potential_fed_saved == _saving(other_income=-18000)[0]
    # The 1,000 that is already in an IRA used some of the earned money too.
    paid = _dashboard(taxable_compensation=15000, spouse_taxable_compensation=3000, hsa_employee=8550, ira_roth=1000)
    assert paid.total_potential_fed_saved == _saving(other_income=-17000)[0]


def test_what_the_projection_already_plans_is_not_counted_again():
    planned = _start(ira_deduction=5000, hsa_deduction=8550)
    report = _dashboard(planned, ira_traditional=1000)
    rows = _rows(report)
    # 6,000 of the limit is left, and the projection holds 4,000 of it.
    before, after = _report(LAW, wages=62000, profile=PROFILE, ira_deduction=5000, hsa_deduction=8550), _report(
        LAW, wages=62000, profile=PROFILE, ira_deduction=7000, hsa_deduction=8550)
    assert rows["Traditional IRA"].marginal_fed_saved == round(before.federal.total_tax - after.federal.total_tax, 2) > 0
    assert _priced(rows["HSA"]) == (0, 0)
    assert "already counts" in rd.render_markdown(report)


def test_a_solo_401k_uses_the_same_limit():
    start = _start()
    start["schedule_se"] = {"projected_solo_401k": {"deferral": 15000, "catch_up": 0}}
    report = _dashboard(start)
    job = _rows(report)["401(k) employee"]
    assert _priced(job) == _job(8500)
    # A base row and a catch-up row take the 15,000 off once, not twice.
    rows = [dataclasses.replace(job, name=name, annual_limit=limit) for name, limit in (("401(k) employee (base)", 16000), ("401(k) catch-up (Roth/pre-tax)", 7500))]
    both = rd.price_dashboard(dataclasses.replace(report, accounts=rows), start, PROFILE, LAW, DAY)
    assert (both.total_potential_fed_saved, both.total_potential_state_saved) == _job(8500)


def test_the_template_that_setup_leaves_is_not_a_start():
    """Its zeros showed 0 saved for 18,500 more in a 401(k), so nobody would put the money in."""
    template = json.loads((Path(__file__).resolve().parents[1] / "agents/templates/result_template.json").read_text(encoding="utf-8"))
    template["meta"].update(tax_year=2026, filing_status="MFJ")
    with pytest.raises(rd.RetirementError, match="template's placeholder"):
        _dashboard(template, taxable_compensation=0, hsa_eligible_months=0, hsa_december_eligible=False)


def test_a_return_with_the_minimum_tax_is_refused():
    start = _start()
    start["form_6251"] = {"amt": 900}
    with pytest.raises(rd.RetirementError, match="minimum tax"):
        _dashboard(start)


@pytest.mark.parametrize("today, job, ira", [("2026-12-31", True, True), ("2027-01-01", False, True), ("2027-04-15", False, True), ("2027-04-16", False, False)])
def test_money_that_is_too_late_saves_nothing(today, job, ira):
    report = _dashboard(today=datetime.date.fromisoformat(today))
    rows = _rows(report)
    assert [rows[name].marginal_fed_saved > 0 for name in ("401(k) employee", "Traditional IRA", "HSA")] == [job, ira, ira]
    assert ("The last day for" in rd.render_markdown(report)) is not job
    assert (report.total_potential_fed_saved > 0) is ira


@pytest.mark.parametrize("start", [[1], {"meta": "2026"}, {"meta": {"tax_year": 2026}, "form_1040": 5}])
def test_a_start_of_the_wrong_shape_is_a_clean_stop(start):
    with pytest.raises(rd.RetirementError, match="start file"):
        _dashboard(start)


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


def _run(tmp_path, *more, ytd=YTD):
    for name, data in (("taxpayer_profile", PROFILE), ("projection_inputs", {"tax_year": 2026, "retirement_ytd": ytd}),
                       ("tax_law_2026", LAW), ("start", _start())):
        (tmp_path / f"{name}.json").write_text(json.dumps(data))
    return rd._main(["--profile", "taxpayer_profile.json", "--inputs", "projection_inputs.json", "--tax-law", "tax_law_2026.json",
                     "--workspace", str(tmp_path), "--year", "2026", "--magi", "66900", *more])


def _set_today(monkeypatch, day):
    monkeypatch.setattr(rd.datetime, "date", type("Day", (datetime.date,), {"today": classmethod(lambda cls: day)}))


@pytest.mark.parametrize("prices", [("--start", "start.json"), ("--marginal-fed", "0.2", "--marginal-state", "0")], ids=["start", "rates"])
@pytest.mark.parametrize("today, job, filing", [
    ("2026-12-31", True, True), ("2027-01-01", False, True), ("2027-04-15", False, True), ("2027-04-16", False, False)])
def test_the_page_shows_no_room_where_the_last_day_has_passed(tmp_path, capsys, monkeypatch, prices, today, job, filing):
    _set_today(monkeypatch, datetime.date.fromisoformat(today))
    ytd = {**YTD, "employee_401k": 4000, "plan_allows_after_tax_401k": True}
    assert _run(tmp_path, *prices, "--json", ytd=ytd) == 0
    out = json.loads(capsys.readouterr().out)
    rows = {row["name"]: row for row in out["accounts"]}
    expected = {"401(k) employee": job, "Mega Backdoor": job, "Traditional IRA": filing, "Roth IRA": filing, "HSA": filing}
    assert {name: row["remaining"] > 0 for name, row in rows.items()} == expected
    assert {name: not row["closed"] for name, row in rows.items()} == expected
    assert all(row["annual_limit"] > 0 for row in rows.values()) and rows["401(k) employee"]["ytd_contributed"] == 4000
    assert all(row["marginal_fed_saved"] == 0 for row in rows.values() if row["closed"])
    assert (out["total_remaining"] > 0) is filing and (out["total_potential_fed_saved"] > 0) is filing
    assert _run(tmp_path, *prices, ytd=ytd) == 0
    page = capsys.readouterr().out
    assert ("**Closed for 2026:** 401(k) employee, Mega Backdoor. The last day was 2026-12-31" in page) is not job
    assert ("Still open for 2026, until 2027-04-15: Traditional IRA, Roth IRA, HSA." in page) is ("Still open" in page) is (filing and not job)
    assert ("The last day was 2027-04-15" in page) is not filing


def test_too_much_paid_in_still_shows_after_the_last_day(tmp_path, capsys, monkeypatch):
    _set_today(monkeypatch, datetime.date(2027, 4, 16))
    ytd = {**YTD, "employee_401k": 90000, "ira_traditional": 7000, "ira_roth": 7000}
    assert _run(tmp_path, "--start", "start.json", "--json", ytd=ytd) == 0
    rows = {row["name"]: row for row in json.loads(capsys.readouterr().out)["accounts"]}
    assert rows["401(k) employee"]["over_contributed"] > 0 and rows["401(k) employee"]["remaining"] == 0
    assert all("corrective distribution required" in rows[name]["note"] for name in ("Traditional IRA", "Roth IRA"))


def test_a_closed_account_has_no_advice_to_pay_in():
    """At a high income both IRA rows point to a backdoor Roth."""
    covered = {**PROFILE, "flags": {**PROFILE["flags"], "has_employer_retirement_plan": True}}
    report = rd.build_dashboard(covered, {"tax_year": 2026, "retirement_ytd": YTD}, LAW, modified_agi=900000, tax_year=2026,
                                marginal_fed_rate=.2, marginal_state_rate=0)
    assert "backdoor" in rd.render_markdown(rd.close_accounts(report, datetime.date(2027, 4, 15)))
    closed = rd.close_accounts(report, datetime.date(2027, 4, 16))
    assert {a.note for a in closed.accounts} == {"Closed for 2026: the last day was 2026-12-31.", "Closed for 2026: the last day was 2027-04-15."}


def test_the_command_takes_a_start_or_both_rates(tmp_path, capsys, monkeypatch):
    # The command reads the clock: after December 31 no pay is left for a 401(k).
    _set_today(monkeypatch, DAY)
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
