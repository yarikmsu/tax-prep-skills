"""Five California households, TY2025: the return to the cent, then its year-end plan.

Every expected line is worked by hand in the comment beside it. The year-end
moves are checked against PolicyEngine US 2.201.4, an independent calculator
(its `income_tax` leaves out the 0.9% Additional Medicare Tax, which no move
here changes). A planner that starts from another return than the one filed
gives wrong advice, so the plan with no change must equal the return first.
"""
import copy
import dataclasses
import datetime
import hashlib
import json

import pytest

from agents.lib import loss_harvest, ptet, return_builder, roth_ladder, scenario, tie_out
from agents.lib.secure_fs import write_secure
from agents.lib.tax_computations import compute_ca_itemized, compute_schedule_a
from evals import ca_filing_2025 as filing

TODAY = datetime.date(2025, 12, 20)
SS_BASE = 176100
INVESTMENT_BOXES = ("us_obligation_interest", "tax_exempt_interest", "exempt_interest_dividends",
                    "fund_ordinary_dividends", "municipal_interest")


def _start(tmp_path, status):
    filing.make_workspace(tmp_path)
    if status == "MFJ":
        filing.joint_employees(tmp_path)
    for key, value in (("social_security", {"wage_base": SS_BASE, "employee_rate": .062}),
                       ("se_tax", {"rate": .153, "net_earnings_factor": .9235}),
                       ("retirement_401k", {"elective_deferral": 23500, "catch_up_50_plus": 7500, "catch_up_60_63": 11250,
                                            "total_annual_limit": 70000, "secure_2_0_high_earner_threshold": 145000}),
                       ("qbi_threshold.single", 197300), ("qbi_threshold.mfj", 394600),
                       ("qbi_deduction_rate", .20), ("child_tax_credit.amount_per_child", 2200),
                       ("child_tax_credit.phase_out_start", {"single": 200000, "mfj": 400000})):
        filing.set_figure(2025, f"federal.{key}", value, filing.IRS, str(tmp_path), applies_to=2025)
    profile = filing.read_json(tmp_path / "taxpayer_profile.json")
    profile["flags"]["lives_abroad"] = False
    law = filing.read_json(tmp_path / filing.LAW)
    template = filing.read_json(filing.ROOT / "agents/templates/result_template.json")
    result = {key: copy.deepcopy(template[key]) for key in ("form_1040", "schedule_d", "california_540")}
    result["meta"] = {"filing_status": status, "tax_year": 2025, "limitations": []}
    result["california_540"].update(
        ca_filing_status=status, ca_deduction=law["state"]["standard_deduction"][status.lower()],
        ca_deduction_method="standard", ca_preference_adjustments=0, ca_preference_adjustments_confirmed=True)
    _gains(result, 0, 0)
    result["form_1040"]["line_12_standard_deduction"] = law["federal"]["filing_statuses"][status.lower()]["standard_deduction"]
    return profile, law, template, result


def _gains(result, short, long):
    sched = result["schedule_d"]
    sched["part_i_short_term"]["line_7_net_short_term"] = short
    sched["part_ii_long_term"]["line_15_net_long_term"] = long
    sched["line_16_combined"] = result["form_1040"]["line_7_capital_gain"] = short + long


def _shift(result, move):
    """Lines 11 and 15 after an income change made by hand."""
    for line in ("line_11_agi", "line_15_taxable_income"):
        result["form_1040"][line] += move


def _record(doc, form, person="primary", **boxes):
    row = {"doc_id": doc, "file": f"documents/{doc}.pdf", "form_type": form, "payer": f"Synthetic {doc}",
           "person": person, "key_boxes": boxes, "source_form": {"tax_year": 2025},
           "source_sha256": hashlib.sha256(doc.encode()).hexdigest()}
    if form in {"1099-INT", "1099-DIV"}:
        row["ca_investments"] = {"tax_year": 2025, "reviewed": True, "municipal_interest": [], "funds": []}
        boxes.update(dict.fromkeys(INVESTMENT_BOXES, 0))
    return row


def _w2(doc, person, wages, medicare, federal, california, **boxes):
    covered = min(medicare, SS_BASE)
    return _record(doc, "W-2", person, wages=wages, medicare_wages=medicare, ss_wages=covered,
                   ss_tax_withheld=round(covered * .062, 2), federal_withholding_w2=federal,
                   state_withholding_ca=california, **boxes)


def _business(result, template, profile, person, gross, expenses, home, ss_wages, adjustments, half_se_tax, **trade):
    profile["flags"]["has_self_employment"] = True
    records = [_record("nec", "1099-NEC", person, self_employment_gross=gross),
               _record("books", "business books", person, self_employment_book_gross=gross)]
    for record in records:
        record["business_activity_id"] = "trade"
    books = records[1]
    books["business_receipts"] = [{"payment_id": "p1", "amount": gross, "reported_by": ["nec"],
                                   "evidence_file": "documents/books.csv"}]
    books["business_costs"] = {"costs": {"category": "supplies", "amount": expenses, "business_use": 1, "allowed": expenses},
                               **({"home": {"category": "home_office", "amount": home}} if home else {})}
    proof = {"doc_id": "books", "sha256": books["source_sha256"], "reviewed": True}
    # The builder works lines 1 to 31 from these records.
    result["schedule_c"] = {**template["schedule_c"], "activities": [{
        "person": person, "activity_id": "trade", "se_treatment": "regular", "expense_review": {
            "reviewed": True, "participants": [person], "qualified_joint_venture": False, "returns": 0,
            "cost_of_goods": 0, "other_income": 0, "depreciation": None,
            "expenses": [{**proof, "reference": "costs", "category": "supplies", "paid": expenses, "business_use": 1,
                          "allowed": expenses}],
            "home_office": {**proof, "reference": "home", "worksheet": "home_office", "allowed": home} if home else None}}]}
    result["schedule_1_other_income"] = {"remaining_income": 0, "remaining_income_confirmed": True,
                                         "schedule_c_excluded_from_remaining": True}
    result["schedule_se"] = {"inputs": {
        "tax_year": 2025, "by_owner": {person: {"confirmed": True, "ss_wages": ss_wages, "other_net_profit": 0}},
        "remaining_adjustments": adjustments, "adjustments_exclude_se_deduction": True,
        "remaining_other_taxes": 0, "other_taxes_exclude_se_tax": True}}
    result["qbi_inputs"] = {"reviewed": True, "ordinary_trades_only": True, "trades": {
        "trade": {"person": person, "qualified": True, "half_se_tax": half_se_tax, "is_sstb": False, **trade}}}
    return records


def investor(tmp_path):
    """Single, one W-2, a brokerage account and a backdoor Roth."""
    profile, law, _, result = _start(tmp_path, "Single")
    _gains(result, -2000, 12000)
    result["schedule_d"]["part_i_short_term"]["line_1a_1099b_box_a"]["gain"] = -2000
    result["schedule_d"]["part_ii_long_term"]["line_8a_1099b_box_d"].update(proceeds=30000, cost=18000, gain=12000)
    # 7,000 converted, all of it basis on Form 8606. Line 23 = 0.9% * (230,000
    # - 200,000) + 3.8% * the 16,200 of investment income = 270 + 615.60.
    result["form_1040"].update(line_4a_ira_distributions=7000, line_4b_taxable_ira=0, line_23_other_taxes=885.60)
    records = [_w2("w2", "primary", 210000, 230000, 42000, 17000), _record("int", "1099-INT", taxable_interest=1200),
               _record("div", "1099-DIV", ordinary_dividends=5000, qualified_dividends=4000)]
    # 210,000 + 1,200 + 5,000 + 10,000; less 15,750. Tax: 39,995 on 196,450 of
    # ordinary income + 15% of 14,000.
    return profile, law, result, records, {
        "line_11_agi": 226200, "line_15_taxable_income": 210450, "line_16_tax": 42095,
        "line_24_total_tax": 42980.60}, {"line_19": 220494, "line_31": 16944.58, "line_64": 16791.58}


def homeowners(tmp_path):
    """Married, two W-2s, a mortgage and two children; itemizes on both returns."""
    profile, law, template, result = _start(tmp_path, "MFJ")
    profile["dependents"] = [{"first_name": name, "relationship": "child", "ctc_eligible": True, "dob": "2016-05-11"} for name in "AB"]
    paid = {"state_local_income_taxes": 15500, "real_estate_taxes": 14000, "mortgage_interest": 26000,
            "average_mortgage_balance": 650000, "charitable_cash": 5000}
    itemized = compute_schedule_a(280800, "MFJ", 2025, 31500, 40000, charitable_over_250_substantiated=True,
                                  modified_agi=280800, **paid)
    state = compute_ca_itemized(280800, 280800, 2025, ca_standard_deduction=11412, phaseout_threshold=504411, **paid)
    result["schedule_a"] = {**template["schedule_a"], **itemized}
    result["schedule_ca_itemized"] = {**template["schedule_ca_itemized"], **state}
    result["california_540"].update(ca_deduction=state["itemized_total"], ca_deduction_method="itemized")
    # Line 23 = 0.9% * (280,000 - 250,000) + 3.8% * 800 of interest.
    result["form_1040"].update(line_12_standard_deduction=itemized["itemized_total"], line_19_ctc=4400,
                               line_23_other_taxes=300.40)
    records = [_w2("w2a", "primary", 160000, 160000, 24000, 9000), _w2("w2b", "spouse", 120000, 120000, 16000, 6500),
               _record("int", "1099-INT", taxable_interest=800)]
    # 29,500 of taxes + 26,000 + 5,000 = 60,500; California drops its own income tax.
    return profile, law, result, records, {
        "line_11_agi": 280800, "line_12_standard_deduction": 60500, "line_15_taxable_income": 220300,
        "line_16_tax": 38566, "line_24_total_tax": 34466.40}, {"line_18": 45000, "line_19": 235800, "line_64": 13550.68}


def side_business(tmp_path):
    """Single, a W-2 and a small business on 1099-NEC."""
    profile, law, template, result = _start(tmp_path, "Single")
    # 29,500 * 92.35% * 15.3% = 4,168.22, half 2,084.11. QBI 29,500 - 2,084.11.
    records = [_w2("w2", "primary", 95000, 95000, 14000, 5000),
               *_business(result, template, profile, "primary", 40000, 9000, 1500, 95000, 0, 2084.11)]
    return profile, law, result, records, {
        "line_10_adjustments": 2084.11, "line_11_agi": 122415.89, "line_15_taxable_income": 101182.71,
        "line_16_tax": 17174.20, "line_24_total_tax": 21342.42}, {"line_19": 116709.89, "line_64": 7139.66}


def freelancer_spouse(tmp_path):
    """Married: one employee, one freelancer with a SEP and health insurance."""
    profile, law, template, result = _start(tmp_path, "MFJ")
    # The employee's 150,000 leaves the freelancer's own Social Security limit
    # whole: 90,000 * 92.35% * 15.3% = 12,716.60 (6,358.30 half). Line 10 adds
    # SEP 15,000 and health 9,600; QBI is 90,000 less all three.
    records = [_w2("w2", "primary", 150000, 150000, 30000, 11000, w2_elective_deferrals=0),
               *_business(result, template, profile, "spouse", 110000, 20000, 0, 0, 24600, 6358.30),
               _record("sep", "SEP statement", "spouse", sep_employer=15000),
               _record("pub560", "Pub. 560 worksheet", "spouse", plan_deduction_reviewed=15000),
               _record("premiums", "health premiums", "spouse", se_health_premiums=9600)]
    # Twelve months of 800, with no employer plan open to either spouse.
    months = [{"month": month, "premium": 800, "own_employer": False, "spouse_employer": False,
               "other_family_employer": False} for month in range(1, 13)]
    result["schedule_se"]["inputs"]["health"] = {
        "confirmed": True, "regular_schedule_c_only": True, "other_medical": 0, "other_adjustments": 0,
        "policies": [{"source": "premiums", "activity_id": "trade", "months": months,
                      "established_under_trade": True, "marketplace": False}]}
    # The limit is 20% of (90,000 - 6,358.30) = 16,728.34.
    result["schedule_se"]["inputs"]["retirement"] = {"confirmed": True, "other_adjustments": 9600, "plans": [
        {"person": "primary", "kind": "w2", "source": "w2", "plan_id": "job", "reviewed": True},
        {"person": "spouse", "kind": "sep", "source": "sep", "plan_id": "sep", "reviewed": True,
         "worksheet": "pub560", "allocations": {"trade": 15000}}]}
    return profile, law, result, records, {
        "line_10_adjustments": 30958.30, "line_11_agi": 209041.70, "line_15_taxable_income": 165733.36,
        "line_16_tax": 26289.34, "line_24_total_tax": 39005.94}, {"line_19": 197629.70, "line_64": 10950.84}


def job_changer(tmp_path):
    """Single, two employers in one year, a 401(k) rollover and an HSA."""
    profile, law, template, result = _start(tmp_path, "Single")
    profile["flags"]["has_hsa"] = True
    result["form_8889_hsa"] = {**template["form_8889_hsa"], "line_1_coverage_type": "self_only",
                               "line_2_contributions": 2000, "line_9_employer_contributions": 1500,
                               "line_13_hsa_deduction": 2000}
    # Social Security withheld 6,820 + 5,890 against 176,100 * 6.2% = 10,918.20.
    result["form_1040"].update(line_5a_pensions=60000, line_5b_taxable_pensions=0, line_10_adjustments=2000,
                               line_23_other_taxes=45, schedule_3_line_11_excess_ss=1791.80,
                               line_31_schedule3_part2=1791.80)
    result["california_540"]["schedule_ca_adjustments"]["hsa_employer_addback"] = 1500
    records = [_w2("w2a", "primary", 110000, 110000, 20000, 7000), _w2("w2b", "primary", 95000, 95000, 17000, 6000)]
    # California gives no HSA deduction and taxes the employer's 1,500.
    return profile, law, result, records, {
        "line_11_agi": 203000, "line_15_taxable_income": 187250, "line_16_tax": 37787,
        "line_24_total_tax": 37832}, {"line_17": 206500, "line_19": 200794, "line_64": 14959.48}


def salary_and_a_failing_business(tmp_path):
    """Single, income over the Form 8995-A limit, a business loss and a REIT fund."""
    profile, law, template, result = _start(tmp_path, "Single")
    profile["prior_year"] = {**(profile.get("prior_year") or {}), "qbi_loss_carryforward": 0,
                             "reit_ptp_loss_carryforward": 0}
    result["form_1040"].update(line_23_other_taxes=597)  # .9% * 60,000 + 3.8% * 1,500
    return profile, law, result, [
        _w2("w2", "primary", 260000, 260000, 52000, 20000),
        _record("div", "1099-DIV", ordinary_dividends=1500, qbi_dividends=1500),
        *_business(result, template, profile, "primary", 10000, 15000, 0, 176100, 0, 0)], {
        "line_11_agi": 256500, "line_13a_qbi_deduction": 300, "line_15_taxable_income": 240450}, {}


def salary_and_a_shop(tmp_path):
    """Single, a high salary and a shop with one part-time employee."""
    profile, law, template, result = _start(tmp_path, "Single")
    # 30,000 * 92.35% * 2.9% = 803.45 of Medicare tax, half 401.72.
    records = [_w2("w2", "primary", 260000, 260000, 52000, 20000),
               *_business(result, template, profile, "primary", 60000, 30000, 0, 176100, 0, 401.72, w2_wages=8000, ubia=0)]
    result["schedule_se"]["inputs"]["other_taxes_exclude_additional_medicare"] = True
    # Before QBI 273,848.28, over 197,300 + 50,000: half of the 8,000 of wages.
    return profile, law, result, records, {
        "line_10_adjustments": 401.72, "line_11_agi": 289598.28, "line_13a_qbi_deduction": 4000,
        "line_15_taxable_income": 269848.28}, {}


ROTH, DEFERRAL = {"ira_distribution": 30000}, {"wages": -10000}
HARVEST, GAIN, BUSINESS = {"capital_gains": -10000}, {"capital_gains": 20000}, {"self_employment_net": 10000}
MOVES = [
    (investor, ROTH, 9532.00), (investor, DEFERRAL, -2400.00), (investor, HARVEST, -1880.00), (investor, GAIN, 3760.00),
    (homeowners, ROTH, 7200.00), (homeowners, DEFERRAL, -2400.00), (homeowners, GAIN, 3760.00),
    # 24% of the 3,000 a year allows, and it takes the 800 of interest out of the 3.8% tax.
    (homeowners, HARVEST, -750.40),
    (side_business, ROTH, 7156.65), (side_business, DEFERRAL, -2200.00), (side_business, HARVEST, -660.00),
    (side_business, GAIN, 3000.00), (side_business, BUSINESS, 3153.96),
    (freelancer_spouse, ROTH, 6600.00), (freelancer_spouse, DEFERRAL, -2200.00), (freelancer_spouse, HARVEST, -660.00),
    (freelancer_spouse, GAIN, 3000.00), (freelancer_spouse, BUSINESS, 3048.61),
    (job_changer, ROTH, 8796.00), (job_changer, DEFERRAL, -2400.00), (job_changer, HARVEST, -720.00),
    (job_changer, GAIN, 3760.00),
    # By hand, for the raise: 850 at 24% and 9,150 at 32%, plus the 0.9% on all of it.
    (investor, {"wages": 10000}, 3222.00)]


@pytest.fixture(scope="module")
def prepared(tmp_path_factory):
    """Each return built once; a test takes its own copy."""
    done = {}

    def get(household):
        if household not in done:
            profile, law, result, records, federal, california = household(tmp_path_factory.mktemp("household"))
            ledger = tie_out.load_ledger({"records": records, "tax_year": 2025})
            status = result["meta"]["filing_status"]
            if "schedule_c" in result:
                result["schedule_c"] = return_builder.schedule_c.activity_workpaper(result["schedule_c"], ledger, 2025)
            form_8995 = {}
            result["form_1040"].update(return_builder._build_with_payment_workpaper(
                result, law, ledger, status, profile, qbi_output=form_8995)[0])
            if form_8995.get("workpaper"):
                result["form_8995_qbi"] = form_8995["workpaper"]
            other = return_builder.schedule1_other_workpaper(result, ledger, profile)
            if other:
                result["schedule_1_other_income"].update(other)
            schedule_se = return_builder._business_tax_workpaper(result, profile, ledger, law, checking=True)[0]
            if schedule_se:
                result["schedule_se"] = schedule_se
            result["form_8959_additional_medicare"] = {
                "line_1_medicare_wages": sum(row["key_boxes"].get("medicare_wages", 0) for row in records)}
            result["california_540"].update(return_builder.build_california(result, law, ledger, profile))
            done[household] = profile, law, result, federal, california
        return copy.deepcopy(done[household])
    return get


def _plan(prepared, household, delta, base=None, change=None):
    profile, law, result, *_ = prepared(household)
    if change:
        change(result)
    return result, scenario.build_report(result, profile, law, 2025, "year-end", delta, base, TODAY)


HOUSEHOLDS = [investor, homeowners, side_business, freelancer_spouse, job_changer]


@pytest.mark.parametrize("household", HOUSEHOLDS)
def test_the_return_matches_the_hand_worked_lines(prepared, household):
    _, _, result, federal, california = prepared(household)
    assert {key: result["form_1040"][key] for key in federal} == federal
    assert {key: result["california_540"][key] for key in california} == california
    qbi = {side_business: 27415.89, freelancer_spouse: 59041.70}.get(household)
    assert (result.get("form_8995_qbi") or {}).get("line_2_total_qbi") == qbi


@pytest.mark.parametrize("household", HOUSEHOLDS)
def test_a_plan_with_no_change_is_the_return(prepared, household):
    result, report = _plan(prepared, household, {"wages": 0})
    form, base = result["form_1040"], report.base_outcome
    assert (base.agi, base.taxable_income) == (form["line_11_agi"], form["line_15_taxable_income"])
    assert report.anchor["baseline_recompute_total"] == pytest.approx(form["line_24_total_tax"], abs=.011)
    assert report.diff.delta_total_tax == 0


@pytest.mark.parametrize("household,delta,tax", MOVES)
def test_a_year_end_move_matches_the_independent_calculator(prepared, household, delta, tax):
    _, report = _plan(prepared, household, delta)
    assert report.diff.delta_total_tax == pytest.approx(tax, abs=.011)


def test_a_stacked_plan_holds_the_returns_figures_not_the_files(prepared):
    result, first = _plan(prepared, freelancer_spouse, BUSINESS)
    saved = scenario._report_to_dict(first)
    # An edited file must not move the SEP deduction or the wage base.
    saved["inputs"]["held"] = {"wages": 0, "medicare_wages": None, "other_adjustments": 0}
    _, stacked = _plan(prepared, freelancer_spouse, ROTH, base=saved)
    _, together = _plan(prepared, freelancer_spouse, {**BUSINESS, **ROTH})
    assert stacked.scenario_outcome == together.scenario_outcome


def test_a_business_return_the_plan_cannot_reproduce_is_refused(prepared):
    # Without Schedule SE's worksheet the employee's wages would stand in for
    # the freelancer's, and the SEP deduction has no place to be held.
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 11"):
        _plan(prepared, freelancer_spouse, ROTH, change=lambda result: result.pop("schedule_se"))
    # A QBI record that disagrees with line 13a moves taxable income alone.
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 15"):
        _plan(prepared, freelancer_spouse, ROTH, change=lambda result: result["form_8995_qbi"].update(line_2_total_qbi=80000))


def test_a_change_to_one_of_two_businesses_is_refused(prepared):
    def second_owner(result):
        rows = result["schedule_se"]["by_owner"]
        spouse = rows["spouse"]
        half = {**spouse, "schedule_c_net_subject_to_se": 45000}
        result["schedule_se"]["by_owner"] = {"primary": half, "spouse": dict(half)}

    # Two owners under the limit pay the same tax as one, so other moves work.
    assert _plan(prepared, freelancer_spouse, ROTH, change=second_owner)[1].diff.delta_total_tax == pytest.approx(6600)
    with pytest.raises(ValueError, match="needs one business owner"):
        _plan(prepared, freelancer_spouse, BUSINESS, change=second_owner)


def test_a_confirmed_spouse_without_a_business_is_not_a_second_owner(prepared):
    def confirmed(result):
        rows = result["schedule_se"]["by_owner"]
        rows["primary"] = {**rows["spouse"], "schedule_c_net_subject_to_se": 0, "line_8d_social_security_wages": 150000}

    assert _plan(prepared, freelancer_spouse, BUSINESS, change=confirmed)[1].diff.delta_total_tax == pytest.approx(3048.61)


def test_a_change_to_exempt_ministry_income_is_refused(prepared):
    # An approved Form 4361 leaves the trade out of Schedule SE; a change to it
    # must not be charged the 15.3% the return does not owe.
    def exempt(result):
        sheet = result["schedule_se"]
        sheet["by_owner"]["primary"].update(schedule_c_net_subject_to_se=0, approved_form_4361=True)
        sheet.update(schedule_1_line_15_deductible_se_tax=0, schedule_2_line_4_se_tax=0)

    assert _plan(prepared, side_business, ROTH, change=exempt)[1].base_outcome.se_tax == 0
    with pytest.raises(ValueError, match="needs one business owner"):
        _plan(prepared, side_business, BUSINESS, change=exempt)


def test_a_small_active_business_keeps_its_minimum_deduction(prepared):
    # From 2026 an active trade deducts at least a set amount. 6,000 stands in
    # for it here, above 20% of the business's 27,415.89 (5,483.18).
    profile, law, result, *_ = prepared(side_business)
    law["tax_year"] = 2026
    law["federal"]["qbi_minimum"] = {"income_threshold": 1000, "amount": 6000}
    result["form_1040"].update(line_13a_qbi_deduction=6000, line_15_taxable_income=100665.89)
    plan = (result, profile, law, 2026, "year-end", ROTH, None, TODAY)
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 15"):
        scenario.build_report(*plan)
    profile["flags"]["qbi_active_trade"] = True
    assert scenario.build_report(*plan).base_outcome.taxable_income == 100665.89


@pytest.mark.parametrize("recorded,surtax", [
    # 0.9% above 200,000. With no Form 8959 wages, box 1 (210,000) stands in.
    ({"line_4_total_medicare_wages": 230000}, 270),
    ({"line_1_medicare_wages": 225000, "line_2_unreported_tips": 5000}, 270), (None, 90)])
def test_a_deferral_never_saves_the_medicare_surtax(prepared, recorded, surtax):
    def change(result):
        result["form_8959_additional_medicare"] = recorded

    _, report = _plan(prepared, investor, DEFERRAL, change=change)
    assert report.diff.delta_total_tax == pytest.approx(-2400)
    assert report.base_outcome.additional_medicare == report.scenario_outcome.additional_medicare == surtax


def test_line_10_is_held_beside_a_business_loss_with_no_schedule_se(prepared):
    *_, result, _, _ = prepared(job_changer)
    assert scenario._held_from_return(result, {"wages": 0, "self_employment_net": -5000})["other_adjustments"] == 2000


def test_a_wage_change_names_the_self_employment_tax_it_moves(prepared):
    # Box 3 at the limit leaves the business only the 2.9% part. With 76,100 of
    # pay gone, all 50,000 * 92.35% = 46,175 owes the 12.4% part: 5,725.70.
    held = {"wages": 176100, "se_net": 50000, "se_owners": [{"net": 50000, "ss_wages": 176100, "exempt": False}]}
    inputs = {"wages": 100000, "self_employment_net": 50000}
    assert scenario._se_tax_if_pay_moves({**inputs, "held": held}, SS_BASE) == pytest.approx(5725.70, abs=.011)
    # A raise of 3,900 uses that much of the limit, at 12.4%: 483.60.
    held["se_owners"][0]["ss_wages"] = 150000
    assert scenario._se_tax_if_pay_moves({**inputs, "wages": 180000, "held": held}, SS_BASE) == pytest.approx(-483.60)
    _, report = _plan(prepared, side_business, DEFERRAL)
    assert "pay itself falls" not in scenario.render_markdown(report)
    assert "rises by up to $5,726" in scenario.render_markdown(dataclasses.replace(report, se_tax_if_pay_moves=5725.7))
    # 81,100 of limit is left beside the 95,000 job. The business uses 27,243.25
    # of it, and a raise of 60,000 leaves 21,100: 6,143.25 at 12.4% is 761.76.
    _, raised = _plan(prepared, side_business, {"wages": 60000})
    assert "falls by up to $762, so the raise costs less" in scenario.render_markdown(raised)


def test_a_deduction_without_a_business_of_ones_own_is_held(prepared):
    # An S corporation's K-1 and a REIT fund: 4,000 and 300, both on line 13a.
    def shareholder(result):
        result["form_8995_qbi"] = {"line_2_total_qbi": 20000, "line_5_qbi_component": 4000,
                                   "line_6_reit_dividends": 1500, "line_9_reit_component": 300}
        form = result["form_1040"]
        form.update(line_13a_qbi_deduction=4300, line_15_taxable_income=form["line_15_taxable_income"] - 4300)

    result, report = _plan(prepared, investor, DEFERRAL, change=shareholder)
    assert report.base_outcome.taxable_income == result["form_1040"]["line_15_taxable_income"]
    # Form 8995-A left 1,000 of it, recorded on line 13a alone.
    def limited(result):
        shareholder(result)
        result["form_8995_qbi"] = None
        result["form_1040"]["line_13a_qbi_deduction"] = 1000
        result["form_1040"]["line_15_taxable_income"] += 3300

    result, report = _plan(prepared, investor, DEFERRAL, change=limited)
    assert report.base_outcome.taxable_income == result["form_1040"]["line_15_taxable_income"]


def _shareholder(result, limited=4000, reit=300):
    """An S corporation's K-1 and a REIT fund on Form 8995, or 8995-A over the limit, worked by the filer."""
    form = result["form_1040"]
    result["form_8995_qbi"] = (
        {"form": "8995-A", "line_31_reit_component": reit} if form["line_15_taxable_income"] > 197300 else
        {"line_5_qbi_component": limited, "line_9_reit_component": reit})
    form.update(line_13a_qbi_deduction=limited + reit,
                line_15_taxable_income=form["line_15_taxable_income"] - limited - reit)


@pytest.mark.parametrize("household, conversion, deduction", [
    (job_changer, 10000, 4300),        # 197,250: under the 197,300 limit
    (job_changer, 35050, 1300),        # 222,300: half of the 50,000 range is left, so a quarter of the 4,000
    (job_changer, 100000, 300),        # past the range: only the REIT part, which has no such limit
    # 210,450 is in the range already, 36,850 of it left; 17,850 after. The
    # 4,000 has its own cut in it, so (17,850 / 36,850) squared: 938.56.
    (investor, 19000, 1238.56),
    (investor, -30000, 4300),          # less income never adds a deduction that the return does not show
])
def test_a_k1_deduction_shrinks_over_the_income_limit(prepared, household, conversion, deduction):
    result, report = _plan(prepared, household, {"other_income": conversion}, change=_shareholder)
    start = result["form_1040"]["line_15_taxable_income"]
    assert report.base_outcome.taxable_income == start
    assert report.scenario_outcome.taxable_income == pytest.approx(start + 4300 + conversion - deduction, abs=.011)
    assert ("priced with no wages" in scenario.render_markdown(report)) == (deduction < 4300)


def test_cents_on_the_return_do_not_shrink_a_k1_deduction(prepared):
    # A form in whole dollars, 40 cents under the plan's income: nothing has changed.
    def whole_dollars(result):
        _shareholder(result)
        result["form_1040"]["line_15_taxable_income"] -= .4

    _, report = _plan(prepared, investor, DEFERRAL, change=whole_dollars)
    assert report.base_outcome.qbi_limit == ""


@pytest.mark.parametrize("line", ["line_3_prior_loss", "schedule_c_prior_loss"])
@pytest.mark.parametrize("more_income, deduction", [
    (10000, 4300),     # under the limit
    (10060, 4298),     # 10 over it: 30,000 x .9998 less 10,000, 20% of it x .9998 = 3,998.00
    (35050, 800),      # half of the range left: 15,000 less 10,000, and half of its 20%
    (45050, 300),      # 30% left: 9,000 of income is less than the loss
])
def test_an_earlier_loss_comes_off_a_reduced_k1_deduction_in_full(prepared, line, more_income, deduction):
    # The 4,000 is 20% of 30,000 less 10,000 of earlier loss.
    def after_a_loss(result):
        _shareholder(result)
        result["form_8995_qbi"][line] = -10000

    result, report = _plan(prepared, job_changer, {"other_income": more_income}, change=after_a_loss)
    start = result["form_1040"]["line_15_taxable_income"] + 4300
    assert report.scenario_outcome.taxable_income == pytest.approx(start + more_income - deduction, abs=.011)


def test_a_new_business_does_not_take_a_k1_loss(prepared):
    # The K-1's earlier loss is in its own deduction already.
    def taxable(loss):
        def change(result):
            _shareholder(result, limited=0)
            result["form_8995_qbi"]["line_3_prior_loss"] = loss
        _, report = _plan(prepared, job_changer, {"other_income": 10000, "self_employment_net": 20000}, change=change)
        return report.scenario_outcome.taxable_income

    assert taxable(-10000) == taxable(0)


def test_a_k1_scenario_over_the_limit_is_not_a_base(prepared):
    _, first = _plan(prepared, job_changer, {"other_income": 35050}, change=_shareholder)
    with pytest.raises(scenario.ScenarioError, match="K-1, price the whole change in one scenario from result.json"):
        _plan(prepared, job_changer, {"other_income": 1000}, base=scenario._report_to_dict(first), change=_shareholder)


def test_the_ptet_rate_holds_a_k1_deduction(prepared):
    # The PTET lowers income, where the plan holds the deduction. 206,150 less
    # 14,000 of gains and qualified dividends is in the 24% bracket, and a worst
    # case would add a fifth to that rate.
    profile, law, result, *_ = prepared(investor)
    _shareholder(result)
    rates = scenario._rate_kwargs(profile, law, "Single", result)
    assert ptet._est_marginal_fed(scenario.extract_baseline_inputs(result), rates) == pytest.approx(.24, abs=.001)


def test_a_reit_deduction_does_not_need_the_income_limit(prepared):
    def without_limit(limited):
        profile, law, result, *_ = prepared(job_changer)
        _shareholder(result, limited)
        law["federal"]["qbi_threshold"] = {"single": None, "mfj": None}
        return scenario.build_report(result, profile, law, 2025, "x", ROTH, None, TODAY)

    assert without_limit(0).scenario_outcome.qbi_limit == ""
    with pytest.raises(scenario.ScenarioError, match="qbi_threshold.*Run /tax-setup"):
        without_limit(4000)


def test_a_k1_deduction_past_the_range_is_held(prepared):
    # Nothing of it is left to lose there: what the return has, its wages allow.
    def past(result):
        form = result["form_1040"]
        form.update(line_1z_total_wages=form["line_1z_total_wages"] + 50000, line_11_agi=form["line_11_agi"] + 50000,
                    line_15_taxable_income=form["line_15_taxable_income"] + 50000)
        _shareholder(result)

    result, report = _plan(prepared, investor, {"other_income": 50000}, change=past)
    assert report.scenario_outcome.taxable_income == result["form_1040"]["line_15_taxable_income"] + 50000
    assert "priced with no wages" not in scenario.render_markdown(report)


def test_a_business_loss_over_the_income_limit_keeps_the_reit_deduction(prepared):
    # Form 8995-A has none of the line numbers of Form 8995.
    _, _, result, federal, _ = prepared(salary_and_a_failing_business)
    assert {key: result["form_1040"][key] for key in federal} == federal
    assert result["form_8995_qbi"]["form"] == "8995-A"
    result, report = _plan(prepared, salary_and_a_failing_business, DEFERRAL)
    assert report.base_outcome.taxable_income == 240450
    assert report.scenario_outcome.taxable_income == 230450


def test_a_plan_starts_from_form_8995_a(prepared):
    _, _, result, federal, _ = prepared(salary_and_a_shop)
    assert {key: result["form_1040"][key] for key in federal} == federal
    # 40,000 less of wages: 36,548.28 over 197,300, so 73.09656% of the way from
    # 20% of 29,598.28 = 5,919.66 down to 4,000.
    _, report = _plan(prepared, salary_and_a_shop, {"wages": -40000})
    assert report.base_outcome.taxable_income == 269848.28
    assert report.scenario_outcome.taxable_income == pytest.approx(233848.28 - 4516.45, abs=.011)
    # An earlier loss of 10,000 is netted first: 20% of 19,598.28 is under the wage limit.
    def after_a_loss(result):
        result["form_8995_qbi"]["schedule_c_prior_loss"] = -10000
        result["form_1040"]["line_15_taxable_income"] = round(273848.28 - 3919.66, 2)

    _, report = _plan(prepared, salary_and_a_shop, DEFERRAL, change=after_a_loss)
    assert report.base_outcome.taxable_income == pytest.approx(273848.28 - 3919.66, abs=.011)


def test_a_conversion_over_the_income_limit_shrinks_the_business_deduction(prepared):
    # 122,415.89 of AGI less 15,750 is 106,665.89; the deduction is 5,483.18.
    def paid(wages, **facts):
        return lambda result: result["qbi_inputs"]["trades"]["trade"].update(w2_wages=wages, ubia=0, **facts)

    for change, conversion, deduction in (
            (paid(0), 200000, 0), (paid(8000), 200000, 4000),
            # 19,365.89 over 197,300 is 38.73178% of the 50,000 range.
            (paid(0), 110000, 3359.45), (paid(4000), 110000, 4134.08),
            (paid(8000, is_sstb=True), 200000, 0),
            # Under the limit nothing is asked and nothing shrinks.
            (None, 90000, 5483.18)):
        _, report = _plan(prepared, side_business, {"ira_distribution": conversion}, change=change)
        assert report.scenario_outcome.taxable_income == pytest.approx(106665.89 + conversion - deduction, abs=.011)


def test_a_plan_over_the_limit_counts_no_wages_that_are_not_recorded(prepared):
    # The least the deduction can be: 5,483.18 * (1 - .3873178) twice, as for a
    # service trade, and nothing past the range. More income never reads cheap.
    def recorded(result, **trade):
        result["qbi_inputs"]["trades"]["trade"].update(w2_wages=100000, ubia=0, **trade)

    def two(result):
        recorded(result)
        result["qbi_inputs"]["trades"]["second"] = dict(result["qbi_inputs"]["trades"]["trade"])

    def a_partnership_too(result):
        # A separately worked form: the shop's wages are not the partnership's.
        recorded(result)
        del result["form_8995_qbi"]["computed_tax_year"]

    for change in (None, two, a_partnership_too):
        for conversion, deduction in ((110000, 2058.27), (200000, 0)):
            _, report = _plan(prepared, side_business, {"ira_distribution": conversion}, change=change)
            assert report.scenario_outcome.taxable_income == pytest.approx(106665.89 + conversion - deduction, abs=.011)
            assert "priced with no wages" in scenario.render_markdown(report)
    # Over the limit before the deduction, and under it after.
    _, report = _plan(prepared, side_business, {"ira_distribution": 91700})
    assert report.scenario_outcome.taxable_income < 197300
    assert "priced with no wages" in scenario.render_markdown(report)
    for household, change, conversion in ((side_business, recorded, 200000), (side_business, None, 90000),
                                          (investor, None, 200000)):
        _, report = _plan(prepared, household, {"ira_distribution": conversion}, change=change)
        assert "priced with no wages" not in scenario.render_markdown(report)


def test_a_ladder_says_when_a_rung_counts_no_wages(prepared):
    def ladder(most, **trade):
        profile, law, result, *_ = prepared(side_business)
        result["qbi_inputs"]["trades"]["trade"].update(trade)
        return roth_ladder.build_ladder(result, profile, law, 2025, max_amount=most, step=50000, name="x", today=TODAY)

    assert "priced with no wages" in roth_ladder.render_markdown(ladder(100000))
    assert "priced with no wages" not in roth_ladder.render_markdown(ladder(50000))
    assert "priced with no wages" not in roth_ladder.render_markdown(ladder(100000, w2_wages=0, ubia=0))


@pytest.mark.parametrize("service, deduction", [(True, 1359.45), (False, 3483.18)])
def test_a_service_trade_takes_an_earlier_loss_off_its_reduced_income(prepared, service, deduction):
    # 27,415.89 of income and a loss of 10,000 before it, at 38.73178% of the
    # range: 27,415.89 * 61.26822% - 10,000 = 6,797.23, of which 20%. Another
    # trade with wages enough keeps 20% of 17,415.89.
    def change(result):
        result["qbi_inputs"]["trades"]["trade"].update(w2_wages=1000000, ubia=0, is_sstb=service)
        result["form_8995_qbi"]["line_3_prior_loss"] = -10000
        result["form_1040"]["line_15_taxable_income"] = round(result["form_1040"]["line_15_taxable_income"] + 2000, 2)

    _, report = _plan(prepared, side_business, {"ira_distribution": 110000}, change=change)
    assert report.scenario_outcome.taxable_income == pytest.approx(216665.89 - deduction, abs=.011)


def test_a_form_8995_a_without_its_earlier_loss_is_worked_again(prepared):
    # The wage limit gives the same 4,000 with the loss and without it.
    with pytest.raises(scenario.ScenarioError, match="earlier year.*Run /tax-compute again"):
        _plan(prepared, salary_and_a_shop, DEFERRAL,
              change=lambda result: result["form_8995_qbi"].pop("schedule_c_prior_loss"))


def test_a_plan_never_starts_from_an_assumed_business_deduction(prepared):
    # Over the limit already: a deduction of nothing could hide what a change
    # loses, or show a saving from a deduction that never went.
    def refused(household, delta, change=None, base=None):
        with pytest.raises(scenario.ScenarioError, match="Before any change.*w2_wages"):
            _plan(prepared, household, delta, base=base, change=change)

    def separate(result):
        result["form_8995_qbi"] = {"form": "8995-A", "line_39_qbi_deduction": 4000}

    def not_qualified(result):
        result["qbi_inputs"] = {"reviewed": True, "no_qualified_business": True}
        del result["form_8995_qbi"]
        result["form_1040"].update(line_13a_qbi_deduction=0, line_15_taxable_income=273848.28)

    for change in (separate, not_qualified):
        refused(salary_and_a_shop, {"capital_gains": -60000}, change=change)
    # Nor does a scenario stacked on one that crossed the limit.
    result, first = _plan(prepared, side_business, {"ira_distribution": 200000})
    refused(side_business, {"ira_distribution": -110000}, base=scenario._report_to_dict(first))


@pytest.mark.parametrize("planner", ["scenario", "ladder", "harvest"])
def test_a_business_needs_the_income_limit_in_every_planner(prepared, planner):
    profile, law, result, *_ = prepared(side_business)
    law["federal"]["qbi_threshold"] = {"single": None, "mfj": None}
    with pytest.raises(scenario.ScenarioError, match="qbi_threshold.*Run /tax-setup"):
        if planner == "scenario":
            scenario.build_report(result, profile, law, 2025, "x", DEFERRAL, None, TODAY)
        elif planner == "ladder":
            roth_ladder.build_ladder(result, profile, law, 2025, max_amount=10000, step=5000, name="x", today=TODAY)
        else:
            loss_harvest.build_harvest(result, profile, law, {
                "as_of": TODAY.isoformat(), "lots": [
                    {"id": "L1", "ticker": "VTSAX", "account": "Brokerage", "acquired": "2023-01-15", "quantity": 100,
                     "cost_basis": 12000, "current_value": 10500, "tax_advantaged": False}]}, 2025, name="x", today=TODAY)


def test_a_business_needs_the_income_limit_of_its_deduction(prepared):
    profile, law, result, *_ = prepared(investor)
    law["federal"]["qbi_threshold"] = {"single": None, "mfj": None}
    scenario.build_report(result, profile, law, 2025, "x", ROTH, None, TODAY)
    with pytest.raises(scenario.ScenarioError, match="qbi_threshold.*Run /tax-setup"):
        scenario.build_report(result, profile, law, 2025, "x", BUSINESS, None, TODAY)


def test_a_loss_from_an_earlier_year_lowers_the_deduction_of_a_plan(prepared):
    # 5,000 on line 3 and 400 on line 7: 20% of each leaves 1,000 less for the
    # business, and 20% of 600 for the REIT fund.
    def after_a_loss(result):
        result["form_8995_qbi"].update(line_3_prior_loss=-5000, line_6_reit_dividends=1000,
                                       line_7_prior_reit_ptp_loss=-400)
        form = result["form_1040"]
        form["line_15_taxable_income"] = round(form["line_15_taxable_income"] + 1000 - 120, 2)

    result, report = _plan(prepared, side_business, DEFERRAL, change=after_a_loss)
    assert report.base_outcome.taxable_income == pytest.approx(result["form_1040"]["line_15_taxable_income"], abs=.011)


def test_the_overall_cap_moves_a_held_deduction():
    # 20% of (30,000 - 15,750) = 2,850 is under the 5,000 held: 11,400.
    from agents.lib.tax_computations import compute_scenario

    baseline = {**dict.fromkeys(scenario.SCENARIO_INPUT_KEYS, 0), "wages": 30000, "held": {"wages": 30000, "qbi_component": 5000}}
    law = {"brackets": [{"min": 0, "max": None, "rate": .1}], "deduction": 15750, "ss_wage_base": SS_BASE}
    assert compute_scenario(baseline, {}, **law)["taxable_income"] == 11400
    assert compute_scenario(baseline, {"wages": 20000}, **law)["taxable_income"] == 50000 - 15750 - 5000


def test_a_business_that_ends_keeps_its_reit_deduction(prepared):
    # The REIT part, 20% of 1,000, does not belong to the business.
    def fund(result):
        result["form_8995_qbi"].update(line_6_reit_dividends=1000, line_9_reit_component=200)
        form = result["form_1040"]
        form["line_15_taxable_income"] = round(form["line_15_taxable_income"] - 200, 2)

    result, report = _plan(prepared, side_business, {"self_employment_net": -29500}, change=fund)
    assert report.base_outcome.taxable_income == pytest.approx(result["form_1040"]["line_15_taxable_income"], abs=.011)
    # 95,000 of wages less 15,750 and 200.
    assert report.scenario_outcome.taxable_income == pytest.approx(79050)
    # And beside a business with no QBI of its own to record.
    def no_qbi(result):
        result["form_8995_qbi"] = {"line_2_total_qbi": 0, "line_6_reit_dividends": 1000}

    *_, result, _, _ = prepared(side_business)
    no_qbi(result)
    assert scenario._held_from_return(result, {"wages": 95000, "self_employment_net": 29500})["reit_dividends"] == 1000


def test_a_short_term_gain_is_charged_the_investment_tax(prepared):
    # The investor's 16,200 of investment income and 226,200 AGI, plus 10,000.
    def short(result):
        _gains(result, 10000, result["schedule_d"]["line_16_combined"])
        _shift(result, 10000)

    assert _plan(prepared, investor, ROTH, change=short)[1].base_outcome.niit == 995.60
    # From an AGI of 195,000, a 30,000 conversion ends 25,000 above the limit, and
    # the 26,200 of investment income covers it: 950. Without the gain, 615.60.
    profile, law, result, *_ = prepared(investor)
    short(result)
    result["form_1040"]["line_1z_total_wages"] -= 41200
    _shift(result, -41200)
    ladder = roth_ladder.build_ladder(result, profile, law, 2025, max_amount=30000, step=30000, name="r", today=TODAY)
    assert ladder.rungs[-1].niit_addon == 950
    # The change itself has one box for every kind of ordinary income.
    _, report = _plan(prepared, investor, {"other_income": 20000})
    assert report.niit_if_investment_income == 760
    assert "add $760." in scenario.render_markdown(report)
    assert "short-term gain or other investment income, add" not in scenario.render_markdown(_plan(prepared, investor, ROTH)[1])


@pytest.mark.parametrize("flag", ["lives_abroad", "moved_abroad_this_year", "claims_foreign_earned_income_exclusion"])
def test_the_investment_tax_is_not_priced_for_a_filer_abroad(prepared, flag):
    profile, law, result, *_ = prepared(investor)
    profile["flags"][flag] = True
    report = scenario.build_report(result, profile, law, 2025, "year-end", GAIN, None, TODAY)
    assert report.niit_modeled is False and "excluded foreign income" in scenario.render_markdown(report)
    assert (report.base_outcome.niit, report.scenario_outcome.niit) == (0, 0)


def test_an_unanswered_question_about_living_abroad_is_not_a_no(prepared):
    profile, law, result, *_ = prepared(investor)
    profile["flags"]["lives_abroad"] = None
    report = scenario.build_report(result, profile, law, 2025, "year-end", GAIN, None, TODAY)
    assert report.niit_modeled is False and "does not answer `lives_abroad`" in scenario.render_markdown(report)
    profile["flags"]["lives_abroad"] = "no"
    with pytest.raises(scenario.ScenarioError, match="lives_abroad must be true/false"):
        scenario.build_report(result, profile, law, 2025, "year-end", GAIN, None, TODAY)


def test_a_placeholder_line_11_is_refused(prepared):
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 11"):
        _plan(prepared, investor, GAIN, change=lambda result: result["form_1040"].update(line_11_agi=0))


def test_the_report_says_when_the_investment_tax_is_not_priced(prepared):
    profile, law, result, *_ = prepared(investor)
    del law["federal"]["niit"]
    report = scenario.build_report(result, profile, law, 2025, "year-end", GAIN, None, TODAY)
    assert report.niit_modeled is False and "NIIT is NOT modeled" in scenario.render_markdown(report)
    assert "NIIT is modeled" in scenario.render_markdown(_plan(prepared, investor, GAIN)[1])


@pytest.mark.parametrize("planner,arguments", [
    (scenario, ["--name", "x", "--no-save", "ira_distribution=1000"]),
    (roth_ladder, ["--max", "10000", "--step", "5000", "--no-save"]),
    (loss_harvest, ["--holdings", "holdings.json", "--no-save"]),
    (ptet, ["--income", "CA=10000"])])
def test_every_planner_refuses_it(prepared, tmp_path, capsys, monkeypatch, planner, arguments):
    profile, law, result, *_ = prepared(freelancer_spouse)
    # Without this line the PTET planner looks for the income in line 8.
    del result["form_1040"]["schedule_e_k1_income"]
    holdings = {"as_of": TODAY.isoformat(), "recent_transactions": [], "wash_sale_classifications": [],
                "transaction_coverage": {"accounts": ["Brokerage"], "from": "2025-11-20", "through": "2025-12-20"},
                "lots": [{"id": "L1", "ticker": "VTSAX", "account": "Brokerage", "acquired": "2023-01-15",
                          "quantity": 100, "cost_basis": 12000, "current_value": 10500, "tax_advantaged": False}]}

    def run(changed):
        for name, content in (("result.json", changed), ("taxpayer_profile.json", profile),
                              (filing.LAW, law), ("holdings.json", holdings)):
            write_secure(tmp_path / name, json.dumps(content))
        paths = [str(tmp_path / part) if part.endswith(".json") else part for part in arguments]
        where = [] if planner is ptet else ["--result", str(tmp_path / "result.json")]
        code = planner._main(["--workspace", str(tmp_path), *where, "--year", "2025", *paths])
        return code, capsys.readouterr().err

    code, error = run(result)
    assert code == 0, error
    del result["schedule_se"]
    code, error = run(result)
    assert code != 0 and "does not reproduce this return" in error
    if planner is ptet:
        # With no income to price it only lists the election deadlines.
        arguments = []
        assert run(result)[0] == 0


def test_income_the_plan_does_not_read_stops_it(prepared):
    # Priced anyway, its 10,000 would sit below the brackets and the 3.8% limit.
    with pytest.raises(scenario.ScenarioError, match="does not reproduce this return.*line 11"):
        _plan(prepared, investor, {"wages": -30000}, change=lambda result: _shift(result, 10000))
