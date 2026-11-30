"""Compare postsecondary education elections from a computed return (AA125)."""

import argparse
import datetime
import itertools
import sys
from typing import NamedTuple

from agents.lib import scenario
from agents.lib.projection import (
    ProjectionError, _normalize_state_code, _read_json, _resolve_state_no_income_tax, _validate_tax_law_year,
)
from agents.lib.rollover import RolloverError, _validate_year_arg
from agents.lib.secure_fs import redact
from agents.lib.tax_computations import (
    _AOTC_TIER1_EXPENSES, _AOTC_TIER2_EXPENSES, _LLC_EXPENSE_CAP,
    compute_education_credits, compute_qtp_coordination,
)
from agents.lib.tax_computations._shared import _normalize_filing_status
from agents.lib.tax_computations.federal.government_benefits import _money
from agents.lib.tax_law_fetcher import _get_path
from agents.lib.tie_out import ca_values_agree, qtp_student_rows
from agents.lib.workspace import WorkspaceError, add_workspace_argument, resolve_under_workspace, resolve_workspace
from agents.lib.yoy_diff import _section_present


_AOTC_EXPENSE_CAP = _AOTC_TIER1_EXPENSES + _AOTC_TIER2_EXPENSES
_STATE_LINES = {
    "CA": ("california_540", "line_78", ("line_91", "line_92")),
    "NY": ("new_york_it201", "line_76_total_payments", ("line_59_sales_or_use_tax",)),
    "NC": ("north_carolina_d400", "line_23", ("line_18_use_tax",)),
}


class Election(NamedTuple):
    credit: str | None
    expenses: float
    allocated: float
    scholarship_included: float


def _coordinate(student, credit, expense, allocated, included):
    return compute_qtp_coordination(
        qtp_qualified_expenses=student["qtp_qualified_expenses"],
        credit_qualified_expenses=expense,
        tax_free_assistance=round(student["tax_free_assistance"] +
                                  student["scholarship_included"] - included, 2),
        credit=credit, credit_expenses_allocated=allocated,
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
                           row.get("credit_expenses_allocated"), included)
    if any(not ca_values_agree(row.get(key), value, exact=True) for key, value in baseline.items()):
        raise ValueError("Recompute the recorded Form 8863 student worksheet before comparing elections")
    if type(row.get("llc_eligible")) is not bool:
        raise ValueError("Confirm each student's LLC eligibility before comparing elections")
    if (baseline["credit"] == "LLC" and not row["llc_eligible"]
            or status == "MFS" and baseline["credit"] is not None):
        raise ValueError("The recorded education credit is incompatible with the eligibility facts")
    choices = [Election(None, baseline["credit_qualified_expenses"], 0.0, 0.0)]
    assistance = round(student["tax_free_assistance"] + included, 2)
    for credit, eligible, cap in (("AOTC", baseline["aotc_eligible"], _AOTC_EXPENSE_CAP),
                                  ("LLC", row["llc_eligible"], _LLC_EXPENSE_CAP)):
        if not eligible or status == "MFS":
            continue
        expense_field = f"{credit.lower()}_qualified_expenses"
        default = baseline["credit_qualified_expenses"] if baseline["credit"] == credit else None
        expense = _money(row.get(expense_field, default), expense_field)
        if expense > baseline["qtp_qualified_expenses"]:
            raise ValueError("Credit qualified expenses exceed the reviewed QTP qualified expenses")
        adjusted = max(0.0, round(expense - assistance, 2))
        if adjusted:
            choices.append(Election(credit, expense, min(cap, adjusted), 0.0))
        if credit == "AOTC" and adjusted < cap and expense >= cap:
            release = round(assistance + cap - expense, 2)
            if 0 < release <= flexible:
                choices.append(Election(credit, expense, cap, release))
    return student, choices


def _llc_allocations(students: list[dict], choices: tuple[Election, ...]) -> list[float]:
    """Use the household LLC pool first where it generates the least QTP income."""
    amounts = [choice.allocated for choice in choices]
    chunks: list[tuple[float, int, float]] = []
    for index, (student, (credit, _expense, limit, _included)) in enumerate(zip(students, choices)):
        if credit != "LLC":
            continue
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


def _state_settlement(report: scenario.ScenarioReport, result: dict, no_state_tax: bool, reasons: set) -> dict:
    effect = report.state_effect or {}
    if effect.get("modeled"):
        point = effect["points"][1]
        section, payment_line, fixed_tax_lines = _STATE_LINES[effect["state"]]
        state_return = result.get(section) or {}
        tax = point["anchored_total_tax"]
        payments = scenario._known_non_negative(state_return.get(payment_line))
        if payments is None:
            reasons.add("Reviewed state payments are unavailable")
        fixed_tax = sum(_money(state_return.get(line) or 0, line) for line in fixed_tax_lines)
        return {"state_tax": tax, "state_tax_before_credits": point.get("tax_before_credits"),
                "state_settlement": None if payments is None else round(tax + fixed_tax - payments, 2)}
    if no_state_tax:
        return {"state_tax": 0.0, "state_tax_before_credits": 0.0, "state_settlement": 0.0}
    reasons.update(effect.get("limitations") or ["State effect is unavailable"])
    return dict.fromkeys(("state_tax", "state_tax_before_credits", "state_settlement"))


def build_education_plan(result: dict, profile: dict, law: dict, year: int, *,
                         name: str, today: datetime.date) -> dict:
    """Price one household product of the reviewed education alternatives."""
    scenario.read_tax_year(result, year)
    _validate_tax_law_year(law, year)
    form = result["form_1040"]
    status = _normalize_filing_status(result["meta"].get("filing_status") or profile.get("filing_status"))
    section = result.get("form_8863") or {}
    rows = qtp_student_rows(result)
    if not rows or len(rows) != len(section.get("students", [])):
        raise ValueError("Record a coordinated Form 8863 QTP worksheet for each student")
    ids = [row.get("student_id") for row in rows]
    if any(not isinstance(i, str) or not i.strip() for i in ids) or len(set(ids)) != len(ids):
        raise ValueError("Each education worksheet needs a unique student_id")
    students, choices = zip(*(_student_choices(row, status) for row in rows))
    students = list(students)
    baseline_magi = _money(section.get("magi"), "Form 8863 MAGI", signed=True)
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
    if (base_nonref != _money(section.get("nonrefundable_credit_schedule3_line3"), "recorded education credit")
            or base_refund != _money(section.get("refundable_aotc_line29"), "recorded refundable AOTC")
            or base_refund != _money(form.get("line_29_refundable_aotc", 0), "Form 1040 line 29")):
        raise ValueError("The recorded allocation does not reproduce Form 8863 credits to the cent")
    if round(sum(row["qualified_expenses"] for row in rows if row["credit"] == "LLC"), 2) > _LLC_EXPENSE_CAP:
        raise ValueError("The recorded LLC allocations exceed the per-return expense cap")
    remaining_credits = round(_money(form.get("line_20_schedule3_line8", 0), "Schedule 3 total credits") - base_nonref, 2)
    fixed_payments = round(_money(form.get("line_33_total_payments"), "Form 1040 line 33") - base_refund, 2)
    if remaining_credits < 0 or fixed_payments < 0:
        raise ValueError("The recorded education credits disagree with Form 1040 totals")

    reasons: set[str] = set()
    flags = profile.get("flags") or {}
    no_state_tax, state_mismatch, _ = _resolve_state_no_income_tax(
        law, _normalize_state_code((profile.get("address") or {}).get("state")), year)
    if state_mismatch:
        reasons.add("The covered-year state cache disagrees with the reviewed state")
    if no_state_tax and (any(_section_present(result, section) for section, _, _ in _STATE_LINES.values())
                         or _section_present(result, "california_540nr") or _section_present(result, "new_york_it203")
                         or any(flags.get(key) is True for key in ("moved_states_this_year",
                             "has_nonresident_source_income", "statutory_resident_of_another_state"))):
        no_state_tax = False
        reasons.add("Separate state income or residency obligations need a reviewed settlement")
    ca = result.get("california_540") or {}
    ca_nr = result.get("california_540nr") or {}
    if flags.get("may_qualify_for_eic") is not False or _money(form.get("line_27_eic", 0), "EIC"):
        reasons.add("Federal EIC is claimed or still possible")
    if any(_money(state_form.get(line, 0), "California family credit")
           for state_form, lines in ((ca, ("line_75", "line_76", "line_77")),
                                     (ca_nr, ("line_85", "line_86", "line_87"))) for line in lines):
        reasons.add("California refundable family credits are present")
    if _money(form.get("line_38_estimated_tax_penalty", 0), "Form 1040 line 38"):
        reasons.add("The federal estimated-tax penalty can change")
    if year != 2025:
        reasons.add("Education elections are reviewed for TY2025 only")
    if any(row["qtp_gross_distributions_total"] > row["qtp_qualified_expenses"] for row in rows):
        reasons.add("Form 5329 Part II or FTB 3805P can change for an over-distribution")
    niit_key = {"MFJ": "mfj", "QSS": "mfj", "MFS": "mfs"}.get(status, "single")
    niit_threshold = scenario._known_non_negative(_get_path(law, f"federal.niit.threshold.{niit_key}"))
    if not niit_threshold:
        reasons.add("The covered-year NIIT threshold is unavailable")
    ctc = round(_money(form.get("line_19_ctc", 0), "Form 1040 line 19")
                + _money(form.get("line_28_refundable_actc", 0), "Form 1040 line 28"), 2)

    original_included = tuple(student["scholarship_included"] for student in students)
    original_income, other_return = _candidate_income(students, rows, original_included)
    original = tuple(Election(row["credit"], row["credit_qualified_expenses"], row["qualified_expenses"], included)
                     for row, included in zip(rows, original_included))
    candidates, seen = [], set()
    for index, combination in enumerate(itertools.chain([original], itertools.product(*choices))):
        allocated = [choice.allocated for choice in original] if index == 0 else _llc_allocations(students, combination)
        signature = tuple((choice.credit, amount, choice.scholarship_included)
                          for choice, amount in zip(combination, allocated))
        if signature in seen:
            continue
        seen.add(signature)
        included = tuple(choice.scholarship_included for choice in combination)
        worksheets = [
            _coordinate(student, credit, expense, amount, scholarship)
            for student, (credit, expense, _limit, scholarship), amount in zip(students, combination, allocated)
        ]
        income, off_return = _candidate_income(students, worksheets, included)
        if off_return != other_return:
            reasons.add("Taxable education income changes on a recipient's separate return")
        delta_income = round(income - original_income, 2)
        report = scenario.build_report(result, profile, law, year, name, {"other_income": delta_income}, None, today)
        magi = round(baseline_magi + report.diff.delta_agi, 2)
        delta_regular_tax = round(report.scenario_outcome.tax_before_credits - report.base_outcome.tax_before_credits, 2)
        tax_before_credits = max(0.0, round(line18 + delta_regular_tax, 2))
        credit_limit = max(0.0, round(baseline_limit + tax_before_credits - line18, 2))
        credits = compute_education_credits(magi, status, worksheets, credit_limit, no_refund)
        nonref = credits["nonrefundable_credit"]
        federal_tax = round(report.diff.anchored_scenario_total_tax + base_nonref - nonref, 2)
        if niit_threshold and magi > niit_threshold:
            reasons.add("Modified AGI exceeds the covered-year NIIT threshold")
        available_for_ctc = round(tax_before_credits - remaining_credits - nonref, 2)
        if max(ctc, report.scenario_outcome.ctc) > max(0, available_for_ctc):
            reasons.add("The child tax credit is limited by available tax in a candidate")
        if report.salt_cap_may_move or report.medical_floor_may_move or report.schedule_a_held:
            reasons.add("Schedule A may change beyond the reviewed repricing inputs")
        state = _state_settlement(report, result, no_state_tax, reasons)
        federal_settlement = round(federal_tax - fixed_payments - credits["refundable_aotc"], 2)
        combined = None if state["state_settlement"] is None else round(federal_settlement + state["state_settlement"], 2)
        candidates.append({
            "baseline": index == 0, "magi": magi, "income_change": delta_income,
            "qtp_taxable_earnings": round(sum(row["qtp_taxable_earnings_on_return"] for row in worksheets), 2),
            "credit_limit_worksheet": credit_limit, "federal_tax_before_credits": tax_before_credits,
            "nonrefundable_education_credit": nonref, "refundable_aotc": credits["refundable_aotc"],
            "federal_tax": federal_tax, "federal_settlement": federal_settlement,
            **state, "combined_settlement": combined,
            "students": [{**worksheet, "student_id": student_id, "scholarship_included": scholarship}
                         for worksheet, student_id, scholarship in zip(worksheets, ids, included)],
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
    lines.extend(f"- {reason}. Candidates are unranked." for reason in report["limitations"])
    lines.extend(["", "| Rank | Election by student | Federal tax | Refundable AOTC | Federal settlement | State tax | State settlement | Combined settlement |",
                  "| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |"])
    columns = ("federal_tax", "refundable_aotc", "federal_settlement", "state_tax", "state_settlement", "combined_settlement")
    for candidate in report["candidates"]:
        elections = ", ".join(
            f"Student {i}: {row['credit'] or 'No credit'}"
            + (f", scholarship income ${row['scholarship_included']:,.2f}" if row["scholarship_included"] else "")
            for i, row in enumerate(candidate["students"], 1))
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
        name = scenario._validate_name(args.name)
        result = _read_json(resolve_under_workspace(args.result, workspace))
        profile = _read_json(workspace / "taxpayer_profile.json")
        law = _read_json(workspace / f"tax_law_{year}.json")
        report = build_education_plan(result, profile, law, year, name=name, today=datetime.date.today())
        if not args.no_save:
            scenario.save_scenario(workspace, name, report)
    except (KeyError, ValueError, TypeError, OverflowError, OSError, ProjectionError,
            RolloverError, scenario.ScenarioError, WorkspaceError) as exc:
        print(f"Education comparison unavailable: {redact(exc)}", file=sys.stderr)
        return 2
    print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
