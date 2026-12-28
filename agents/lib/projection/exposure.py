"""Reviewed AMT inputs, Medicare exposure and the December baseline of a projection.

The AMT and Medicare inputs are full-year worksheets, never annualized YTD or
archived preferences. The return and the law cache remain read-only.

The baseline lays a projection out as the lines of a return. `/tax-harvest`,
`/tax-roth-convert` and `/tax-scenario` price a move from a finished return, and
their moves must be made by December 31, before that return exists. The
projection has worked the same full year, so its figures stand in. They are
marked, and every tool that files, checks or carries a return forward refuses
them (`rollover.projection_refusal`).
"""

import json
import math
from dataclasses import replace
from pathlib import Path

from agents.lib.projection.types import (
    SCHEDULE_1A_UNFETCHED_NOTE, FederalProjection, ProjectedInputs, ProjectionError, ProjectionReport, StateProjection, is_status)
from agents.lib.secure_fs import atomic_write, redact, secure_path
from agents.lib.tax_computations import line_22_tax
from agents.lib.tax_computations.federal.amt import compute_form_6251, compute_form_8801_credit


AMT_NOT_MODELED = (
    "AMT NOT MODELED: complete amt_projection with reviewed full-year Form 6251 "
    "preferences and credits. Federal tax, balance, current-year safe harbor and "
    "payment recommendations exclude AMT and may be too low. This is not a zero-AMT finding."
)

AMT_ROOM = (
    "FEDERAL AMT NOT MODELED. The amounts that this plan knows bring none: about ${room:,.0f} of other items, such as the paper gain of "
    "incentive stock options that you exercise and keep, would have to come on top before the federal tax starts. That holds for the income "
    "and deductions of the projection: a later move can change it, and a state's own minimum tax, as in California, can start sooner. With any "
    "such item, complete amt_projection first: the federal tax and the payments here exclude AMT, and then they may be too low."
)

AMT_HELD = ("The projection worked the alternative minimum tax and found none. A plan does not work it again, and a large "
            "enough change can bring it in.")

_AMT_MONEY = {
    "iso_bargain_element", "private_activity_bond_interest", "salt_deducted",
    "senior_deduction", "section_68_reduction", "regular_foreign_tax_credit",
    "amt_foreign_tax_credit", "prior_minimum_tax_credit",
}
_AMT_KEYS = _AMT_MONEY | {
    "tax_year", "filing_status", "full_year_inputs_confirmed",
    "federal_agi_at_review", "unsupported_items", "california_adjustments",
    "california_deduction_at_review",
}

CA_AMT_NOT_MODELED = (
    "CALIFORNIA AMT NOT MODELED: {fix}. State tax, balance and 540-ES payments leave it out and may be "
    "too low, most of all in a year you exercise incentive stock options and keep the shares.")

ISO_SALE_NOTE = (
    "The minimum tax here comes with shares from incentive stock options exercised in {year} and not sold in that year. If the exercise is "
    "only planned, exercise fewer options. If it is done, shares sold by December 31, {year} leave this tax (Form 6251 line 2i), and a later "
    "sale does not change it. The gain of a sale is taxed as pay instead, also by a state that taxes income. Where the shares are worth less "
    "now than on the day of the exercise, such a sale can lower the tax of {year} a lot: `references/amt-irmaa.md` says how to compare it.")


def _number(value, where: str, *, signed=False) -> float:
    try:
        number = float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else math.nan
    except OverflowError:
        number = math.nan
    if not math.isfinite(number) or (not signed and number < 0):
        raise ProjectionError(f"{where} needs an explicit finite {'signed ' if signed else 'nonnegative '}number, including zero")
    return number


def _year(value, expected: int, where: str) -> None:
    if type(value) is not int or value != expected:
        raise ProjectionError(f"{where} must name the covered year")


def _unmodeled_credit_screen(profile: dict, *, foreign_credit_reviewed: bool = False) -> None:
    """Omitting a known credit can turn the nominally low fallback high."""
    prior = profile.get("prior_year")
    flags = profile.get("flags")
    prior = {} if prior is None else prior
    flags = {} if flags is None else flags
    if not isinstance(prior, dict) or not isinstance(flags, dict):
        raise ProjectionError("Review the profile's prior-year credit and foreign-tax records")
    foreign = flags.get("has_foreign_tax_paid", False)
    if type(foreign) is not bool:
        raise ProjectionError("Confirm has_foreign_tax_paid before using an AMT-excluding estimate")
    opening = _number(prior.get("amt_credit_carryforward", 0), "profile prior AMT credit")
    if opening > 0 or (foreign is True and not foreign_credit_reviewed):
        raise ProjectionError(
            "Complete amt_projection with the reviewed opening minimum-tax credit and "
            "FTC worksheets (or foreign_tax_credit_projection for the regular FTC alone) "
            "before projecting payments; omitting a known credit could overstate the estimate. "
            "A positive prior AMT credit still requires amt_projection.")


def review_frame(federal: FederalProjection) -> dict:
    """The income and tax a reviewed regular FTC worksheet is bound to."""
    return {"federal_agi_at_review": round(federal.gross_income - federal.adjustments, 2),
            "taxable_income_at_review": federal.taxable_income,
            "regular_tax_at_review": federal.tax_before_credits}


def _require_foreign_tax_flag(profile: dict, *credits: float) -> None:
    """A credit on a profile that records no foreign tax paid would lower this
    estimate below the return the same profile prepares without Form 1116."""
    flags = profile.get("flags")
    if any(credits) and (not isinstance(flags, dict) or flags.get("has_foreign_tax_paid") is not True):
        raise ProjectionError("A positive foreign tax credit requires flags.has_foreign_tax_paid: true; "
                              "resolve the profile before projecting the credit")


def _regular_foreign_tax_credit(raw, federal: FederalProjection,
                                profile: dict, fs: str, year: int | None) -> float:
    """Accept an allowed regular credit, never infer it from foreign taxes paid.

    Eligibility, elections, baskets and carryovers are reviewed outside this
    forecast. Bind that review to its income/deduction/tax frame so a stale
    credit cannot silently lower a changed projection's payment target.
    """
    keys = {"tax_year", "filing_status", "full_year_inputs_confirmed",
            "federal_agi_at_review", "taxable_income_at_review", "regular_tax_at_review",
            "regular_foreign_tax_credit"}
    name = "foreign_tax_credit_projection"
    if not isinstance(raw, dict) or set(raw) - keys:
        raise ProjectionError(f"{name} must be the documented reviewed regular FTC worksheet object")
    if type(year) is not int:
        raise ProjectionError("A reviewed regular foreign tax credit requires a covered tax year")
    _year(raw.get("tax_year"), year, f"{name}.tax_year")
    _year(profile.get("tax_year"), year, "taxpayer profile tax_year")
    if not is_status(raw.get("filing_status"), fs) or raw.get("full_year_inputs_confirmed") is not True:
        raise ProjectionError("Confirm the regular FTC worksheet's filing status and full-year inputs")
    for key, expected in review_frame(federal).items():
        value = _number(raw.get(key), f"{name}.{key}", signed=key == "federal_agi_at_review")
        if round(value, 2) != expected:
            raise ProjectionError(f"Rework the regular foreign tax credit at the projected {key}")
    credit = round(_number(raw.get("regular_foreign_tax_credit"), f"{name}.regular_foreign_tax_credit"), 2)
    if credit > federal.tax_before_credits:
        raise ProjectionError("Reviewed regular foreign tax credit cannot exceed regular income tax")
    _require_foreign_tax_flag(profile, credit)
    return credit


def _amt_law(tax_law: dict, fs: str) -> tuple[dict, dict, float]:
    """The covered year's `federal.amt`, its exemption and phase-out for this status, and the start of the 28% rate."""
    fed = tax_law.get("federal")
    cfg = fed.get("amt") if isinstance(fed, dict) else None
    if not isinstance(cfg, dict):
        raise ProjectionError("Fetch covered-year federal.amt exemptions, phase-outs and breakpoint")
    key = "mfj" if fs in {"MFJ", "QSS"} else "mfs" if fs == "MFS" else "single"
    indexed = {}
    for name in ("exemption", "phaseout_start"):
        block = cfg.get(name)
        value = _number(block.get(key) if isinstance(block, dict) else None, f"federal.amt.{name}.{key}")
        if value <= 0:
            raise ProjectionError(f"Fetch a positive covered-year federal.amt.{name}.{key}")
        indexed[name] = value
    breakpoint = _number(cfg.get("rate_28_breakpoint"), "federal.amt.rate_28_breakpoint")
    if breakpoint <= 0:
        raise ProjectionError("Fetch a positive covered-year AMT breakpoint")
    return cfg, indexed, breakpoint


def _amt_room(federal: FederalProjection, proj: ProjectedInputs, tax_law: dict, fs: str, year: int | None, foreign_credit: float,
              net_ltcg: float, cg_zero, cg_fifteen) -> float:
    """How much of items that this plan does not know, in whole thousands, fits before Form 6251 has a tax. 0 when that cannot be said.

    What is unsure counts against the person: every itemized deduction as state tax, every deduction of Schedule 1-A as the senior one."""
    if type(year) is not int:
        return 0.0
    try:
        cfg, indexed, breakpoint = _amt_law(tax_law, fs)
        itemized, extra = federal.deduction if federal.itemized else 0.0, federal.schedule_1a_deduction

        def owed(items: float) -> float:
            return compute_form_6251(
                taxable_income=round(federal.gross_income - federal.adjustments - federal.deduction - extra
                                     - federal.charitable_non_itemizer_deduction - federal.qbi_deduction, 2),
                filing_status=fs, tax_year=year, regular_tax=round(federal.tax_before_credits - foreign_credit, 2), **indexed,
                rate_28_breakpoint=breakpoint, salt_deducted=itemized, standard_deduction_taken=0.0 if federal.itemized else federal.deduction,
                iso_bargain_element=items, senior_deduction=extra, qualified_dividends=proj.qualified_dividends, net_ltcg=net_ltcg,
                zero_pct_limit=cg_zero, fifteen_pct_limit=cg_fifteen, exemption_phaseout_rate=cfg.get("phaseout_rate"))["amt"]

        fits, too_much = 0, 10_000  # thousands
        while too_much - fits > 1:
            middle = (fits + too_much) // 2
            fits, too_much = (middle, too_much) if owed(middle * 1000.0) <= 0 else (fits, middle)
        return fits * 1000.0
    except (ProjectionError, ValueError):
        return 0.0


def apply_projected_amt(federal: FederalProjection, proj: ProjectedInputs,
                        profile: dict, tax_law: dict, fs: str, year: int | None,
                        net_ltcg: float, cg_zero, cg_fifteen,
                        schedule_a: dict | None) -> FederalProjection:
    raw = proj.amt_projection
    regular = proj.foreign_tax_credit_projection
    if raw is not None and regular is not None:
        raise ProjectionError("Use amt_projection.regular_foreign_tax_credit with an AMT worksheet; do not also supply foreign_tax_credit_projection")
    if raw is None:
        _unmodeled_credit_screen(profile, foreign_credit_reviewed=regular is not None)
        ftc = 0.0 if regular is None else _regular_foreign_tax_credit(regular, federal, profile, fs, year)
        # An unanswered question about options, or an answer for another year, is no "none".
        asked = (profile.get("flags") or {}).get("has_iso_exercise") is False and profile.get("tax_year") == year
        room = _amt_room(federal, proj, tax_law, fs, year, ftc, net_ltcg, cg_zero, cg_fifteen) if asked else 0.0
        note = AMT_ROOM.format(room=room) if room else AMT_NOT_MODELED
        if regular is None:
            return replace(federal, amt_note=note)
        # A nonrefundable credit offsets regular income tax, never SE tax,
        # Additional Medicare or NIIT. Rebuild before flooring the income tax
        # rather than subtracting the credit from the already floored total.
        total = round(line_22_tax(federal.tax_before_credits, 0.0, federal.ctc + ftc)
                      + federal.se_tax + federal.additional_medicare + federal.niit, 2)
        return replace(federal, foreign_tax_credit=ftc, amt_note=note,
                       total_tax=total,
                       balance=round(total - federal.withholding - federal.estimates_paid, 2))
    if not isinstance(raw, dict) or set(raw) - _AMT_KEYS:
        raise ProjectionError("amt_projection must be the documented Form 6251 worksheet object; unknown fields are refused")
    if type(year) is not int:
        raise ProjectionError("AMT requires covered-year fetched federal.amt law")
    _year(raw.get("tax_year"), year, "amt_projection.tax_year")
    _year(profile.get("tax_year"), year, "taxpayer profile tax_year")
    if not is_status(raw.get("filing_status"), fs):
        raise ProjectionError(f"amt_projection.filing_status must be \"{fs}\", the filing status of the profile")
    if raw.get("full_year_inputs_confirmed") is not True:
        raise ProjectionError("Review the AMT worksheet for the full year, then set amt_projection.full_year_inputs_confirmed to true")
    unsupported = raw.get("unsupported_items")
    if not isinstance(unsupported, list) or unsupported:
        raise ProjectionError(
            "Form 6251 unsupported preference items require a separate reviewed model: "
            "refunds of deducted taxes, investment-interest/depletion/NOL adjustments, "
            "QSBS, AMT basis or capital-gain differences, depreciation/passive losses, "
            "business preferences, foreign earned income, kiddie tax, Schedule J, "
            "Form 4972/8978 or other adjustments. Confirm an empty unsupported_items list only when none applies.")
    signed_agi = round(federal.gross_income - federal.adjustments, 2)
    reviewed_agi = _number(raw.get("federal_agi_at_review"), "AMT federal_agi_at_review", signed=True)
    if round(reviewed_agi, 2) != signed_agi:
        raise ProjectionError("amt_projection.federal_agi_at_review is not the federal AGI of this projection. Run the same command with "
                              "--review-frame to read it, and rework the worksheet's deductions and credits at that income")
    amounts = {key: _number(raw.get(key), f"amt_projection.{key}") for key in _AMT_MONEY}
    salt, haircut = amounts["salt_deducted"], amounts["section_68_reduction"]
    if not federal.itemized and (salt or haircut):
        raise ProjectionError("A standard-deduction AMT projection must record zero SALT and section 68 reduction")
    if year < 2026 and haircut:
        raise ProjectionError("The section 68 reduction is not applied before TY2026")
    if salt > federal.deduction + haircut:
        raise ProjectionError("AMT SALT cannot exceed the reviewed pre-section-68 itemized total")
    if schedule_a is not None and federal.itemized:
        if (round(salt, 2) != schedule_a["salt_deductible"]
                or round(haircut, 2) != schedule_a["obbba_70111_reduction"]):
            raise ProjectionError("AMT SALT and section 68 reduction must reconcile to the repriced Schedule A")
    senior = amounts["senior_deduction"]
    if senior > federal.schedule_1a_deduction:
        raise ProjectionError("AMT senior addback cannot exceed the applied Schedule 1-A deduction")
    ftc = amounts["regular_foreign_tax_credit"]
    if ftc > federal.tax_before_credits:
        raise ProjectionError("Reviewed regular foreign tax credit cannot exceed regular income tax")
    _require_foreign_tax_flag(profile, ftc, amounts["amt_foreign_tax_credit"])
    prior = profile.get("prior_year") or {}
    if not isinstance(prior, dict):
        raise ProjectionError("The profile prior_year credit record must be an object")
    if "amt_credit_carryforward" in prior:
        opening = _number(prior["amt_credit_carryforward"], "profile prior AMT credit")
        if round(opening, 2) != round(amounts["prior_minimum_tax_credit"], 2):
            raise ProjectionError("Resolve the prior minimum-tax credit with the profile carryforward")
    cfg, indexed, breakpoint = _amt_law(tax_law, fs)
    # Form 6251 refigures line 1 below zero when deductions exceed income.
    # Section 68 does not apply for AMT (§56(b)(1)(E)); reverse the regular
    # haircut before the engine adds the full deducted SALT back.
    line1 = round(signed_agi - federal.deduction - federal.schedule_1a_deduction
                  - federal.charitable_non_itemizer_deduction - federal.qbi_deduction, 2)
    try:
        detail = compute_form_6251(
            taxable_income=line1, filing_status=fs, tax_year=year,
            regular_tax=round(federal.tax_before_credits - ftc, 2),
            **indexed, rate_28_breakpoint=breakpoint,
            salt_deducted=salt,
            standard_deduction_taken=0.0 if federal.itemized else federal.deduction,
            iso_bargain_element=amounts["iso_bargain_element"],
            private_activity_bond_interest=amounts["private_activity_bond_interest"],
            other_adjustments=-haircut, senior_deduction=senior,
            qualified_dividends=proj.qualified_dividends, net_ltcg=net_ltcg,
            zero_pct_limit=cg_zero, fifteen_pct_limit=cg_fifteen,
            amt_ftc=amounts["amt_foreign_tax_credit"],
            exemption_phaseout_rate=cfg.get("phaseout_rate"))
        credit = compute_form_8801_credit(
            amounts["prior_minimum_tax_credit"], federal.tax_before_credits,
            detail["tmt"], nonrefundable_credits=ftc + federal.ctc)
    except ValueError:
        raise ProjectionError("Cannot model AMT from the reviewed worksheet and covered-year federal.amt inputs") from None
    # CTC may offset both regular tax and AMT; flooring regular tax BEFORE
    # adding AMT would discard the part of that credit available against AMT.
    total = round(line_22_tax(federal.tax_before_credits, detail["amt"],
                              ftc + federal.ctc + credit["credit_allowed"])
                  + federal.se_tax + federal.additional_medicare + federal.niit, 2)
    detail = {**detail, "line_1_refigure": line1, "section_68_reversed": round(haircut, 2),
              "private_activity_bond_interest": round(amounts["private_activity_bond_interest"], 2),
              "credit_8801": credit, "scope": "reviewed full-year ISO/PAB, deduction and credit worksheets"}
    detail["notes"] = ["Projected AMT and credit carryforward are planning estimates; do not write them into the filed-return or rollover records."]
    if detail["form_8801_carryforward"] > 0:
        detail["notes"].append(f"Of this minimum tax, ${detail['form_8801_carryforward']:,.0f} would be a credit against the regular tax "
                               "of later years (Form 8801). It can take years to use.")
    if detail["amt"] > 0 and amounts["iso_bargain_element"] > 0:
        detail["notes"].append(ISO_SALE_NOTE.format(year=year))
    return replace(federal, amt=detail["amt"], amt_details=detail, amt_note=None,
                   foreign_tax_credit=round(ftc, 2), minimum_tax_credit=credit["credit_allowed"],
                   total_tax=total,
                   balance=round(total - federal.withholding - federal.estimates_paid, 2))


def _price_ca_amt(raw: "dict | None", law: dict, signed_taxable: float, line_31: float,
                  status_key: str, deduction: float, itemized: bool, profile: dict) -> float:
    from agents.lib.return_builder import refuse_schedule_p_child  # it imports the projection
    from agents.lib.tax_computations.state.ca import ca_schedule_p
    if raw is None or raw.get("california_adjustments") is None:
        raise ProjectionError("complete amt_projection, with california_adjustments for the California-only items")
    other = _number(raw["california_adjustments"], "amt_projection.california_adjustments", signed=True)
    reviewed = raw.get("california_deduction_at_review")
    if (reviewed is None or round(_number(reviewed, "amt_projection.california_deduction_at_review"), 2)
            != round(deduction, 2)):
        raise ProjectionError(
            f"review california_adjustments for the {'itemized' if itemized else 'standard'} deduction of "
            f"{deduction:,.2f} this projection takes for California, then record that amount as "
            "california_deduction_at_review (property tax belongs in it only for a filer who itemizes)")
    refuse_schedule_p_child(profile, status_key)
    # Line 1 adds the standard deduction back.
    return ca_schedule_p(law, signed_taxable, line_31, status_key, other + (0.0 if itemized else deduction),
                         _number(raw.get("iso_bargain_element"), "amt_projection.iso_bargain_element"))["ca_amt"]


def projected_ca_amt(raw: "dict | None", law: dict, signed_taxable: float, line_31: float,
                     status_key: str, deduction: float, itemized: bool,
                     profile: "dict | None") -> "tuple[float | None, str | None]":
    """Form 540 line 61 from the reviewed AMT worksheet, and what to say about
    it. None means it is left out, never zero. Whatever stops it leaves out
    California AMT alone: no federal figure reads these answers. Only this
    year's `state.amt` serves, since last year's lower exemption overstates."""
    amt, notes, profile = None, [], profile or {}
    try:
        amt = _price_ca_amt(raw, law, signed_taxable, line_31, status_key, deduction, itemized, profile)
    except (ProjectionError, ValueError) as exc:
        notes.append(CA_AMT_NOT_MODELED.format(fix=exc))
    prior = profile.get("prior_year")
    try:
        opening = _number((prior if isinstance(prior, dict) else {}).get("ca_amt_credit_carryforward") or 0,
                          "profile prior California AMT credit")
        if opening:
            notes.append(f"The ${opening:,.0f} California AMT credit from last year (FTB 3510) is not counted "
                         "here, so the state tax can read high by up to that amount.")
    except ProjectionError as exc:
        notes.append(f"Last year's California AMT credit is not counted: {exc}.")
    return amt, " ".join(notes) or None


def project_irmaa(raw, federal: FederalProjection, fs: str, year: int,
                  premium_law: dict | None) -> dict:
    """Premium year is the income year plus the statutory two-year lookback.

    Read that year's independently fetched cache. An income-year table is
    never substituted for unpublished future premiums, even as a zero cost.
    """
    from agents.lib.tax_computations.federal.irmaa import (
        irmaa_surcharge, irmaa_status_key, read_irmaa_tiers, validate_irmaa_premium_law,
    )

    premium_year = year + 2
    out: dict = {"income_year": year, "premium_year": premium_year, "lookback_years": 2,
           "modeled": False, "projected_magi": None, "beneficiaries": None,
           "annual_surcharge_per_beneficiary": None, "annual_household_surcharge": None,
           "note": "IRMAA not modeled: supply reviewed irmaa_projection inputs; Medicare premiums are separate from income tax."}
    if raw is None:
        return out
    keys = {"tax_year", "filing_status", "full_year_inputs_confirmed", "federal_agi_at_review",
            "tax_exempt_interest", "excluded_income_addbacks", "beneficiaries",
            "lived_apart_all_year", "full_year_parts_b_and_d_confirmed"}
    if not isinstance(raw, dict) or set(raw) - keys:
        raise ProjectionError("irmaa_projection must be the documented MAGI and beneficiary worksheet object")
    _year(raw.get("tax_year"), year, "irmaa_projection.tax_year")
    if not is_status(raw.get("filing_status"), fs) or raw.get("full_year_inputs_confirmed") is not True:
        raise ProjectionError("Confirm the IRMAA filing status and full-year MAGI inputs")
    reviewed_agi = _number(raw.get("federal_agi_at_review"), "IRMAA federal_agi_at_review", signed=True)
    agi = round(federal.gross_income - federal.adjustments, 2)
    if round(reviewed_agi, 2) != agi:
        raise ProjectionError("Review IRMAA MAGI at the projected federal AGI")
    exempt = _number(raw.get("tax_exempt_interest"), "IRMAA tax_exempt_interest")
    exclusions = _number(raw.get("excluded_income_addbacks"), "IRMAA excluded_income_addbacks")
    if federal.amt_details is not None:
        pab = _number(federal.amt_details.get("private_activity_bond_interest"), "known AMT private-activity-bond interest")
        if exempt < pab:
            raise ProjectionError("IRMAA tax-exempt interest must include the known private-activity-bond interest")
    beneficiaries = raw.get("beneficiaries")
    if type(beneficiaries) is not int or not 0 <= beneficiaries <= (2 if fs == "MFJ" else 1):
        raise ProjectionError("IRMAA beneficiaries must be an explicit whole count for this return")
    magi = _number(round(agi + exempt + exclusions, 2), "projected IRMAA MAGI", signed=True)
    out.update(projected_magi=magi, beneficiaries=beneficiaries)
    if beneficiaries == 0:
        return {**out, "note": "No Medicare beneficiary declared for the premium year; no premium estimate requested."}
    if raw.get("full_year_parts_b_and_d_confirmed") is not True:
        raise ProjectionError("IRMAA combined surcharges require full-year Parts B and D coverage; partial-year or one-part premiums need a separate worksheet")
    lived_apart = raw.get("lived_apart_all_year")
    if fs != "MFS" and lived_apart is not None:
        raise ProjectionError("IRMAA lived_apart_all_year must be null outside MFS")
    try:
        key = irmaa_status_key(fs, lived_apart)
    except ValueError as exc:
        raise ProjectionError(str(exc)) from None
    if premium_law is None:
        return {**out, "note": f"IRMAA not modeled: TY{year} MAGI generally affects {premium_year} premiums. That premium year's law is unavailable; no current-year table is reused as a verified future figure."}
    try:
        validate_irmaa_premium_law(premium_law, premium_year)
        tiers = read_irmaa_tiers(premium_law, fs, lived_apart=lived_apart)
        if not tiers:
            return {**out, "note": f"IRMAA not modeled: fetch the complete {premium_year} Medicare table for this filing status; an empty table is not zero surcharge."}
        annual = irmaa_surcharge(out["projected_magi"], tiers, separate=key == "mfs", premium_year=premium_year)
    except ValueError as exc:
        raise ProjectionError(str(exc)) from None
    return {**out, "modeled": True, "annual_surcharge_per_beneficiary": annual,
            "annual_household_surcharge": _number(round(annual * beneficiaries, 2), "annual household IRMAA"),
            "note": "Full-year Part B plus Part D surcharge above base/plan premiums, per beneficiary. Separate from income tax; SSA may use another income year or grant a life-event redetermination."}


def projected_result(report: ProjectionReport, profile: dict, prior_tax_law: "dict | None" = None) -> dict:
    """The planners' starting lines, from the projection's own figures."""
    proj, fed = report.proj, report.federal
    profit = round(proj.self_employment_net, 2)
    prior = profile.get("prior_year") or {}
    if profit > 0 and _number(prior.get("qbi_loss_carryforward") or 0, "profile prior QBI loss", signed=True):
        raise ProjectionError(
            "The profile records an unused business loss from last year (qbi_loss_carryforward). It lowers this year's "
            "deduction for a business, and a projection does not count it. The planning tools cannot start from this projection.")
    if fed.amt or fed.minimum_tax_credit:
        raise ProjectionError(
            "The alternative minimum tax, or a credit for an earlier one, is part of this projection. It moves the other way "
            "when a plan changes the regular tax, and the planning tools do not work it again. To price a move, run "
            "/tax-project on a copy of the inputs that has the move and the reworked amt_projection in it.")
    from agents.lib.projection import _canonical_status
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
            "line_15_taxable_income": fed.taxable_income, "line_20_schedule3_line8": fed.foreign_tax_credit,
            "line_24_total_tax": fed.total_tax},
        "schedule_d": {
            "part_i_short_term": {"line_7_net_short_term": proj.capital_gains_short},
            # The old single gain field is long-term.
            "part_ii_long_term": {"line_15_net_long_term": round(proj.capital_gains_long + proj.capital_gains, 2)}},
        "form_8959_additional_medicare": {"line_4_total_medicare_wages": proj.medicare_wages},
        # The full year's plan, so /tax-retirement does not count the same money again.
        "projected_contributions": {"ira": proj.ira_deduction or 0.0,
                                    "hsa": round((proj.hsa_deduction or 0.0) + (proj.hsa_through_payroll or 0.0), 2)}}
    if fed.amt_details is not None:
        # How far the regular tax can fall before the minimum tax takes over.
        result["minimum_tax_room"] = round(max(0.0, fed.tax_before_credits - fed.foreign_tax_credit - fed.amt_details["tmt"]), 2)
    if fed.schedule_a is not None:
        result["schedule_a"] = {**fed.schedule_a,
                                "charitable_limits_confirmed": proj.schedule_a_charitable_limits_confirmed}
    elif proj.itemized_deductions:
        result["schedule_a"] = {"use_itemized": fed.itemized, "itemized_total": proj.itemized_deductions}
    if proj.schedule_1a_se_tips:
        tips = min(proj.schedule_1a_se_tips, max(0.0, profit), fed.schedule_1a_deduction)
        result["schedule_1a"] = {"tips": {"allowed": tips}, "se_tips_deducted": tips}
    if proj.qbi_trade is not None:
        result["qbi_inputs"] = {"trades": {"business": proj.qbi_trade}}
    if profit:
        result.update(_business_sections(proj, fed, report.year, profit))
    if report.state is not None and report.state.code == "CA" and not report.state.form_modeled:
        result["projected_state"] = _california_start(report, prior_tax_law)
    return result


def _california_start(report: ProjectionReport, prior_tax_law: "dict | None") -> dict:
    """What `price_california` needs to work the projection's California tax again."""
    state = report.state
    assert state is not None
    from agents.lib.projection import _last_ca_law
    last = _last_ca_law(prior_tax_law, report.year)
    notes = [note for note in (state.exemption_note, state.amt_note, report.state_mfs_deduction_note,
                               report.nonresident_income_warning) if note]
    if state.itemized and not state.itemized_cut:
        notes.append("California itemized deductions are held as entered. Over California's income limit they shrink as "
                     "income grows, so the cost of more income can read too low.")
    if state.exemption_left_out:
        notes.append("No exemption credit is in California's tax here, so a credit that more income takes away is not in the "
                     "cost of a plan.")
    return {"code": "CA", "tax": state.tax, "inputs": vars(report.proj), "notes": notes, "exemption_left_out": state.exemption_left_out,
            "last_year_law": {"tax_year": report.year - 1, "state": {
                key: last[key] for key in ("code", "type", "personal_exemption", "dependent_exemption",
                                           "exemption_phaseout", "itemized_phaseout") if key in last}} if last else None}


def _require_a_whole_addition(result: dict, proj: ProjectedInputs, now: StateProjection, after: StateProjection, limit: "float | None",
                              change: float) -> None:
    """Refuse where a new itemized deduction does not lower California's income by its full amount, and nothing here can tell by how much."""
    from agents.lib.projection import _california_cut, _full_status_key
    if now.amt is not None:
        raise ProjectionError("its alternative minimum tax was worked with other itemized deductions")
    if _full_status_key(result["meta"]["filing_status"]) == "mfs" and now.itemized != after.itemized:
        raise ProjectionError("the move changes the choice to itemize, and a married person who files separately must make the same choice "
                              "as the spouse")
    agi, total = result["form_1040"]["line_11_agi"] + max(0.0, change), proj.state_itemized_deductions or 0.0
    cut = _california_cut(agi, math.inf, limit or 0.0)
    if proj.state_itemized_cut_included is None and cut:
        raise ProjectionError("nobody said if California's cut at high income is in the itemized total: answer "
                              "`forecast_overrides.state_itemized_cut_included`")
    counted = total - (proj.state_itemized_outside_cut or 0.0)
    if proj.state_itemized_cut_included is False and limit is None and cut >= .8 * counted:
        raise ProjectionError("California's cut at high income can take 80% of an added deduction here, and its income limit is not in the "
                              "tax-law file (`state.itemized_phaseout`): run /tax-setup. If this year's is not published, last year's tax-law file serves")
    # The cut takes at most 80%. There, the entered total is the 20% that is left, and only 20% of an addition counts.
    if proj.state_itemized_cut_included and cut >= 4 * counted:
        raise ProjectionError("California's cut at high income takes 80% of an added deduction here: enter the itemized total before the cut, "
                              "with `state_itemized_cut_included` false")


def price_california(result: dict, profile: "dict | None", tax_law: dict, agi_changes: "list[float]",
                     itemized_changes: "list[float] | None" = None) -> "list[float]":
    """California's tax after each change of federal AGI, and of California's itemized total, from the projection's own calculation."""
    from agents.lib.projection import _california_limit, _normalize_state_code, project_state_tax
    start = result["projected_state"]
    proj = ProjectedInputs(**start["inputs"])
    surtax = (tax_law.get("state") or {}).get("mental_health_surcharge") or {}
    if None in (surtax.get("rate"), surtax.get("threshold")):
        raise ProjectionError("the tax-law file does not have the mental health tax on high income. Run /tax-setup")
    address = (profile or {}).get("address")
    resident = _normalize_state_code(address.get("state") if isinstance(address, dict) else None)
    changed = "the profile or the tax-law file has changed since it was saved"

    def priced(change: float, itemized: float = 0.0, worksheet: "dict | None" = proj.amt_projection) -> StateProjection:
        total = round((proj.state_itemized_deductions or 0.0) + itemized, 2) if itemized else proj.state_itemized_deductions
        state = project_state_tax(
            replace(proj, other_income=round(proj.other_income + change, 2), amt_projection=worksheet, state_itemized_deductions=total), None, tax_law, result["meta"]["filing_status"],
            resident_state=resident or "CA", profile=profile, prior_tax_law=start["last_year_law"])
        if state is None:
            raise ProjectionError(changed)
        return state

    now = priced(0.0)

    def moved(change: float, itemized: float) -> StateProjection:
        """The state tax after a change. California's minimum tax adds the cut back, so a larger cut moves the reviewed answers by as much."""
        state = priced(change, itemized)
        if itemized:
            _require_a_whole_addition(result, proj, now, state, _california_limit(result["meta"]["filing_status"], tax_law.get("state") or {},
                                                                                 start["last_year_law"] and start["last_year_law"]["state"] or {})[0], change)
        if now.amt is None or not (now.itemized and state.itemized) or state.itemized_cut == now.itemized_cut:
            return state
        reviewed = {**(proj.amt_projection or {}), "california_deduction_at_review": state.deduction}
        reviewed["california_adjustments"] = round(reviewed["california_adjustments"] - (state.itemized_cut - now.itemized_cut), 2)
        return priced(change, worksheet=reviewed)

    after = [moved(change, itemized) for change, itemized in zip(agi_changes, itemized_changes or [0.0] * len(agi_changes), strict=True)]
    if now.tax != start["tax"]:
        raise ProjectionError(changed)
    if any((state.amt is None) != (now.amt is None) for state in after):
        raise ProjectionError("its alternative minimum tax can be worked for some of the amounts only")
    return [state.tax for state in after]


def _tax_notes(report: ProjectionReport) -> "list[str]":
    """The projection's own warnings about its tax, which the planners start from."""
    return [note for note in (
        report.federal.amt_note or AMT_HELD, SCHEDULE_1A_UNFETCHED_NOTE if report.federal.schedule_1a_unfetched else None,
        report.mfs_deduction_note, report.itemized_deduction_note, report.charitable_gifts_note, report.business_owner_note,
        report.adjustments_note, *report.left_out_notes) if note]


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
            "schedule_1_line_15_deductible_se_tax": round(fed.adjustments - proj.own_adjustments, 2), "schedule_2_line_4_se_tax": fed.se_tax,
            "schedule_1_line_16_retirement": proj.business_plans, "projected_solo_401k": proj.solo_401k_paid or {},
            "by_owner": {"primary": {"schedule_c_net_subject_to_se": profit, "line_8d_social_security_wages": pay or 0.0}}}
    return sections


def _recorded_losses(prior_year: dict) -> "tuple[dict, float]":
    """Last year's unused capital losses on the profile, by term, and an older file's single total."""
    def recorded(key: str) -> float:
        return abs(_number(prior_year.get(key) or 0, f"profile prior_year.{key}", signed=True))
    return ({term: recorded(f"capital_loss_carryforward_{term}_term") for term in ("short", "long")},
            recorded("capital_loss_carryforward"))


def unused_loss_note(overrides: dict, prior_year: dict) -> "str | None":
    """The unused loss that the profile records and an unanswered question leaves out."""
    by_term, old_total = _recorded_losses(prior_year)
    open_terms = [term for term in by_term if overrides.get(f"last_year_capital_loss_{term}") is None]
    if any(by_term.values()):
        left_out = sum(by_term[term] for term in open_terms)
    else:
        entered = sum(_number(overrides.get(f"last_year_capital_loss_{term}") or 0, "last year's loss") for term in by_term)
        left_out = old_total - entered if open_terms else 0
    if left_out <= 0:
        return None
    return (f"The profile records ${left_out:,.0f} of unused capital losses from last year that this projection does not count, "
            "so the tax can be too high. Check last year's return, then answer `forecast_overrides.last_year_capital_loss_short` "
            "and `last_year_capital_loss_long`.")


def _require_the_answers(overrides: dict, prior_year: dict) -> None:
    """Facts a projection can miss without saying so, each of which moves a plan's saving."""
    from agents.lib.projection import _declared_answer
    counted = {}
    for term in ("short", "long"):
        answer = _declared_answer(overrides, f"last_year_capital_loss_{term}")
        if answer is None:
            raise ProjectionError(
                f"forecast_overrides.last_year_capital_loss_{term} is not set. Enter last year's unused {term}-term "
                "capital loss (its capital loss carryover) as a positive amount, 0 if none. The projection takes it off "
                "this year's gains. Left out, a new loss looks worth more than it is.")
        counted[term] = answer
    recorded, old_total = _recorded_losses(prior_year)
    differs = (any(abs(counted[term] - recorded[term]) >= 1 for term in counted) if any(recorded.values())
               else old_total and abs(sum(counted.values()) - old_total) >= 1)
    if differs:
        raise ProjectionError(
            "forecast_overrides.last_year_capital_loss_short and last_year_capital_loss_long are not the unused capital "
            "losses that the profile records from last year. Check both against last year's return.")
    benefits = _declared_answer(overrides, "social_security_benefits")
    if benefits is None:
        raise ProjectionError("forecast_overrides.social_security_benefits is not set. Enter all the Social Security "
                              "benefits of the year, taxable or not, 0 if none.")
    if benefits:
        raise ProjectionError("The planning tools cannot start from a projection with Social Security benefits: more "
                              "income can make more of the benefits taxable, which it does not rework. Use a finished return.")


def save_baseline(workspace: Path, report: ProjectionReport, inputs: dict, profile: dict,
                  prior_tax_law: "dict | None" = None) -> Path:
    """Write projections/TY<year>_baseline.json, owner-only."""
    _require_the_answers(inputs.get("forecast_overrides") or {}, profile.get("prior_year") or {})
    content = json.dumps(projected_result(report, profile, prior_tax_law), indent=2)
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
