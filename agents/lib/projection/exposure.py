"""Reviewed AMT inputs and Medicare exposure for the mid-year projection.

These are full-year worksheets, never annualized YTD or archived preferences.
The return and the law cache remain read-only.
"""

import math
from dataclasses import replace

from agents.lib.projection.types import FederalProjection, ProjectedInputs, ProjectionError
from agents.lib.tax_computations import line_22_tax
from agents.lib.tax_computations.federal.amt import compute_form_6251, compute_form_8801_credit


AMT_NOT_MODELED = (
    "AMT NOT MODELED: complete amt_projection with reviewed full-year Form 6251 "
    "preferences and credits. Federal tax, balance, current-year safe harbor and "
    "payment recommendations exclude AMT and may be too low. This is not a zero-AMT finding."
)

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
    if raw.get("filing_status") != fs or raw.get("full_year_inputs_confirmed") is not True:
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
        if regular is None:
            return replace(federal, amt_note=AMT_NOT_MODELED)
        ftc = _regular_foreign_tax_credit(regular, federal, profile, fs, year)
        # A nonrefundable credit offsets regular income tax, never SE tax,
        # Additional Medicare or NIIT. Rebuild before flooring the income tax
        # rather than subtracting the credit from the already floored total.
        total = round(line_22_tax(federal.tax_before_credits, 0.0, federal.ctc + ftc)
                      + federal.se_tax + federal.additional_medicare + federal.niit, 2)
        return replace(federal, foreign_tax_credit=ftc, amt_note=AMT_NOT_MODELED,
                       total_tax=total,
                       balance=round(total - federal.withholding - federal.estimates_paid, 2))
    if not isinstance(raw, dict) or set(raw) - _AMT_KEYS:
        raise ProjectionError("amt_projection must be the documented Form 6251 worksheet object; unknown fields are refused")
    if type(year) is not int:
        raise ProjectionError("AMT requires covered-year fetched federal.amt law")
    _year(raw.get("tax_year"), year, "amt_projection.tax_year")
    _year(profile.get("tax_year"), year, "taxpayer profile tax_year")
    if raw.get("filing_status") != fs or raw.get("full_year_inputs_confirmed") is not True:
        raise ProjectionError("Confirm the AMT worksheet's filing status and full-year inputs")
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
        raise ProjectionError("Rework AMT deduction and credit worksheets at the projected federal AGI")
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
    if raw.get("filing_status") != fs or raw.get("full_year_inputs_confirmed") is not True:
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
