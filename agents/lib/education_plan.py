"""Compare postsecondary education elections from a computed return (AA125)."""

import argparse
import datetime
import itertools
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass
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


_CREDIT_TIERS = {"AOTC": (_AOTC_TIER1_EXPENSES, _AOTC_EXPENSE_CAP), "LLC": (_LLC_EXPENSE_CAP,)}
# The claims each state pays out of an overpayment before the amount applied
# forward: New York's other penalties and North Carolina's contributions.
_OVERPAYMENT_CLAIMS = {"CA": (), "NY": ("line_82_other_penalties",), "NC": ("line_30", "line_31", "line_32")}
# Credits that follow the education credits and are limited by the tax left.
_TAX_LIMITED_CREDIT_FLAGS = ("has_energy_credits", "has_ev_purchase", "has_adoption_expenses")
# Below the ceiling the filed Tax Table prices the middle of a $50 federal row
# (at most 22% in 2025) and a $100 California row (at most 9.3%), so a
# candidate's tax is within about $6 federal and $5 state of exact brackets,
# and two candidates within $22 of each other. $25 covers both.
_TAX_TABLE_TIE = 25
# The markdown table shows the lowest settlements and the recorded election;
# the saved scenario keeps every candidate.
_TABLE_ROWS = 15


class Election(NamedTuple):
    credit: str | None
    expenses: float
    allocated: float
    scholarship_included: float
    credit_on_return: bool


@dataclass
class _Return:
    """The reviewed return, reconciled to the cent before any repricing."""
    result: dict
    profile: dict
    law: dict
    year: int
    status: str
    rows: list
    students: list
    choices: tuple
    magi: float
    agi: float
    limit: float
    no_refund: bool
    line18: float
    line19: float
    line23: float
    line24: float
    nonrefundable: float
    remaining_credits: float
    prior_credits: float
    fixed_payments: float

    @property
    def form(self) -> dict:
        return self.result["form_1040"]

    @property
    def section(self) -> dict:
        return self.result.get("form_8863") or {}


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


def _read_scholarship(row: dict, student: dict) -> None:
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
    student.update(scholarship_flexible=flexible, scholarship_included=included,
                   scholarship_on_return=recipient is True)


def _credit_elections(credit: str, expense: float, assistance: float, flexible: float,
                      unfunded: float, claim_here: bool) -> list[Election]:
    """The allocations and scholarship inclusions at which a credit's rate or
    the 529 cost of its expenses changes: each credit tier, the expenses
    nothing else pays, and the inclusion that reaches each tier."""
    tiers = _CREDIT_TIERS[credit]
    cap = tiers[-1]
    adjusted = max(0.0, round(expense - assistance, 2))
    amounts = {min(cap, adjusted), min(cap, adjusted, unfunded), *(tier for tier in tiers if tier < adjusted)}
    elections = [Election(credit, expense, amount, 0.0, claim_here) for amount in sorted(amounts) if amount > 0]
    for tier in tiers:
        release = min(flexible, round(assistance + tier - expense, 2))
        raised = max(0.0, round(expense - assistance + release, 2))
        if release > 0 and raised > adjusted:
            elections.append(Election(credit, expense, min(cap, raised), release, claim_here))
    return elections


def _student_choices(row: dict, status: str) -> tuple[dict, list[Election]]:
    """Normalize a reviewed election and list its allowable alternatives."""
    student = dict(row)
    _read_scholarship(row, student)
    included = student["scholarship_included"]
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
    unfunded = max(0.0, round(baseline["qtp_qualified_expenses"] - assistance
                              - baseline["qtp_gross_distributions_total"], 2))
    for credit, eligible in (("AOTC", baseline["aotc_eligible"]), ("LLC", row["llc_eligible"])):
        if not eligible or status == "MFS" and claim_here:
            continue
        expense_field = f"{credit.lower()}_qualified_expenses"
        default = baseline["credit_qualified_expenses"] if baseline["credit"] == credit else None
        expense = _money(row.get(expense_field, default), expense_field)
        if expense > baseline["qtp_qualified_expenses"]:
            raise ValueError("Credit qualified expenses exceed the reviewed QTP qualified expenses")
        choices.extend(_credit_elections(credit, expense, assistance, student["scholarship_flexible"],
                                         unfunded, claim_here))
    return student, choices


def _llc_allocations(students: list[dict], choices: tuple[Election, ...]) -> list[float]:
    """Use the household LLC pool first where it generates the least QTP
    income, and last where that income lands on a separate return."""
    amounts = [choice.allocated for choice in choices]
    chunks: list[tuple[bool, float, int, float]] = []
    for index, (student, choice) in enumerate(zip(students, choices)):
        if choice.credit != "LLC" or not choice.credit_on_return:
            continue
        limit = choice.allocated
        gross = student["qtp_gross_distributions_total"]
        aid = student["tax_free_assistance"] + student["scholarship_included"] - choice.scholarship_included
        slack = min(limit, max(0.0, round(student["qtp_qualified_expenses"] - aid - gross, 2)))
        forms = student["qtp_distributions"]
        earnings = sum(max(0, row["box_2"]) for row in forms if row["recipient_on_return"])
        elsewhere = any(not row["recipient_on_return"] and row["box_2"] > 0 for row in forms)
        chunks.extend(((False, 0.0, index, slack),
                       (elsewhere, earnings / gross if gross else 0.0, index, limit - slack)))
        amounts[index] = 0.0
    remaining = _LLC_EXPENSE_CAP
    for _elsewhere, _cost, index, size in sorted(chunks):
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
            claims = sum(_amount(form, line) for line in _OVERPAYMENT_CLAIMS[code])
            if forward + claims > max(0.0, round(payments - tax - use_tax - penalty, 2)):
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


def _read_students(result: dict, status: str) -> tuple[list, list, tuple]:
    section = result.get("form_8863") or {}
    rows = qtp_student_rows(result)
    if not rows or len(rows) != len(section.get("students", [])):
        raise ValueError("Record a coordinated Form 8863 QTP worksheet for each student")
    ids = [row.get("student_id") for row in rows]
    if any(not isinstance(i, str) or not i.strip() for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Each education worksheet needs a unique student_id")
    students, choices = zip(*(_student_choices(row, status) for row in rows))
    distribution_ids = [form["doc_id"] for student in students for form in student["qtp_distributions"]]
    if len(set(distribution_ids)) != len(distribution_ids):
        raise ValueError("Each Form 1099-Q distribution belongs to one student")
    return rows, list(students), choices


def _read_return(result: dict, profile: dict, law: dict, year: int) -> _Return:
    """Reconcile the recorded Form 8863 and the Form 1040 lines it feeds."""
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
    rows, students, choices = _read_students(result, status)
    section = result.get("form_8863") or {}
    magi = _money(section.get("magi"), "Form 8863 MAGI", signed=True)
    agi = _money(form.get("line_11_agi"), "Form 1040 AGI", signed=True)
    if round(agi - magi, 2) > 0.01 and magi != math.floor(agi + 0.5):
        raise ValueError("Form 8863 MAGI cannot be below Form 1040 AGI")
    limit = _money(section.get("credit_limit_worksheet"), "Form 8863 Credit Limit Worksheet")
    line18 = _money(form.get("line_18_tax_plus_schedule2"), "Form 1040 line 18")
    if limit > line18:
        raise ValueError("The Form 8863 Credit Limit Worksheet cannot exceed Form 1040 line 18")
    no_refund = section.get("no_refundable_aotc_checkbox")
    if not isinstance(no_refund, bool):
        raise ValueError("Confirm Form 8863's refundable-AOTC checkbox")
    credits = compute_education_credits(magi, status, rows, limit, no_refund)
    recorded_credits = {
        "aotc_tentative": "aotc_tentative", "llc_tentative": "llc_tentative",
        "nonrefundable_credit_schedule3_line3": "nonrefundable_credit",
        "refundable_aotc_line29": "refundable_aotc",
    }
    if (any(_money(section.get(field), f"Form 8863 {field}") != credits[key]
            for field, key in recorded_credits.items())
            or credits["refundable_aotc"] != _amount(form, "line_29_refundable_aotc")):
        raise ValueError("The recorded allocation does not reproduce Form 8863 credits to the cent")
    if credits["phase_out_ratio"] == 0 and any(row["qualified_expenses"] > 0 for row in rows):
        raise ValueError("The recorded education credit is fully phased out")
    if round(sum(row["qualified_expenses"] for row in rows if row["credit"] == "LLC"), 2) > _LLC_EXPENSE_CAP:
        raise ValueError("The recorded LLC allocations exceed the per-return expense cap")
    remaining_credits = round(_amount(form, "line_20_schedule3_line8") - credits["nonrefundable_credit"], 2)
    prior_credits = section.get("credit_limit_prior_credits")
    if prior_credits is None:
        prior_credits = round(line18 - limit, 2)
    prior_credits = _money(prior_credits, "Form 8863 Credit Limit Worksheet prior credits")
    ftc = _amount(form, "schedule_3_line_1_foreign_tax_credit")
    if not ftc <= prior_credits <= remaining_credits or max(0.0, round(line18 - prior_credits, 2)) != limit:
        raise ValueError("The Form 8863 Credit Limit Worksheet disagrees with recorded Schedule 3 credits")
    ret = _Return(result, profile, law, year, status, rows, students, choices, magi, agi, limit, no_refund,
                  line18, _amount(form, "line_19_ctc"), _amount(form, "line_23_other_taxes"),
                  _money(form.get("line_24_total_tax"), "Form 1040 line 24"), credits["nonrefundable_credit"],
                  remaining_credits, prior_credits, 0.0)
    _reconcile_settlement(ret, credits["refundable_aotc"])
    return ret


def _reconcile_settlement(ret: _Return, refundable_aotc: float) -> None:
    form = ret.form
    schedule3 = round(ret.remaining_credits + ret.nonrefundable, 2)
    if ret.line24 != round(max(0.0, ret.line18 - schedule3 - ret.line19) + ret.line23, 2):
        raise ValueError("Form 1040 line 24 does not reconcile with the recorded credits and other taxes")
    ret.fixed_payments = round(sum(_amount(form, line) for line in (
        "line_25d_total_withholding", "line_26_estimated_payments",
        "line_27_eic", "line_28_refundable_actc", "line_31_schedule3_part2")), 2)
    if _money(form.get("line_33_total_payments"), "Form 1040 line 33") != round(ret.fixed_payments + refundable_aotc, 2):
        raise ValueError("Form 1040 line 33 does not reconcile with the recorded refundable AOTC and payments")


def _dependent_answers(profile: dict, status: str) -> list:
    exemptions = profile.get("ca_exemptions") or {}
    people = ("primary", "spouse") if status == "MFJ" else ("primary",)
    return [exemptions.get(f"{who}_can_be_claimed") for who in people]


def _screen_return(ret: _Return) -> tuple[set[str], dict]:
    """Return-wide limitations, and the facts each candidate is screened against."""
    result, profile, law, form = ret.result, ret.profile, ret.law, ret.form
    reasons: set[str] = set()
    flags = profile.get("flags") or {}
    resident = _normalize_state_code((profile.get("address") or {}).get("state"))
    no_state_tax, state_mismatch, _ = _resolve_state_no_income_tax(law, resident, ret.year)
    if state_mismatch:
        reasons.add("The covered-year state cache disagrees with the reviewed state")
    other_state_return = any(state.regime != "none" and state.code != resident
                             and _section_present(result, state.section) for state in STATE_SECTIONS)
    if other_state_return or any(flags.get(key) is True for key in (
            "moved_states_this_year", "has_nonresident_source_income",
            "statutory_resident_of_another_state", "moved_abroad_this_year")):
        no_state_tax = False
        reasons.add("Separate state income or residency obligations need a reviewed settlement")
    if flags.get("may_qualify_for_eic") is not False or _amount(form, "line_27_eic"):
        reasons.add("Federal EIC is claimed or still possible")
    if any(_amount(result.get(ca_section_key(variant)) or {}, line)
           for variant, lines in CA_FAMILY_CREDIT_LINES.items() for line in lines):
        reasons.add("California refundable family credits are present")
    if _amount(form, "line_38_estimated_tax_penalty"):
        reasons.add("The federal estimated-tax penalty can change")
    if ret.year != 2025:
        reasons.add("Education elections are reviewed for TY2025 only")
    if any(row["qtp_gross_distributions_total"] > row["qtp_qualified_expenses"] for row in ret.rows):
        reasons.add("Form 5329 Part II or FTB 3805P can change for an over-distribution")
    niit_key = {"MFJ": "mfj", "QSS": "mfj", "MFS": "mfs"}.get(ret.status, "single")
    niit_threshold = scenario._known_non_negative(_get_path(law, f"federal.niit.threshold.{niit_key}"))
    if not niit_threshold:
        reasons.add("The covered-year NIIT threshold is unavailable")
    try:
        has_ptc = _form_8962_required(flags) or _section_present(result, "form_8962")
    except CapabilityError:
        raise ValueError("Record valid Marketplace and Premium Tax Credit answers") from None
    form_8801 = _amount(result.get("form_6251") or {}, "form_8801_carryforward")
    ftc = _amount(form, "schedule_3_line_1_foreign_tax_credit")
    simplified_ftc = ftc if (result.get("form_1116_ftc") or {}).get("method") == "simplified" else 0.0
    screen = {
        "flags": flags, "resident": resident, "no_state_tax": no_state_tax, "niit_threshold": niit_threshold,
        "has_ptc": has_ptc,
        "ca_review": resident == "CA" or any(_section_present(result, ca_section_key(variant))
                                             for variant in CA_FAMILY_CREDIT_LINES),
        "ctc": round(ret.line19 + _amount(form, "line_28_refundable_actc"), 2),
        "has_amt": (_amount(form, "line_17_schedule2_part1") > 0 or _section_present(result, "form_6251")
                    or flags.get("has_iso_exercise") is True or form_8801 > 0),
        # Form 2441's rate, Form 1116's limit and Schedule R all move with AGI.
        "agi_credits": flags.get("has_dependent_care") is True or round(ret.remaining_credits - simplified_ftc, 2) > 0,
        # A later credit can absorb tax a smaller education credit frees only
        # when the recorded credits already used all of the tax.
        "later_credits": round(ret.line24 - ret.line23, 2) == 0 and (
            any(flags.get(key) is True for key in _TAX_LIMITED_CREDIT_FLAGS) or form_8801 > 0
            or round(ret.remaining_credits - ret.prior_credits, 2) > 0),
        "dependent": _dependent_answers(profile, ret.status),
    }
    return reasons, screen


def _income_reasons(ret: _Return, screen: dict, report: scenario.ScenarioReport, magi: float,
                    delta_income: float, reasons: set[str]) -> None:
    """Limitations that arise when a candidate changes this return's income."""
    flags, form, delta_agi = screen["flags"], ret.form, report.diff.delta_agi
    if screen["ca_review"] and not _income_rules_out_refundable_credit(
            {**form, "line_11_agi": round(ret.agi + delta_agi, 2)},
            _get_path(ret.law, "state.caleitc.income_limit"),
            _get_path(ret.law, "state.caleitc.investment_income_limit")):
        reasons.add("California refundable family credits are still possible")
    if screen["niit_threshold"] and magi > screen["niit_threshold"]:
        reasons.add("Modified AGI exceeds the covered-year NIIT threshold")
    if delta_income and ret.agi < 0:
        reasons.add("The federal scenario floors negative AGI")
    if delta_income and True in screen["dependent"]:
        reasons.add("A filer who can be claimed as a dependent has a standard deduction "
                    "and Form 8615 tax that can change")
    elif delta_income and any(type(answer) is not bool for answer in screen["dependent"]):
        reasons.add("Answer whether each filer can be claimed as a dependent")
    if report.salt_cap_may_move or report.medical_floor_may_move or report.schedule_a_held:
        reasons.add("Schedule A may change beyond the reviewed repricing inputs")
    if not delta_agi:
        return
    for applies, reason in (
        (screen["ca_review"] and flags.get("ca_has_coverage_penalty") is True,
         "The California coverage penalty can change"),
        (screen["has_ptc"], "The federal Premium Tax Credit can change"),
        (screen["has_amt"], "The federal alternative minimum tax can change"),
        (screen["agi_credits"], "Schedule 3 credits other than the education credits are held at their recorded amounts"),
        (_amount(form, "line_13b_schedule_1a_deductions"),
         "Federal Schedule 1-A deductions are held at the recorded amounts"),
        # The keystone carries them (held_adjustments), so its level matches
        # line 10; what is disclosed is that they stay fixed as AGI moves.
        (bool(report.inputs.get("held_adjustments"))
         or _amount(form, "line_10_adjustments") != report.base_outcome.adjustments,
         "Federal Schedule 1 adjustments beyond the modeled self-employment deduction are held"),
        (_amount(form, "line_13a_qbi_deduction"),
         "The federal qualified business income deduction needs a reviewed comparison"),
        (ret.section.get("credit_limit_prior_credits") is None
         and not ret.limit and ret.remaining_credits > ret.prior_credits,
         "The Form 8863 Credit Limit Worksheet needs the credits that precede education credits"),
    ):
        if applies:
            reasons.add(reason)


def _federal_settlement(ret: _Return, screen: dict, report: scenario.ScenarioReport, tax_before_credits: float,
                        credits: dict, reasons: set[str]) -> tuple[float, float]:
    form = ret.form
    nonref = credits["nonrefundable_credit"]
    available_for_ctc = round(tax_before_credits - ret.remaining_credits - nonref, 2)
    if available_for_ctc < 0 and ret.remaining_credits:
        reasons.add("Schedule 3 other nonrefundable credits can be limited by available tax")
    if max(screen["ctc"], report.scenario_outcome.ctc) > max(0.0, available_for_ctc):
        reasons.add("The child tax credit is limited by available tax in a candidate")
    net_ctc = max(0.0, round(ret.line19 + report.scenario_outcome.ctc - report.base_outcome.ctc, 2))
    if (screen["later_credits"]
            and round(tax_before_credits - nonref - net_ctc, 2) != round(ret.line18 - ret.nonrefundable - ret.line19, 2)):
        reasons.add("The available tax for later credits such as Form 5695, 8936, 8839 or 8801 can change")
    federal_tax = round(max(0.0, available_for_ctc - net_ctc) + ret.line23, 2)
    penalty = _amount(form, "line_38_estimated_tax_penalty")
    forward = _amount(form, "line_36_applied_to_next_year")
    settlement = round(federal_tax + penalty - ret.fixed_payments - credits["refundable_aotc"], 2)
    if forward > max(0.0, -settlement):
        reasons.add("The federal overpayment applied to next year may change")
    return federal_tax, round(settlement + forward, 2)


def _price_candidate(ret: _Return, screen: dict, combination: tuple, allocated: list, baseline: bool,
                     original_income: float, other_return: tuple,
                     price: Callable[[float], scenario.ScenarioReport], reasons: set[str]) -> dict | None:
    included = tuple(choice.scholarship_included for choice in combination)
    worksheets = [
        _coordinate(student, choice.credit, choice.expenses, amount,
                    choice.scholarship_included, choice.credit_on_return)
        for student, choice, amount in zip(ret.students, combination, allocated)
    ]
    income, off_return = _candidate_income(ret.students, worksheets, included)
    delta_income = round(income - original_income, 2)
    report = price(delta_income)
    magi = round(ret.magi + report.diff.delta_agi, 2)
    delta_regular_tax = round(report.scenario_outcome.tax_before_credits - report.base_outcome.tax_before_credits, 2)
    tax_before_credits = max(0.0, round(ret.line18 + delta_regular_tax, 2))
    credit_limit = max(0.0, round(tax_before_credits - ret.prior_credits, 2))
    credits = compute_education_credits(magi, ret.status, worksheets, credit_limit, ret.no_refund)
    if credits["phase_out_ratio"] == 0 and any(row["qualified_expenses"] > 0 for row in worksheets):
        return None
    if any(choice.credit is not None and not choice.credit_on_return for choice in combination):
        reasons.add("The education credit belongs to a separate return")
    if off_return != other_return:
        reasons.add("Taxable education income changes on a recipient's separate return")
    if screen["resident"] == "NY" and any(
        priced["qtp_taxable_earnings_on_return"] != recorded["qtp_taxable_earnings_on_return"]
        for priced, recorded in zip(worksheets, ret.rows)
    ):
        reasons.add("New York IT-201 line 30 treatment of 529 earnings needs a separate worksheet")
    _income_reasons(ret, screen, report, magi, delta_income, reasons)
    federal_tax, federal_settlement = _federal_settlement(ret, screen, report, tax_before_credits, credits, reasons)
    state = _state_settlement(report, ret.result, screen["no_state_tax"], reasons)
    combined = None if state["state_settlement"] is None else round(federal_settlement + state["state_settlement"], 2)
    return {
        "baseline": baseline, "magi": magi, "income_change": delta_income,
        "qtp_taxable_earnings": round(sum(row["qtp_taxable_earnings_on_return"] for row in worksheets), 2),
        "credit_limit_worksheet": credit_limit, "federal_tax_before_credits": tax_before_credits,
        "nonrefundable_education_credit": credits["nonrefundable_credit"], "refundable_aotc": credits["refundable_aotc"],
        "federal_tax": federal_tax, "federal_settlement": federal_settlement,
        **state, "combined_settlement": combined,
        "students": [
            {**{key: value for key, value in worksheet.items() if key != "qtp_distributions"},
             "student_number": number, "scholarship_included": scholarship}
            for number, (worksheet, scholarship) in enumerate(zip(worksheets, included), 1)
        ],
    }


def _pooled(student: dict, choice: Election, amount: float) -> Election:
    """Include only the scholarship the pooled allocation still uses: an
    inclusion sized to the student's own cap is wasted where the household
    LLC pool gives them less."""
    assistance = student["tax_free_assistance"] + student["scholarship_included"]
    needed = max(0.0, round(amount + assistance - choice.expenses, 2))
    return choice._replace(scholarship_included=min(choice.scholarship_included, needed))


def _combinations(ret: _Return):
    """The recorded election first, then each distinct household product."""
    original = tuple(Election(row["credit"], row["credit_qualified_expenses"],
                              row["credit_expenses_allocated"], student["scholarship_included"],
                              row["credit_on_return"])
                     for row, student in zip(ret.rows, ret.students))
    seen = set()
    for index, combination in enumerate(itertools.chain([original], itertools.product(*ret.choices))):
        if index == 0:
            allocated = [choice.allocated for choice in original]
        else:
            allocated = _llc_allocations(ret.students, combination)
            combination = tuple(
                _pooled(student, choice, amount) if amount else Election(None, choice.expenses, 0.0, 0.0, False)
                for student, choice, amount in zip(ret.students, combination, allocated)
            )
        signature = tuple((choice.credit, amount, choice.scholarship_included, choice.credit_on_return)
                          for choice, amount in zip(combination, allocated))
        if signature not in seen:
            seen.add(signature)
            yield index == 0, combination, allocated


def _notes(ret: _Return, candidates: list) -> list[str]:
    """Disclosures that leave the ranking in place."""
    notes = []
    ceiling = _get_path(ret.law, "federal.tax_table.max_taxable_income")
    if _amount(ret.form, "line_15_taxable_income") < (ceiling if isinstance(ceiling, (int, float)) else 100000):
        notes.append("Federal tax is priced with exact brackets. The filed Tax Table taxes the middle of each "
                     f"$50 row, so settlements within ${_TAX_TABLE_TIE} of each other can rank in either order.")
    if any(student["scholarship_flexible"] or student["qtp_gross_distributions_total"] for student in ret.students):
        notes.append("Candidates allocate expenses and include scholarship at each credit tier and at the expenses "
                     "a 529 does not pay. An amount between two of them can cost less where a tax bracket "
                     "boundary or the credit's MAGI phase-out falls between them.")
    if any(row["credit"] == "AOTC" and row["credit_on_return"]
           and row["credit_expenses_allocated"] < _AOTC_EXPENSE_CAP
           for candidate in candidates for row in candidate["students"]):
        notes.append("Each AOTC claim uses one of the student's four AOTC years. An AOTC on less than "
                     f"${_AOTC_EXPENSE_CAP:,.0f} of expenses can be worth less than keeping that year for later.")
    return notes


class _UnpricedIncomeChange(Exception):
    """The return's own income prices, and this change to it does not."""


def build_education_plan(result: dict, profile: dict, law: dict, year: int, *,
                         name: str, today: datetime.date) -> dict:
    """Price one household product of the reviewed education alternatives."""
    if name != redact(name):
        raise ValueError("Use a scenario name without sensitive identifiers")
    scenario._validate_name(name)
    ret = _read_return(result, profile, law, year)
    reasons, screen = _screen_return(ret)
    original_included = tuple(student["scholarship_included"] for student in ret.students)
    original_income, other_return = _candidate_income(ret.students, ret.rows, original_included)
    reports: dict[float, scenario.ScenarioReport] = {}

    def price(delta_income: float) -> scenario.ScenarioReport:
        if delta_income not in reports:
            try:
                reports[delta_income] = scenario.build_report(
                    result, profile, law, year, name, {"other_income": delta_income}, None, today)
            except (ValueError, scenario.ScenarioError) as exc:
                if delta_income:
                    raise _UnpricedIncomeChange(redact(exc)) from exc
                raise
        return reports[delta_income]

    candidates = []
    for baseline, combination, allocated in _combinations(ret):
        try:
            candidate = _price_candidate(ret, screen, combination, allocated, baseline,
                                         original_income, other_return, price, reasons)
        except _UnpricedIncomeChange as exc:
            reasons.add(f"Candidates that change income are left out where they cannot be priced: {exc}")
            continue
        if candidate is not None:
            candidates.append(candidate)
    if not reasons:
        candidates.sort(key=lambda candidate: candidate["combined_settlement"])
        for rank, candidate in enumerate(candidates, start=1):
            candidate["rank"] = rank
    return {"schema": "tax-education-plan/v1", "name": name, "tax_year": year,
            "created": today.isoformat(), "ranked": not reasons, "limitations": sorted(reasons),
            "notes": _notes(ret, candidates), "candidates": candidates}


def render_markdown(report: dict) -> str:
    lines = ["# Education election comparison", "", "Settlement is positive for tax due and negative for a refund.", ""]
    if not report["ranked"]:
        lines.extend(["Candidates are unranked. Settlement estimates may omit changing items.", ""])
    lines.extend(f"- {reason.rstrip('.')}." for reason in report["limitations"])
    lines.extend(f"- {note}" for note in report["notes"])
    lines.extend(["", "| Rank | Election by student | Federal tax | Refundable AOTC | Federal settlement | State tax | State settlement | Combined settlement |",
                  "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
    columns = ("federal_tax", "refundable_aotc", "federal_settlement", "state_tax", "state_settlement", "combined_settlement")
    # Unranked candidates are listed by their estimated settlement too.
    ordered = sorted(report["candidates"], key=lambda candidate: (
        candidate["combined_settlement"] is None, candidate["combined_settlement"] or 0.0))
    shown = ordered[:_TABLE_ROWS]
    shown += [candidate for candidate in ordered[_TABLE_ROWS:] if candidate["baseline"]]
    for candidate in shown:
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
    if len(shown) < len(report["candidates"]):
        lines.extend(["", f"{len(report['candidates']) - len(shown)} more candidates are in "
                      f"scenarios/{report['name']}.json."])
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
