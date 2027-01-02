"""/tax-retirement --person spouse: each spouse of a joint return has limits of their own."""
import dataclasses
import json
import re

import pytest

from agents.lib import retirement_dashboard as rd
from agents.lib.projection.exposure import projected_result
from tests.test_projected_california import LAST, _report
from tests.test_retirement_dashboard_priced import DAY, LAW, PROFILE, YTD, _rows, _set_today

NO_HSA = {**YTD, "hsa_coverage": "none", "hsa_eligible_months": None, "hsa_december_eligible": None, "taxable_compensation": None}
PRIMARY = {**YTD, "employee_401k": 23500, "ira_traditional": 7000, "taxable_compensation": 50000, "spouse_taxable_compensation": 12000}
SPOUSE = {**NO_HSA, "employee_401k": 1000}
COUPLE = {**PROFILE, "flags": {**PROFILE["flags"], "has_employer_retirement_plan": False, "has_employer_retirement_plan_spouse": False}}


def _build(person="spouse", profile=COUPLE, magi=66900, **blocks):
    inputs = {"tax_year": 2026, "retirement_ytd": PRIMARY, "spouse_retirement_ytd": SPOUSE, **blocks}
    return rd.build_dashboard(profile, inputs, LAW, modified_agi=magi, tax_year=2026, marginal_fed_rate=0.2, marginal_state_rate=0, person=person)


def _run(tmp_path, *more, spouse=SPOUSE, primary=PRIMARY, profile=COUPLE, **overrides):
    start = projected_result(_report(LAW, wages=62000, profile=profile, **overrides), profile, LAST)
    for name, data in (("profile", profile), ("inputs", {"tax_year": 2026, "retirement_ytd": primary, "spouse_retirement_ytd": spouse}),
                       ("law", LAW), ("start", start)):
        (tmp_path / f"{name}.json").write_text(json.dumps(data))
    return rd._main(["--profile", "profile.json", "--inputs", "inputs.json", "--tax-law", "law.json", "--start", "start.json",
                     "--workspace", str(tmp_path), "--year", "2026", "--magi", "66900", *more])


@pytest.mark.parametrize("magi", [66900, 130000, 240000, 400000])
@pytest.mark.parametrize("plans", [(True, False), (False, True), (True, True), (False, False)])
def test_the_page_of_the_spouse_is_the_page_of_a_couple_that_changed_places(plans, magi):
    def couple(first, second, plans):
        flags = {**COUPLE["flags"], "has_employer_retirement_plan": plans[0], "has_employer_retirement_plan_spouse": plans[1]}
        return {**COUPLE, "primary": {"dob": first}, "spouse": {"dob": second}, "flags": flags}
    flat = {"employee_401k": 0, "employer_match": 0}
    older, younger = {**NO_HSA, **flat, "taxable_compensation": 50000, "ira_roth": 500}, {**NO_HSA, **flat, "taxable_compensation": 12000}
    page = _build("spouse", couple("1990-03-01", "1974-03-01", plans), magi, retirement_ytd=younger, spouse_retirement_ytd=older)
    swapped = _build("primary", couple("1974-03-01", "1990-03-01", plans[::-1]), magi, retirement_ytd=older, spouse_retirement_ytd=younger)
    # Only the block that a note names is another one.
    assert page.accounts == [dataclasses.replace(a, note=a.note.replace("Provide retirement_ytd.", "Provide spouse_retirement_ytd.")) for a in swapped.accounts]
    assert _rows(page)["Traditional IRA"].annual_limit == 8000  # 50 and over: 7,000 + 1,000


@pytest.mark.parametrize("counted", [0, 7000])
def test_the_ira_of_the_spouse_saves_what_two_projections_say(tmp_path, capsys, monkeypatch, counted):
    """The primary's 7,000 is paid. A start file that counts it must not read as money that the spouse still plans to pay."""
    _set_today(monkeypatch, DAY)
    assert _run(tmp_path, "--person", "spouse", "--json", ira_deduction=counted) == 0
    out = json.loads(capsys.readouterr().out)
    before, after = (_report(LAW, wages=62000, profile=COUPLE, other_income=more, ira_deduction=counted) for more in (0, -7000))
    row = next(row for row in out["accounts"] if row["name"] == "Traditional IRA")
    assert row["marginal_fed_saved"] == round(before.federal.total_tax - after.federal.total_tax, 2) > 0
    assert out["person"] == "spouse"
    assert any("is read as what the other spouse has already paid in" in note for note in out["pricing_notes"]) is bool(counted)


def test_a_plan_over_what_the_other_spouse_paid_is_still_taken_off(tmp_path, capsys, monkeypatch):
    _set_today(monkeypatch, DAY)
    assert _run(tmp_path, "--person", "spouse", "--json", ira_deduction=14000) == 0
    row = next(row for row in json.loads(capsys.readouterr().out)["accounts"] if row["name"] == "Traditional IRA")
    assert row["marginal_fed_saved"] == 0 and row["remaining"] == 7000


def test_money_of_the_other_spouse_that_is_not_deductible_is_not_taken_for_it(tmp_path, capsys, monkeypatch):
    """Over the income limit the primary's 7,000 is not in the start file's deduction, so the 7,000 there is the spouse's own plan."""
    _set_today(monkeypatch, DAY)
    covered = {**COUPLE, "flags": {**COUPLE["flags"], "has_employer_retirement_plan": True}}
    assert _run(tmp_path, "--person", "spouse", "--json", "--magi", "200000", profile=covered, ira_deduction=7000,
                spouse={**SPOUSE, "employee_401k": 0}) == 0
    out = json.loads(capsys.readouterr().out)
    row = next(row for row in out["accounts"] if row["name"] == "Traditional IRA")
    assert row["marginal_fed_saved"] == 0 and "Non-deductible" not in row["note"]
    assert any("already counts $7,000 more for the Traditional IRA" in note for note in out["pricing_notes"])


@pytest.mark.parametrize("own, other, paid, limit", [(0, 9000, 7000, 2000), (0, 9000, 0, 7000), (3000, 9000, 7000, 5000), (0, 5000, 6000, 0), (50000, 0, 0, 7000)])
def test_one_pay_does_not_carry_two_iras(own, other, paid, limit):
    """Section 219(c)(1)(B)(ii): both spouses' pay, less the other's own IRA money."""
    page = _build(retirement_ytd={**PRIMARY, "ira_traditional": 0, "ira_roth": paid, "taxable_compensation": other, "spouse_taxable_compensation": own})
    assert _rows(page)["Traditional IRA"].annual_limit == limit
    assert page.own_compensation == own


@pytest.mark.parametrize("own, other, other_paid, own_paid, room", [
    (9000, 0, 7000, 0, 2000), (9000, 0, 7000, 1000, 1000), (9000, 0, 7000, 2000, 0), (9000, 3000, 7000, 0, 5000), (50000, 0, 7000, 0, 7000)])
def test_an_ira_of_the_higher_earner_leaves_the_pay_behind_the_other_one(own, other, other_paid, own_paid, room):
    """More would make too much of what the other spouse has already paid in."""
    page = _build(spouse_retirement_ytd={**SPOUSE, "ira_traditional": own_paid}, retirement_ytd={
        **PRIMARY, "ira_traditional": 0, "ira_roth": other_paid, "taxable_compensation": other, "spouse_taxable_compensation": own})
    assert _rows(page)["Traditional IRA"].remaining == _rows(page)["Roth IRA"].remaining == room
    assert _rows(page)["Traditional IRA"].pool_over_contributed == 0


@pytest.mark.parametrize("pay, deferred", [(9000, 20500), (30000, 0)])
def test_a_401k_and_an_ira_share_the_pay_that_the_other_ira_left(tmp_path, capsys, monkeypatch, pay, deferred):
    """The other spouse's 7,000 stands on this pay. With the 401(k) filled, less than 7,000 of it is left: no more IRA."""
    _set_today(monkeypatch, DAY)
    primary = {**PRIMARY, "ira_traditional": 0, "ira_roth": 7000, "taxable_compensation": 0, "spouse_taxable_compensation": pay}
    assert _run(tmp_path, "--person", "spouse", "--json", primary=primary, spouse={**SPOUSE, "employee_401k": deferred}) == 0
    out = json.loads(capsys.readouterr().out)
    job, ira = (next(row for row in out["accounts"] if row["name"] == name) for name in ("401(k) employee", "Traditional IRA"))
    assert out["couple_ira_left"] == pay - 7000
    assert ira["marginal_fed_saved"] > 0 and out["total_potential_fed_saved"] == job["marginal_fed_saved"] > 0


def test_two_empty_iras_name_the_pay_that_both_share():
    low = {**PRIMARY, "ira_traditional": 0, "taxable_compensation": 9000, "spouse_taxable_compensation": 0}
    for person in ("primary", "spouse"):
        page = _build(person, retirement_ytd=low)
        assert _rows(page)["Traditional IRA"].remaining == 7000
        assert "the pay of the couple: $9,000 more for the two pages together" in rd.render_markdown(page)
    assert "cannot take more than the pay of the couple." in rd.render_markdown(_build())


@pytest.mark.parametrize("person, deducts", [("spouse", "primary"), ("primary", "spouse")])
def test_plan_money_of_the_other_spouse_counts_as_a_plan_at_work(person, deducts):
    """Both flags say no plan. At 300,000 the plan of either spouse takes the deduction away."""
    blocks = {"primary": {**PRIMARY, "employee_401k": 0, "ira_traditional": 0}, "spouse": {**SPOUSE, "employee_401k": 0}}
    blocks[deducts] = {**blocks[deducts], "employee_401k": 5000}
    page = _build(person, magi=300000, retirement_ytd=blocks["primary"], spouse_retirement_ytd=blocks["spouse"])
    row = _rows(page)["Traditional IRA"]
    assert row.marginal_fed_saved == 0 and "your spouse put money into a 401(k)" in row.note
    flag = "has_employer_retirement_plan" + ("_spouse" if deducts == "spouse" else "")
    assert f"set `flags.{flag}` to true" in row.note


@pytest.mark.parametrize("payer", ["hsa_employee", "hsa_employer"])
def test_two_self_only_hsas_have_a_limit_each(tmp_path, capsys, monkeypatch, payer):
    _set_today(monkeypatch, DAY)
    own = {"hsa_coverage": "self_only", "hsa_eligible_months": 12, "hsa_december_eligible": True, payer: 1000}
    blocks = {"retirement_ytd": {**PRIMARY, **own}, "spouse_retirement_ytd": {**SPOUSE, **own}}
    one, two = (_rows(_build(who, **blocks))["HSA"] for who in ("primary", "spouse"))
    assert one.annual_limit == two.annual_limit > 0
    assert _run(tmp_path, "--person", "spouse", primary=blocks["retirement_ytd"], spouse=blocks["spouse_retirement_ytd"], hsa_deduction=2000) == 0
    assert "can hold HSA money of both spouses" in capsys.readouterr().out
    monthly = {**SPOUSE, "hsa_monthly_coverage": ["none"] * 11 + ["family"]}
    with pytest.raises(rd.RetirementError, match="two pages would offer it twice"):
        _build("primary", retirement_ytd={**PRIMARY, **own}, spouse_retirement_ytd=monthly)


@pytest.mark.parametrize("business", [0, 30000])
def test_the_page_says_that_nobody_named_the_owner_of_the_business(tmp_path, capsys, monkeypatch, business):
    _set_today(monkeypatch, DAY)
    more = {"self_employment_net": business, "business_owner_ss_wages": 0} if business else {}
    assert _run(tmp_path, "--person", "spouse", **more) == 0
    assert ("does not say whose business it is" in capsys.readouterr().out) is bool(business)


def test_the_pay_of_the_couple_is_asked_once():
    assert _build("spouse").own_compensation == 12000
    first = _build("primary", retirement_ytd={**PRIMARY, "spouse_taxable_compensation": None}, spouse_retirement_ytd={**SPOUSE, "taxable_compensation": 12000})
    assert first.household_compensation == 62000
    with pytest.raises(rd.RetirementError, match="are the same pay, and they differ"):
        _build("spouse", spouse_retirement_ytd={**SPOUSE, "taxable_compensation": 13000})


@pytest.mark.parametrize("change, words", [
    ({"spouse_retirement_ytd": None}, "needs projection_inputs.spouse_retirement_ytd"),
    ({"spouse_retirement_ytd": []}, "spouse_retirement_ytd must be a JSON object"),
    ({"spouse_retirement_ytd": {**SPOUSE, "hsa_coverage": "family"}}, "two pages would offer it twice"),
    ({"spouse_retirement_ytd": {**SPOUSE, "hsa_employer": 100}}, "two pages would offer it twice"),
    ({"spouse_retirement_ytd": {"taxable_compensation": 12000}}, "no employee_401k, ira_traditional, ira_roth"),
    ({"retirement_ytd": None, "spouse_retirement_ytd": {"taxable_compensation": 50000}}, "no employee_401k, ira_traditional, ira_roth"),
    ({"person": "primary", "spouse_retirement_ytd": {**SPOUSE, "ira_roth": None}}, "no ira_roth"),
    ({"profile": {**COUPLE, "filing_status": "Single"}}, "for a joint return"),
    ({"profile": {**COUPLE, "filing_status": "MFS", "flags": {**COUPLE["flags"], "lived_apart_from_spouse_all_year": True}}}, "for a joint return")])
def test_a_page_that_would_read_wrong_is_refused(change, words):
    with pytest.raises(rd.RetirementError, match=words):
        _build(**change)


def test_an_hsa_of_the_spouse_alone_stands_on_their_page():
    own = {**SPOUSE, "hsa_coverage": "self_only", "hsa_eligible_months": 12, "hsa_december_eligible": True}
    page = _build(retirement_ytd={**PRIMARY, "hsa_coverage": "none"}, spouse_retirement_ytd=own)
    assert _rows(page)["HSA"].annual_limit > 0 and "HSA" not in _rows(_build())


def test_the_page_says_whose_accounts_it_has(tmp_path, capsys, monkeypatch):
    _set_today(monkeypatch, DAY)

    def page(*more, **kwargs):
        assert _run(tmp_path, *more, **kwargs) == 0
        return capsys.readouterr().out
    alone = page(spouse=None)
    assert "covers one person: the primary" in alone and "fill `spouse_retirement_ytd`" in alone
    both = page()
    assert "covers one person: the primary" in both and "--person spouse" in both and "fill `spouse" not in both
    assert "covers the accounts of your spouse" in page("--person", "spouse")
    single = rd.render_markdown(dataclasses.replace(_build("primary"), filing_status="Single"))
    assert "covers one person" not in single


def test_a_message_names_the_block_of_the_spouse(tmp_path, capsys):
    open_plan = {**COUPLE, "flags": {**COUPLE["flags"], "has_employer_retirement_plan_spouse": None}}
    note = _rows(_build(profile=open_plan, magi=240000, spouse_retirement_ytd={**SPOUSE, "employee_401k": 0}))["Traditional IRA"].note
    assert "`flags.has_employer_retirement_plan_spouse`" in note
    no_pay = _build(retirement_ytd={**PRIMARY, "taxable_compensation": None, "spouse_taxable_compensation": None})
    assert " spouse_retirement_ytd.taxable_compensation" in _rows(no_pay)["Traditional IRA"].note
    assert _run(tmp_path, "--person", "spouse", spouse={**SPOUSE, "employee_401k": -1}) == 1
    assert "spouse_retirement_ytd.employee_401k" in capsys.readouterr().err
    for person in ("primary", "spouse"):
        assert _run(tmp_path, "--person", person, primary={**PRIMARY, "ira_roth": "7000"}) == 1
        assert re.match(r"ERROR: (projection_inputs\.)?retirement_ytd\.ira_roth", capsys.readouterr().err)
        assert _run(tmp_path, "--person", person, spouse={**SPOUSE, "ira_roth": "7000"}) == 1
        assert re.match(r"ERROR: (projection_inputs\.)?spouse_retirement_ytd\.ira_roth", capsys.readouterr().err)
    assert _run(tmp_path, "--person", "spouse", spouse=None) == 1
    assert "fields as projection_inputs.retirement_ytd. Without" in capsys.readouterr().err
    page = rd.render_markdown(_build())
    assert "`flags.has_employer_retirement_plan` for the primary" in page and "`flags.has_employer_retirement_plan_spouse` for the spouse" in page
    assert _run(tmp_path, "--person", "spouse", primary={**PRIMARY, "employer_match": -1}) == 1
    assert "ERROR: retirement_ytd.employer_match" in capsys.readouterr().err
    assert _run(tmp_path, "--person", "spouse", spouse={**SPOUSE, "taxable_compensation": 1}) == 1
    assert "ERROR: projection_inputs.spouse_retirement_ytd.taxable_compensation and" in capsys.readouterr().err
    assert _run(tmp_path, "--person", "spouse", primary={**PRIMARY, "spouse_taxable_compensation": None}) == 1
    assert "needs spouse_retirement_ytd.taxable_compensation" in capsys.readouterr().err
