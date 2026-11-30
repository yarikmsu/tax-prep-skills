"""TY2025 household elections from Publication 970 chapters 2 and 7."""

import datetime

import pytest

from agents.lib import education_plan
from agents.lib.tax_computations import compute_qtp_coordination
from evals.ca_filing_2025 import _brackets, read_json, run, seed_law, write_json


TODAY = datetime.date(2026, 2, 1)


def _student(name="first", expenses=8300, assistance=3100, *, credit=None, allocated=0,
             distribution=None, aotc=True, llc=True, on_return=True, scholarship=None):
    forms = []
    if distribution is not None:
        gross, earnings = distribution
        forms.append(dict(doc_id=f"qtp-{name}", use="postsecondary", recipient="beneficiary",
                          recipient_on_return=on_return, box_1=gross, box_2=earnings, box_3=gross - earnings))
    row = compute_qtp_coordination(
        qtp_qualified_expenses=expenses, credit_qualified_expenses=expenses, tax_free_assistance=assistance,
        credit=credit, credit_expenses_allocated=allocated, aotc_eligible=aotc, qtp_distributions=forms)
    row.update(student_id=name, llc_eligible=llc,
               aotc_qualified_expenses=expenses, llc_qualified_expenses=expenses)
    if scholarship is not None:
        row["scholarship"] = scholarship
    return row


def _case(rows, wages=39250, regular=2585, *, status="Single", year=2025):
    joint = status == "MFJ"
    on_return = sum(row["qtp_taxable_earnings_on_return"] + (
        row.get("scholarship", {}).get("included", 0) if row.get("scholarship", {}).get("recipient_on_return") else 0)
        for row in rows)
    agi = round(wages + on_return, 2)
    regular_limits = ((23850, 96950, 206700, 394600, 501050, 751600) if joint
                      else (11925, 48475, 103350, 197300, 250525, 626350))
    result = {
        "meta": {"tax_year": year, "filing_status": status},
        "form_1040": {"line_1z_total_wages": wages, "line_8_schedule1_other": on_return,
                      "line_11_agi": agi, "line_12_standard_deduction": 31500 if joint else 15750,
                      "line_16_tax": regular, "line_18_tax_plus_schedule2": regular,
                      "line_24_total_tax": regular, "line_29_refundable_aotc": 0,
                      "line_33_total_payments": 0},
        "form_8863": {"students": rows, "magi": agi, "credit_limit_worksheet": regular,
                      "nonrefundable_credit_schedule3_line3": 0, "refundable_aotc_line29": 0,
                      "no_refundable_aotc_checkbox": False},
    }
    profile = {"filing_status": status, "address": {"state": "FL"}, "flags": {"may_qualify_for_eic": False}}
    law = {"tax_year": year, "state": {"code": "FL", "type": "none"}, "federal": {
        "filing_statuses": {status.lower(): {"brackets": _brackets(regular_limits, (.10, .12, .22, .24, .32, .35, .37))}},
        "niit": {"threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}}}}
    return result, profile, law


def _compare(result, profile, law):
    return education_plan.build_education_plan(result, profile, law, law["tax_year"], name="school", today=TODAY)


@pytest.fixture
def california(tmp_path):
    seed_law(tmp_path)
    return read_json(tmp_path / "tax_law_2025.json")["state"]


def _state(result, profile, law, cfg, total):
    # FTB TY2025 Tax Table, single column. At-least 33,451/33,551/34,251/34,451/37,451.
    cfg["tax_table"]["rows"] = [
        {"min": lo, "max": lo + 100, "tax": {"single": amount}}
        for lo, amount in ((33451, 704), (33551, 708), (34251, 736), (34451, 744), (37451, 864))]
    cfg["itemized_phaseout"] = {"single": 252203, "mfj": 504411}
    status = result["meta"]["filing_status"]
    joint = status == "MFJ"
    if joint:
        # 2025 Schedule Y is twice the Schedule X bounds.
        cfg["brackets"] = _brackets(
            (22158, 52528, 82904, 115084, 145448, 742958, 891542, 1485906),
            (.01, .02, .04, .06, .08, .093, .103, .113, .123))
        cfg["standard_deduction"]["mfj"] = 11412
    law["state"] = cfg
    profile["address"]["state"] = "CA"
    result["california_540"] = {"ca_total_tax": total, "line_78": 250}
    result["state_planning_inputs"] = {
        "tax_year": 2025, "state": "CA", "filing_status": status, "residency": "full_year",
        "scope_confirmed": True, "income_treatment": {"other_income": "taxable"},
        "ca": {"additions": 0, "subtractions_except_ss": 0, "no_amt_preferences_confirmed": True,
               "itemized": {}, "personal_blind_senior_count": 2 if joint else 1, "dependent_count": 0},
    }


def _candidate(plan, credit, include=None):
    return next(c for c in plan["candidates"] if c["students"][0]["credit"] == credit
                and (include is None or c["students"][0]["scholarship_included"] == include))


def test_bill_flexible_scholarship_reprices_the_full_household(california):
    # Publication 970 ch. 2 Examples 2–3. The table line 16 rises from
    # 2585 to 3065, then the 2500 credit reduces the federal settlement to 565.
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 5600, "included": 0, "recipient_on_return": True})
    result, profile, law = _case([row])
    _state(result, profile, law, california, 551)  # 704 less 153 personal exemption.
    plan = _compare(result, profile, law)
    assert plan["ranked"], plan["limitations"]
    baseline, elected = _candidate(plan, None), _candidate(plan, "AOTC", 4000)
    assert elected["rank"] == 1
    assert elected["federal_settlement"] == 565
    assert baseline["federal_settlement"] - elected["federal_settlement"] == 2020
    assert (baseline["state_tax_before_credits"], elected["state_tax_before_credits"]) == (704, 864)
    assert elected["state_settlement"] - baseline["state_settlement"] == 160
    assert baseline["combined_settlement"] - elected["combined_settlement"] == 1860


def test_qtp_recipient_prices_credit_and_529_tax_together(california):
    # Pub. 970 ch. 7 Example 1 with single wages 39250. Use the exact
    # brackets for the federal anchor and the published CA table rows.
    row = _student(distribution=(5300, 950))
    result, profile, law = _case([row], regular=2583.65)
    _state(result, profile, law, california, 555)  # 708 less 153.
    plan = _compare(result, profile, law)
    assert plan["ranked"], plan["limitations"]
    prior, elected = _candidate(plan, None), _candidate(plan, "AOTC")
    assert (prior["qtp_taxable_earnings"], elected["qtp_taxable_earnings"]) == (17.92, 734.91)
    assert elected["federal_tax_before_credits"] == 2669.69
    assert elected["nonrefundable_education_credit"] == 1500
    assert elected["refundable_aotc"] == 1000
    assert round(prior["federal_settlement"] - elected["federal_settlement"], 2) == 2413.96
    assert (prior["state_tax_before_credits"], elected["state_tax_before_credits"]) == (708, 736)


def test_joint_aotc_phaseout_uses_new_magi(california):
    # $2,000 of extra earnings at 22% federal and 9.3% California.
    # AOTC at 167,000 MAGI is 2500 × (180000 − 167000)/20000 = 1625.
    row = _student(expenses=20000, assistance=0, distribution=(20000, 10000))
    result, profile, law = _case([row], wages=165000, regular=19198, status="MFJ")
    _state(result, profile, law, california, 6854.96)
    plan = _compare(result, profile, law)
    assert plan["ranked"], plan["limitations"]
    prior, elected = _candidate(plan, None), _candidate(plan, "AOTC")
    assert elected["magi"] == 167000
    assert elected["qtp_taxable_earnings"] == 2000
    assert elected["federal_tax_before_credits"] - prior["federal_tax_before_credits"] == 440
    assert elected["nonrefundable_education_credit"] + elected["refundable_aotc"] == 1625
    assert round(elected["state_tax"] - prior["state_tax"], 2) == 186
    assert round(prior["combined_settlement"] - elected["combined_settlement"], 2) == 999


def test_llc_pool_applies_once_to_two_students():
    rows = [_student(name, expenses=6000, assistance=0, aotc=False) for name in ("first", "second")]
    plan = _compare(*_case(rows))
    assert plan["ranked"]
    best = plan["candidates"][0]
    assert best["rank"] == 1
    assert [s["credit"] for s in best["students"]] == ["LLC", "LLC"]
    assert sum(s["credit_expenses_allocated"] for s in best["students"]) == 10000
    assert best["nonrefundable_education_credit"] == 2000


def test_qtp_income_changes_on_separate_return_unranked():
    row = _student(distribution=(5300, 950), on_return=False)
    plan = _compare(*_case([row]))
    assert not plan["ranked"]
    assert any("separate return" in reason for reason in plan["limitations"])
    assert all("rank" not in candidate for candidate in plan["candidates"])
    assert _candidate(plan, "AOTC")["students"][0]["qtp_taxable_earnings"] == 734.91


@pytest.mark.parametrize(("change", "message"), [
    ({"credit": ["AOTC", "LLC"]}, "select AOTC, LLC or no education credit"),
    ({"credit_expenses_allocated": 6000}, "exceeds adjusted credit expenses"),
    ({"qtp_adjusted_qualified_expenses": 5200}, "Recompute the recorded Form 8863 student worksheet"),
])
def test_reject_invalid_recorded_allocation(change, message):
    row = _student(credit="AOTC", allocated=4000)
    row.update(change)
    with pytest.raises(ValueError, match=message):
        _compare(*_case([row]))


def test_refuse_recorded_credits_that_differ_by_a_cent():
    args = _case([_student(credit="LLC", allocated=4000)])
    args[0]["form_8863"]["nonrefundable_credit_schedule3_line3"] = 799.99
    with pytest.raises(ValueError, match="does not reproduce Form 8863"):
        _compare(*args)


def test_recorded_refundable_aotc_is_replaced_in_the_settlement():
    result, profile, law = _case([_student(expenses=4000, assistance=0, credit="AOTC", allocated=4000)])
    result["form_8863"].update(nonrefundable_credit_schedule3_line3=1500, refundable_aotc_line29=1000)
    result["form_1040"].update(line_20_schedule3_line8=1500, line_24_total_tax=1085,
                              line_29_refundable_aotc=1000, line_33_total_payments=1500)
    plan = _compare(result, profile, law)
    assert plan["ranked"]
    assert _candidate(plan, "AOTC")["federal_settlement"] == -415
    assert _candidate(plan, None)["federal_settlement"] == 2085


@pytest.mark.parametrize(("flag", "reason"), [
    ("eic_unanswered", "Federal EIC"),
    ("eic_claimed", "Federal EIC"),
    ("caleitc", "California refundable"),
    ("penalty", "estimated-tax penalty"),
    ("niit", "NIIT threshold"),
    ("other_year", "TY2025 only"),
    ("state_missing", "State/local tax not modeled"),
    ("ctc_limit", "child tax credit is limited"),
])
def test_named_limits_keep_candidates_unranked(flag, reason):
    result, profile, law = _case([_student(distribution=(5300, 950))], year=2026 if flag == "other_year" else 2025)
    if flag == "eic_unanswered":
        profile["flags"]["may_qualify_for_eic"] = None
    if flag == "eic_claimed":
        result["form_1040"]["line_27_eic"] = 100
    if flag == "caleitc":
        result["california_540"] = {"line_75": 100}
    if flag == "penalty":
        result["form_1040"]["line_38_estimated_tax_penalty"] = 1
    if flag == "niit":
        law["federal"]["niit"]["threshold"]["single"] = 39500
    if flag == "state_missing":
        profile["address"]["state"] = "CA"
        law["state"] = {"code": "CA", "type": "graduated_income"}
    if flag == "ctc_limit":
        result["form_1040"]["line_19_ctc"] = 2200
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any(reason in message for message in plan["limitations"])
    assert all("rank" not in candidate for candidate in plan["candidates"])


def test_over_distribution_unranked():
    plan = _compare(*_case([_student(distribution=(9000, 950))]))
    assert not plan["ranked"]
    assert any("over-distribution" in problem for problem in plan["limitations"])


def test_scholarship_inclusion_on_separate_return_unranked():
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 5600, "included": 0, "recipient_on_return": False})
    plan = _compare(*_case([row]))
    assert not plan["ranked"]
    assert any("separate return" in problem for problem in plan["limitations"])


def test_cli_saves_separate_scenario_without_modifying_return(tmp_path):
    result, profile, law = _case([_student()])
    sources = {"result.json": result, "taxpayer_profile.json": profile, "tax_law_2025.json": law}
    for name, data in sources.items():
        write_json(tmp_path / name, data)
    before = {name: (tmp_path / name).read_bytes() for name in sources}
    output = run(tmp_path, "education_plan", "--year", "2025")
    assert "Combined settlement" in output
    path = tmp_path / "scenarios" / "education-plan.json"
    assert read_json(path)["schema"] == "tax-education-plan/v1"
    assert {name: (tmp_path / name).read_bytes() for name in sources} == before
