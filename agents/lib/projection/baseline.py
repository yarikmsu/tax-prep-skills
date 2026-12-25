"""A projection laid out as the lines of a return, for planning in December.

`/tax-harvest`, `/tax-roth-convert` and `/tax-scenario` price a move from a
finished return, and their moves must be made by December 31, before that
return exists. The projection has worked the same full year, so its figures
stand in. They are marked, and every tool that files, checks or carries a
return forward refuses them (`rollover.projection_refusal`)."""
import json
from pathlib import Path

from agents.lib.projection import ProjectionError, ProjectionReport, _canonical_status, _declared_answer, _num
from agents.lib.projection.types import SCHEDULE_1A_UNFETCHED_NOTE
from agents.lib.secure_fs import atomic_write, redact, secure_path


def projected_result(report: ProjectionReport, profile: dict) -> dict:
    """The planners' starting lines, from the projection's own figures."""
    proj, fed = report.proj, report.federal
    profit = round(proj.self_employment_net, 2)
    if profit > 0 and fed.qbi_over_threshold:
        raise ProjectionError(
            "Taxable income is over the limit where the deduction for a business depends on the wages and property of "
            "that business, which a projection does not have. The planning tools cannot start from this projection.")
    status = _canonical_status(profile.get("filing_status"), "projected baseline")
    below_agi = {"line_12_standard_deduction": fed.deduction, "line_13a_qbi_deduction": fed.qbi_deduction,
                 "line_13b_schedule_1a_deductions": fed.schedule_1a_deduction,
                 "line_13c_charitable_non_itemizer": fed.charitable_non_itemizer_deduction}
    result: dict = {
        "meta": {"tax_year": report.year, "filing_status": status, "projected_as_of": f"{report.year}-{report.as_of}",
                 "projection_notes": _tax_notes(report)},
        "form_1040": {
            "line_1z_total_wages": proj.wages, "line_2b_taxable_interest": proj.taxable_interest,
            "line_3a_qualified_dividends": proj.qualified_dividends,
            "line_3b_ordinary_dividends": proj.ordinary_dividends,
            "line_8_schedule1_other": round(proj.other_income + profit, 2),
            "line_10_adjustments": fed.adjustments,
            # Line 11 keeps a loss; the projection's own AGI stops at 0.
            "line_11_agi": round(fed.gross_income - fed.adjustments, 2),
            **below_agi, "line_14_total_deductions": round(sum(below_agi.values()), 2),
            "line_15_taxable_income": fed.taxable_income, "line_24_total_tax": fed.total_tax},
        "schedule_d": {
            "part_i_short_term": {"line_7_net_short_term": proj.capital_gains_short},
            # The old single gain field is long-term.
            "part_ii_long_term": {"line_15_net_long_term": round(proj.capital_gains_long + proj.capital_gains, 2)}},
        "form_8959_additional_medicare": {"line_4_total_medicare_wages": proj.medicare_wages or proj.wages}}
    if fed.schedule_a is not None:
        result["schedule_a"] = {**fed.schedule_a,
                                "charitable_limits_confirmed": proj.schedule_a_charitable_limits_confirmed}
    elif proj.itemized_deductions:
        result["schedule_a"] = {"use_itemized": fed.itemized, "itemized_total": proj.itemized_deductions}
    if proj.schedule_1a_se_tips:
        tips = min(proj.schedule_1a_se_tips, max(0.0, profit), fed.schedule_1a_deduction)
        result["schedule_1a"] = {"tips": {"allowed": tips}, "se_tips_deducted": tips}
    if profit:
        result.update(_business_sections(proj, fed, report.year, profit))
    return result


def _tax_notes(report: ProjectionReport) -> "list[str]":
    """The projection's own warnings about its tax, which the planners start from."""
    return [note for note in (
        report.federal.amt_note, SCHEDULE_1A_UNFETCHED_NOTE if report.federal.schedule_1a_unfetched else None,
        report.mfs_deduction_note, report.itemized_deduction_note, report.charitable_gifts_note) if note]


def _business_sections(proj, fed, year: int, profit: float) -> dict:
    """The one business of the projection, on the lines the planners check it against."""
    pay = proj.ss_wages if proj.business_owner_ss_wages is None else proj.business_owner_ss_wages
    sections: dict = {
        "schedule_c": {"line_1_gross_receipts": max(0.0, profit), "line_7_gross_income": max(0.0, profit),
                       "line_28_total_expenses": max(0.0, -profit), "line_31_net": profit},
        "schedule_1_other_income": {
            "computed_tax_year": year, "remaining_income": proj.other_income, "remaining_income_confirmed": True,
            "miscellaneous_other_income": 0, "gambling_income": 0, "schedule_c_excluded_from_remaining": True,
            "schedule_1_line_3_business_income": profit, "total": round(proj.other_income + profit, 2)}}
    if profit > 0:
        sections["schedule_se"] = {
            "schedule_1_line_15_deductible_se_tax": fed.adjustments, "schedule_2_line_4_se_tax": fed.se_tax,
            "by_owner": {"primary": {"schedule_c_net_subject_to_se": profit, "line_8d_social_security_wages": pay or 0.0}}}
    return sections


def _require_the_answers(overrides: dict, prior_year: dict) -> None:
    """Two facts a projection can hold without saying so, each of which moves a plan's saving."""
    counted = _declared_answer(overrides, "last_year_capital_loss_counted")
    split = [abs(_num(prior_year.get(f"capital_loss_carryforward_{term}_term"), "prior_year capital loss"))
             for term in ("short", "long")]
    recorded = sum(split) or abs(_num(prior_year.get("capital_loss_carryforward"), "prior_year capital loss"))
    if counted is None or (recorded and abs(counted - recorded) >= 1):
        raise ProjectionError(
            "forecast_overrides.last_year_capital_loss_counted is "
            + ("not set" if counted is None else "not the unused capital loss that the profile records from last year")
            + ". Add last year's unused capital loss (its capital loss carryover) to capital_gains_short or "
            "capital_gains_long as a negative amount, then enter that loss here as a positive amount, 0 if there was "
            "none. Left out, a new loss looks worth more than it is.")
    benefits = _declared_answer(overrides, "social_security_in_other_income")
    if benefits is None:
        raise ProjectionError("forecast_overrides.social_security_in_other_income is not set. Enter how much of "
                              "other_income is taxable Social Security, 0 if none.")
    if benefits:
        raise ProjectionError("The planning tools cannot start from a projection with Social Security benefits: more "
                              "income can make more of the benefits taxable, which it does not rework. Use a finished return.")


def save_baseline(workspace: Path, report: ProjectionReport, inputs: dict, profile: dict) -> Path:
    """Write projections/TY<year>_baseline.json, owner-only."""
    _require_the_answers(inputs.get("forecast_overrides") or {}, profile.get("prior_year") or {})
    content = json.dumps(projected_result(report, profile), indent=2)
    folder = Path(workspace) / "projections"
    target = folder / f"TY{report.year}_baseline.json"
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
        secure_path(folder)  # refuses a link, so nothing is written outside the workspace
        with atomic_write(target) as handle:
            handle.write(content)
    except OSError as exc:
        raise ProjectionError(f"Could not write {redact(target.name)}: {redact(exc)}") from None
    return target
