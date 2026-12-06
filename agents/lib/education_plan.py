"""Compare postsecondary education elections from a computed return (AA125)."""

import argparse
import datetime
import itertools
import math
import sys
from typing import NamedTuple

from agents.lib import scenario
from agents.lib.capabilities import CapabilityError, _form_8962_required
from agents.lib.material_evidence import _income_rules_out_refundable_credit
from agents.lib.projection import (
    ProjectionError, _normalize_state_code, _read_json, _resolve_state_no_income_tax,
)
from agents.lib.rollover import RolloverError, _validate_year_arg
from agents.lib.secure_fs import redact
from agents.lib.tax_computations import (
    _AOTC_TIER1_EXPENSES, _AOTC_TIER2_EXPENSES, _LLC_EXPENSE_CAP,
    compute_education_credits, compute_qtp_coordination, qtp_student_rows,
)
from agents.lib.tax_computations.federal.government_benefits import _money
from agents.lib.tax_law_fetcher import _get_path
from agents.lib.tax_computations.state.registry import CA_FAMILY_CREDIT_LINES, STATE_SECTIONS, ca_section_key
from agents.lib.tie_out import _qtp_filing_status, ca_values_agree
from agents.lib.workspace import WorkspaceError, add_workspace_argument, resolve_under_workspace, resolve_workspace
from agents.lib.yoy_diff import _section_present


_AOTC_EXPENSE_CAP = _AOTC_TIER1_EXPENSES + _AOTC_TIER2_EXPENSES
_STATE_LINES = {
    "CA": ("california_540", "line_78", "line_91", ("line_92", "line_110", "line_112"),
           "line_98", "line_113", "ca_amount_owed", "ca_refund"),
    "NY": ("new_york_it201", "line_76_total_payments", "line_59_sales_or_use_tax", ("line_82_other_penalties",),
           "line_79_applied_forward", "line_81_estimated_tax_penalty", "line_80_amount_owed", "line_78_refund"),
    "NC": ("north_carolina_d400", "line_23", "line_18_use_tax", ("line_26d", "line_30", "line_31", "line_32"),
           "line_29", "line_26e", "line_27_amount_due", "line_34_refund"),
}


class Election(NamedTuple):
    credit: str | None
    expenses: float
    allocated: float
    scholarship_included: float
    credit_on_return: bool


def _coordinate(student, credit, expense, allocated, included, credit_on_return):
    if credit not in ("AOTC", "LLC", None):
        raise ValueError("select AOTC, LLC or no education credit")
    return compute_qtp_coordination(
        qtp_qualified_expenses=student["qtp_qualified_expenses"],
        credit_qualified_expenses=expense,
        tax_free_assistance=round(student["tax_free_assistance"] +
                                  student["scholarship_included"] - included, 2),
        credit=credit, credit_expenses_allocated=allocated, credit_on_return=credit_on_return,
        aotc_eligible=student["aotc_eligible"], qtp_distributions=student["qtp_distributions"])


def _student_choices(row: dict, status: str) -> tuple[dict, list[Election]]:
    """Normalize a reviewed election and list its allowable alternatives."""
    student = dict(row)
    student["tax_free_assistance"] = _money(row.get("tax_free_assistance"), "tax-free education assistance")
    scholarship = row.get("scholarship", {})
    if not isinstance(scholarship, dict):
        raise ValueError("Record a reviewed scholarship worksheet for each optional inclusion")
    flexible = _money(scholarship.get("flexible_total", 0), "scholarship usable for nonqualified expenses")
    included = _money(scholarship.get("included", 0), "recorded taxable scholarship election")
    recipient = scholarship.get("recipient_on_return")
    if (included > flexible or round(flexible - included, 2) > student["tax_free_assistance"]
            or (flexible and type(recipient) is not bool)):
        raise ValueError("Reconcile the optional scholarship to tax-free assistance and identify its recipient")
    student.update(scholarship_included=included, scholarship_on_return=recipient is True)

    baseline = _coordinate(student, row.get("credit"), row.get("credit_qualified_expenses"),
                           row.get("credit_expenses_allocated"), included, row.get("credit_on_return"))
    if any(not ca_values_agree(row.get(key), value, exact=True) for key, value in baseline.items()):
        raise ValueError("Recompute the recorded Form 8863 student worksheet before comparing elections")
    if type(row.get("llc_eligible")) is not bool:
        raise ValueError("Confirm each student's LLC eligibility before comparing elections")
    claim_here = baseline["credit_on_return"]
    if baseline["credit"] is None and (baseline["aotc_eligible"] or row["llc_eligible"]):
        claim_here = row.get("credit_claimant_on_return")
        if type(claim_here) is not bool:
            raise ValueError("Confirm the claimant on any alternative education credit")
    if (baseline["credit"] == "LLC" and not row["llc_eligible"]
            or status == "MFS" and baseline["credit_on_return"]):
        raise ValueError("The recorded education credit is incompatible with the eligibility facts")
    choices = [Election(None, baseline["credit_qualified_expenses"], 0.0, 0.0, False)]
    assistance = round(student["tax_free_assistance"] + included, 2)
    for credit, eligible, cap in (("AOTC", baseline["aotc_eligible"], _AOTC_EXPENSE_CAP),
                                  ("LLC", row["llc_eligible"], _LLC_EXPENSE_CAP)):
        if not eligible or status == "MFS" and claim_here:
            continue
        expense_field = f"{credit.lower()}_qualified_expenses"
        default = baseline["credit_qualified_expenses"] if baseline["credit"] == credit else None
        expense = _money(row.get(expense_field, default), expense_field)
        if expense > baseline["qtp_qualified_expenses"]:
            raise ValueError("Credit qualified expenses exceed the reviewed QTP qualified expenses")
        adjusted = max(0.0, round(expense - assistance, 2))
        if adjusted:
            choices.append(Election(credit, expense, min(cap, adjusted), 0.0, claim_here))
        if credit == "AOTC" and adjusted < cap and expense >= cap:
            release = round(assistance + cap - expense, 2)
            if 0 < release <= flexible:
                choices.append(Election(credit, expense, cap, release, claim_here))
    return student, choices


def _llc_allocations(students: list[dict], choices: tuple[Election, ...]) -> list[float]:
    """Use the household LLC pool first where it generates the least QTP income."""
    amounts = [choice.allocated for choice in choices]
    chunks: list[tuple[float, int, float]] = []
    for index, (student, choice) in enumerate(zip(students, choices)):
        if choice.credit != "LLC" or not choice.credit_on_return:
            continue
        limit = choice.allocated
        gross = student["qtp_gross_distributions_total"]
        aid = student["tax_free_assistance"] + student["scholarship_included"]
        slack = min(limit, max(0.0, round(student["qtp_qualified_expenses"] - aid - gross, 2)))
        earnings = sum(max(0, row["box_2"]) for row in student["qtp_distributions"] if row["recipient_on_return"])
        chunks.extend(((0.0, index, slack), (earnings / gross if gross else 0.0, index, limit - slack)))
        amounts[index] = 0.0
    remaining = _LLC_EXPENSE_CAP
    for _cost, index, size in sorted(chunks):
        used = min(round(size, 2), remaining)
        amounts[index] = round(amounts[index] + used, 2)
        remaining = round(remaining - used, 2)
    return amounts


def _candidate_income(students: list[dict], worksheets: list[dict], included: tuple) -> tuple[float, tuple]:
    on_return, off_return = 0.0, []
    for student, worksheet, taxable_scholarship in zip(students, worksheets, included):
        earnings = worksheet["qtp_taxable_earnings"]
        own_earnings = worksheet["qtp_taxable_earnings_on_return"]
        own_scholarship = taxable_scholarship if student["scholarship_on_return"] else 0.0
        on_return += own_earnings + own_scholarship
        off_return.append((round(earnings - own_earnings, 2), round(taxable_scholarship - own_scholarship, 2)))
    return round(on_return, 2), tuple(off_return)


def _amount(form: dict, field: str) -> float:
    return _money(form.get(field, 0), field)


def _state_settlement(report: scenario.ScenarioReport, result: dict, no_state_tax: bool, reasons: set[str]) -> dict:
    effect = report.state_effect or {}
    if effect.get("modeled"):
        point = effect["points"][1]
        code = effect["state"]
        section, payments_line, use_tax_line, costs, forward_line, penalty_line, owed_line, refund_line = _STATE_LINES[code]
        form = result[section]
        tax = point["anchored_total_tax"]
        payments = scenario._known_non_negative(form.get(payments_line))
        use_tax = scenario._known_non_negative(form.get(use_tax_line, 0 if code == "CA" else None))
        settlement = None
        if payments is None or use_tax is None:
            reasons.add("Reviewed state payments or use tax are unavailable")
        else:
            penalty = _amount(form, penalty_line)
            forward = _amount(form, forward_line)
            if penalty:
                reasons.add("The state estimated-tax penalty can change")
            if code == "CA" and _amount(form, "line_92"):
                reasons.add("The California coverage penalty can change")
            if code == "NY" and report.diff.delta_agi and any(
                _amount(form.get("refundable_credits_and_payments") or {}, line) for line in (
                    "line_63_empire_state_child", "line_64_child_and_dependent_care",
                    "line_65_earned_income", "line_66_noncustodial_parent_eic",
                    "line_67_real_property_tax", "line_68_college_tuition",
                    "line_69_nyc_school_tax_fixed", "line_69a_nyc_school_tax_rate_reduction",
                    "line_70_nyc_earned_income", "line_70a_nyc_income_tax_elimination", "line_71_other_refundable")
            ):
                reasons.add("New York refundable credits may change")
            contributions = sum(_amount(form, line) for line in ("line_30", "line_31", "line_32")) if code == "NC" else 0
            if forward + contributions > max(0.0, round(payments - tax - use_tax - penalty, 2)):
                reasons.add("The state disposition of overpayment may change")
            settlement = round(tax + use_tax + sum(_amount(form, line) for line in costs) + forward + penalty - payments, 2)
            if report.diff.delta_agi == 0 and owed_line in form and refund_line in form:
                recorded = round(_amount(form, owed_line) - _amount(form, refund_line), 2)
                if recorded != settlement:
                    reasons.add("The state settlement does not reproduce the recorded amount due or refund")
                    settlement = recorded
        return {"state_tax": tax, "state_tax_before_credits": point.get("tax_before_credits"),
                "state_settlement": settlement}
    if no_state_tax:
        return {"state_tax": 0.0, "state_tax_before_credits": 0.0, "state_settlement": 0.0}
    reasons.update(effect.get("limitations") or ["State effect is unavailable"])
    return dict.fromkeys(("state_tax", "state_tax_before_credits", "state_settlement"))


def build_education_plan(result: dict, profile: dict, law: dict, year: int, *,
                         name: str, today: datetime.date) -> dict:
    """Price one household product of the reviewed education alternatives."""
    if name != redact(name):
        raise ValueError("Use a scenario name without sensitive identifiers")
    scenario._validate_name(name)
    for source, recorded_year in (("computed return", _get_path(result, "meta.tax_year")),
                                  ("tax-law cache", law.get("tax_year"))):
        if type(recorded_year) is not int or recorded_year != year:
            raise ValueError(f"The {source} must match the requested tax year")
    scenario.read_tax_year(result, year)
    form = result["form_1040"]
    try:
        status = _qtp_filing_status(result, profile)
    except ValueError:
        raise ValueError("Record one valid filing status in the profile and return") from None
    section = result.get("form_8863") or {}
    rows = qtp_student_rows(result)
    if not rows or len(rows) != len(section.get("students", [])):
        raise ValueError("Record a coordinated Form 8863 QTP worksheet for each student")
    ids = [row.get("student_id") for row in rows]
    if any(not isinstance(i, str) or not i.strip() for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Each education worksheet needs a unique student_id")
    students, choices = zip(*(_student_choices(row, status) for row in rows))
    students = list(students)
    distribution_ids = [form["doc_id"] for student in students for form in student["qtp_distributions"]]
    if len(set(distribution_ids)) != len(distribution_ids):
        raise ValueError("Each Form 1099-Q distribution belongs to one student")
    baseline_magi = _money(section.get("magi"), "Form 8863 MAGI", signed=True)
    agi = _money(form.get("line_11_agi"), "Form 1040 AGI", signed=True)
    if round(agi - baseline_magi, 2) > 0.01 and baseline_magi != math.floor(agi + 0.5):
        raise ValueError("Form 8863 MAGI cannot be below Form 1040 AGI")
    baseline_limit = _money(section.get("credit_limit_worksheet"), "Form 8863 Credit Limit Worksheet")
    line18 = _money(form.get("line_18_tax_plus_schedule2"), "Form 1040 line 18")
    if baseline_limit > line18:
        raise ValueError("The Form 8863 Credit Limit Worksheet cannot exceed Form 1040 line 18")
    no_refund = section.get("no_refundable_aotc_checkbox")
    if not isinstance(no_refund, bool):
        raise ValueError("Confirm Form 8863's refundable-AOTC checkbox")
    base_credits = compute_education_credits(baseline_magi, status, rows, baseline_limit, no_refund)
    base_nonref = base_credits["nonrefundable_credit"]
    base_refund = base_credits["refundable_aotc"]
    recorded_credits = {
        "aotc_tentative": "aotc_tentative", "llc_tentative": "llc_tentative",
        "nonrefundable_credit_schedule3_line3": "nonrefundable_credit",
        "refundable_aotc_line29": "refundable_aotc",
    }
    if (any(_money(section.get(field), f"Form 8863 {field}") != base_credits[key]
            for field, key in recorded_credits.items())
            or base_refund != _amount(form, "line_29_refundable_aotc")):
        raise ValueError("The recorded allocation does not reproduce Form 8863 credits to the cent")
    if base_credits["phase_out_ratio"] == 0 and any(row["qualified_expenses"] > 0 for row in rows):
        raise ValueError("The recorded education credit is fully phased out")
    if round(sum(row["qualified_expenses"] for row in rows if row["credit"] == "LLC"), 2) > _LLC_EXPENSE_CAP:
        raise ValueError("The recorded LLC allocations exceed the per-return expense cap")
    schedule3 = _amount(form, "line_20_schedule3_line8")
    remaining_credits = round(schedule3 - base_nonref, 2)
    ftc = _amount(form, "schedule_3_line_1_foreign_tax_credit")
    prior_credits = section.get("credit_limit_prior_credits")
    if prior_credits is None:
        prior_credits = round(line18 - baseline_limit, 2)
    prior_credits = _money(prior_credits, "Form 8863 Credit Limit Worksheet prior credits")
    if not ftc <= prior_credits <= remaining_credits or max(0.0, round(line18 - prior_credits, 2)) != baseline_limit:
        raise ValueError("The Form 8863 Credit Limit Worksheet disagrees with recorded Schedule 3 credits")
    line19 = _amount(form, "line_19_ctc")
    line23 = _amount(form, "line_23_other_taxes")
    line24 = _money(form.get("line_24_total_tax"), "Form 1040 line 24")
    if line24 != round(max(0.0, line18 - schedule3 - line19) + line23, 2):
        raise ValueError("Form 1040 line 24 does not reconcile with the recorded credits and other taxes")
    fixed_payments = round(sum(_amount(form, line) for line in (
        "line_25d_total_withholding", "line_26_estimated_payments",
        "line_27_eic", "line_28_refundable_actc", "line_31_schedule3_part2")), 2)
    if _money(form.get("line_33_total_payments"), "Form 1040 line 33") != round(fixed_payments + base_refund, 2):
        raise ValueError("Form 1040 line 33 does not reconcile with the recorded refundable AOTC and payments")

    reasons: set[str] = set()
    flags = profile.get("flags") or {}
    resident = _normalize_state_code((profile.get("address") or {}).get("state"))
    no_state_tax, state_mismatch, _ = _resolve_state_no_income_tax(law, resident, year)
    if state_mismatch:
        reasons.add("The covered-year state cache disagrees with the reviewed state")
    other_state_return = any(state.regime != "none" and state.code != resident
                             and _section_present(result, state.section) for state in STATE_SECTIONS)
    if other_state_return or any(flags.get(key) is True for key in (
            "moved_states_this_year", "has_nonresident_source_income",
            "statutory_resident_of_another_state", "moved_abroad_this_year")):
        no_state_tax = False
        reasons.add("Separate state income or residency obligations need a reviewed settlement")
    ca_review = resident == "CA" or any(_section_present(result, ca_section_key(variant))
                                        for variant in CA_FAMILY_CREDIT_LINES)
    if flags.get("may_qualify_for_eic") is not False or _amount(form, "line_27_eic"):
        reasons.add("Federal EIC is claimed or still possible")
    if any(_amount(result.get(ca_section_key(variant)) or {}, line)
           for variant, lines in CA_FAMILY_CREDIT_LINES.items() for line in lines):
        reasons.add("California refundable family credits are present")
    penalty = _amount(form, "line_38_estimated_tax_penalty")
    forward = _amount(form, "line_36_applied_to_next_year")
    if penalty:
        reasons.add("The federal estimated-tax penalty can change")
    if year != 2025:
        reasons.add("Education elections are reviewed for TY2025 only")
    if any(row["qtp_gross_distributions_total"] > row["qtp_qualified_expenses"] for row in rows):
        reasons.add("Form 5329 Part II or FTB 3805P can change for an over-distribution")
    niit_key = {"MFJ": "mfj", "QSS": "mfj", "MFS": "mfs"}.get(status, "single")
    niit_threshold = scenario._known_non_negative(_get_path(law, f"federal.niit.threshold.{niit_key}"))
    if not niit_threshold:
        reasons.add("The covered-year NIIT threshold is unavailable")
    ctc = round(line19 + _amount(form, "line_28_refundable_actc"), 2)
    try:
        has_ptc = _form_8962_required(flags) or _section_present(result, "form_8962")
    except CapabilityError:
        raise ValueError("Record valid Marketplace and Premium Tax Credit answers") from None
    has_amt = (_amount(form, "line_17_schedule2_part1") > 0
               or _section_present(result, "form_6251") or flags.get("has_iso_exercise") is True)

    original_included = tuple(student["scholarship_included"] for student in students)
    original_income, other_return = _candidate_income(students, rows, original_included)
    original = tuple(Election(row["credit"], row["credit_qualified_expenses"],
                              row["credit_expenses_allocated"], included, row["credit_on_return"])
                     for row, included in zip(rows, original_included))
    candidates, seen = [], set()
    for index, combination in enumerate(itertools.chain([original], itertools.product(*choices))):
        allocated = [choice.allocated for choice in original] if index == 0 else _llc_allocations(students, combination)
        if index != 0:
            combination = tuple(
                choice if amount else Election(None, choice.expenses, 0.0, 0.0, False)
                for choice, amount in zip(combination, allocated)
            )
        signature = tuple((choice.credit, amount, choice.scholarship_included, choice.credit_on_return)
                          for choice, amount in zip(combination, allocated))
        if signature in seen:
            continue
        seen.add(signature)
        included = tuple(choice.scholarship_included for choice in combination)
        worksheets = [
            _coordinate(student, choice.credit, choice.expenses, amount,
                        choice.scholarship_included, choice.credit_on_return)
            for student, choice, amount in zip(students, combination, allocated)
        ]
        income, off_return = _candidate_income(students, worksheets, included)
        delta_income = round(income - original_income, 2)
        report = scenario.build_report(result, profile, law, year, name, {"other_income": delta_income}, None, today)
        delta_agi = report.diff.delta_agi
        magi = round(baseline_magi + delta_agi, 2)
        delta_regular_tax = round(report.scenario_outcome.tax_before_credits - report.base_outcome.tax_before_credits, 2)
        tax_before_credits = max(0.0, round(line18 + delta_regular_tax, 2))
        credit_limit = max(0.0, round(tax_before_credits - prior_credits, 2))
        credits = compute_education_credits(magi, status, worksheets, credit_limit, no_refund)
        if credits["phase_out_ratio"] == 0 and any(row["qualified_expenses"] > 0 for row in worksheets):
            continue
        if any(choice.credit is not None and not choice.credit_on_return for choice in combination):
            reasons.add("The education credit belongs to a separate return")
        if off_return != other_return:
            reasons.add("Taxable education income changes on a recipient's separate return")
        if resident == "NY" and any(
            priced["qtp_taxable_earnings_on_return"] != recorded["qtp_taxable_earnings_on_return"]
            for priced, recorded in zip(worksheets, rows)
        ):
            reasons.add("New York IT-201 line 30 treatment of 529 earnings needs a separate worksheet")
        if ca_review and not _income_rules_out_refundable_credit(
                {**form, "line_11_agi": round(agi + delta_agi, 2)},
                _get_path(law, "state.caleitc.income_limit"), _get_path(law, "state.caleitc.investment_income_limit")):
            reasons.add("California refundable family credits are still possible")
        if niit_threshold and magi > niit_threshold:
            reasons.add("Modified AGI exceeds the covered-year NIIT threshold")
        if delta_income and agi < 0:
            reasons.add("The federal scenario floors negative AGI")
        if delta_agi:
            if ca_review and flags.get("ca_has_coverage_penalty") is True:
                reasons.add("The California coverage penalty can change")
            if has_ptc:
                reasons.add("The federal Premium Tax Credit can change")
            if has_amt:
                reasons.add("The federal alternative minimum tax can change")
            if _amount(form, "line_13b_schedule_1a_deductions"):
                reasons.add("Federal Schedule 1-A deductions are held at the recorded amounts")
            if _amount(form, "line_10_adjustments") != report.base_outcome.adjustments:
                reasons.add("Federal Schedule 1 adjustments beyond the modeled self-employment deduction are held")
            if _amount(form, "line_13a_qbi_deduction"):
                reasons.add("The federal qualified business income deduction needs a reviewed comparison")
            if (section.get("credit_limit_prior_credits") is None
                    and not baseline_limit and remaining_credits > prior_credits):
                reasons.add("The Form 8863 Credit Limit Worksheet needs the credits that precede education credits")
        if report.salt_cap_may_move or report.medical_floor_may_move or report.schedule_a_held:
            reasons.add("Schedule A may change beyond the reviewed repricing inputs")

        nonref = credits["nonrefundable_credit"]
        available_for_ctc = round(tax_before_credits - remaining_credits - nonref, 2)
        if available_for_ctc < 0 and remaining_credits:
            reasons.add("Schedule 3 other nonrefundable credits can be limited by available tax")
        if max(ctc, report.scenario_outcome.ctc) > max(0.0, available_for_ctc):
            reasons.add("The child tax credit is limited by available tax in a candidate")
        net_ctc = max(0.0, round(line19 + report.scenario_outcome.ctc - report.base_outcome.ctc, 2))
        if (flags.get("has_energy_credits") is True
                and round(tax_before_credits - nonref - net_ctc, 2) != round(line18 - base_nonref - line19, 2)):
            reasons.add("The available tax for Form 5695 energy credits can change")
        federal_tax = round(max(0.0, available_for_ctc - net_ctc) + line23, 2)
        federal_settlement = round(federal_tax + penalty - fixed_payments - credits["refundable_aotc"], 2)
        if forward > max(0.0, -federal_settlement):
            reasons.add("The federal overpayment applied to next year may change")
        federal_settlement = round(federal_settlement + forward, 2)
        state = _state_settlement(report, result, no_state_tax, reasons)
        combined = None if state["state_settlement"] is None else round(federal_settlement + state["state_settlement"], 2)
        candidates.append({
            "baseline": index == 0, "magi": magi, "income_change": delta_income,
            "qtp_taxable_earnings": round(sum(row["qtp_taxable_earnings_on_return"] for row in worksheets), 2),
            "credit_limit_worksheet": credit_limit, "federal_tax_before_credits": tax_before_credits,
            "nonrefundable_education_credit": nonref, "refundable_aotc": credits["refundable_aotc"],
            "federal_tax": federal_tax, "federal_settlement": federal_settlement,
            **state, "combined_settlement": combined,
            "students": [
                {**{key: value for key, value in worksheet.items() if key != "qtp_distributions"},
                 "student_number": number, "scholarship_included": scholarship}
                for number, (worksheet, scholarship) in enumerate(zip(worksheets, included), 1)
            ],
        })
    if not reasons:
        candidates.sort(key=lambda candidate: candidate["combined_settlement"])
        for rank, candidate in enumerate(candidates, start=1):
            candidate["rank"] = rank
    return {"schema": "tax-education-plan/v1", "name": name, "tax_year": year,
            "created": today.isoformat(), "ranked": not reasons, "limitations": sorted(reasons),
            "candidates": candidates}


def render_markdown(report: dict) -> str:
    lines = ["# Education election comparison", "", "Settlement is positive for tax due and negative for a refund.", ""]
    if not report["ranked"]:
        lines.extend(["Candidates are unranked. Settlement estimates may omit changing items.", ""])
    lines.extend(f"- {reason}." for reason in report["limitations"])
    lines.extend(["", "| Rank | Election by student | Federal tax | Refundable AOTC | Federal settlement | State tax | State settlement | Combined settlement |",
                  "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
    columns = ("federal_tax", "refundable_aotc", "federal_settlement", "state_tax", "state_settlement", "combined_settlement")
    for candidate in report["candidates"]:
        elections = ", ".join(
            f"Student {row['student_number']}: {row['credit'] or 'No credit'}"
            + (f" on ${row['credit_expenses_allocated']:,.2f}" if row["credit"] else "")
            + (" (separate return)" if row["credit"] and not row["credit_on_return"] else "")
            + (f", scholarship income ${row['scholarship_included']:,.2f}" if row["scholarship_included"] else "")
            for row in candidate["students"])
        if candidate["baseline"]:
            elections += " (recorded)"
        amounts = " | ".join(f"${candidate[key]:,.2f}" if candidate[key] is not None else "—" for key in columns)
        lines.append(f"| {candidate.get('rank', '—')} | {elections} | {amounts} |")
    return "\n".join(lines)


def _main(argv: list) -> int:
    parser = argparse.ArgumentParser(prog="agents.lib.education_plan")
    parser.add_argument("--result", default="result.json")
    parser.add_argument("--year", required=True)
    parser.add_argument("--name", default="education-plan")
    parser.add_argument("--no-save", action="store_true")
    add_workspace_argument(parser)
    args = parser.parse_args(argv)
    try:
        workspace = resolve_workspace(args.workspace).resolve()
        year = _validate_year_arg(args.year)
        name = args.name
        baseline_path = resolve_under_workspace(args.result, workspace)
        result = _read_json(baseline_path)
        profile = _read_json(workspace / "taxpayer_profile.json")
        law = _read_json(workspace / f"tax_law_{year}.json")
        report = build_education_plan(result, profile, law, year, name=name, today=datetime.date.today())
        if not args.no_save:
            destination = workspace / "scenarios" / f"{name}.json"
            if destination.exists() and destination.samefile(baseline_path):
                raise ValueError("The scenario must have a different path from the baseline")
            scenario.save_scenario(workspace, name, report)
    except (AttributeError, KeyError, TypeError, OverflowError, OSError):
        print("Education comparison unavailable: incomplete or invalid workspace inputs.", file=sys.stderr)
        return 2
    except (ValueError, ProjectionError, RolloverError, scenario.ScenarioError, WorkspaceError) as exc:
        print(f"Education comparison unavailable: {redact(exc)}", file=sys.stderr)
        return 2
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
