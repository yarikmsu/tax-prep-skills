"""TY2025 household elections from Publication 970 chapters 2 and 7."""

import datetime
import json
import os
import stat

import pytest

from agents.lib import education_plan
from agents.lib.tax_computations import compute_bracket_tax, compute_education_credits, compute_qtp_coordination
from evals.ca_filing_2025 import _brackets, read_json, run, seed_law, write_json


TODAY = datetime.date(2026, 2, 1)


def _student(name="first", expenses=8300, assistance=3100, *, credit=None, allocated=0,
             distribution=None, aotc=True, llc=True, on_return=True, scholarship=None,
             credit_on_return=None, claimant_on_return=True):
    forms = []
    if distribution is not None:
        gross, earnings = distribution
        forms.append(dict(doc_id=f"qtp-{name}", use="postsecondary", recipient="beneficiary",
                          recipient_on_return=on_return, box_1=gross, box_2=earnings, box_3=gross - earnings,
                          box_7_code=None))
    row = compute_qtp_coordination(
        qtp_qualified_expenses=expenses, credit_qualified_expenses=expenses, tax_free_assistance=assistance,
        credit=credit, credit_expenses_allocated=allocated,
        credit_on_return=(credit is not None if credit_on_return is None else credit_on_return),
        aotc_eligible=aotc, qtp_distributions=forms)
    row.update(student_id=name, llc_eligible=llc, credit_claimant_on_return=claimant_on_return,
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
    credits = compute_education_credits(agi, status, rows, regular)
    nonref = credits["nonrefundable_credit"]
    refund = credits["refundable_aotc"]
    result = {
        "meta": {"tax_year": year, "filing_status": status},
        "form_1040": {"line_1z_total_wages": wages, "line_8_schedule1_other": on_return,
                      "line_11_agi": agi, "line_12_standard_deduction": 31500 if joint else 15750,
                      "line_16_tax": regular, "line_18_tax_plus_schedule2": regular,
                      "line_20_schedule3_line8": nonref, "line_24_total_tax": round(regular - nonref, 2),
                      "line_29_refundable_aotc": refund, "line_33_total_payments": refund},
        "form_8863": {"students": rows, "magi": agi, "credit_limit_worksheet": regular,
                      "aotc_tentative": credits["aotc_tentative"], "llc_tentative": credits["llc_tentative"],
                      "nonrefundable_credit_schedule3_line3": nonref, "refundable_aotc_line29": refund,
                      "no_refundable_aotc_checkbox": False},
    }
    profile = {"filing_status": status, "address": {"state": "FL"}, "flags": {"may_qualify_for_eic": False},
               "ca_exemptions": {"primary_can_be_claimed": False, "spouse_can_be_claimed": False}}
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


# FTB TY2025 Tax Table, single column, at least 23,251/33,451/33,551/34,251/34,451/37,451.
_PUBLISHED_CA_ROWS = {23251: 355, 33451: 704, 33551: 708, 34251: 736, 34451: 744, 37451: 864}


def _ca_table_rows(brackets):
    # FTB prints the bracket tax at each $100 row's midpoint, to the dollar.
    rows = [{"min": lo, "max": lo + 100,
             "tax": {"single": int(compute_bracket_tax(lo + 50, brackets)[0] + 0.5)}}
            for lo in range(20051, 100051, 100)]
    assert {row["min"]: row["tax"]["single"] for row in rows
            if row["min"] in _PUBLISHED_CA_ROWS} == _PUBLISHED_CA_ROWS
    return rows


def _state(result, profile, law, cfg, total):
    cfg["tax_table"]["rows"] = _ca_table_rows(cfg["brackets"])
    cfg["caleitc"] = {"income_limit": 32901, "investment_income_limit": 4814}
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
    result["california_540"] = {"ca_total_tax": total, "ca_amount_owed": round(total - 250, 2),
                                "ca_refund": 0, "line_78": 250}
    result["state_planning_inputs"] = {
        "tax_year": 2025, "state": "CA", "filing_status": status, "residency": "full_year",
        "scope_confirmed": True, "income_treatment": {"other_income": "taxable"},
        "ca": {"additions": 0, "subtractions_except_ss": 0, "no_amt_preferences_confirmed": True,
               "itemized": {}, "personal_blind_senior_count": 2 if joint else 1, "dependent_count": 0},
    }


def _candidate(plan, credit, include=None, allocated=None):
    # Without an allocation, the candidate that allocates the most expenses.
    matches = [c for c in plan["candidates"] if c["students"][0]["credit"] == credit
               and (include is None or c["students"][0]["scholarship_included"] == include)
               and (allocated is None or c["students"][0]["credit_expenses_allocated"] == allocated)]
    return max(matches, key=lambda c: (c["students"][0]["credit_expenses_allocated"], c["baseline"]))


def test_bill_flexible_scholarship_reprices_the_full_household(california):
    # Publication 970 ch. 2 Examples 2–3. The table line 16 rises from
    # 2585 to 3065, then the 2500 credit reduces the federal settlement to 565.
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 4400, "included": 0, "recipient_on_return": True})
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


def test_held_schedule_1_adjustments_leave_an_income_change_unranked():
    # Student-loan interest (§221) and an IRA deduction (§219(g)) phase out as
    # MAGI rises, and the keystone holds them fixed. The keystone now carries
    # them, so its line 10 matches the return's and only held_adjustments
    # still shows they are there.
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 4400, "included": 0, "recipient_on_return": True})
    result, profile, law = _case([row], wages=41750)
    result["form_1040"]["line_10_adjustments"] = 2500
    result["form_1040"]["line_11_agi"] -= 2500
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert ("Federal Schedule 1 adjustments beyond the modeled self-employment "
            "deduction are held") in plan["limitations"]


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
    args = _case([_student(credit="AOTC", allocated=4000)])
    args[0]["form_8863"]["students"] = [row]
    with pytest.raises(ValueError, match=message):
        _compare(*args)


def test_refuse_recorded_credits_that_differ_by_a_cent():
    args = _case([_student(credit="LLC", allocated=4000)])
    args[0]["form_8863"]["nonrefundable_credit_schedule3_line3"] = 799.99
    with pytest.raises(ValueError, match="does not reproduce Form 8863"):
        _compare(*args)


def test_recorded_refundable_aotc_is_replaced_in_the_settlement():
    result, profile, law = _case([_student(expenses=4000, assistance=0, credit="AOTC", allocated=4000)])
    result["form_8863"].update(nonrefundable_credit_schedule3_line3=1500, refundable_aotc_line29=1000)
    result["form_1040"].update(line_20_schedule3_line8=1500, line_24_total_tax=1085,
                              line_29_refundable_aotc=1000, line_25d_total_withholding=500, line_33_total_payments=1500)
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
    ("ptc", "Premium Tax Credit"),
    ("amt", "alternative minimum tax"),
    ("schedule_1a", "Schedule 1-A"),
    ("energy_credit", "Form 5695"),
])
def test_named_limits_keep_candidates_unranked(flag, reason, california):
    result, profile, law = _case([_student(distribution=(5300, 950))], year=2026 if flag == "other_year" else 2025)
    if flag == "eic_unanswered":
        profile["flags"]["may_qualify_for_eic"] = None
    if flag == "eic_claimed":
        result["form_1040"].update(line_27_eic=100, line_33_total_payments=100)
    if flag == "caleitc":
        _state(result, profile, law, california, 555)
        result["california_540"].update(line_75=100, line_78=350, ca_amount_owed=205)
    if flag == "penalty":
        result["form_1040"]["line_38_estimated_tax_penalty"] = 1
    if flag == "niit":
        law["federal"]["niit"]["threshold"]["single"] = 39500
    if flag == "state_missing":
        profile["address"]["state"] = "CA"
        law["state"] = {"code": "CA", "type": "graduated_income"}
    if flag == "ctc_limit":
        result["form_1040"].update(line_19_ctc=2200, line_24_total_tax=385)
    if flag == "ptc":
        profile["flags"].update(has_marketplace_insurance=True, claims_premium_tax_credit=True)
    if flag == "amt":
        result["form_1040"].update(line_17_schedule2_part1=100, line_18_tax_plus_schedule2=2685, line_24_total_tax=2685)
        result["form_8863"]["credit_limit_worksheet"] = 2685
    if flag == "schedule_1a":
        result["form_1040"]["line_13b_schedule_1a_deductions"] = 100
    if flag == "energy_credit":
        # 828 of regular tax at 24,000 wages is fully used by the AOTC.
        # Dropping the AOTC could free tax for an energy credit recorded at zero.
        row = _student(expenses=4000, assistance=0, credit="AOTC", allocated=4000)
        result, profile, law = _case([row], wages=24000, regular=828)
        profile["flags"]["has_energy_credits"] = True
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
    result, profile, law = _case([_student("private-label", distribution=(5300, 950))])
    sources = {"result.json": result, "taxpayer_profile.json": profile, "tax_law_2025.json": law}
    for name, data in sources.items():
        write_json(tmp_path / name, data)
    before = {name: (tmp_path / name).read_bytes() for name in sources}
    output = run(tmp_path, "education_plan", "--year", "2025")
    assert "Combined settlement" in output
    path = tmp_path / "scenarios" / "education-plan.json"
    saved = read_json(path)
    assert saved["schema"] == "tax-education-plan/v1"
    assert saved["candidates"][0]["students"][0]["student_number"] == 1
    assert "private-label" not in json.dumps(saved)
    assert "private-label" not in output
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    assert {name: (tmp_path / name).read_bytes() for name in sources} == before



def test_off_return_credit_keeps_its_expense_allocation_and_cannot_rank():
    row = _student(credit="AOTC", allocated=4000, distribution=(5300, 950), credit_on_return=False)
    plan = _compare(*_case([row]))
    recorded = next(item for item in plan["candidates"] if item["baseline"])
    assert recorded["students"][0]["credit_expenses_allocated"] == 4000
    assert recorded["students"][0]["credit_on_return"] is False
    assert recorded["qtp_taxable_earnings"] == 734.91
    assert recorded["refundable_aotc"] == 0
    assert not plan["ranked"]
    assert any("education credit" in reason and "separate return" in reason for reason in plan["limitations"])


def test_ca_family_credits_possible_even_at_zero_claimed(california):
    result, profile, law = _case([_student()], wages=29000, regular=1370.25)
    _state(result, profile, law, california, 202)
    result["california_540"].update(ca_total_tax=202, ca_refund=48, ca_amount_owed=0, line_75=0)
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any("California refundable family credits" in reason for reason in plan["limitations"])
    assert _candidate(plan, None)["state_tax"] == 202, plan["limitations"]


def test_refuses_same_recorded_credit_with_inconsistent_line24():
    result, profile, law = _case([_student(credit="AOTC", allocated=4000)])
    result["form_1040"]["line_24_total_tax"] += 1500
    with pytest.raises(ValueError, match="Form 1040 line 24"):
        _compare(result, profile, law)


def test_refuses_unreconciled_payment_total():
    result, profile, law = _case([_student(credit="AOTC", allocated=4000)])
    result["form_1040"]["line_33_total_payments"] += 10
    with pytest.raises(ValueError, match="Form 1040 line 33"):
        _compare(result, profile, law)


def test_refuses_recorded_magi_below_agi():
    result, profile, law = _case([_student()])
    result["form_8863"]["magi"] -= 1
    with pytest.raises(ValueError, match="MAGI"):
        _compare(result, profile, law)


@pytest.mark.parametrize("source", ["return", "cache"])
def test_malformed_stored_year_is_not_echoed(source):
    result, profile, law = _case([_student()])
    container = result["meta"] if source == "return" else law
    container["tax_year"] = "private input label"
    with pytest.raises(ValueError, match="must match the requested tax year") as error:
        education_plan.build_education_plan(result, profile, law, 2025, name="school", today=TODAY)
    assert "private input label" not in str(error.value)


def test_ca_settlement_includes_fixed_use_tax_and_contributions(california):
    result, profile, law = _case([_student()])
    _state(result, profile, law, california, 551)
    result["california_540"].update(line_91=20, line_110=10, line_112=5, ca_amount_owed=336)
    plan = _compare(result, profile, law)
    assert plan["ranked"], plan["limitations"]
    assert _candidate(plan, None)["state_settlement"] == 336


def test_no_candidate_claims_phased_out_credit():
    row = _student(expenses=20000, assistance=0, distribution=(20000, 10000))
    plan = _compare(*_case([row], wages=89000, regular=10600))
    assert all(candidate["students"][0]["credit"] is None for candidate in plan["candidates"])



def test_refuses_recorded_nonzero_allocation_to_a_phased_out_credit():
    row = _student(expenses=20000, assistance=0, credit="AOTC", allocated=4000, distribution=(20000, 10000))
    with pytest.raises(ValueError, match="fully phased out"):
        _compare(*_case([row], wages=89000, regular=10600))


def test_other_nonrefundable_credit_can_be_limited_by_education_credit():
    result, profile, law = _case([_student(expenses=4000, assistance=0)])
    result["form_1040"].update(line_20_schedule3_line8=2000, line_24_total_tax=585)
    plan = _compare(result, profile, law)
    elected = _candidate(plan, "AOTC")
    assert not plan["ranked"]
    assert any("other nonrefundable credits" in reason for reason in plan["limitations"])
    assert elected["federal_tax"] == 0


def test_worksheet_cannot_reserve_less_tax_than_committed_foreign_tax_credit():
    result, profile, law = _case([_student()])
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=100, line_20_schedule3_line8=100,
                              line_24_total_tax=2485)
    with pytest.raises(ValueError, match="Credit Limit Worksheet"):
        _compare(result, profile, law)



def test_recorded_mixed_household_includes_student_without_qtp():
    parent = _student(expenses=6000, assistance=0, distribution=(6000, 1500), llc=False)
    other = _student("second", expenses=6000, assistance=0, aotc=False)
    plan = _compare(*_case([parent, other]))
    assert plan["ranked"]
    assert any([student["credit"] for student in candidate["students"]] == ["AOTC", "LLC"]
               for candidate in plan["candidates"])



@pytest.mark.parametrize(("state", "section", "use_tax_field"), [
    ("NY", "new_york_it201", "line_59_sales_or_use_tax"),
    ("NC", "north_carolina_d400", "line_18_use_tax"),
])
def test_known_state_needs_the_reviewed_use_tax_answer(state, section, use_tax_field):
    from tests.test_state_planning import case as state_case

    result, profile, law = _case([_student(distribution=(5300, 950))],
                                  wages=59982.08, status="MFJ", regular=2943)
    state_return, state_law = state_case(state)
    result.update({key: state_return[key] for key in (section, "state_planning_inputs")})
    law["state"] = state_law["state"]
    profile["address"]["state"] = state
    result[section].update({use_tax_field: None, "line_23": 0, "line_76_total_payments": 0})
    if state == "NY":
        result[section].update(line_46_total_state_tax=result[section]["line_60_total_taxes"],
                               line_58_total_city_and_yonkers=0)
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert all(candidate["state_tax"] is not None and candidate["state_settlement"] is None
               for candidate in plan["candidates"])


def test_new_york_income_sensitive_refundable_credit_keeps_candidates_unranked():
    from tests.test_state_planning import case as state_case

    result, profile, law = _case([_student(distribution=(5300, 950))],
                                  wages=59982.08, status="MFJ", regular=2943)
    state_return, state_law = state_case("NY")
    result.update({key: state_return[key] for key in ("new_york_it201", "state_planning_inputs")})
    law["state"] = state_law["state"]
    profile["address"]["state"] = "NY"
    result["new_york_it201"].update(line_76_total_payments=100,
                                    refundable_credits_and_payments={"line_65_earned_income": 100})
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert "New York refundable credits may change" in plan["limitations"]
    assert _candidate(plan, "AOTC")["state_settlement"] is not None



def test_unclaimed_credit_requires_reviewed_claimant():
    row = _student()
    del row["credit_claimant_on_return"]
    with pytest.raises(ValueError, match="claimant"):
        _compare(*_case([row]))


def test_candidate_for_separate_claimant_cannot_rank_when_initial_credit_is_unclaimed():
    row = _student(claimant_on_return=False)
    plan = _compare(*_case([row]))
    assert not plan["ranked"]
    assert any("education credit" in reason and "separate return" in reason for reason in plan["limitations"])
    assert _candidate(plan, "AOTC")["refundable_aotc"] == 0


def test_cli_refuses_to_replace_a_custom_baseline_with_the_scenario(tmp_path):
    result, profile, law = _case([_student()])
    scenario_dir = tmp_path / "scenarios"
    scenario_dir.mkdir(mode=0o700)
    baseline = scenario_dir / "education-plan.json"
    write_json(baseline, result)
    write_json(tmp_path / "taxpayer_profile.json", profile)
    write_json(tmp_path / "tax_law_2025.json", law)
    original = baseline.read_bytes()
    error = run(tmp_path, "education_plan", "--year", "2025",
                "--result", "scenarios/education-plan.json", expected=2)
    assert "baseline" in error
    assert baseline.read_bytes() == original



def test_new_york_529_taxability_requires_its_own_worksheet():
    from tests.test_state_planning import case as state_case

    result, profile, law = _case([_student(distribution=(5300, 950))],
                                  wages=59982.08, status="MFJ", regular=2943)
    state_return, state_law = state_case("NY")
    result.update({key: state_return[key] for key in ("new_york_it201", "state_planning_inputs")})
    law["state"] = state_law["state"]
    profile["address"]["state"] = "NY"
    result["new_york_it201"]["line_76_total_payments"] = 0
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any("IT-201 line 30" in reason for reason in plan["limitations"])
    assert _candidate(plan, "AOTC")["state_settlement"] is not None


def test_california_coverage_penalty_can_change_from_zero(california):
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 4400, "included": 0, "recipient_on_return": True})
    result, profile, law = _case([row])
    _state(result, profile, law, california, 551)
    profile["flags"]["ca_has_coverage_penalty"] = True
    result["california_540"]["line_92"] = 0
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any("California coverage penalty" in reason for reason in plan["limitations"])


def _federal_tax(wages, deduction=15750):
    brackets = [{"min": 0, "max": 11925, "rate": .10}, {"min": 11925, "max": 48475, "rate": .12},
                {"min": 48475, "max": 103350, "rate": .22}]
    return round(compute_bracket_tax(wages - deduction, brackets)[0], 2)


def test_scholarship_inclusion_stops_at_the_first_aotc_tier_when_tax_costs_more(california):
    # Single, 70,000 of wages: 22% federal plus 8% California exceeds the
    # AOTC's 25% second tier, so including 2,000 beats including 4,000.
    # The extra 2,000 adds 500 of credit and 440 + 160 of tax.
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 4400, "included": 0, "recipient_on_return": True})
    result, profile, law = _case([row], wages=70000, regular=_federal_tax(70000))
    # CA taxable 64,294 is in the row at least 64,251; less the 153 exemption credit.
    _state(result, profile, law, california, 2528 - 153)
    plan = _compare(result, profile, law)
    assert plan["ranked"], plan["limitations"]
    tier, full = _candidate(plan, "AOTC", 2000), _candidate(plan, "AOTC", 4000)
    assert tier["rank"] == 1
    assert (tier["nonrefundable_education_credit"] + tier["refundable_aotc"],
            full["nonrefundable_education_credit"] + full["refundable_aotc"]) == (2000, 2500)
    assert full["combined_settlement"] - tier["combined_settlement"] == 100


def test_partial_scholarship_inclusion_is_offered_when_it_cannot_reach_a_tier():
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 1500, "included": 0, "recipient_on_return": True})
    plan = _compare(*_case([row]))
    assert _candidate(plan, "AOTC", 1500)["students"][0]["credit_expenses_allocated"] == 1500


def test_credit_allocations_include_each_tier_and_the_expenses_a_529_does_not_pay():
    row = _student(expenses=10000, assistance=0, distribution=(8000, 4000))
    plan = _compare(*_case([row]))
    offered = {(c["students"][0]["credit"], c["students"][0]["credit_expenses_allocated"])
               for c in plan["candidates"]}
    assert {("AOTC", 2000), ("AOTC", 4000), ("LLC", 2000), ("LLC", 10000)} <= offered


def test_llc_pool_goes_first_to_expenses_that_leave_separate_returns_unchanged():
    own = _student("own-return", expenses=8000, assistance=0, aotc=False,
                   distribution=(8000, 2000), on_return=False)
    other = _student("second", expenses=8000, assistance=0, aotc=False)
    plan = _compare(*_case([own, other]))
    both = next(c for c in plan["candidates"] if [s["credit"] for s in c["students"]] == ["LLC", "LLC"])
    assert [s["credit_expenses_allocated"] for s in both["students"]] == [2000, 8000]


@pytest.mark.parametrize("credit", ["dependent_care", "saver"])
def test_agi_sensitive_credits_keep_candidates_unranked(credit):
    result, profile, law = _case([_student(distribution=(5300, 950))])
    if credit == "dependent_care":
        profile["flags"]["has_dependent_care"] = True
    else:
        # A recorded 100 saver's credit, after the education credit.
        result["form_1040"].update(line_20_schedule3_line8=100, line_24_total_tax=2485)
        result["form_8863"]["credit_limit_prior_credits"] = 0
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any("held at their recorded amounts" in reason for reason in plan["limitations"])


def test_a_simplified_foreign_tax_credit_does_not_move_with_agi():
    row = _student(distribution=(5300, 950))
    result, profile, law = _case([row])
    credits = compute_education_credits(result["form_1040"]["line_11_agi"], "Single", [row], 2485)
    result["form_8863"].update(credit_limit_worksheet=2485, credit_limit_prior_credits=100)
    result["form_1040"].update(schedule_3_line_1_foreign_tax_credit=100, line_20_schedule3_line8=100,
                              line_24_total_tax=2485)
    result["form_1116_ftc"] = {"method": "simplified"}
    assert credits["nonrefundable_credit"] == 0
    plan = _compare(result, profile, law)
    assert not any("held at their recorded amounts" in reason for reason in plan["limitations"])
    result["form_1116_ftc"]["method"] = "form_1116"
    assert any("held at their recorded amounts" in reason for reason in _compare(result, profile, law)["limitations"])


@pytest.mark.parametrize("later", ["has_ev_purchase", "has_adoption_expenses", "form_8801"])
def test_tax_freed_for_any_later_limited_credit_keeps_candidates_unranked(later):
    row = _student(expenses=4000, assistance=0, credit="AOTC", allocated=4000)
    result, profile, law = _case([row], wages=24000, regular=828)
    if later == "form_8801":
        result["form_6251"] = {"form_8801_carryforward": 300}
    else:
        profile["flags"][later] = True
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any("later credits" in reason for reason in plan["limitations"])


def test_later_credit_flags_do_not_matter_while_tax_is_left_over():
    profile_flags = {"has_energy_credits": True, "has_ev_purchase": True}
    result, profile, law = _case([_student(distribution=(5300, 950))])
    profile["flags"].update(profile_flags)
    plan = _compare(result, profile, law)
    assert plan["ranked"], plan["limitations"]


@pytest.mark.parametrize(("answer", "reason"), [
    (True, "can be claimed as a dependent has a standard deduction"),
    (None, "Answer whether each filer can be claimed"),
])
def test_dependent_filer_income_changes_keep_candidates_unranked(answer, reason):
    row = _student(expenses=5600, assistance=5600, scholarship={
        "flexible_total": 4400, "included": 0, "recipient_on_return": True})
    result, profile, law = _case([row])
    profile["ca_exemptions"]["primary_can_be_claimed"] = answer
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    assert any(reason in message for message in plan["limitations"])


def test_new_york_other_penalties_come_out_of_the_overpayment_applied_forward():
    from tests.test_state_planning import case as state_case

    result, profile, law = _case([_student(distribution=(5300, 950))],
                                  wages=59982.08, status="MFJ", regular=2943)
    state_return, state_law = state_case("NY")
    result.update({key: state_return[key] for key in ("new_york_it201", "state_planning_inputs")})
    law["state"] = state_law["state"]
    profile["address"]["state"] = "NY"
    ny = result["new_york_it201"]
    tax = _compare(result, profile, law)["candidates"][0]["state_tax"]
    for key in ("line_80_amount_owed", "line_78_refund"):
        ny.pop(key, None)
    ny.update(line_76_total_payments=round(tax + 400, 2), line_79_applied_forward=300, line_82_other_penalties=150)
    plan = _compare(result, profile, law)
    assert "The state disposition of overpayment may change" in plan["limitations"]


def test_report_notes_disclose_the_tier_search_tax_table_and_aotc_years():
    plan = _compare(*_case([_student(distribution=(5300, 950))]))
    notes = " ".join(plan["notes"])
    assert "Tax Table" in notes and "credit tier" in notes and "four AOTC years" in notes
    text = education_plan.render_markdown({**plan, "limitations": ["Rework the worksheet."]})
    assert "- Rework the worksheet.\n" in text + "\n" and ".." not in text


def test_markdown_lists_the_best_candidates_and_the_recorded_election():
    rows = [_student(name, expenses=12000, assistance=3000, distribution=(6000, 1500), scholarship={
        "flexible_total": 2500, "included": 0, "recipient_on_return": True}) for name in "abc"]
    plan = _compare(*_case(rows, wages=60000, status="MFJ", regular=2943))
    assert plan["ranked"], plan["limitations"]
    text = education_plan.render_markdown(plan)
    table = [line for line in text.splitlines() if line.startswith("| ") and "---" not in line][1:]
    recorded = next(candidate for candidate in plan["candidates"] if candidate["baseline"])
    assert len(table) == 16 and recorded["rank"] > 15 and "(recorded)" in table[-1]
    assert f"{len(plan['candidates']) - 16} more candidates are in scenarios/school.json." in text


def test_pooled_llc_includes_only_the_scholarship_its_allocation_uses():
    # The first student takes 7,000 of the 10,000 LLC pool; the second
    # needs only 3,000 of their 5,000 flexible scholarship to use the rest.
    # Each 1,000 included costs 120 at 12% and adds 200 of credit.
    first = _student("a", expenses=7000, assistance=0, aotc=False)
    second = _student("b", expenses=5000, assistance=5000, aotc=False, scholarship={
        "flexible_total": 5000, "included": 0, "recipient_on_return": True})
    plan = _compare(*_case([first, second], regular=_federal_tax(39250)))
    assert plan["ranked"], plan["limitations"]
    best = plan["candidates"][0]
    assert [(s["credit"], s["credit_expenses_allocated"], s["scholarship_included"]) for s in best["students"]] == [
        ("LLC", 7000, 0), ("LLC", 3000, 3000)]
    unpooled = next(c for c in plan["candidates"] if [s["credit"] for s in c["students"]] == ["LLC", None])
    assert round(unpooled["federal_settlement"] - best["federal_settlement"], 2) == 240
    assert not any(s["scholarship_included"] > s["credit_expenses_allocated"]
                   for c in plan["candidates"] for s in c["students"] if s["credit"] == "LLC")


def test_unranked_table_lists_the_lowest_estimated_settlements():
    rows = [_student(name, expenses=12000, assistance=3000, distribution=(6000, 1500), scholarship={
        "flexible_total": 2500, "included": 0, "recipient_on_return": True}) for name in "abc"]
    result, profile, law = _case(rows, wages=60000, status="MFJ", regular=2943)
    profile["flags"]["may_qualify_for_eic"] = None
    plan = _compare(result, profile, law)
    assert not plan["ranked"]
    lowest = min(c["combined_settlement"] for c in plan["candidates"])
    table = [line for line in education_plan.render_markdown(plan).splitlines()
             if line.startswith("| ") and "---" not in line][1:]
    assert table[0].endswith(f"| ${lowest:,.2f} |")


def test_an_income_change_nothing_prices_leaves_the_other_candidates():
    # What the pricing does where line 10 holds deductions beside a Schedule C
    # and the return never recorded that schedule's QBI: only a change refuses.
    row = _student(expenses=4000, assistance=3000,
                   scholarship={"flexible_total": 3000, "included": 0, "recipient_on_return": True})
    result, profile, law = _case([row], wages=39250)
    prices = education_plan.scenario.build_report

    def refuse(*args):
        if args[5]["other_income"]:
            raise education_plan.scenario.ScenarioError("nothing records how much; run /tax-compute")
        return prices(*args)
    everything = _compare(result, profile, law)
    assert any(c["income_change"] for c in everything["candidates"])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(education_plan.scenario, "build_report", refuse)
        plan = _compare(result, profile, law)
    assert not plan["ranked"] and "nothing records how much" in " ".join(plan["limitations"])
    kept = [c["students"] for c in everything["candidates"] if not c["income_change"]]
    assert len(plan["candidates"]) == len(kept) > 1
    assert all(c["students"] in kept for c in plan["candidates"])
    assert "nothing records how much; run /tax-compute." in education_plan.render_markdown(plan)


def test_a_return_that_does_not_price_still_stops_the_comparison(monkeypatch):
    def refuse(*args):
        raise education_plan.scenario.ScenarioError("no baseline")
    monkeypatch.setattr(education_plan.scenario, "build_report", refuse)
    with pytest.raises(education_plan.scenario.ScenarioError, match="no baseline"):
        _compare(*_case([_student()]))
