#!/usr/bin/env python3
"""Roth conversion ladder modeler for /tax-roth-convert (backlog #6).

Sweeps Roth conversion amounts $0 .. --max in --step increments, recomputing the
FEDERAL tax effect of each rung via the compute_scenario keystone (a conversion is
taxable ordinary income, modeled as an extra IRA distribution), and reports the
marginal cost per dollar plus a flagged list of exactly which rung trips each
planning threshold: LTCG 0%/15%/20% bracket bumping, NIIT onset, and IRMAA tiers.

The absolute tax at each rung is ANCHORED to the real result.json line 24 (same
contract as /tax-scenario) — only the marginal effect of the conversion is modeled.
NIIT is layered on OUTSIDE the keystone (which omits it); IRMAA is a flagged side
cost, not income tax, so it is never folded into the tax total.

Never mutates result.json or taxpayer_profile.json. Writes ONLY one
scenarios/<name>.json via the reused scenario.save_scenario guard. Pure compute +
markdown renderer + guarded writer + CLI.
"""

import datetime
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.capabilities import (  # noqa: E402
    _TERRITORIES,
    CapabilityError,
    _flag_value,
    _form_8962_required,
    _profile_state,
    _residency_domicile,
)
from agents.lib.projection import (  # noqa: E402
    ProjectionError,
    _binary_status_key,
    _full_status_key,
    _money,
    _num,
    _read_json,
)
from agents.lib.rollover import (  # noqa: E402
    RolloverError,
    _validate_year_arg,
)
from agents.lib.scenario import (  # noqa: E402
    ScenarioError,
    _known_amount,
    _rate_kwargs,
    _return_frame,
    _validate_name,
    extract_baseline_inputs,
    medical_floor_caveat,
    reprice_outcomes,
    signed_agi,
    schedule_a_caveat,
    medical_floor_may_move,
    read_tax_year,
    refuse_where_the_charity_cap_moves,
    salt_cap_may_move,
    salt_phasedown_caveat,
    save_scenario,
)
from agents.lib.tax_computations import (  # noqa: E402
    _coerce_numeric,
    compute_form_8606,
    compute_niit,
    compute_scenario,
)
from agents.lib.secure_fs import redact  # noqa: E402
from agents.lib.tax_computations.federal.irmaa import (  # noqa: E402
    read_irmaa_tiers,
    validate_irmaa_enrollment,
    validate_irmaa_premium_law,
)
from agents.lib.tax_computations.state.planning import price_state_points  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_argument,
    resolve_under_workspace as _resolve_under,
    resolve_workspace,
)

SCHEMA = "tax-roth-ladder/v1"
MAX_RUNGS = 200  # bound output / compute for pathological --max/--step combinations


class RothLadderError(Exception):
    """Raised when /tax-roth-convert cannot safely proceed."""


@dataclass(frozen=True)
class LadderRung:
    amount: float           # gross conversion modeled at this rung
    taxable_conversion: float  # taxable portion after Form 8606 pro-rata (== amount when no basis)
    agi: float              # keystone AGI before its 0 floor: off line 11 by non-SE adjustments, right as a change
    taxable_income: float
    fed_tax_anchored: float  # line 24 + keystone marginal effect (ex-NIIT)
    niit_addon: float        # incremental NIIT vs the $0 rung
    total_tax: float         # fed_tax_anchored + niit_addon
    cumulative_cost: float   # total_tax - baseline (== line 24)
    marginal_rate: "float | None"  # Δtotal / step vs the previous rung; None at $0
    flags: "list[str]"       # threshold labels first crossed at this rung
    state_local_tax: "float | None" = None
    state_local_cost: "float | None" = None
    combined_cost: "float | None" = None
    combined_marginal_rate: "float | None" = None
    medicare_magi: float | None = None
    medicare_premium_cost: float | None = None


@dataclass(frozen=True)
class ThresholdCrossing:
    kind: 'Literal["ltcg_0_15", "ltcg_15_20", "niit", "irmaa"]'
    label: str
    at_amount: float         # conversion amount at which it first trips
    magi: float
    est_annual_cost: "float | None"  # incremental annual $ (NIIT/IRMAA); None for LTCG


@dataclass(frozen=True)
class LadderReport:
    schema: str
    name: str
    tax_year: int
    created: str
    filing_status: "str | None"
    max_amount: float
    step: float
    anchor: dict             # {"line_24", "baseline_recompute_total"}
    basis_modeled: bool      # True → Form 8606 pro-rata diluted each rung's taxable conversion
    ira_basis: "float | None"  # after-tax basis used; None when not modeled
    ira_value: "float | None"  # total beginning-of-year traditional IRA balance B; None when not modeled
    baseline_nii: float
    niit_threshold: "float | None"
    niit_modeled: bool       # False → no NIIT threshold, or `niit_note`; surtax EXCLUDED
    irmaa_modeled: bool      # True when the premium-year tiers were checked
    premium_year: int
    rungs: "list[LadderRung]"
    crossings: "list[ThresholdCrossing]"
    salt_cap_may_move: bool = True  # gates salt_phasedown_caveat
    medical_floor_may_move: bool = True  # gates medical_floor_caveat
    # AA23: Schedule A re-priced at each rung's AGI, and what that still held.
    schedule_a_repriced: bool = False
    schedule_a_held: "list[str]" = field(default_factory=list)
    state_effect: dict = field(default_factory=dict)
    ira_owner: "str | None" = None
    irmaa_note: str | None = None
    medicare_months: list[int] | None = None
    marketplace_credit_warning: str | None = None
    medicare_magi_warning: str | None = None
    niit_note: str | None = None
    recompute_agi_gap: float | None = None  # the recompute's AGI less line 11
    held_adjustments: float | None = None  # line 10 beyond half the SE tax, held fixed


_LIVES_ABROAD_UNANSWERED = "does not answer `lives_abroad`"


@dataclass(frozen=True)
class _MedicareInputs:
    """Medicare pricing resolved once, before the sweep."""
    exempt_interest: "float | None"  # None: no Medicare MAGI; `note` says why
    tiers: "list[dict]"               # empty: IRMAA not modeled; `note` says why
    separate: bool                    # the cohabiting-MFS table
    abroad: "str | None"              # why a foreign earned income exclusion may apply
    months: "list[int] | None"        # None: no enrollment entered; []: nobody enrolled
    note: "str | None"
    magi_warning: "str | None"
    marketplace_warning: "str | None"


def parse_sweep(max_amount, step) -> "list[float]":
    """Validate --max/--step and return the rung amounts [0, step, 2*step, ..., max].

    A final partial rung at exactly --max is appended if max is not a step multiple.
    """
    try:
        mx = _coerce_numeric(max_amount, default=None)
        st = _coerce_numeric(step, default=None)
    except TypeError:
        raise RothLadderError("--max and --step must be numeric, got bool.")
    if mx is None or st is None:
        raise RothLadderError(f"--max ({max_amount!r}) and --step ({step!r}) must be numeric.")
    if st <= 0:
        raise RothLadderError(f"--step must be positive, got {st}.")
    if mx < 0:
        raise RothLadderError(f"--max must be non-negative, got {mx}.")
    if mx == 0:
        return [0.0]
    if st > mx:
        raise RothLadderError(f"--step ({st}) cannot exceed --max ({mx}).")
    n = int(mx // st)
    if n + 1 > MAX_RUNGS:
        raise RothLadderError(
            f"--max/--step would produce {n + 1} rungs (limit {MAX_RUNGS}). "
            "Use a larger --step or smaller --max."
        )
    rungs = [round(i * st, 2) for i in range(n + 1)]
    if rungs[-1] < mx:
        rungs.append(round(mx, 2))
    return rungs


def _net_investment_income(inputs: dict) -> float:
    """Baseline NII for NIIT: interest + ordinary dividends + net positive cap gains.

    A Roth conversion / IRA distribution is NOT investment income and is excluded.
    Constant across the sweep, so NIIT rises only via MAGI clearing the threshold.
    """
    interest = _num(inputs.get("taxable_interest"), "taxable_interest")
    dividends = _num(inputs.get("ordinary_dividends"), "ordinary_dividends")
    cap_gain = max(0.0, _num(inputs.get("capital_gains"), "capital_gains"))
    return round(interest + dividends + cap_gain, 2)


def _niit_params(tax_law: dict, filing_status: "str | None") -> "tuple[float | None, float]":
    """(threshold, rate) for NIIT from tax_law; threshold None → NIIT not modeled."""
    niit = (tax_law.get("federal", {}) or {}).get("niit", {}) or {}
    tmap = niit.get("threshold") or {}
    threshold = tmap.get(_full_status_key(filing_status)) or tmap.get(_binary_status_key(filing_status))
    rate = niit.get("rate", 0.038)
    return threshold, rate


def _irmaa_tiers(tax_law: dict, filing_status: "str | None", *, lived_apart=None) -> "list[dict]":
    """Read a complete premium-year table; empty is explicitly unmodeled."""
    from agents.lib.tax_computations.federal.irmaa import read_irmaa_tiers
    try:
        return read_irmaa_tiers(tax_law, filing_status, lived_apart=lived_apart)
    except ValueError as exc:
        raise RothLadderError(str(exc)) from None


def _irmaa_tiers_reached(magi: float, tiers: "list[dict]", *, separate=False, premium_year=2020) -> int:
    from agents.lib.tax_computations.federal.irmaa import irmaa_tiers_reached
    try:
        return irmaa_tiers_reached(magi, tiers, separate=separate, premium_year=premium_year)
    except ValueError as exc:
        raise RothLadderError(str(exc)) from None


def _irmaa_surcharge(magi: float, tiers: "list[dict]", *, separate=False, premium_year=2020) -> float:
    from agents.lib.tax_computations.federal.irmaa import irmaa_surcharge
    try:
        return irmaa_surcharge(magi, tiers, separate=separate, premium_year=premium_year)
    except ValueError as exc:
        raise RothLadderError(str(exc)) from None


def _resolve_basis(profile: dict, ira_basis, ira_value, ira_owner=None) -> "tuple[bool, float | None, float | None]":
    """Resolve (basis_modeled, basis, value) for the pro-rata sweep.

    `ira_basis` defaults to the selected individual opening profile balance when not passed
    explicitly. Pro-rata is modeled only when a positive total IRA value B is known
    (the ratio denominator); without it the ladder degrades to full-conversion-taxable.
    A negative basis/value is rejected as a data error. basis > value is NOT rejected:
    after investment losses a taxpayer can legitimately have Form 8606 basis exceeding the
    current IRA value, and the keystone caps the line-10 ratio at 1.0 (the conversion is
    then fully nontaxable up to the balance, with leftover basis carried forward).
    """
    from agents.lib.tax_computations.federal.ira_basis import opening_basis
    if ira_owner is not None and ira_owner not in {"primary", "spouse"}:
        raise RothLadderError("--ira-owner must be primary/spouse")
    if ira_owner == "spouse" and profile.get("filing_status") != "MFJ":
        raise RothLadderError("A spouse's IRA belongs on their own separate return")
    if ira_value is not None and profile.get("filing_status") == "MFJ" and ira_owner is None:
        raise RothLadderError("Joint IRA pro-rata planning requires --ira-owner; never pool spouses' balances")
    try:
        individual_basis = opening_basis(profile)
    except ValueError as exc:
        raise RothLadderError(str(exc)) from exc
    if ira_basis is None:
        ira_basis = individual_basis[ira_owner or "primary"]
    try:
        basis = _coerce_numeric(ira_basis, default=None) if ira_basis is not None else None
        value = _coerce_numeric(ira_value, default=None) if ira_value is not None else None
    except TypeError:  # bool is never a valid amount (mirrors the keystones)
        raise RothLadderError("--ira-basis/--ira-value must be numeric, got bool.")
    if ira_basis is not None and basis is None:
        raise RothLadderError(f"--ira-basis is not numeric: {ira_basis!r}")
    if ira_value is not None and value is None:
        raise RothLadderError(f"--ira-value is not numeric: {ira_value!r}")
    if basis is not None and basis < 0:
        raise RothLadderError(f"--ira-basis cannot be negative (got {basis}).")
    if value is not None and value < 0:
        raise RothLadderError(f"--ira-value cannot be negative (got {value}).")
    if value is None or value <= 0:
        return False, None, None  # no denominator → degrade to full-taxable v1
    basis = basis or 0.0
    # basis > value is allowed (post-loss IRA): the keystone caps the ratio at 1.0, so the
    # conversion is fully nontaxable up to the balance and leftover basis carries forward.
    return True, round(basis, 2), round(value, 2)


def _medicare_inputs(result: dict, profile: dict, filing_status: "str | None",
                     premium_year: int, premium_law: "dict | None",
                     enrollees, months, parts_confirmed,
                     premium_law_error: "str | None" = None) -> _MedicareInputs:
    """Validate the enrollment and read the premium-year table.

    An entered beneficiary asks for a premium cost, so a premium-year table
    that cannot be used then refuses. Otherwise the ladder only lists tier
    crossings, and an unusable table leaves IRMAA unmodeled with its reason:
    the omission under-states, and the output is advisory.
    """
    if any(value is not None for value in (enrollees, months, parts_confirmed)):
        if enrollees == 0 and months is None:
            months = []
        try:
            validate_irmaa_enrollment(filing_status, enrollees, months,
                                      False if parts_confirmed is None else parts_confirmed)
        except ValueError as exc:
            raise RothLadderError(str(exc)) from None
    profile_flags = profile.get("flags") or {}
    if not isinstance(profile_flags, dict):
        raise RothLadderError("Profile flags must be an object")
    # Read as the capability gate reads them: a non-boolean flag refuses, and
    # a territory address or domicile counts as territory residency.
    try:
        abroad = ("reports living or moving abroad this year"
                  if (_flag_value(profile_flags, "lives_abroad")
                      or _flag_value(profile_flags, "moved_abroad_this_year"))
                  # Not a required gate answer: read unanswered as the return builder does.
                  else _LIVES_ABROAD_UNANSWERED
                  if profile_flags.get("lives_abroad") is None else None)
        territory = (_flag_value(profile_flags, "bona_fide_territory_resident")
                     or bool({_profile_state(profile), _residency_domicile(profile)} & _TERRITORIES))
        form_8962 = (_flag_value(profile_flags, "has_marketplace_insurance")
                     or _form_8962_required(profile_flags))
    except CapabilityError as exc:
        raise RothLadderError(str(exc)) from None
    marketplace = None
    if form_8962:
        marketplace = (
            "A conversion can raise Form 8962 household income. The worksheet includes tax-exempt "
            "interest, untaxed Social Security and excluded foreign earned income in modified AGI. "
            "The premium tax credit is not repriced, so the conversion cost can be higher.")
    lived_apart = profile.get("medicare_lived_apart_all_year")
    separate = _full_status_key(filing_status) == "mfs" and lived_apart is False
    if abroad == _LIVES_ABROAD_UNANSWERED and not territory and months:
        # One answer prices it, as the lived-apart answer does below.
        raise RothLadderError("`taxpayer_profile.json` needs `flags.lives_abroad` (true or "
                              "false) to price Medicare: living abroad adds excluded income "
                              "to its MAGI")
    residency = [label for label in (
        abroad,
        territory and "reports bona fide territory residency, or a territory address or domicile",
    ) if label]
    if residency:
        note = (f"The profile {' and '.join(residency)}. Medicare MAGI must add "
                "back excluded income, which this ladder does not have.")
        return _MedicareInputs(None, [], separate, abroad, months, note, None, marketplace)
    raw = (result.get("form_1040") or {}).get("line_2a_tax_exempt_interest")
    exempt_interest = _num(raw, "Form 1040 line 2a tax-exempt interest")
    if exempt_interest < 0:
        raise RothLadderError("Form 1040 line 2a tax-exempt interest must be nonnegative")
    magi_warning = None if raw is not None else (
        "Form 1040 line 2a is not recorded, so Medicare MAGI includes no tax-exempt "
        "interest: a tier can be crossed at a smaller conversion, and the premium cost "
        "can be higher than shown.")
    tiers: "list[dict]" = []
    problem = premium_law_error
    if problem is None and premium_law is not None:
        unanswered = _full_status_key(filing_status) == "mfs" and type(lived_apart) is not bool
        try:
            validate_irmaa_premium_law(premium_law, premium_year)
            if not unanswered:
                tiers = read_irmaa_tiers(premium_law, filing_status, lived_apart=lived_apart)
            # Each answer picks a table: ask once either one has figures.
            elif any(read_irmaa_tiers(premium_law, filing_status, lived_apart=answer)
                     for answer in (True, False)):
                problem = ("`taxpayer_profile.json` needs `medicare_lived_apart_all_year` "
                           "(true or false) to choose the married-filing-separately table")
        except ValueError as exc:
            problem = f"`tax_law_{premium_year}.json` cannot be used: {exc}"
    if problem is not None and months:
        raise RothLadderError(problem)
    if raw is None and months and tiers:
        raise RothLadderError("Form 1040 line 2a must be recorded, 0 when there is none, to price "
                              "Medicare: its MAGI adds tax-exempt interest. Run /tax-compute.")
    if problem is not None:
        note = f"{problem}."
    elif not tiers:
        note = (f"A complete table for this filing status is needed in `tax_law_{premium_year}.json`. "
                "Fetch the published premium-year figures when available.")
    else:
        note = None
    return _MedicareInputs(exempt_interest, tiers, separate, abroad, months, note,
                           magi_warning, marketplace)


def build_ladder(result: dict, profile: dict, tax_law: dict, year: int, *,
                 max_amount: float, step: float, name: str,
                 today: datetime.date,
                 ira_basis=None, ira_value=None, ira_owner=None,
                 premium_law: dict | None = None,
                 medicare_enrollees: int | None = None,
                 medicare_months: list[int] | None = None,
                 medicare_parts_b_and_d_confirmed: bool | None = None,
                 premium_law_error: str | None = None,
                 niit_magi_addbacks: float | None = None) -> LadderReport:
    from agents.lib.tax_computations.federal.rentals import rental_planning_block
    if rental_planning_block(profile, result):
        raise RothLadderError("Residential rental passive-loss limits and depreciation are not repriced by Roth ladders; recompute the return with revised inputs instead")
    filing_status = ((result.get("meta", {}) or {}).get("filing_status")
                     or profile.get("filing_status"))
    premium_year = year + 2
    medicare = _medicare_inputs(result, profile, filing_status, premium_year, premium_law,
                                medicare_enrollees, medicare_months,
                                medicare_parts_b_and_d_confirmed, premium_law_error)
    enrollment_years = None if medicare.months is None else sum(medicare.months) / 12

    rate_kwargs = _rate_kwargs(profile, tax_law, filing_status, result)
    base_inputs = extract_baseline_inputs(result)
    if base_inputs.get("social_security") is not None:
        read_tax_year(result, year)
    basis_modeled, basis, value = _resolve_basis(profile, ira_basis, ira_value, ira_owner)

    line24 = round(_num(((result.get("form_1040", {}) or {})
                         .get("line_24_total_tax")), "line_24"), 2)
    base_out = compute_scenario(base_inputs, {}, **rate_kwargs)
    baseline_recompute = base_out["total_federal_tax"]
    anchor = {"line_24": line24, "baseline_recompute_total": baseline_recompute}
    # The keystone's only line-10 adjustment is half the SE tax, so its AGI
    # sits off line 11 by any other adjustment; only its differences are
    # right (scenario._return_frame). NIIT and IRMAA compare an AGI level, so
    # they read line 11 plus each rung's move. The brackets, the LTCG
    # breakpoints and the credit phase-outs still read the keystone's level,
    # which the recompute-gap banner names.
    form = result.get("form_1040") or {}
    line_11 = _known_amount(form.get("line_11_agi"))
    if line_11 is None:
        raise RothLadderError("Form 1040 line 11 AGI must be recorded: NIIT and Medicare MAGI "
                              "are measured from it. Run /tax-compute.")
    raw_line_10 = form.get("line_10_adjustments")
    other_adjustments = (0.0 if raw_line_10 is None
                         else _num(raw_line_10, "Form 1040 line 10") - base_out["adjustments"])
    # Before the keystone's floor at 0, as the frame reads it: a loss year's
    # placeholder 0 would carry the loss into every rung's MAGI. Cent-rounded
    # as each rung's is, or a $0 rung reads float residue as an AGI move.
    unfloored_agi = signed_agi(base_out)
    if line_11 == 0 and abs(unfloored_agi - other_adjustments) >= 1:
        raise RothLadderError(
            "Form 1040 line 11 is 0, the template's placeholder, although the return has "
            "income. Run /tax-compute. If line 11 is right, the recompute reads the income "
            "differently (for example a Schedule C counted in line 8 and again as "
            "self-employment income), and the ladder cannot price this return.")
    # Measured, not inferred from line 10: income the keystone reads
    # differently moves its level too.
    agi_gap = unfloored_agi - line_11
    recompute_agi_gap = None if abs(agi_gap) < 1 else round(agi_gap, 2)
    # What line 10 holds fixed, apart from any level gap that could cancel
    # it: the return's own record when Schedule SE confirmed one, since the
    # keystone's half-SE reads box 1 wages where Schedule SE reads box 3.
    schedule_se = result.get("schedule_se")
    se_inputs = schedule_se.get("inputs") if isinstance(schedule_se, dict) else None
    recorded = (se_inputs.get("remaining_adjustments")
                if isinstance(se_inputs, dict)
                and se_inputs.get("adjustments_exclude_se_deduction") is True else None)
    held = (other_adjustments if recorded is None
            else _num(recorded, "Schedule SE remaining adjustments"))
    held_adjustments = round(held, 2) if held > 0.01 else None

    nii = _net_investment_income(base_inputs)
    niit_threshold, niit_rate = _niit_params(tax_law, filing_status)
    niit_note = None
    niit_addbacks = 0.0
    if niit_magi_addbacks is not None:
        # A caller that confirmed the excluded income (roth_plan) prices NIIT abroad too.
        niit_addbacks = _num(niit_magi_addbacks, "NIIT MAGI addbacks")
        if niit_addbacks < 0:
            raise RothLadderError("NIIT MAGI addbacks must be nonnegative")
    elif medicare.abroad and niit_threshold is not None:
        # NIIT MAGI adds back a foreign earned income exclusion the return does not record.
        niit_threshold = None
        niit_note = (f"The profile {medicare.abroad}. NIIT MAGI adds back the foreign earned "
                     "income exclusion, which this ladder does not have.")
    cg_zero = rate_kwargs.get("cg_zero_limit")
    cg_fifteen = rate_kwargs.get("cg_fifteen_limit")
    preferential = (max(0.0, base_inputs.get("capital_gains", 0.0))
                    + min(max(0.0, base_inputs.get("qualified_dividends", 0.0)),
                          max(0.0, base_inputs.get("ordinary_dividends", 0.0))))

    base_niit = compute_niit(line_11 + niit_addbacks, nii, niit_threshold, rate=niit_rate)

    amounts = parse_sweep(max_amount, step)
    # When pro-rata is modeled, truncate the sweep at the IRA balance so every rung is an
    # ACHIEVABLE conversion. Without this, rungs past B would carry a gross `amount`
    # exceeding the real maximum convertible (wrong threshold-crossing labels) and a
    # marginal-rate denominator using the full step instead of the real B − prev_amount
    # (understated rate). Both bugs vanish by construction once amounts <= B.
    truncated_at_balance = False
    if basis_modeled and value is not None and value < amounts[-1]:
        amounts = [a for a in amounts if a < value] + [round(value, 2)]
        truncated_at_balance = True
    rungs: "list[LadderRung]" = []
    crossings: "list[ThresholdCrossing]" = []
    _ltcg_zero_ceiling = cg_zero if cg_zero is not None else float("inf")
    _ltcg_fifteen_ceiling = cg_fifteen if cg_fifteen is not None else float("inf")
    seen_ltcg_0 = base_out["taxable_income"] > _ltcg_zero_ceiling
    seen_ltcg_15 = base_out["taxable_income"] > _ltcg_fifteen_ceiling
    seen_niit = (niit_threshold is not None and line_11 + niit_addbacks >= niit_threshold)
    prev_total = None
    prev_amount = None

    # Form 8606 pro-rata: only the taxable fraction of the conversion is ordinary
    # income. A conversion of `amt` out of beginning balance B leaves year-end FMV
    # B - amt, so the keystone's line 9 recovers B and the taxable portion is
    # amt * (1 - basis/B). Amounts are clamped to <= B by the truncation above, so
    # we never need to cap converted here. Without basis/B we feed the full amount.
    convs = [compute_form_8606(0.0, basis, max(0.0, value - amt), 0.0,
                               amt)["taxable_conversion"]
             if basis_modeled else amt for amt in amounts]
    runs = [(base_inputs, {"ira_distribution": c}) for c in convs]
    # AA23: every rung priced on Schedule A at its own AGI where the return
    # recorded what a re-run needs, or all held.
    scens, repriced, held_notes = reprice_outcomes(
        result, rate_kwargs, unfloored_agi, runs,
        [compute_scenario(i, d, **rate_kwargs) for i, d in runs])
    # Before the keystone's floor at 0: in a loss year the first dollars of
    # conversion move AGI from below 0, and the floored AGI drops that move.
    priced = [signed_agi(scen) for scen in scens]
    _, framed = _return_frame(result, unfloored_agi, priced)
    return_agis = [round(agi, 2) for agi in framed]
    irmaa_tiers = medicare.tiers
    irmaa_kwargs = {"separate": medicare.separate, "premium_year": premium_year}
    magis = [None if medicare.exempt_interest is None else round(agi + medicare.exempt_interest, 2)
             for agi in return_agis]
    # Crossings start above the zero-conversion rung's tier.
    irmaa_crossed = (_irmaa_tiers_reached(magis[0], irmaa_tiers, **irmaa_kwargs)
                     if magis[0] is not None else 0)
    base_irmaa_surcharge = (_irmaa_surcharge(magis[0], irmaa_tiers, **irmaa_kwargs)
                            if magis[0] is not None else 0.0)
    last_irmaa_surcharge = base_irmaa_surcharge

    state_effect = price_state_points(
        result, tax_law, year, filing_status, base_inputs, base_out,
        [({**base_inputs, "ira_distribution": base_inputs["ira_distribution"] + c}, s)
         for c, s in zip(convs, scens)], profile=profile,
        retirement_owner=ira_owner or ("primary" if profile.get("filing_status") != "MFJ" else "unconfirmed"))
    prev_combined = None
    for index, (amt, taxable_conv, scen) in enumerate(zip(amounts, convs, scens)):
        agi_here = return_agis[index]
        fed_anchored = round(line24 + (scen["total_federal_tax"] - baseline_recompute), 2)
        niit_magi = round(agi_here + niit_addbacks, 2)
        niit_here = compute_niit(niit_magi, nii, niit_threshold, rate=niit_rate)
        niit_addon = round(niit_here - base_niit, 2)
        total = round(fed_anchored + niit_addon, 2)
        # Divide by the ACTUAL spend since the previous rung — not `step` — so the
        # appended partial final rung (when --max isn't a step multiple) reports a
        # correct marginal rate rather than diluting it across a full step.
        rung_delta = (amt - prev_amount) if prev_amount is not None else 0
        marginal = (round((total - prev_total) / rung_delta, 4)
                    if prev_total is not None and rung_delta else None)
        flags: "list[str]" = []

        # LTCG bracket bumping — taxable income crossing the preferential breakpoints,
        # only meaningful when there is preferential income to be bumped.
        if preferential > 0 and cg_zero is not None and not seen_ltcg_0 \
                and scen["taxable_income"] > cg_zero:
            seen_ltcg_0 = True
            flags.append("LTCG 0%→15%")
            crossings.append(ThresholdCrossing(
                kind="ltcg_0_15", label="Long-term gains start being taxed at 15%",
                at_amount=amt, magi=agi_here, est_annual_cost=None))
        if preferential > 0 and cg_fifteen is not None and not seen_ltcg_15 \
                and scen["taxable_income"] > cg_fifteen:
            seen_ltcg_15 = True
            flags.append("LTCG 15%→20%")
            crossings.append(ThresholdCrossing(
                kind="ltcg_15_20", label="Long-term gains start being taxed at 20%",
                at_amount=amt, magi=agi_here, est_annual_cost=None))

        # NIIT onset — MAGI clearing the threshold with investment income present.
        # The onset rung itself usually lands at zero excess (cost ramps in on later
        # rungs), so report the FULLY-PHASED-IN annual NIIT (3.8% × baseline NII) — the
        # planning magnitude now in play — rather than the ~$0 add-on at the boundary.
        if niit_threshold is not None and nii > 0 and not seen_niit \
                and niit_magi >= niit_threshold:
            seen_niit = True
            flags.append("NIIT onset (3.8%)")
            crossings.append(ThresholdCrossing(
                kind="niit",
                label="MAGI crosses NIIT threshold — 3.8% on investment income "
                      "(cost shown is the fully-phased-in annual NIIT)",
                at_amount=amt, magi=niit_magi, est_annual_cost=round(niit_rate * nii, 2)))

        # IRMAA tiers — each new tier crossed by the conversion. est_annual_cost is the
        # INCREMENT over the previously-crossed tier so the crossings list sums correctly.
        medicare_magi = magis[index]
        tiers_now = (_irmaa_tiers_reached(medicare_magi, irmaa_tiers, **irmaa_kwargs)
                     if medicare_magi is not None else 0)
        medicare_cost = None
        if enrollment_years == 0:
            medicare_cost = 0.0  # nobody enrolled: no surcharge, whatever the table
        elif medicare_magi is not None and irmaa_tiers and enrollment_years is not None:
            annual = _irmaa_surcharge(medicare_magi, irmaa_tiers, **irmaa_kwargs)
            medicare_cost = round((annual - base_irmaa_surcharge) * enrollment_years, 2)
        while medicare_magi is not None and tiers_now > irmaa_crossed:
            tier = irmaa_tiers[irmaa_crossed]
            at_least = premium_year >= 2019 and irmaa_crossed == len(irmaa_tiers) - 1
            irmaa_crossed += 1
            incremental = round(tier["annual_surcharge_per_person"] - last_irmaa_surcharge, 2)
            last_irmaa_surcharge = tier["annual_surcharge_per_person"]
            flags.append(f"IRMAA tier @ MAGI {_money(tier['magi_threshold'])}")
            crossings.append(ThresholdCrossing(
                kind="irmaa",
                label=(f"Medicare IRMAA surcharge tier (MAGI {'≥' if at_least else '>'} "
                       f"{_money(tier['magi_threshold'])})"),
                at_amount=amt, magi=medicare_magi,
                est_annual_cost=None if enrollment_years == 0 else incremental))

        # When the sweep was truncated at the IRA balance (--max ran past B), flag the
        # final rung so the user sees the sweep stopped at their balance, not at --max.
        if truncated_at_balance and amt == amounts[-1]:
            flags.append(f"Full IRA balance reached (max convertible {_money(value)})")

        state_tax = state_cost = combined_cost = combined_marginal = None
        if state_effect["modeled"]:
            state_tax = state_effect["points"][index]["anchored_total_tax"]
            state_cost = round(state_tax - state_effect["recorded_liability"], 2)
            combined_cost = round(total - line24 + state_cost, 2)
            combined_marginal = (round((combined_cost - prev_combined) / rung_delta, 4)
                                if prev_combined is not None and rung_delta else None)
            prev_combined = combined_cost
        rungs.append(LadderRung(
            amount=amt, taxable_conversion=round(taxable_conv, 2),
            # The return's level, as IRMAA and NIIT read it: the keystone's own
            # can sit up to $0.99 off line 11 and still pass the gap check.
            agi=return_agis[index], taxable_income=scen["taxable_income"],
            fed_tax_anchored=fed_anchored, niit_addon=niit_addon, total_tax=total,
            cumulative_cost=round(total - line24, 2), marginal_rate=marginal, flags=flags,
            state_local_tax=state_tax, state_local_cost=state_cost,
            combined_cost=combined_cost, combined_marginal_rate=combined_marginal,
            medicare_magi=medicare_magi, medicare_premium_cost=medicare_cost))
        prev_total = total
        prev_amount = amt

    refuse_where_the_charity_cap_moves(result, unfloored_agi, priced, repriced=repriced)
    return LadderReport(
        schema=SCHEMA, name=name, tax_year=year, created=today.isoformat(),
        filing_status=filing_status, max_amount=round(float(amounts[-1]), 2),
        step=round(float(step), 2), anchor=anchor,
        basis_modeled=basis_modeled, ira_basis=basis, ira_value=value,
        baseline_nii=nii,
        niit_threshold=niit_threshold, niit_modeled=(niit_threshold is not None),
        irmaa_modeled=bool(irmaa_tiers), premium_year=premium_year, rungs=rungs, crossings=crossings,
        salt_cap_may_move=(not repriced and salt_cap_may_move(
            result, tax_law, year, filing_status, unfloored_agi, priced)),
        medical_floor_may_move=(not repriced and medical_floor_may_move(
            result, unfloored_agi, priced)),
        schedule_a_repriced=repriced, schedule_a_held=held_notes, state_effect=state_effect,
        ira_owner=ira_owner or ("primary" if basis_modeled else None),
        irmaa_note=medicare.note,
        medicare_months=None if medicare.months is None else list(medicare.months),
        marketplace_credit_warning=medicare.marketplace_warning,
        medicare_magi_warning=medicare.magi_warning,
        niit_note=niit_note, recompute_agi_gap=recompute_agi_gap,
        held_adjustments=held_adjustments)


def _report_to_dict(r: LadderReport) -> dict:
    return {
        "schema": r.schema, "name": r.name, "tax_year": r.tax_year, "created": r.created,
        "filing_status": r.filing_status, "max_amount": r.max_amount, "step": r.step,
        "anchor": r.anchor, "basis_modeled": r.basis_modeled, "ira_basis": r.ira_basis,
        "ira_value": r.ira_value, "ira_owner": r.ira_owner, "baseline_nii": r.baseline_nii,
        "niit_threshold": r.niit_threshold,
        "niit_modeled": r.niit_modeled, "irmaa_modeled": r.irmaa_modeled,
        "premium_year": r.premium_year, "irmaa_note": r.irmaa_note,
        "medicare_months": r.medicare_months,
        "marketplace_credit_warning": r.marketplace_credit_warning,
        "medicare_magi_warning": r.medicare_magi_warning,
        "niit_note": r.niit_note, "recompute_agi_gap": r.recompute_agi_gap,
        "held_adjustments": r.held_adjustments,
        "rungs": [vars(x) for x in r.rungs],
        "crossings": [vars(x) for x in r.crossings],
        "salt_cap_may_move": r.salt_cap_may_move,
        "medical_floor_may_move": r.medical_floor_may_move,
        "schedule_a_repriced": r.schedule_a_repriced,
        "schedule_a_held": r.schedule_a_held,
        "state_effect": r.state_effect,
    }


def _pct(v) -> str:
    return "—" if v is None else f"{v:.1%}"


def render_markdown(r: LadderReport) -> str:
    lines = [f"# Roth Conversion Ladder \"{r.name}\" — TY{r.tax_year}", ""]

    lines += ["## What this models", "",
              f"- Filing status: {r.filing_status or 'unknown'}",
              f"- Sweep: $0 → {_money(r.max_amount)} in {_money(r.step)} steps",
              "- A Roth conversion is taxable **ordinary income**, modeled as an extra "
              "traditional-IRA distribution.",
              "- Absolute tax at each rung is **anchored** to your real `result.json` "
              "line 24; only the marginal effect of the conversion is modeled.",
              f"- Baseline net investment income (for NIIT): **{_money(r.baseline_nii)}**"
              + ("" if not r.niit_modeled
                 else f"; NIIT threshold **{_money(r.niit_threshold)}**"), ""]

    if r.basis_modeled:
        # Floor at 0: when basis >= value (post-loss IRA) the taxable fraction is 0%,
        # never negative — the conversion is fully nontaxable up to the balance.
        taxable_frac = max(0.0, 1 - (r.ira_basis / r.ira_value)) if r.ira_value else 1.0
        lines += ["- **Form 8606 pro-rata applied:** after-tax basis "
                  f"**{_money(r.ira_basis)}** of a **{_money(r.ira_value)}** total traditional "
                  f"IRA balance, so only **{taxable_frac:.1%}** of each conversion is taxable "
                  "(the rest is return of basis). The *Taxable convert* column shows the taxed "
                  "portion.", ""]
    else:
        lines += ["- **Basis not modeled** — the full conversion is treated as taxable. Pass "
                  "`--ira-basis` and `--ira-value` (or set individual opening basis and provide "
                  "`--ira-value`) to apply the Form 8606 pro-rata rule.", ""]

    if not r.niit_modeled:
        reason = r.niit_note or (f"No `federal.niit.threshold` in `tax_law_{r.tax_year}.json`; "
                                 "run `/tax-setup` to fetch it.")
        lines += [f"> **⚠ NIIT NOT MODELED.** {reason} The 3.8% surtax is **excluded from "
                  "every rung** below; a conversion may incur NIIT this ladder does not show.", ""]
    if r.recompute_agi_gap is not None:
        side = "more" if r.recompute_agi_gap > 0 else "less"
        lines += [f"> **⚠ The recompute's AGI is {_money(abs(r.recompute_agi_gap))} {side} "
                  "than line 11.** It models only half the self-employment tax in line 10 "
                  "(not, for example, IRA, HSA, SEP or student-loan deductions), and it can read "
                  "income differently from the return. Its brackets, long-term-gain rates and "
                  "credit phase-outs start from the wrong income, so the federal cost and the "
                  "long-term-gain crossings can be wrong in either direction. NIIT and Medicare "
                  "MAGI start from line 11.", ""]
    if r.held_adjustments is not None:
        lines += [f"> **⚠ Line 10 holds {_money(r.held_adjustments)} beyond half the "
                  "self-employment tax, held fixed at every rung.** An adjustment that phases "
                  "out as income rises (an IRA deduction, student-loan interest) makes the "
                  "federal cost, MAGI and the Medicare cost higher than shown.", ""]
    nobody_enrolled = r.medicare_months == []
    if nobody_enrolled:
        lines += [f"> **No one is enrolled in Medicare in premium year {r.premium_year}**, "
                  "so the premium cost is $0.", ""]
    elif not r.irmaa_modeled:
        lines += [f"> **IRMAA not modeled for premium year {r.premium_year}.** {r.irmaa_note} "
                  "Tier crossings and the premium cost are not checked, so a conversion can "
                  "raise Medicare premiums by more than this ladder shows.", ""]
    elif r.medicare_months is None:
        lines += ["> **Medicare premium cost needs enrollment information.** The ladder shows "
                  "tier crossings and annual surcharge changes per beneficiary.", ""]
    if r.medicare_magi_warning is not None and not nobody_enrolled:
        lines += [f"> **Tax-exempt interest not recorded.** {r.medicare_magi_warning}", ""]
    if r.marketplace_credit_warning is not None:
        lines += [f"> **Marketplace coverage.** {r.marketplace_credit_warning}", ""]

    tx_hdr = " Taxable convert |" if r.basis_modeled else ""
    tx_sep = "---:|" if r.basis_modeled else ""
    lines += ["## Ladder", "",
              f"| Convert |{tx_hdr} Taxable income | Fed tax | NIIT add | Federal total | Federal cost | "
              f"Federal marginal rate | Medicare MAGI | Medicare premium cost (premium year {r.premium_year}) | Flags |",
              f"|---:|{tx_sep}---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for rung in r.rungs:
        tx_cell = f" {_money(rung.taxable_conversion)} |" if r.basis_modeled else ""
        lines.append(
            f"| {_money(rung.amount)} |{tx_cell} {_money(rung.taxable_income)} | "
            f"{_money(rung.fed_tax_anchored)} | {_money(rung.niit_addon)} | "
            f"{_money(rung.total_tax)} | {_money(rung.cumulative_cost)} | "
            f"{_pct(rung.marginal_rate)} | {_money(rung.medicare_magi)} | "
            f"{_money(rung.medicare_premium_cost)} | {', '.join(rung.flags) or '—'} |")
    lines.append("")

    if r.state_effect.get("modeled"):
        lines += ["## State and local effects", "",
                  "State liability is repriced independently. Refundable credits, payments, "
                  "use tax and penalties are excluded.", "",
                  f"| Convert | {r.state_effect['state']} state/local liability | State/local cost | Combined cost | Combined marginal rate |",
                  "|---:|---:|---:|---:|---:|"]
        for rung in r.rungs:
            lines.append(f"| {_money(rung.amount)} | {_money(rung.state_local_tax)} | "
                         f"{_money(rung.state_local_cost)} | {_money(rung.combined_cost)} | "
                         f"{_pct(rung.combined_marginal_rate)} |")
        lines.append("")
    else:
        lines += [f"> **State/local tax not modeled:** {note}" for note in r.state_effect.get("limitations", [])]
        lines.append("")

    lines += ["## Threshold crossings", ""]
    if not r.crossings:
        unchecked = [n for n, on in (("NIIT", r.niit_modeled),
                                     ("IRMAA", r.irmaa_modeled or nobody_enrolled))
                     if not on]
        note = (f" (note: {' and '.join(unchecked)} not modeled — see banner above)"
                if unchecked else "")
        lines.append(f"- None of the modeled thresholds tripped within the swept range{note}.")
    else:
        for c in r.crossings:
            cost = "" if c.est_annual_cost is None else f" — est. +{_money(c.est_annual_cost)}/yr"
            if cost and c.kind == "irmaa":
                cost += " per beneficiary"
            lines.append(f"- **At {_money(c.at_amount)} converted** (MAGI {_money(c.magi)}): "
                         f"{c.label}{cost}.")
    lines.append("")

    lines += ["## Caveats",
              "- Non-deductible IRA **basis** (Form 8606 pro-rata) is applied when "
              "`--ira-basis`/`--ira-value` are supplied; otherwise the full conversion is "
              "treated as taxable. Basis is aggregated across all traditional/SEP/SIMPLE "
              "IRAs (per IRS rules) and is per-individual — a couple each converting needs "
              "separate runs.",
              "- NIIT and Medicare MAGI start from Form 1040 line 11 and add each rung's "
              "change in AGI. Medicare MAGI also adds line 2a tax-exempt interest. It does "
              "not add back excluded savings-bond interest (Form 8815), so for a Form 8815 "
              "filer Medicare MAGI and the premium cost can be higher than shown."
              + (f" IRMAA tiers come from the {r.premium_year} premium-year table."
                 if r.irmaa_modeled else ""),
              "- NIIT add-on uses baseline net investment income held fixed (a conversion "
              "is not itself investment income). NII = interest + ordinary dividends + net "
              "long-term gains; net **short-term** gains (routed to ordinary income by the "
              "toolkit) are not added back, so baseline NII may be understated if you have "
              "large short-term gains.",
              "- Medicare premium cost is the change in Part B and Part D surcharges "
              "from the zero-conversion rung for the entered enrollment months. Federal "
              "and combined income-tax costs are shown separately.",
              "- Marginal-rate column already reflects LTCG bracket bumping (the QDCG "
              "worksheet stacks the conversion under preferential income).",
              "- HOH/QSS use the unmarried Medicare table. MFS requires an explicit "
              "`medicare_lived_apart_all_year` answer; spouses who lived together "
              "use the separate-return table, never the single schedule.",
              "- OBBBA Schedule 1-A (line 13b) deductions, the senior deduction "
              "among them, are held at the baseline amount: a rung that carries "
              "MAGI through a phase-out removes deduction this table does not, "
              "so its cost may read low.",
              "- Taxable Social Security is recomputed at each rung from confirmed "
              "regular-worksheet inputs. Gross benefits, tax-exempt interest, exclusion "
              "add-backs and non-SE adjustments stay fixed. Lump-sum and combined IRA "
              "worksheets require separate review."]
    lines += schedule_a_caveat(r.schedule_a_repriced, r.schedule_a_held)
    lines += salt_phasedown_caveat(
        r.salt_cap_may_move, "rungs that carry modified AGI above the threshold can cost "
        "more than shown.")
    lines += medical_floor_caveat(
        r.medical_floor_may_move, "each rung can cost more than shown.")
    if r.ira_owner:
        lines += [f"- IRA owner: **{r.ira_owner}**; only this individual\'s traditional/SEP/SIMPLE IRAs are pooled."]
    lines += ["- This is a planning estimate, not a filed return.", ""]
    return "\n".join(lines) + "\n"


def _main(argv: list) -> int:
    import argparse

    def months_arg(raw: str) -> list[int]:
        # int() also takes "1_2", " 12" and non-ASCII digits; only plain digits are a count.
        parts = raw.split(",")
        if not all(part.isascii() and part.isdigit() for part in parts):
            raise argparse.ArgumentTypeError("use one comma-separated whole month count per enrollee")
        return [int(part) for part in parts]

    parser = argparse.ArgumentParser(prog="agents.lib.roth_ladder")
    parser.add_argument("--result", required=True, help="path to result.json")
    add_workspace_argument(parser)
    parser.add_argument("--year", required=True, help="current tax year")
    parser.add_argument("--name", default="roth-ladder", help="scenario name (single path segment)")
    parser.add_argument("--max", default=100000, help="maximum conversion to sweep (default 100000)")
    parser.add_argument("--step", default=5000, help="sweep increment (default 5000)")
    parser.add_argument("--today", default=None, help="override today's date YYYY-MM-DD (testing)")
    parser.add_argument("--ira-basis", default=None,
                        help="after-tax basis for --ira-owner; default: individual opening profile balance")
    parser.add_argument("--ira-owner", choices=["primary", "spouse"],
                        help="individual whose IRA balance/basis is modeled; required for joint pro-rata")
    parser.add_argument("--ira-value", default=None,
                        help="total beginning-of-year traditional/SEP/SIMPLE IRA balance; "
                             "required to apply Form 8606 pro-rata")
    parser.add_argument("--medicare-enrollees", type=int, choices=(0, 1, 2),
                        help="beneficiaries in the premium year, with two allowed on a joint return")
    parser.add_argument("--medicare-months", type=months_arg,
                        help="premium-year enrollment months per beneficiary, comma-separated")
    parser.add_argument("--medicare-parts-b-and-d-confirmed", action="store_true", default=None,
                        help="confirm both Part B and Part D for the entered months")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of markdown")
    parser.add_argument("--no-save", action="store_true",
                        help="do not write scenarios/<name>.json")
    args = parser.parse_args(argv)

    try:
        year = _validate_year_arg(args.year)
        workspace = resolve_workspace(args.workspace).resolve()
        result_path = _resolve_under(args.result, workspace)
        result = _read_json(result_path)
        read_tax_year(result, year)

        profile = _read_json(workspace / "taxpayer_profile.json")
        tax_law_path = workspace / f"tax_law_{year}.json"
        tax_law = _read_json(tax_law_path) if tax_law_path.exists() else {}
        premium_path = _resolve_under(f"tax_law_{year + 2}.json", workspace)
        premium_law = premium_law_error = None
        try:
            premium_law = _read_json(premium_path) if premium_path.exists() else None
        except (OSError, ValueError, ProjectionError):
            # Unusable like a bad table: it refuses only when a beneficiary is entered.
            premium_law_error = f"`tax_law_{year + 2}.json` cannot be read as JSON"

        name = _validate_name(args.name)
        amounts = parse_sweep(args.max, args.step)  # validate early
        today = (datetime.date.fromisoformat(args.today) if args.today
                 else datetime.date.today())
    except (WorkspaceError, RothLadderError, ScenarioError, RolloverError,
            ProjectionError, ValueError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    try:
        report = build_ladder(result, profile, tax_law, year, max_amount=amounts[-1],
                              step=_coerce_numeric(args.step, default=5000), name=name,
                              today=today, ira_basis=args.ira_basis, ira_value=args.ira_value,
                              ira_owner=args.ira_owner, premium_law=premium_law,
                              medicare_enrollees=args.medicare_enrollees,
                              medicare_months=args.medicare_months,
                              medicare_parts_b_and_d_confirmed=args.medicare_parts_b_and_d_confirmed,
                              premium_law_error=premium_law_error)
    except (RothLadderError, ScenarioError, ProjectionError, ValueError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    data = _report_to_dict(report)
    if not args.no_save:
        try:
            out = save_scenario(workspace, name, data)
            print(f"# Saved {redact(out)}", file=sys.stderr)
        except (ScenarioError, RolloverError) as e:
            print(f"ERROR: {redact(e)}", file=sys.stderr)
            return 1

    if args.json:
        print(json.dumps(data, indent=2, default=str))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
