#!/usr/bin/env python3
"""Retirement contribution dashboard for /tax-retirement (backlog #11).

Read-only mid-year planning. Reads YTD contribution figures from
projection_inputs.json + age flags from taxpayer_profile.json + statutory
limits from tax_law_<year>.json, and reports remaining capacity per account
type plus marginal tax savings per remaining dollar.

Account types modeled (MVP):
- 401(k) employee deferral (pre-tax + Roth aggregate against same limit)
- Traditional IRA (deductible / phased / non-deductible per MAGI + plan coverage)
- Roth IRA (allowed / phased / disallowed per MAGI)
- HSA (self-only / family + age-55 catch-up; CA/NJ non-conformity flagged)
- Mega Backdoor (after-tax 401(k) space = total_annual_limit - non-catch-up
  employee deferral (§414(v) catch-up excluded from the §415(c) cap) -
  employer match; INDEPENDENT of after-tax YTD. Emitted when
  plan_allows_after_tax_401k OR after_tax_ytd > 0 — the latter surfaces an
  over-contribution against a plan that doesn't allow after-tax dollars.)

With a start file (this year's return or saved projection) the engine of /tax-scenario works out the savings: `price_dashboard`.

Marginal-saved semantics without one:
- pre_tax: federal + state marginal × remaining
- hsa_conforming: federal + state marginal × remaining
- hsa_non_conforming: federal marginal × remaining (CA/NJ state-taxable)
- roth: $0 current-year savings (post-tax dollars in)
- after_tax: $0 current-year savings (tax-free growth not modeled in v1)

Architectural lineage:
- pure-compute lib (no result.json mutation) modeled on projection /
  withholding.py
- reuses rollover._validate_subpath + _validate_year_arg for boundary
  checks (same pattern as every write-derived skill)
- strict parse-boundary helpers (no `or default` short-circuit ahead of
  isinstance) — see lessons from PR #19's review rounds
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import re
import sys
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.rollover import (  # noqa: E402
    RolloverError,
    _validate_year_arg,
)
from agents.lib.capabilities import CapabilityError, _USPS_STATES, age_at_year_end  # noqa: E402
from agents.lib.irs_dates import next_business_day  # noqa: E402
from agents.lib.tax_computations._shared import (  # noqa: E402
    _normalize_filing_status,
)
from agents.lib.secure_fs import redact, year_or_shape  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_argument,
    resolve_under_workspace,
    resolve_workspace,
    whole_interview,
)


class RetirementError(Exception):
    """Raised when /tax-retirement cannot safely proceed."""


# State account treatment is fetched in the complete per-jurisdiction matrix.
# An absent entry never claims conformity (including New York). Public-employee
# 414(h) pick-ups are not elective deferrals; their add-back is a return worksheet.

# MFS IRA phase-out window per IRS Pub 590-A. Statutory constant —
# unchanged since 1997 (Roth IRA introduction), not inflation-indexed.
# Applied to:
#   - Traditional IRA deduction when MFS + primary covered by employer plan
#   - Roth IRA contribution when MFS + lived with spouse during the year
# An MFS taxpayer who lived APART from their spouse all year uses the
# Single phase-out window for Roth (and is still limited to MFS-covered
# $0-$10k for Traditional if covered).
_MFS_IRA_PHASEOUT_START = 0
_MFS_IRA_PHASEOUT_END = 10_000

# §603 mandatory-Roth-catchup designation for high earners — effective
# TY2026 (delayed from 2024 by Notice 2023-62).
_SECURE_2_0_EFFECTIVE_YEAR = 2026
# DISTINCT effective year: the SECURE 2.0 §109 age-60-63 "super" catch-up
# AMOUNT applies to taxable years beginning after Dec 31, 2024 (TY2025+),
# NOT delayed like §603. Before TY2025 a 60-63 participant gets only the
# standard 50+ catch-up, and the catch_up_60_63 field is absent from a
# pre-2025 tax-law cache — so the super amount must be year-gated to avoid
# a hard-error (or overstatement) on older-year dashboards (Codex PR #20).
_SUPER_CATCHUP_EFFECTIVE_YEAR = 2025

# Canonical filing statuses recognized throughout the dashboard (stored
# upper-cased for case-insensitive membership). The CLI reads
# profile.filing_status verbatim from JSON, so a hand-entered value like
# "Married Filing Jointly" or "" must be REJECTED — otherwise it silently
# falls through to the Single-status phase-out windows AND skips the
# load-bearing MFS lived-apart hard-error. None still defaults to Single
# (the documented benign case).
_VALID_FILING_STATUSES = frozenset({"SINGLE", "MFJ", "MFS", "HOH", "QSS"})

AccountKind = Literal[
    "pre_tax", "roth", "hsa_conforming", "hsa_non_conforming", "after_tax"
]


# ---------------------------------------------------------------------------
# Strict parse-boundary helpers (PR #19 lessons)
# ---------------------------------------------------------------------------

def _strict_bool(d: dict, key: str, *, default: bool = False,
                 label: str = "retirement_ytd") -> bool:
    """Optional boolean — strict; truthy strings rejected.

    `label` is the dotted-prefix used in error messages so the helper can
    serve both `retirement_ytd.<key>` (default) and `flags.<key>` callers.
    """
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if not isinstance(v, bool):
        raise RetirementError(
            f"{label}.{key} must be a JSON boolean, got {v!r}"
        )
    return v


def _covered_by_plan(flags: dict, key: str, person: str, paid_in: float = 0.0) -> tuple[bool, str]:
    """Whether a plan at work covers this person, and what to say when the profile does not settle it.

    A plan can take the deduction of a traditional IRA away. So an open answer counts as yes, as does money that went into
    the plan this year: the page may then show too little saving, and never one that does not exist."""
    answer = _strict_bool(flags, key, label="flags")
    if paid_in > 0 and not answer:
        return True, f" {person} put money into a 401(k) this year, so a plan at work covers {person}: set `flags.{key}` to true."
    if flags.get(key) is None:
        return True, f" The profile does not say if a retirement plan at work covers {person}. This counts it as yes: answer `flags.{key}`."
    return answer, ""


def _strict_num(d: dict, key: str, *, default: float = 0.0,
                allow_negative: bool = False) -> float:
    """Optional numeric — strict; bool rejected (Python quirk)."""
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if isinstance(v, bool):
        raise RetirementError(
            f"retirement_ytd.{key} must be a number, got bool {v!r}"
        )
    if not isinstance(v, (int, float)):
        raise RetirementError(
            f"retirement_ytd.{key} must be a number, got {type(v).__name__}"
        )
    if not math.isfinite(v):
        # json.loads accepts NaN/Infinity by default; they pass the
        # isinstance check and slip past `< 0` (NaN/Inf comparisons are
        # False), then poison capacity/savings math. Reject at the boundary.
        raise RetirementError(
            f"retirement_ytd.{key} must be a finite number, got {v}"
        )
    if not allow_negative and v < 0:
        raise RetirementError(
            f"retirement_ytd.{key} must be non-negative, got {v}"
        )
    return float(v)


def _optional_non_negative_num(d: dict, key: str) -> "float | None":
    """Optional retirement_ytd numeric that distinguishes ABSENT (None) from
    a provided value, rejecting bool / non-numeric / negative inputs.

    Differs from `_strict_num` (which folds absent → a numeric default): the
    callers here branch on whether the field was supplied at all — e.g.
    missing `taxable_compensation` triggers a warning note, while a provided
    $0 caps IRA capacity at $0.
    """
    if key not in d or d[key] is None:
        return None
    v = d[key]
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise RetirementError(
            f"retirement_ytd.{key} must be a non-negative number or null, "
            f"got {type(v).__name__}"
        )
    if not math.isfinite(v):
        raise RetirementError(
            f"retirement_ytd.{key} must be a finite number, got {v}"
        )
    if v < 0:
        raise RetirementError(
            f"retirement_ytd.{key} must be non-negative, got {v}"
        )
    return float(v)


def _strict_str(d: dict, key: str, *, allowed: "tuple[str, ...] | None" = None,
                default: str = "") -> str:
    if key not in d or d[key] is None:
        return default
    v = d[key]
    if not isinstance(v, str):
        raise RetirementError(
            f"retirement_ytd.{key} must be a string, got {type(v).__name__}"
        )
    if allowed is not None and v not in allowed:
        raise RetirementError(
            f"retirement_ytd.{key} must be one of {list(allowed)}, got {v!r}"
        )
    return v


def _require_tax_law_amount(law: dict, *path: str) -> float:
    """Dig into a tax_law dict, raise RetirementError if any segment is
    missing or None — half-fetched tax_law would otherwise silently
    report $0 limits."""
    cur = law
    for seg in path:
        if not isinstance(cur, dict) or seg not in cur or cur[seg] is None:
            raise RetirementError(
                f"tax_law missing required value at {'.'.join(path)}"
            )
        cur = cur[seg]
    if not isinstance(cur, (int, float)) or isinstance(cur, bool):
        raise RetirementError(
            f"tax_law value at {'.'.join(path)} must be numeric, "
            f"got {type(cur).__name__}"
        )
    if not math.isfinite(cur):
        raise RetirementError(
            f"tax_law value at {'.'.join(path)} must be a finite number, "
            f"got {cur}"
        )
    if cur < 0:
        raise RetirementError(f"tax_law value at {'.'.join(path)} must be nonnegative")
    return float(cur)


# ---------------------------------------------------------------------------
# Limit computations
# ---------------------------------------------------------------------------

def compute_401k_employee_limit(tax_law: dict, *, age_50_plus: bool,
                                age_60_63: bool) -> float:
    """401(k) employee elective deferral limit including any applicable
    catch-up. SECURE 2.0 60-63 super catch-up SUPERSEDES (does not stack
    with) the standard 50+ catch-up when both apply."""
    base = _require_tax_law_amount(
        tax_law, "federal", "retirement_401k", "elective_deferral"
    )
    return base + compute_401k_catchup_amount(
        tax_law, age_50_plus=age_50_plus, age_60_63=age_60_63
    )


def _get_secure_2_0_high_earner_threshold(
    tax_law: dict, *, effective_year: "int | None" = None
) -> float:
    """Read the year's indexed threshold; no built-in annual default."""
    amount = _require_tax_law_amount(
        tax_law, "federal", "retirement_401k", "secure_2_0_high_earner_threshold")
    if amount <= 0:
        raise RetirementError("secure_2_0_high_earner_threshold must be positive")
    return amount


def compute_401k_catchup_amount(tax_law: dict, *, age_50_plus: bool,
                                age_60_63: bool) -> float:
    """Just the CATCH-UP portion of the 401(k) elective deferral limit
    (i.e. the limit ABOVE the base elective deferral). Returns 0 when
    not age-eligible. SECURE 2.0 60-63 super catch-up SUPERSEDES (does
    not stack with) the standard 50+ catch-up. Separated from the
    combined-limit helper to support row-splitting for SECURE 2.0 §603
    mandatory Roth catch-up (high-earner case, PR #20 round-13)."""
    if age_60_63:
        return _require_tax_law_amount(
            tax_law, "federal", "retirement_401k", "catch_up_60_63"
        )
    if age_50_plus:
        return _require_tax_law_amount(
            tax_law, "federal", "retirement_401k", "catch_up_50_plus"
        )
    return 0.0


def compute_ira_limit(tax_law: dict, *, age_50_plus: bool) -> float:
    """IRA contribution limit (Traditional + Roth aggregate against this
    limit) including 50+ catch-up if applicable."""
    base = _require_tax_law_amount(
        tax_law, "federal", "ira_limits", "contribution_limit"
    )
    if age_50_plus:
        catchup = _require_tax_law_amount(
            tax_law, "federal", "ira_limits", "catch_up_50_plus"
        )
        return base + catchup
    return base


def compute_hsa_limit(tax_law: dict, *, coverage: str,
                      age_55_plus: bool) -> float:
    """HSA contribution limit per coverage tier. Returns 0 for no
    HSA-eligible HDHP coverage."""
    if coverage == "none":
        return 0.0
    if coverage not in ("self_only", "family"):
        raise RetirementError(
            f"hsa_coverage must be 'none' | 'self_only' | 'family', "
            f"got {coverage!r}"
        )
    base = _require_tax_law_amount(
        tax_law, "federal", "hsa_limits", coverage
    )
    if age_55_plus:
        catchup = _require_tax_law_amount(
            tax_law, "federal", "hsa_limits", "catch_up_55_plus"
        )
        return base + catchup
    return base


def _hsa_eligibility_limit(tax_law, ytd, coverage, age_55, *, spouse=False):
    """Monthly limit, or last-month election with explicit testing-period consent."""
    prefix = "hsa_spouse_" if spouse else "hsa_"
    monthly = ytd.get(prefix + "monthly_coverage")
    if monthly is not None:
        if (not isinstance(monthly, list) or len(monthly) != 12
                or any(x not in ("none", "self_only", "family") for x in monthly)):
            raise RetirementError(prefix + "monthly_coverage requires twelve first-of-month tiers")
        months = ytd.get(prefix + "eligible_months")
        december = ytd.get(prefix + "december_eligible")
        if months is not None and (type(months) is not int
                or months != sum(tier != "none" for tier in monthly)):
            raise RetirementError(prefix + "eligible_months conflicts with monthly_coverage")
        if december is not None and (type(december) is not bool
                or december != (monthly[-1] != "none")):
            raise RetirementError(prefix + "december_eligible conflicts with monthly_coverage")
    else:
        months = ytd.get(prefix + "eligible_months")
        if type(months) is not int or not 0 <= months <= 12:
            raise RetirementError(prefix + "eligible_months requires an explicit integer 0–12")
        december = ytd.get(prefix + "december_eligible")
        if type(december) is not bool:
            raise RetirementError(prefix + "december_eligible requires true/false")
        if (december and months == 0) or (not december and months == 12):
            raise RetirementError(prefix + "eligible_months contradicts December eligibility")
        # No month-dependent law beyond the tier: the count is enough when
        # coverage is unchanged. Place an eligible month at Dec only if confirmed.
        monthly = [coverage] * (months - int(december)) + ["none"] * (12 - months)
        monthly += [coverage] if december else []
        if len(monthly) != 12:
            raise RetirementError("Inconsistent HSA eligibility schedule")
    last_month = _strict_bool(ytd, prefix + "last_month_rule")
    testing = _strict_bool(ytd, prefix + "testing_period_acknowledged")
    if last_month and (monthly[-1] == "none" or not testing):
        raise RetirementError("HSA last-month rule requires December eligibility and testing-period acknowledgement")
    if spouse:
        catch = _require_tax_law_amount(tax_law, "federal", "hsa_limits", "catch_up_55_plus")
        limits = [catch if tier != "none" else 0.0 for tier in monthly]
    else:
        limits = [compute_hsa_limit(tax_law, coverage=tier, age_55_plus=age_55)
                  for tier in monthly]
    prorated = sum(limits) / 12
    allowed = max(prorated, limits[-1]) if last_month else prorated
    note = "HSA limit uses confirmed first-of-month eligibility; coverage tiers are not calendar-day prorated."
    if last_month:
        note += " Last-month rule elected: retain eligibility through the end of the following tax year; failure requires income inclusion and additional tax (Pub 969)."
    return round(allowed, 2), note


def _retirement_state_treatment(tax_law, code, year, account):
    """Only a year-matched, source-pinned true value earns state savings."""
    from agents.lib.tax_law_fetcher import _source_host_authoritative, create_retirement_conformity_template
    label = {"employee_401k": "401(k) deferrals", "traditional_ira": "Traditional IRA deduction",
             "hsa": "HSA contributions"}[account]
    matrix = tax_law.get("retirement_conformity")
    if matrix is not None and not isinstance(matrix, dict):
        raise RetirementError("retirement_conformity must be a per-state object")
    if code not in create_retirement_conformity_template():
        return False, f" State {code or 'unknown'} {label} treatment is unverified: no supported jurisdiction; state savings shown as $0."
    state = tax_law.get("state")
    if account == "hsa" and isinstance(state, dict) and state.get("code") == code and state.get("hsa_conformity") is False:
        return False, f" State {code} does not allow the federal treatment of {label}: state savings shown as $0."
    row = matrix.get(code) if isinstance(matrix, dict) else None
    if row is not None and not isinstance(row, dict):
        raise RetirementError("retirement_conformity state row must be an object")
    value = row.get(account) if isinstance(row, dict) else None
    if value is not None and type(value) is not bool:
        raise RetirementError("retirement_conformity account value must be true/false/null")
    sources = tax_law.get("_sources")
    source = sources.get(f"retirement_conformity.{code}") if isinstance(sources, dict) else None
    if (not isinstance(row, dict) or type(row.get("tax_year")) is not int
            or row["tax_year"] != year or value is None
            or not isinstance(source, str) or not _source_host_authoritative(source)):
        return False, f" State {code or 'unknown'} {label} treatment is unverified for this year: state savings shown as $0; fetch and pin the current DOR worksheet."
    if value is False:
        return False, f" State {code} does not allow the federal treatment of {label}: state savings shown as $0."
    return True, ""


# ---------------------------------------------------------------------------
# Phase-out computations
# ---------------------------------------------------------------------------

def _status(filing_status) -> str:
    """The canonical UPPERCASE code, or a hard error (X8).

    Every read here was `(filing_status or "").upper()` compared against a
    literal — a TYPE check wearing a value check's clothes. "Married Filing
    Jointly" is not "MFJ", so it matched nothing and fell to the Single
    branch: a NARROWER IRA and Roth phase-out window than the taxpayer is
    entitled to, silently. AGENTS.md §8 names that wrong-but-plausible branch
    as the reason value-validation exists.
    """
    return _normalize_filing_status(filing_status)


def _binary_status_key(filing_status: str) -> str:
    return "mfj" if _status(filing_status) in {"MFJ", "QSS"} else "single"


def _phaseout_fraction(magi: float, start: float, end: float) -> float:
    """Standard IRS phase-out — returns the FRACTION of full benefit
    allowed at the given MAGI (1.0 fully allowed → 0.0 fully phased
    out, linear in between). Filing-status-agnostic: this helper only
    does the linear interpolation. The MFS window selection (the
    $0-$10,000 MFS-with-spouse window vs the Single-equivalent window
    for MFS-lived-apart) is chosen by the callers
    (compute_ira_traditional_deductible_fraction /
    compute_roth_contribution_fraction) before calling this.

    Returns the fraction at FULL precision — do NOT round here. IRS Pub
    590-A rounds the reduced DOLLAR limit (ceil to $10, $200 floor) AFTER
    multiplying the limit by this fraction, via _apply_irs_phaseout_rounding.
    Rounding the fraction first injects error that, combined with the
    ceil-to-$10 step, can shift the dollar cap by a whole $10 increment —
    e.g. a $7,000 Single Roth limit at MAGI $150,064 is $6,970.13 → $6,980
    exact, but a 4-dp fraction (0.9957) gives $6,969.90 → $6,970, a $10
    understatement that can falsely flag a small contribution as excess
    (Codex PR #20)."""
    if magi <= start:
        return 1.0
    if magi >= end:
        return 0.0
    return (end - magi) / (end - start)


def _apply_irs_phaseout_rounding(raw_dollar_limit: float) -> float:
    """Pub 590-A Worksheet 1-2 steps 5-6: discretize a phased IRA dollar
    limit per IRS rules. Used for both the Traditional IRA deductible
    cap and the Roth IRA direct-contribution cap.

    Step 5: round the reduced amount UP to the next multiple of $10.
    Step 6: if the result is GREATER THAN $0 AND LESS THAN $200, set
            it to $200 (statutory floor for partial-eligibility cases).

    A raw amount of 0 (taxpayer at or above the phase-out upper bound)
    is left at 0 — the $200 floor is for partial phase-out, not full
    phase-out. Without this rounding, a taxpayer 1 dollar inside a
    $10,000 phase-out window sees their cap as $0.70 instead of the
    statutory $200 — a 285× understatement (Codex round-10 finding)."""
    if raw_dollar_limit <= 0:
        return 0.0
    rounded = math.ceil(raw_dollar_limit / 10.0) * 10
    if rounded < 200:
        return 200.0
    return float(rounded)


def compute_ira_traditional_deductible_fraction(
    tax_law: dict, *, modified_agi: float, filing_status: str,
    covered_by_employer_plan: bool,
    spouse_covered_by_employer_plan: bool = False,
    lived_apart_from_spouse_all_year: bool = False,
) -> float:
    """Fraction of Traditional IRA contribution that's deductible.

    Per IRS Pub 590-A Tables 1-2 and 1-3, the case split is SEVEN-way:
    1. Primary covered + MFS-with-spouse → $0-$10k phase-out
    2. Primary covered + MFS-lived-apart-all-year → treated as Single
       (Pub 590-A footnote: "If you file separately and didn't live with
       your spouse at any time during the year, your IRA deduction is
       determined under the Single filing status.")
    3. Primary covered + MFJ/QSS → mfj_covered
    4. Primary covered + Single/HoH → single_covered
    5. Primary NOT covered + MFJ (NOT QSS) + spouse covered →
       mfj_spouse_not_covered (wider window). QSS is excluded: a
       qualifying surviving spouse has a DECEASED spouse who cannot be
       covered by a current-year employer plan, so a stale
       has_employer_retirement_plan_spouse flag must not route them here
       (they fall through to case 7). Mirrors §219(c)'s MFJ-only gating.
    6. Primary NOT covered + MFS-with-spouse + spouse covered → $0-$10k
       phase-out (Pub 590-A Table 1-3 row: "You are not covered, your
       spouse is covered" + "MFS lived with spouse"). Same window as
       case 1, different table — the spouse's coverage is what triggers
       the workplace-plan rules for an MFS-with-spouse taxpayer.
    7. Neither covered (any filing status, including MFS lived apart with
       spouse covered → treated as Single → no phase-out) → unlimited (1.0)
    """
    status_key = _status(filing_status)
    is_mfj = status_key in {"MFJ", "QSS"}
    is_mfs = status_key == "MFS"
    if covered_by_employer_plan:
        if is_mfs and not lived_apart_from_spouse_all_year:
            # Case 1: MFS + lived with spouse → $0-$10k window
            return _phaseout_fraction(
                modified_agi, _MFS_IRA_PHASEOUT_START, _MFS_IRA_PHASEOUT_END
            )
        if is_mfs and lived_apart_from_spouse_all_year:
            # Case 2: MFS + lived apart all year → Single
            key = "single_covered"
        else:
            # Cases 3 & 4: MFJ → mfj_covered; Single/HoH → single_covered
            key = "mfj_covered" if is_mfj else "single_covered"
    elif status_key == "MFJ" and spouse_covered_by_employer_plan:
        # Case 5: spouse-only covered → wider phase-out window. MFJ ONLY
        # (NOT the MFJ/QSS `is_mfj` helper): QSS has a deceased spouse who
        # cannot be covered by a current-year employer plan, so a stale
        # has_employer_retirement_plan_spouse flag must NOT route a QSS
        # into this phase-out — they fall through to case 7 (unlimited).
        # The COVERED branch above keeps QSS on mfj_covered per Pub 590-A's
        # "MFJ or QSS" grouping (that's the taxpayer's OWN window); this is
        # a spouse-property branch, which requires a LIVING spouse = MFJ
        # (mirrors the §219(c) round-18 gating). Codex PR #20.
        key = "mfj_spouse_not_covered"
    elif (
        is_mfs
        and spouse_covered_by_employer_plan
        and not lived_apart_from_spouse_all_year
    ):
        # Case 6: MFS + lived with spouse + ONLY spouse covered → same
        # $0-$10k window as case 1 (Pub 590-A Table 1-3). The spouse's
        # coverage triggers the workplace-plan rules for the MFS-with-
        # spouse taxpayer; lived-apart MFS falls through to case 7.
        return _phaseout_fraction(
            modified_agi, _MFS_IRA_PHASEOUT_START, _MFS_IRA_PHASEOUT_END
        )
    else:
        # Case 7: neither covered (any status) → unlimited
        return 1.0
    # Walk the full path through _require_tax_law_amount so a half-fetched
    # cache (missing the ira_limits block, the phase-out map, or the per-
    # status sub-key) raises a clean RetirementError instead of a raw
    # KeyError/TypeError that escapes the CLI's error handler. Consistent
    # with every other tax_law read in this module.
    start = _require_tax_law_amount(
        tax_law, "federal", "ira_limits",
        "traditional_deduction_phaseout", key, "start")
    end = _require_tax_law_amount(
        tax_law, "federal", "ira_limits",
        "traditional_deduction_phaseout", key, "end")
    return _phaseout_fraction(modified_agi, start, end)


def compute_roth_contribution_fraction(
    tax_law: dict, *, modified_agi: float, filing_status: str,
    lived_apart_from_spouse_all_year: bool = False,
) -> float:
    """Fraction of Roth IRA contribution allowed per MAGI.

    Per IRS Pub 590-A Table 2-1, the case split is:
    1. MFS + lived with spouse during year → $0-$10,000 phase-out
    2. MFS + lived apart from spouse all year → use Single phase-out
       (Pub 590-A footnote)
    3. MFJ / QSS → mfj phase-out
    4. Single / HoH → single phase-out

    Above the phase-out end, direct Roth is disallowed (the user can
    still do a backdoor Roth — handled by /tax-roth-convert).
    """
    status_key = _status(filing_status)
    if status_key == "MFS" and not lived_apart_from_spouse_all_year:
        # Case 1: MFS-with-spouse → $0-$10k window (statutory constant)
        return _phaseout_fraction(
            modified_agi, _MFS_IRA_PHASEOUT_START, _MFS_IRA_PHASEOUT_END
        )
    # Cases 2-4: MFS-lived-apart uses Single; MFJ uses mfj; Single/HoH
    # uses single. (_binary_status_key maps MFS→single, which IS correct
    # for the lived-apart subcase.)
    key = _binary_status_key(filing_status)
    # Full-path guard (see compute_ira_traditional_deductible_fraction):
    # a missing roth_income_phaseout map or sub-key raises a clean
    # RetirementError, not a raw KeyError.
    start = _require_tax_law_amount(
        tax_law, "federal", "ira_limits",
        "roth_income_phaseout", key, "start")
    end = _require_tax_law_amount(
        tax_law, "federal", "ira_limits",
        "roth_income_phaseout", key, "end")
    return _phaseout_fraction(modified_agi, start, end)


# ---------------------------------------------------------------------------
# Frozen dataclasses
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class AccountStatus:
    """One row in the dashboard.

    `shared_pool_id` tags accounts that share a single regulatory limit
    (e.g. Traditional + Roth IRA share the IRS annual IRA limit). When
    set, `pool_remaining` is the budget available to the WHOLE pool and
    per-account `remaining` is capped by it. `DashboardReport` totals
    dedupe by pool so a $0/$0 IRA case doesn't double-count.

    `marginal_eligible_dollars` overrides `remaining` for the marginal
    tax savings calc. Required for Traditional IRA in phase-out: the
    IRS rule (Pub 590-A Worksheet 1-2) caps the DEDUCTIBLE DOLLARS at
    `contribution_limit × phaseout_fraction`, so the savings on each
    next dollar is at the full marginal rate (not a scaled rate) until
    the cap is reached, then $0. When None, falls back to `remaining`.

    `pool_over_contributed` is the pool-level excess (sum of pool YTD
    minus pool cap) shared by all members of the pool. Distinct from
    `over_contributed` which is bucket-vs-bucket-cap. For the Traditional
    IRA bucket the bucket cap IS the pool cap, so its bucket excess
    coincides with the pool excess; for the Roth bucket the cap is the
    MAGI-reduced limit (can sit below the pool cap), so its bucket excess
    differs. The pool excess is what flags a corrective-distribution
    requirement when both buckets together exceed the shared limit.
    """
    name: str
    ytd_contributed: float
    annual_limit: float
    marginal_fed_rate: float
    marginal_state_rate: float
    kind: AccountKind
    note: str = ""
    shared_pool_id: "str | None" = None
    pool_remaining: "float | None" = None
    marginal_eligible_dollars: "float | None" = None
    pool_over_contributed: float = 0.0
    state_follows: bool = False  # the state allows this deduction too
    deducted: float = 0.0  # a traditional IRA: the part of the money paid in that is deductible
    # Federal and state savings worked out from a start file, in place of the rates. The state's is None where it is not modeled.
    priced: "tuple[float, float | None] | None" = None
    closed: bool = False  # the last day for this year's money has passed: the limit stays on the page, the room does not

    @property
    def remaining(self) -> float:
        if self.closed:
            return 0.0
        bucket_remaining = max(0.0, self.annual_limit - self.ytd_contributed)
        if self.pool_remaining is not None:
            return round(min(bucket_remaining, self.pool_remaining), 2)
        return round(bucket_remaining, 2)

    @property
    def over_contributed(self) -> float:
        return round(max(0.0, self.ytd_contributed - self.annual_limit), 2)

    @property
    def pct_used(self) -> float:
        if self.annual_limit <= 0:
            return 0.0
        return round(min(1.0, self.ytd_contributed / self.annual_limit), 4)

    @property
    def _saved_basis(self) -> float:
        if self.closed:
            return 0.0
        if self.marginal_eligible_dollars is not None:
            return max(0.0, self.marginal_eligible_dollars)
        return self.remaining

    @property
    def deductible_remaining(self) -> float:
        return 0.0 if self.kind in ("roth", "after_tax") else self._saved_basis

    @property
    def marginal_fed_saved(self) -> float:
        if self.priced is not None:
            return self.priced[0]
        if self.kind in ("roth", "after_tax"):
            return 0.0
        return round(self._saved_basis * self.marginal_fed_rate, 2)

    @property
    def marginal_state_saved(self) -> "float | None":
        if self.priced is not None:
            return self.priced[1]
        if self.kind in ("roth", "after_tax", "hsa_non_conforming"):
            return 0.0
        return round(self._saved_basis * self.marginal_state_rate, 2)


@dataclass(frozen=True)
class DashboardReport:
    year: int
    filing_status: str
    state: str
    marginal_fed_rate: float
    marginal_state_rate: float
    modified_agi: float
    accounts: "list[AccountStatus]"
    priced_together: "tuple[float, float | None] | None" = None
    own_compensation: "float | None" = None  # the year's earned money of the person with these accounts
    household_compensation: "float | None" = None  # with the spouse's on a joint return: what an IRA can come from
    person: str = "primary"  # whose accounts: a limit belongs to one person, also on a joint return
    other_on_file: bool = False  # the contributions of the other spouse are in the inputs too
    couple_ira_left: "float | None" = None  # the IRA money that the pay of both can still carry, for the two pages together
    couple_pay_is_short: bool = False  # less than two full IRAs
    other_hsa: bool = False  # the other spouse put money into an HSA of their own
    other_ira_deducted: float = 0.0  # the other spouse's deductible IRA money, which a joint start file counts too
    projected: "dict | None" = None
    banner: "tuple[str, ...]" = ()
    pricing_notes: "tuple[str, ...]" = ()

    def _dedupe_by_pool(self, attr: str) -> float:
        """Sum `attr` across accounts, counting each shared pool ONCE.

        For shared-pool accounts, take the MAX `attr` across the pool's
        members — this represents the user's best path (e.g. put all
        remaining IRA capacity into the bucket with the highest deductible
        marginal saved). Non-pooled accounts add normally.
        """
        seen_pools: dict[str, float] = {}
        total = 0.0
        for a in self.accounts:
            v = getattr(a, attr)
            if a.shared_pool_id is None:
                total += v
            else:
                prev = seen_pools.get(a.shared_pool_id, 0.0)
                if v > prev:
                    seen_pools[a.shared_pool_id] = v
        total += sum(seen_pools.values())
        return round(total, 2)

    @property
    def total_remaining(self) -> float:
        return self._dedupe_by_pool("remaining")

    @property
    def total_potential_fed_saved(self) -> float:
        if self.priced_together is not None:
            return self.priced_together[0]
        return self._dedupe_by_pool("marginal_fed_saved")

    @property
    def total_potential_state_saved(self) -> "float | None":
        if self.priced_together is not None:
            return self.priced_together[1]
        return self._dedupe_by_pool("marginal_state_saved")


def _last_days(year: int) -> "dict[str, datetime.date]":
    """The last day to pay in for `year`: payroll money with the year, the rest with the return."""
    payroll, filing = datetime.date(year, 12, 31), next_business_day(datetime.date(year + 1, 4, 15))
    return {"401(k)": payroll, "Mega Backdoor": payroll, "Traditional IRA": filing, "Roth IRA": filing, "HSA": filing}


def _kind(account: AccountStatus) -> str:
    return "401(k)" if account.name.startswith("401(k)") else account.name


def close_accounts(report: DashboardReport, today: datetime.date) -> DashboardReport:
    """No room and no saving where the last day for the year's money has passed. A note about too much money stays."""
    last_day = _last_days(report.year)

    def close(a: AccountStatus) -> AccountStatus:
        day = last_day[_kind(a)]
        if today <= day:
            return a
        closed = f"Closed for {report.year}: the last day was {day.isoformat()}."
        return replace(a, closed=True, note=f"{closed} {a.note}" if a.over_contributed or a.pool_over_contributed else closed)
    return replace(report, accounts=[close(a) for a in report.accounts])


def _payable(report: DashboardReport, start: dict, today: datetime.date):
    """What can still be paid in and deducted, for a list of accounts paid in together, and the reasons for each cut.

    Every cut can only lower a saving. The limits of the accounts themselves are already in `deductible_remaining`."""
    from agents.lib.scenario import _solo_paid, extract_baseline_inputs
    inputs = extract_baseline_inputs(start)
    wages, profit = (max(0.0, inputs[key]) for key in ("wages", "self_employment_net"))
    if _status(report.filing_status) == "MFJ":
        if report.own_compensation is None:
            raise RetirementError(f"On a joint return, `--start` needs {_BLOCKS[report.person]}.taxable_compensation: the year's earned money of the person "
                                  "with these accounts. The start file has the pay of both spouses together.")
        wages = min(wages, max(0.0, report.own_compensation - profit))
    earned = wages + profit if report.household_compensation is None else report.household_compensation
    paid = {a.name: a.ytd_contributed for a in report.accounts}
    earned -= paid.get("Traditional IRA", 0.0) + paid.get("Roth IRA", 0.0)
    if report.couple_ira_left is not None:
        earned = min(earned, report.couple_ira_left)
    held = start.get("projected_contributions") or {"hsa": (start.get("form_8889") or {}).get("line_13_hsa_deduction") or 0.0}
    solo = _solo_paid(start)
    planned = {"401(k)": solo["deferral"] + solo["catch_up"],
               "Traditional IRA": max(0.0, held.get("ira", 0.0) - paid.get("Traditional IRA", 0.0) - report.other_ira_deducted),
               "HSA": max(0.0, held.get("hsa", 0.0) - paid.get("HSA", 0.0))}
    other_ira = min(report.other_ira_deducted, held.get("ira", 0.0))
    last_day = _last_days(report.year)
    reasons: "dict[str, None]" = {}
    if other_ira:
        reasons[f"The start file takes off {_money(held['ira'])} for IRA money of both spouses. {_money(other_ira)} of it is read as what the other "
                "spouse has already paid in. If it is money that this person still plans to pay, the IRA saves nothing more here."] = None

    if report.other_hsa and held.get("hsa"):
        reasons["The start file's HSA deduction can hold HSA money of both spouses. This page reads all of it as this person's, so the saving of the "
                "HSA can read too low."] = None
    if _status(report.filing_status) == "MFJ" and (profit or planned["401(k)"]):
        reasons["**The start file does not say whose business it is.** This page reads the business and its solo 401(k) as this person's. If they are "
                "the other spouse's, the 401(k) here saves more than the page shows."] = None

    def amounts(accounts: "list[AccountStatus]") -> "list[tuple[AccountStatus, float]]":
        pay_left, earned_left, planned_left, out = wages, earned, dict(planned), []
        for account in accounts:
            kind = _kind(account)
            amount = account.deductible_remaining
            if not amount:
                continue
            counted = min(amount, planned_left[kind])
            planned_left[kind] -= counted
            amount -= counted
            if counted:
                reasons[f"**The start file already counts {_money(planned[kind])} more for the {kind} than the year-to-date figure.** "
                        "That part saves nothing more, so it is not in the savings."] = None
            if today > last_day[kind]:
                amount = 0.0
                reasons[f"**The last day for {kind} money of {report.year} was {last_day[kind].isoformat()}**, so it saves nothing here."] = None
            if kind == "401(k)":
                if amount > pay_left:
                    reasons[f"**Pay limits a 401(k) deferral.** The start file has {_money(wages)} of own pay, so no more than that is counted. "
                            "On a joint return that is `taxable_compensation` less the business profit."] = None
                amount = min(amount, pay_left)
                pay_left -= amount
                earned_left -= amount
            elif kind == "Traditional IRA" and amount > max(0.0, earned_left):
                amount = max(0.0, earned_left)
                reasons["**An IRA needs earned money that did not go into the 401(k).** With both filled, less of the IRA counts, so the total "
                        "has less than the row."] = None
            if amount:
                out.append((account, round(amount, 2)))
        return out
    return amounts, reasons


def price_dashboard(report: DashboardReport, start: dict, profile: dict, tax_law: dict, today: datetime.date) -> DashboardReport:
    """The savings from `start`, a return or a saved projection of this year, with the engine of /tax-scenario.

    One rate for every dollar reads high where the money reaches into a lower bracket. All accounts together are a run of their own."""
    from agents.lib.scenario import NOT_COUNTED, ProjectionError, ScenarioError, move_pricer, projected_start, projection_banner, read_tax_year

    def saved(accounts: "list[AccountStatus]") -> "tuple[tuple[float, float | None], list[str]]":
        moves = []
        for account, amount in amounts(accounts):
            # 401(k) money lowers taxed pay. An IRA or HSA deduction lowers ordinary income, like a smaller IRA distribution.
            key = "wages" if account.name.startswith("401(k)") else "ira_distribution"
            moves.append({"changes": {key: 0.0 - amount}, "state_follows": account.state_follows, "is_deduction": key != "wages"})
        out = price(moves)
        if out["problem"]:
            raise RetirementError(f"The start file cannot price these contributions: {out['problem']}")
        return (round(0.0 - out["federal"], 2), None if out["state"] is None else round(0.0 - out["state"], 2)), [*out["state_notes"], *out["notes"]]

    if not isinstance(start, dict) or not isinstance(start.get("form_1040"), dict):
        raise RetirementError("The start file is not a return or a saved projection.")
    try:
        read_tax_year(start, report.year, projection_allowed=True)
        if _status(start["meta"].get("filing_status")) != _status(report.filing_status):
            raise RetirementError("The start file has another filing status than taxpayer_profile.json.")
        if (start.get("form_6251") or {}).get("amt"):
            raise RetirementError("This return owes the alternative minimum tax. That tax rises when a deduction lowers the regular tax, and it is "
                                  "not worked out again here, so every saving would read high. Run /tax-compute on a copy of the return "
                                  "with the contribution in it.")
        amounts, reasons = _payable(report, start, today)
        price = move_pricer(start, profile, tax_law, report.year, today)
        rows = [replace(a, priced=saved([a])[0]) for a in report.accounts]
        together, notes = saved(report.accounts)
    except (ScenarioError, ProjectionError, ValueError) as e:
        raise RetirementError(f"The start file cannot be used: {redact(e)}") from None
    notes = [*reasons, f"Not worked out again: {NOT_COUNTED[0].lower()}{NOT_COUNTED[1:]}", *notes]
    return replace(report, accounts=rows, priced_together=together, projected=projected_start(start),
                   banner=tuple(projection_banner(projected_start(start))),
                   pricing_notes=tuple(dict.fromkeys(notes)))


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------

def _join_note(note: str, clause: str) -> str:
    """Append `clause` to `note`, space-separated, with no leading space when
    `note` is empty. No-op when `clause` is empty."""
    if not clause:
        return note
    return (note + " " + clause).strip() if note else clause


def _validate_rate(rate: float, *, label: str) -> float:
    if isinstance(rate, bool) or not isinstance(rate, (int, float)):
        raise RetirementError(
            f"{label} must be a number, got {type(rate).__name__}"
        )
    if not math.isfinite(rate):
        # NaN slips past the [0,1] range check (NaN comparisons are False).
        raise RetirementError(
            f"{label} must be a finite number, got {rate}"
        )
    if rate < 0 or rate > 1:
        raise RetirementError(
            f"{label} must be in [0.0, 1.0], got {rate}"
        )
    return float(rate)


_BLOCKS = {"primary": "retirement_ytd", "spouse": "spouse_retirement_ytd"}
_HSA_KEYS = ("hsa_employee", "hsa_employer", "hsa_monthly_coverage")
_IRAS, _PLAN_MONEY = ("ira_traditional", "ira_roth"), ("employee_401k", "employer_match", "after_tax_401k")


def _has_hsa(block: dict) -> bool:
    return block.get("hsa_coverage") not in (None, "none") or any(block.get(key) for key in _HSA_KEYS)


def _family_hsa(block: dict) -> bool:
    months = block.get("hsa_monthly_coverage")
    return block.get("hsa_coverage") == "family" or isinstance(months, list) and "family" in months


def _paid_in(block: "dict | None", person: str, keys: "tuple[str, ...]") -> float:
    """What the block of `person` has under these keys. An error names that block, on either page."""
    try:
        return sum(_strict_num(block or {}, key) for key in keys)
    except RetirementError as e:
        raise RetirementError(str(e).replace("retirement_ytd.", f"projection_inputs.{_BLOCKS[person]}.")) from None


def _own_names(text: str, person: str) -> str:
    """A message names the block that the figures of this page came from. A full `projection_inputs.` name is right already."""
    return text if person == "primary" else re.sub(r"(?<![\w.])retirement_ytd\.", "spouse_retirement_ytd.", text)


def _contributions(profile: dict, inputs: dict, person: str) -> "tuple[dict, dict | None]":
    """One person's block of contributions, and the other spouse's when it is there.

    The pay of both spouses stands in both blocks, each from its own side, so one block can fill the other."""
    blocks = {who: inputs.get(key) for who, key in _BLOCKS.items()}
    for who, block in blocks.items():
        if block is not None and not isinstance(block, dict):
            raise RetirementError(f"projection_inputs.{_BLOCKS[who]} must be a JSON object or null, got {type(block).__name__}")
    joint = str(profile.get("filing_status") or "").strip().upper() == "MFJ"
    if person == "spouse":
        if not joint:
            raise RetirementError("--person spouse is for a joint return. On any other return each spouse has a profile of their own.")
        if blocks["spouse"] is None:
            raise RetirementError("--person spouse needs projection_inputs.spouse_retirement_ytd: what your spouse paid in this year, with the same "
                                  "fields as projection_inputs.retirement_ytd. Without it every limit would read as unused.")
    own, other = blocks[person] or {}, blocks["spouse" if person == "primary" else "primary"]
    if not joint:
        return own, None
    theirs_too = blocks["spouse"]
    unanswered = [] if theirs_too is None else [key for key in ("employee_401k", *_IRAS) if theirs_too.get(key) is None]
    if unanswered:
        raise RetirementError(f"projection_inputs.spouse_retirement_ytd has no {', '.join(unanswered)}: what your spouse paid in this year, 0 for "
                              "none. An open answer is not a zero, and the page would offer that money again.")
    if other is None:
        return own, None
    own = dict(own)
    for mine, theirs in (("taxable_compensation", "spouse_taxable_compensation"), ("spouse_taxable_compensation", "taxable_compensation")):
        if own.get(mine) is None:
            own[mine] = other.get(theirs)
        elif other.get(theirs) is not None and other[theirs] != own[mine]:
            raise RetirementError(f"projection_inputs.{_BLOCKS[person]}.{mine} and the other block's {theirs} are the same pay, and they differ. Correct one of them.")
    if _has_hsa(own) and _has_hsa(other) and (_family_hsa(own) or _family_hsa(other)):
        raise RetirementError("Both blocks have HSA answers, and one has family coverage. One family limit covers both spouses, so two pages would "
                              "offer it twice. Keep the HSA in projection_inputs.retirement_ytd, the spouse's catch-up in its hsa_spouse_ fields, and "
                              "take it out of projection_inputs.spouse_retirement_ytd.")
    return own, other


def build_dashboard(profile: dict, projection_inputs: dict, tax_law: dict,
                    *, marginal_fed_rate: float, marginal_state_rate: float,
                    modified_agi: float,
                    tax_year: "int | None" = None, person: str = "primary") -> DashboardReport:
    """Assemble one person's dashboard from a profile + projection_inputs + tax_law.

    All numeric inputs validated strict at the parse boundary. Missing
    optional blocks degrade to "feature off" (e.g. no HSA when
    hsa_coverage='none'); malformed blocks hard-error.
    """
    if not isinstance(profile, dict):
        raise RetirementError(
            f"taxpayer_profile must be a JSON object, "
            f"got {type(profile).__name__}"
        )
    if not isinstance(projection_inputs, dict):
        raise RetirementError(
            f"projection_inputs must be a JSON object, "
            f"got {type(projection_inputs).__name__}"
        )
    if not isinstance(tax_law, dict):
        raise RetirementError(
            f"tax_law must be a JSON object, got {type(tax_law).__name__}"
        )

    # Both year comparisons below describe the SHAPE of a value that is not a
    # plain integer year rather than printing it. Both files are hand-edited,
    # and a misplaced name or nested object reaches these messages as readily
    # as a wrong year does; `redact` masks SSN and credential shapes only
    # (AGENTS.md #1). A genuine wrong year still prints, because which year the
    # file is for is the whole content of the message.
    profile_year = profile.get("tax_year")
    if tax_year is not None and profile_year not in (None, tax_year):
        raise RetirementError(
            f"taxpayer_profile.tax_year is {year_or_shape(profile_year)}, "
            f"expected TY{tax_year}"
        )
    inputs_year = projection_inputs.get("tax_year")
    if tax_year is not None and inputs_year not in (None, tax_year):
        raise RetirementError(
            f"projection_inputs.tax_year is {year_or_shape(inputs_year)}, "
            f"expected TY{tax_year}. Combining stale YTD figures with the "
            f"requested year's limits would produce a cross-year dashboard."
        )
    # Same generalization rule applied to the third input source.
    # Real cache writer (agents/lib/tax_law_fetcher.py) persists year at
    # BOTH top-level `tax_year` (create_empty_tax_law) AND `_meta.tax_year`
    # (prepare_tax_law_for_save). Read either; both should agree. If
    # they disagree, hard-error — a drifted writer is itself a bug.
    tax_law_meta = tax_law.get("_meta")
    if tax_law_meta is not None and not isinstance(tax_law_meta, dict):
        raise RetirementError(
            f"tax_law._meta must be a JSON object or absent, got "
            f"{type(tax_law_meta).__name__}"
        )
    law_year_top = tax_law.get("tax_year")
    law_year_meta = (tax_law_meta or {}).get("tax_year")
    if (law_year_top is not None and law_year_meta is not None
            and law_year_top != law_year_meta):
        raise RetirementError(
            f"tax_law has conflicting year fields: tax_year={law_year_top} "
            f"vs _meta.tax_year={law_year_meta}. Re-fetch via /tax-setup."
        )
    law_year = law_year_top if law_year_top is not None else law_year_meta
    if tax_year is not None and law_year not in (None, tax_year):
        raise RetirementError(
            f"tax_law year is {law_year}, expected tax_year={tax_year}. "
            f"Stale tax_law would silently price every limit and phase-out "
            f"with the wrong year's law."
        )

    fed_rate = _validate_rate(marginal_fed_rate, label="marginal_fed_rate")
    state_rate = _validate_rate(marginal_state_rate, label="marginal_state_rate")
    if isinstance(modified_agi, bool) or not isinstance(modified_agi, (int, float)):
        raise RetirementError(
            f"modified_agi must be a number, got {type(modified_agi).__name__}"
        )
    if not math.isfinite(modified_agi):
        raise RetirementError(
            f"modified_agi must be a finite number, got {modified_agi}"
        )
    if modified_agi < 0:
        raise RetirementError(f"modified_agi must be non-negative, got {modified_agi}")
    magi = float(modified_agi)

    # NOTE: do NOT use `or {}` here — that would collapse falsy non-dict
    # values like `[]`, `""`, `0` to `{}` BEFORE the isinstance check
    # fires, silently treating a malformed workspace file as if no flags
    # were set (PR #20 round-11 finding 2). Only `None` (missing or
    # explicit null) should map to the empty-dict default.
    flags = profile.get("flags")
    if flags is None:
        flags = {}
    elif not isinstance(flags, dict):
        raise RetirementError(
            f"profile.flags must be a JSON object or null, "
            f"got {type(flags).__name__}"
        )
    address = profile.get("address")
    if address is None:
        address = {}
    elif not isinstance(address, dict):
        raise RetirementError(
            f"profile.address must be a JSON object or null, "
            f"got {type(address).__name__}"
        )

    def age_answer(name: str, who: str, youngest: int, oldest: int = 200) -> bool:
        """The birth date decides where the profile has one: the template's `false` can mean that nobody asked."""
        answer = _strict_bool(flags, f"{name}_{who}", label="flags")
        if who == "spouse" and str(profile.get("filing_status") or "").strip().upper() != "MFJ":
            return answer  # only a joint return uses the spouse's age, so an old spouse block stops nobody else
        year = tax_year if tax_year is not None else profile_year
        try:
            age = None if year is None else age_at_year_end(profile, who, year)
        except CapabilityError as e:
            raise RetirementError(str(e)) from None
        if age is None:
            return answer
        if answer and not youngest <= age <= oldest:
            raise RetirementError(f"flags.{name}_{who} is true, but {who}.dob gives another age at the end of {year}. Correct one of them.")
        return youngest <= age <= oldest

    # On the spouse's page "primary" and "spouse" below change places.
    other = "spouse" if person == "primary" else "primary"
    plans = {"primary": "has_employer_retirement_plan", "spouse": "has_employer_retirement_plan_spouse"}
    own_plan, other_plan = plans[person], plans[other]
    age_50 = age_answer("age_50_plus", person, 50)
    age_55 = age_answer("age_55_plus", person, 55)
    age_55_spouse = age_answer("age_55_plus", other, 55)
    age_60_63 = age_answer("age_60_63", person, 60, 63)
    age_60_63_spouse = age_answer("age_60_63", other, 60, 63)
    # Age windows are NESTED: 60-63 ⊂ 55+ ⊂ 50+. A taxpayer who sets only
    # the narrowest applicable flag (e.g. age_60_63_primary, leaving the
    # broader flags at the template's False default) is STILL entitled to
    # the broader catch-ups. Propagate the implication now so every
    # per-account computation sees consistent flags — otherwise the 401(k)
    # section (which checks age_60_63 first) grants the super catch-up while
    # the IRA (age_50) and HSA (age_55) sections silently omit theirs,
    # understating capacity (Codex PR #20). Only narrows→broadens; never
    # infers the narrow window from a broad flag, and the 401(k)
    # supersession is preserved (compute_401k_catchup_amount checks
    # age_60_63 before age_50).
    age_55 = age_55 or age_60_63
    age_50 = age_50 or age_55
    # Spouse side: the template defines age_60_63_spouse (symmetric with
    # age_60_63_primary), but the only spouse-driven computation here is the
    # HSA spouse catch-up, which keys on age_55_spouse. The HSA catch-up is
    # a FLAT $1,000 at age 55+ (no 60-63 enhancement — the super catch-up is
    # a 401(k)-only feature), so a 60-63 spouse is simply 55+ for HSA. Without
    # this a profile that sets only age_60_63_spouse would silently drop the
    # spouse's $1,000 HSA catch-up (Codex PR #20). There is no age_50_plus_
    # spouse / spouse IRA-401(k) row, so only this one propagation is needed.
    age_55_spouse = age_55_spouse or age_60_63_spouse
    # Strict typing — same generalization-gap rule as profile.flags /
    # profile.address / projection_inputs.retirement_ytd above. The
    # benign `or "Single"` shorthand silently coerces falsy non-string
    # values (`0`, `[]`, `""`) to "Single", which would silently mis-
    # bracket the taxpayer — driving wrong IRA phase-out windows, wrong
    # tax brackets, wrong 401(k) SECURE-2.0 catch-up handling. None /
    # missing key correctly defaults to Single (the original benign
    # reason for the shorthand).
    filing_status = profile.get("filing_status")
    if filing_status is None:
        filing_status = "Single"
    elif not isinstance(filing_status, str):
        raise RetirementError(
            f"profile.filing_status must be a string or null, "
            f"got {type(filing_status).__name__}"
        )
    elif filing_status.strip().upper() not in _VALID_FILING_STATUSES:
        # Type-valid but not a recognized status. Downstream comparisons
        # only match MFJ/MFS/QSS and _binary_status_key() falls back to
        # Single, so a value like "Married Filing Jointly" or "" would
        # silently apply the wrong phase-out windows and skip the MFS
        # lived-apart requirement. Reject rather than guess (Codex PR #20).
        raise RetirementError(
            f"profile.filing_status must be one of Single / MFJ / MFS / "
            f"HoH / QSS (case-insensitive) or null, got {filing_status!r}. "
            f"A non-canonical value would silently apply the Single "
            f"phase-out windows and skip the MFS lived-apart requirement."
        )
    else:
        # Normalize surrounding whitespace so downstream `.upper()`
        # comparisons (which do not strip) match the canonical tokens.
        filing_status = filing_status.strip()

    # MFS lived-apart flag is LOAD-BEARING for any MFS filer's IRA
    # computations: lived-with-spouse triggers the $0-$10K phase-out
    # window; lived-apart-all-year triggers Single treatment per
    # Pub 590-A footnote ("If you file separately and didn't live
    # with your spouse at any time during the year, your IRA
    # deduction is determined under the Single filing status").
    # Silent default-False (lived-together) would apply the MORE
    # RESTRICTIVE window to actually-lived-apart taxpayers — wrong
    # numbers, wrong phase-out, potentially wrong refund. Hard-error
    # rather than guess (PR #20 round-16). For non-MFS, the flag is
    # unused, so the default is fine.
    if filing_status.upper() == "MFS":
        if (
            "lived_apart_from_spouse_all_year" not in flags
            or flags.get("lived_apart_from_spouse_all_year") is None
        ):
            raise RetirementError(
                "profile.flags.lived_apart_from_spouse_all_year is REQUIRED "
                "for MFS filers — it determines whether IRA computations use "
                "the MFS-with-spouse $0-$10K phase-out window or Single "
                "treatment (Pub 590-A footnote). Set to TRUE if you lived "
                "apart from your spouse at any time during ALL of the tax "
                "year, FALSE otherwise. Cannot guess this — silent default "
                "would silently apply the wrong phase-out."
            )
    lived_apart = _strict_bool(
        flags, "lived_apart_from_spouse_all_year", label="flags"
    )

    # Same strict-typing rule as profile.flags / profile.address above:
    # `or {}` silently coerces falsy non-dicts (e.g. `retirement_ytd: 0`,
    # `retirement_ytd: []`) and would zero all YTD contributions —
    # producing phantom full-capacity recommendations for a taxpayer who
    # has actually maxed out (PR #20 round-11 finding 2).
    ytd, other_ytd = _contributions(profile, projection_inputs, person)

    ytd_401k = _strict_num(ytd, "employee_401k")
    roth_ytd = _optional_non_negative_num(ytd, "roth_401k_ytd")
    if roth_ytd is not None and roth_ytd > ytd_401k:
        raise RetirementError("roth_401k_ytd cannot exceed employee_401k")
    plan_pretax_catchup = _strict_bool(ytd, "plan_allows_pretax_catchup_after_roth")
    ytd_match = _strict_num(ytd, "employer_match")
    ytd_ira_trad = _strict_num(ytd, "ira_traditional")
    ytd_ira_roth = _strict_num(ytd, "ira_roth")
    ytd_hsa_employee = _strict_num(ytd, "hsa_employee")
    ytd_hsa_employer = _strict_num(ytd, "hsa_employer")
    hsa_coverage = _strict_str(
        ytd, "hsa_coverage",
        allowed=("none", "self_only", "family"),
        default="none",
    )
    after_tax_ytd = _strict_num(ytd, "after_tax_401k")
    plan_allows_after_tax = _strict_bool(ytd, "plan_allows_after_tax_401k")
    # Whether the 401(k) plan offers a designated Roth source. Load-bearing
    # ONLY for the §603 high-earner case: if the catch-up MUST be Roth but
    # the plan has no Roth source, affected high earners cannot make catch-up
    # at all. Tri-state: explicit False → catch-up unavailable; True/absent →
    # assume available (absent adds a caveat). Defaults True since most plans
    # that permit catch-ups add a Roth source to comply with §603 (Codex P20).
    roth_source_specified = isinstance(ytd, dict) and "plan_offers_roth_401k" in ytd
    plan_offers_roth_401k = _strict_bool(
        ytd, "plan_offers_roth_401k", default=True
    )
    if roth_ytd and not plan_offers_roth_401k:
        raise RetirementError("Positive roth_401k_ytd contradicts plan_offers_roth_401k false")
    # SECURE 2.0 §603 (TY2026+): if prior-year FICA wages exceed the
    # high-earner threshold ($150k indexed), 401(k) catch-up MUST be
    # designated Roth (no current-year deduction). Per IRC §414(v)(7)(A)
    # the threshold is keyed to the wages the PLAN uses for its Roth-
    # catch-up determination — generally wages from the sponsoring
    # employer, though the final regs let a plan aggregate wages across
    # related common-law employers in the same §414(b)/(c)/(m)/(o)
    # controlled group. So a taxpayer with $200k total but only $100k from
    # this (unrelated) sponsor is NOT a high earner for this plan, while a
    # controlled-group participant may have wages aggregated. v1 takes a
    # single plan-determined figure (documented in the skill + template);
    # the caveat rides on the catch-up/warning notes and defers to the
    # plan administrator rather than asserting a blanket no-aggregation
    # rule. Optional field — when absent, dashboard warns rather than guess.
    prior_year_fica_wages = _optional_non_negative_num(
        ytd, "prior_year_fica_wages"
    )
    # IRC §219(b)(1)(A) (Traditional) / §408A(c)(2) (Roth): IRA
    # contributions cannot exceed taxable compensation. Optional
    # field — when null, dashboard emits warning. A retiree with $0
    # wages running the dashboard without this field would otherwise
    # see $7K IRA capacity that they cannot legally use, risking the
    # 6%-per-year excess-contribution penalty (PR #20 round-15).
    taxable_compensation = _optional_non_negative_num(ytd, "taxable_compensation")
    spouse_taxable_compensation = _optional_non_negative_num(
        ytd, "spouse_taxable_compensation"
    )
    covered_by_employer_plan, coverage_note = _covered_by_plan(
        flags, own_plan, "you", ytd_401k + ytd_match + after_tax_ytd)
    spouse_covered_by_employer_plan = _strict_bool(flags, other_plan, label="flags")
    if not covered_by_employer_plan and _status(filing_status) in {"MFJ", "MFS"}:  # else the spouse's plan changes nothing
        spouse_covered_by_employer_plan, spouse_note = _covered_by_plan(
            flags, other_plan, "your spouse", _paid_in(other_ytd, other, _PLAN_MONEY))
        coverage_note += spouse_note

    # Strict typing — same `or default` generalization-gap rule as
    # profile.flags / profile.address / projection_inputs.retirement_ytd /
    # filing_status. `address.state: 0` or `address.state: []` would
    # silently coerce to "" (no state), flipping CA/NJ HSA conformity
    # from "non-conforming" to "conforming" and overstating state
    # savings (PR #20 round-13 finding 2).
    state_code = address.get("state")
    if state_code is None:
        state_code = ""
    elif not isinstance(state_code, str):
        raise RetirementError(
            f"profile.address.state must be a string or null, "
            f"got {type(state_code).__name__}"
        )
    raw_state = state_code
    state_code = state_code.strip().upper()
    if state_code == "WA" and state_rate:
        raise RetirementError("WA has no individual wage income tax; marginal_state_rate must be zero. The separate capital-gains excise is not a retirement deduction rate.")
    # Require a real 2-letter USPS postal code (or "" for no state). A full
    # name like "California" uppercases to "CALIFORNIA", misses
    # the state conformity rows, and would silently report CA/NJ HSA
    # contributions as state-deductible — overstating state savings.
    # Reject non-two-letter values rather than guess (Codex PR #20).
    #
    # MEMBERSHIP, not shape, and the paragraph above is why: the harm named
    # there is falling outside a small set, and the SHAPE check let every
    # two-letter miss straight through it. "CN" for CA and "NU" for NJ are
    # the ordinary typos, both accepted, both flipping the HSA row from
    # `hsa_non_conforming` to `hsa_conforming` — a state deduction invented
    # at the taxpayer's own marginal rate, silently, which is the
    # OVER-statement direction AGENTS.md ranks as the hard error. The
    # conformity sets below (PA/NJ/MA for the IRA and 401(k) rates) miss the
    # same way. `_USPS_STATES` is imported rather than re-listed; it is the
    # set capabilities and tax_calendar already validate against.
    if state_code and (not (len(state_code) == 2 and state_code.isalpha())
                       or state_code not in _USPS_STATES):
        raise RetirementError(
            f"profile.address.state must be a 2-letter US postal code "
            f"(e.g. 'CA', 'NJ', 'TX') or null, got {raw_state!r}. A full "
            f"state name, or a two-letter value that is not a real code, "
            f"would silently miss the CA/NJ HSA non-conformity check and "
            f"overstate state savings."
        )
    year_for_treatment = tax_year if tax_year is not None else profile_year
    retirement_conforms, retirement_nonconforming_note = _retirement_state_treatment(
        tax_law, state_code, year_for_treatment, "employee_401k")
    ira_conforms, ira_nonconforming_note = _retirement_state_treatment(
        tax_law, state_code, year_for_treatment, "traditional_ira")
    hsa_conforms, hsa_state_note = _retirement_state_treatment(
        tax_law, state_code, year_for_treatment, "hsa")
    retirement_state_rate = state_rate if retirement_conforms else 0.0
    ira_state_rate = state_rate if ira_conforms else 0.0
    hsa_state_rate = state_rate if hsa_conforms else 0.0
    hsa_kind: AccountKind = "hsa_conforming" if hsa_conforms else "hsa_non_conforming"

    accounts: list[AccountStatus] = []

    # 401(k) employee deferral
    # Per IRC §414(v)(7)(A) (SECURE 2.0 §603, effective TY2026 per
    # IRS Notice 2023-62): catch-up contributions MUST be designated
    # Roth for participants with prior-year FICA wages above the
    # high-earner threshold. When this applies, split the 401(k) row
    # into a pre-tax BASE row and a Roth CATCH-UP row so the
    # marginal-savings calc correctly reports $0 fed/state savings on
    # the catch-up dollars (PR #20 round-13 finding 1).
    base_elective = _require_tax_law_amount(
        tax_law, "federal", "retirement_401k", "elective_deferral"
    )
    # Effective-year context (used for both SECURE 2.0 gates below). When
    # unknown (rare; the skill always passes tax_year), default to applying
    # the post-effective rules — matches the skill's "default to current
    # calendar year" practice.
    effective_year = tax_year if tax_year is not None else profile_year
    # The §109 age-60-63 super catch-up AMOUNT is effective TY2025+. Before
    # that a 60-63 participant gets only the standard 50+ catch-up (and the
    # catch_up_60_63 field is absent from a pre-2025 cache). Gate the super
    # AMOUNT by year — but NOT the age-fact normalization above: a 60-63
    # taxpayer is still 55+/50+ for IRA/HSA in any year (Codex PR #20).
    super_catchup_applies = (
        effective_year is None
        or effective_year >= _SUPER_CATCHUP_EFFECTIVE_YEAR
    )
    age_60_63_for_amount = age_60_63 and super_catchup_applies
    catchup_amount = compute_401k_catchup_amount(
        tax_law, age_50_plus=age_50, age_60_63=age_60_63_for_amount
    )
    # §603 mandatory-Roth designation is separately gated on TY2026 per IRS
    # Notice 2023-62 (delayed from 2024). Pre-fix bug: I added
    # _SECURE_2_0_EFFECTIVE_YEAR constant in round 13 but didn't use it —
    # pre-2026 dashboards incorrectly split the row and reported $0 catch-up
    # savings, understating the user's TY2024/TY2025 tax position (round-14).
    secure_2_0_applies = (
        effective_year is None
        or effective_year >= _SECURE_2_0_EFFECTIVE_YEAR
    )
    # The high-earner threshold lookup hard-errors for a post-2026 cache that
    # lacks the indexed value — so DEFER it until catch-up classification is
    # actually needed (catchup_amount > 0 and §603 in effect). An under-50
    # taxpayer (catchup_amount == 0) never uses the threshold, so their
    # otherwise-valid dashboard must not be blocked by a post-2026 high-earner
    # value they can't use (Codex PR #20).
    high_earner_threshold = None
    is_high_earner = False
    if catchup_amount > 0 and secure_2_0_applies:
        high_earner_threshold = _get_secure_2_0_high_earner_threshold(
            tax_law, effective_year=effective_year
        )
        is_high_earner = (
            prior_year_fica_wages is not None
            and prior_year_fica_wages > high_earner_threshold
        )
    # Catch-up is UNAVAILABLE when a §603 high earner's plan has no Roth
    # source (explicit plan_offers_roth_401k=False): the mandatory-Roth
    # catch-up can't be made, so dollars above base are excess deferrals (NOT
    # legal catch-up) — this also makes them consume §415(c) annual-additions
    # space in the Mega Backdoor calc below (Codex PR #20).
    catchup_unavailable = (
        is_high_earner and roth_source_specified and not plan_offers_roth_401k
    )
    if catchup_amount > 0 and catchup_unavailable:
        # High earner whose §603 catch-up MUST be designated Roth, but the
        # plan has NO designated Roth source (plan_offers_roth_401k=False).
        # Affected high earners then cannot make catch-up at all — show the
        # base elective deferral only; the full catch-up would be a phantom,
        # unavailable contribution path (Codex PR #20).
        accounts.append(AccountStatus(
            name="401(k) employee",
            ytd_contributed=ytd_401k,
            annual_limit=base_elective,
            marginal_fed_rate=fed_rate,
            marginal_state_rate=retirement_state_rate,
            state_follows=retirement_conforms,
            kind="pre_tax",
            note=(
                f"Catch-up UNAVAILABLE: SECURE 2.0 §603 requires this high "
                f"earner's catch-up to be designated Roth, but "
                f"`plan_offers_roth_401k` is False — a plan with no "
                f"designated Roth source cannot accept catch-up from "
                f"affected high earners. Only the ${base_elective:,.0f} "
                f"base elective deferral is available; ask the plan "
                f"administrator to add a Roth source to enable the "
                f"${catchup_amount:,.0f} catch-up."
            ) + retirement_nonconforming_note,
        ))
    elif catchup_amount > 0 and is_high_earner:
        # Split into base (pre-tax) + catch-up (Roth) rows. YTD
        # contributions allocate to base first, then overflow to
        # catch-up (matches IRS treatment: catch-up only applies
        # once the base elective limit is filled).
        ytd_base = min(ytd_401k, base_elective)
        if roth_ytd is not None and roth_ytd < min(catchup_amount, max(0.0, ytd_401k - base_elective)):
            raise RetirementError("Recorded Roth deferrals are below already-used mandatory catch-up; reconcile with the plan administrator")
        ytd_catchup_portion = max(0.0, ytd_401k - base_elective)
        accounts.append(AccountStatus(
            name="401(k) employee (base)",
            ytd_contributed=ytd_base,
            annual_limit=base_elective,
            marginal_fed_rate=fed_rate,
            marginal_state_rate=retirement_state_rate,
            state_follows=retirement_conforms,
            kind="pre_tax",
            note=(
                "Base elective deferral — pre-tax. Catch-up moves to "
                "the Roth row below per SECURE 2.0 §603 (prior-year "
                "FICA wages above the high-earner threshold)."
            ) + retirement_nonconforming_note,
        ))
        remaining_catchup = max(0.0, catchup_amount - ytd_catchup_portion)
        pretax_remaining = 0.0
        if roth_ytd is not None and plan_pretax_catchup:
            required_roth = max(0.0, catchup_amount - roth_ytd)
            pretax_remaining = max(0.0, remaining_catchup - required_roth)
        accounts.append(AccountStatus(
            name=("401(k) catch-up (Roth/pre-tax)" if pretax_remaining
                  else "401(k) catch-up (Roth required)"),
            ytd_contributed=ytd_catchup_portion,
            annual_limit=catchup_amount,
            marginal_fed_rate=fed_rate,
            marginal_state_rate=retirement_state_rate,
            state_follows=retirement_conforms,
            kind="pre_tax" if pretax_remaining else "roth",
            marginal_eligible_dollars=pretax_remaining,
            note=(
                f"SECURE 2.0 §603: the plan-determined prior-year FICA wages exceed "
                f"the fetched ${high_earner_threshold:,.0f} threshold. Related "
                "common-law employers in the same controlled group may be aggregated; "
                "confirm the sponsoring plan's figure with its administrator. "
                f"Of remaining catch-up capacity, ${pretax_remaining:,.2f} may be "
                "pre-tax under Treas. Reg. §1.414(v)-2(b)(1) after crediting prior "
                "designated-Roth deferrals, only where the plan permits this treatment. "
                "Missing roth_401k_ytd or plan confirmation retains Roth-only savings "
                "and may UNDERSTATE the benefit. Catch-up REQUIRES a designated Roth "
                "source; plan_offers_roth_401k false makes it unavailable."
            ) + retirement_nonconforming_note,
        ))
    else:
        limit_401k = base_elective + catchup_amount
        note_401k = "Pre-tax + Roth aggregate against the same elective limit."
        if (
            secure_2_0_applies
            and catchup_amount > 0
            and prior_year_fica_wages is None
        ):
            # Catch-up eligible but wage data missing — cannot determine
            # high-earner status. Preserve existing behavior + warn.
            # Gate on effective year too (round-14): pre-2026 catch-up
            # is statutorily pre-tax regardless of wages, so the
            # warning would be noise.
            note_401k += (
                f" NOTE: SECURE 2.0 §603 (effective TY2026) requires "
                f"catch-up to be designated Roth (no current-year "
                f"deduction) for participants with prior-year FICA "
                f"wages above ${high_earner_threshold:,.0f}. Provide "
                f"retirement_ytd.prior_year_fica_wages (the wages your PLAN "
                f"uses for its Roth-catch-up determination per IRC "
                f"§414(v)(7)(A) — generally the sponsoring employer's, with "
                f"related controlled-group employers possibly aggregated; "
                f"not your total W-2 across unrelated employers) for accurate "
                f"accounting; the marginal savings shown here may be "
                f"overstated by the catch-up portion × marginal rate."
            )
        note_401k += retirement_nonconforming_note
        accounts.append(AccountStatus(
            name="401(k) employee",
            ytd_contributed=ytd_401k,
            annual_limit=limit_401k,
            marginal_fed_rate=fed_rate,
            marginal_state_rate=retirement_state_rate,
            state_follows=retirement_conforms,
            kind="pre_tax",
            note=note_401k,
        ))

    # Traditional IRA
    # IRC §219(b)(1)(A) (Traditional) / §408A(c)(2) (Roth): IRA
    # contributions are capped by taxable compensation. §219(c) MFJ
    # spousal exception: a non-working spouse can use the working
    # spouse's compensation when filing jointly (MFJ ONLY — does not
    # extend to MFS, Single, HoH, QSS). PR #20 round-15 fix:
    # previously the pool was uncapped, silently letting retirees
    # with $0 wages see $7K capacity they cannot legally use.
    ira_statutory_limit = compute_ira_limit(tax_law, age_50_plus=age_50)
    couple_left = math.inf  # what the pay of the couple can still carry, after the IRA money of both
    if taxable_compensation is not None:
        # §219(c) MFJ spousal exception is MFJ-ONLY. Do NOT use
        # `_binary_status_key()` here — that helper collapses MFJ + QSS
        # into "mfj" for capital-gains lookups, but QSS has a DECEASED
        # spouse who cannot have current-year taxable compensation
        # (PR #20 round-18). Stratum-14 recurrence: spouse-property
        # fields must be gated on filing_status with a LIVING spouse,
        # which is MFJ alone (MFS technically has a living spouse but
        # §219(c) is statutorily MFJ-only).
        ira_combines_spouse_comp = (
            _status(filing_status) == "MFJ"
        )
        if ira_combines_spouse_comp and spouse_taxable_compensation is not None:
            # Section 219(c)(1)(B)(ii): the other spouse's own IRA money cannot carry this one too.
            other_ira = _paid_in(other_ytd, other, _IRAS)
            available_compensation = (
                taxable_compensation + max(0.0, spouse_taxable_compensation - other_ira)
            )
            # More here would leave the other spouse's IRA with no pay behind it, and that money would be too much.
            couple_left = max(0.0, taxable_compensation + spouse_taxable_compensation - other_ira - ytd_ira_trad - ytd_ira_roth)
        else:
            available_compensation = taxable_compensation
        ira_limit = min(ira_statutory_limit, available_compensation)
    else:
        # Compensation data missing — fall back to statutory limit
        # and emit a warning below so the user knows capacity may be
        # overstated for no-wage / low-wage years.
        ira_limit = ira_statutory_limit
    trad_frac = compute_ira_traditional_deductible_fraction(
        tax_law, modified_agi=magi, filing_status=filing_status,
        covered_by_employer_plan=covered_by_employer_plan,
        spouse_covered_by_employer_plan=spouse_covered_by_employer_plan,
        lived_apart_from_spouse_all_year=lived_apart,
    )
    # IRA pool — Traditional and Roth share the annual IRA limit per IRS
    # Pub 590-A. Compute pool_remaining ONCE and pass to both accounts so
    # per-bucket `remaining` caps at the shared budget and
    # `DashboardReport.total_remaining` dedupes the pool.
    ira_pool_remaining = round(
        min(couple_left, max(0.0, ira_limit - ytd_ira_trad - ytd_ira_roth)), 2
    )
    # Symmetric inverse: the pool can also OVER-contribute even when
    # each bucket is at or under its bucket cap (e.g. $7000 Trad +
    # $7000 Roth = $14k vs $7000 pool cap = $7k excess). IRS excise
    # tax: 6% per year on excess IRA contributions until corrected.
    # Surfaced on each pool member so the user sees the
    # corrective-distribution requirement on either IRA row.
    ira_pool_excess = round(
        max(0.0, ytd_ira_trad + ytd_ira_roth - ira_limit), 2
    )
    # Shared warning text appended to BOTH IRA rows when the pool is over.
    ira_pool_excess_note = (
        f" IRA pool over-contributed by ${ira_pool_excess:,.0f} — "
        f"corrective distribution required before April 15 to avoid "
        f"6% excise tax per year."
    ) if ira_pool_excess > 0 else ""
    # Phase-out reduces the DEDUCTIBLE CAP, not the per-dollar rate
    # (IRS Pub 590-A Worksheet 1-2). Each dollar up to
    # `ira_limit × trad_frac` is fully deductible at the full marginal
    # rate; dollars above are nondeductible. Cap eligible-remaining at
    # the IRA pool budget — a maxed Roth leaves no Trad capacity.
    # Worksheet 1-2 steps 5-6 round the raw cap UP to the next $10 and
    # impose a $200 floor when partially phased out (raw > 0), so a
    # taxpayer 1 dollar inside a phase-out window gets $200 cap not
    # $0.70 cap (Codex round-10 fix).
    trad_deductible_cap = _apply_irs_phaseout_rounding(ira_limit * trad_frac)
    trad_eligible_remaining = round(
        max(0.0, min(
            ira_pool_remaining,
            trad_deductible_cap - ytd_ira_trad,
        )),
        2,
    )
    # Note text: fire on TRAD_FRAC value, not on the primary-coverage
    # flag alone. The spouse-covered MFJ case (round-3 fix) also
    # produces partial / zero deductibility and the user deserves the
    # same explanation.
    is_spouse_covered_case = (
        not covered_by_employer_plan
        and spouse_covered_by_employer_plan
        and _binary_status_key(filing_status) == "mfj"
    )
    trad_note = ""
    if ira_pool_remaining > 0:
        instead = (f" (first use the room on the Roth IRA row, if any; a backdoor Roth can take the rest of the "
                   f"${ira_pool_remaining:,.0f} that both share).")
    elif ytd_ira_trad + ytd_ira_roth >= ira_statutory_limit:
        instead = ". Nothing more can go into any IRA for this year, a backdoor Roth included."
    else:
        instead = ". The pay entered leaves no more room in any IRA, a backdoor Roth included."
    if 0 < trad_frac < 1:
        if is_spouse_covered_case:
            trad_note = (
                f"Partial deduction ({int(trad_frac * 100)}%) — your spouse "
                f"is covered by an employer plan and your MAGI is inside the "
                f"MFJ spouse-covered phase-out (per IRS Pub 590-A Table 1-3)."
            )
        else:
            trad_note = (
                f"Partial deduction ({int(trad_frac * 100)}%) — Traditional "
                f"IRA deduction phases out per MAGI."
            )
    elif trad_frac == 0 and (covered_by_employer_plan or is_spouse_covered_case):
        if is_spouse_covered_case:
            trad_note = (
                "Non-deductible — your spouse is covered and your MAGI "
                "exceeds the MFJ spouse-covered phase-out" + instead
            )
        else:
            trad_note = (
                "Non-deductible — direct deduction phased out" + instead
            )
    if trad_note:
        trad_note += " "
    trad_note += "Shares the IRS annual IRA limit with Roth IRA."
    if trad_frac < 1:  # at a lower income a plan takes nothing away
        trad_note += coverage_note
    trad_note += ira_pool_excess_note
    if taxable_compensation is None and ira_pool_remaining > 0:
        # PR #20 round-15: warn when compensation data is missing AND
        # the pool has nonzero remaining capacity. Without comp data,
        # the dashboard shows statutory capacity that a no-wage
        # retiree cannot legally use — providing the field
        # protects against 6%-per-year excess-contribution penalty.
        trad_note += (
            " NOTE: IRA contributions are capped by taxable "
            "compensation per IRC §219(b)(1)(A). Provide "
            "retirement_ytd.taxable_compensation (and "
            "spouse_taxable_compensation if MFJ for the §219(c) "
            "spousal exception) for accurate accounting — without "
            "it, capacity may be overstated for retirees / no-wage "
            "years, and a contribution above the compensation cap "
            "triggers the IRS 6%-per-year contribution-limit "
            "excise tax."
        )
    elif (
        _status(filing_status) == "MFJ"
        and taxable_compensation is not None  # not entered, and the IRA is full: there is no room to warn about
        and spouse_taxable_compensation is None
        and taxable_compensation < ira_statutory_limit
    ):
        # MFJ with the PRIMARY's own compensation supplied but the spouse's
        # omitted (template default null). The primary-only compensation
        # constrains the cap below the statutory limit — but §219(c) lets a
        # non-working / lower-earning spouse use the WORKING spouse's
        # compensation, which could raise the cap. A single-earner couple
        # whose dashboard subject is the $0-wage spouse would otherwise see a
        # CONFIDENT $0 capacity. Warn rather than silently understate — but
        # keep the conservative cap (don't lift to statutory) so we never
        # OVERSTATE and induce the 6% excise the round-15 guard prevents
        # (Codex PR #20).
        trad_note += (
            " NOTE: capacity is capped at the provided "
            f"taxable_compensation (${taxable_compensation:,.0f}), but under "
            "the §219(c) MFJ spousal exception you may use the working "
            "spouse's compensation — provide "
            "retirement_ytd.spouse_taxable_compensation for an accurate cap; "
            "without it, IRA capacity may be UNDERSTATED here."
        )
    trad_note += ira_nonconforming_note
    accounts.append(AccountStatus(
        name="Traditional IRA",
        ytd_contributed=ytd_ira_trad,
        annual_limit=ira_limit,
        marginal_fed_rate=fed_rate,
        marginal_state_rate=ira_state_rate,
        state_follows=ira_conforms,
        kind="pre_tax",
        note=trad_note,
        shared_pool_id="ira",
        pool_remaining=ira_pool_remaining,
        marginal_eligible_dollars=trad_eligible_remaining,
        pool_over_contributed=ira_pool_excess,
        deducted=min(ytd_ira_trad, trad_deductible_cap),
    ))

    # Roth IRA
    roth_frac = compute_roth_contribution_fraction(
        tax_law, modified_agi=magi, filing_status=filing_status,
        lived_apart_from_spouse_all_year=lived_apart,
    )
    # Bucket cap: shared IRA limit × MAGI-allowed Roth fraction. Pool
    # remaining (set above) further caps `remaining` so a maxed Traditional
    # correctly shows Roth additional capacity as $0. The Pub 590-A Roth
    # reduced-contribution worksheet (number shifts across publication
    # years; confirm against the targeted edition) uses the same ceil-to-$10
    # + $200 floor rounding the Trad cap above applies.
    roth_effective_limit = _apply_irs_phaseout_rounding(ira_limit * roth_frac)
    roth_note = ""
    if roth_frac == 0:
        roth_note = "Direct Roth fully phased out — backdoor Roth available."
    elif roth_frac < 1:
        roth_note = (
            f"Partial Roth ({int(roth_frac * 100)}%) — direct Roth phases "
            f"out per MAGI."
        )
    if roth_note:
        roth_note += " "
    roth_note += "Shares the IRS annual IRA limit with Traditional IRA."
    roth_note += ira_pool_excess_note
    accounts.append(AccountStatus(
        name="Roth IRA",
        ytd_contributed=ytd_ira_roth,
        annual_limit=roth_effective_limit,
        marginal_fed_rate=fed_rate,
        marginal_state_rate=state_rate,
        kind="roth",
        note=roth_note,
        shared_pool_id="ira",
        pool_remaining=ira_pool_remaining,
        pool_over_contributed=ira_pool_excess,
    ))

    # HSA
    # Emit the HSA row when EITHER coverage is set OR YTD > 0. A user who
    # contributed without HDHP eligibility (coverage="none" + ytd > 0) has
    # all-excess contributions — silently skipping the row hides the
    # corrective-action signal this dashboard is meant to surface.
    hsa_ytd_total = ytd_hsa_employee + ytd_hsa_employer
    monthly_coverage = ytd.get("hsa_monthly_coverage")
    if monthly_coverage is not None and (not isinstance(monthly_coverage, list)
            or len(monthly_coverage) != 12
            or any(x not in ("none", "self_only", "family") for x in monthly_coverage)):
        raise RetirementError("hsa_monthly_coverage requires twelve first-of-month tiers")
    hsa_has_eligibility = hsa_coverage in ("self_only", "family") or (
        isinstance(monthly_coverage, list) and any(x != "none" for x in monthly_coverage))
    if hsa_has_eligibility or hsa_ytd_total > 0:
        hsa_extra_note = ""
        if hsa_has_eligibility:
            hsa_limit, hsa_extra_note = _hsa_eligibility_limit(
                tax_law, ytd, hsa_coverage, age_55)
        else:
            hsa_limit = 0.0
        family_during_year = hsa_coverage == "family" or (
            isinstance(monthly_coverage, list) and "family" in monthly_coverage)
        if family_during_year and age_55_spouse and _status(filing_status) == "MFJ":
            spouse_catchup, spouse_note = _hsa_eligibility_limit(
                tax_law, ytd, "family", True, spouse=True)
            hsa_limit += spouse_catchup
            hsa_extra_note += " Includes a separate spouse catch-up: contribute to a SECOND HSA in the spouse's name. " + spouse_note
        hsa_ytd = hsa_ytd_total
        hsa_note = ""
        if not hsa_has_eligibility and hsa_ytd_total > 0:
            # Data-vs-flag contradiction: corrective action required.
            hsa_note = (
                "HSA contributions reported but `hsa_coverage` is 'none' "
                "— every contributed dollar is excess. Verify HDHP "
                "eligibility; if eligible, set `hsa_coverage` to your "
                "tier in projection_inputs.json and re-run. If not "
                "eligible, withdraw the excess before April 15 to avoid "
                "the 6% excise tax per year on the excess."
            )
        hsa_note = _join_note(hsa_note, hsa_state_note)
        if hsa_extra_note:
            hsa_note = _join_note(hsa_note, hsa_extra_note)
        if hsa_limit > hsa_ytd:
            hsa_note = _join_note(hsa_note, "HSA money that an employer's payroll takes out before tax also saves Medicare tax, and Social Security tax "
                                  "while your wages are under the year's Social Security wage base. A deposit that you make yourself saves neither. That saving is not in the figures here (IRC 125 and 3121(a)(5)(G)).")
        accounts.append(AccountStatus(
            name="HSA",
            ytd_contributed=hsa_ytd,
            annual_limit=hsa_limit,
            marginal_fed_rate=fed_rate,
            marginal_state_rate=hsa_state_rate,
            state_follows=hsa_conforms,
            kind=hsa_kind,
            note=hsa_note,
        ))

    # Mega Backdoor Roth (after-tax 401(k) space)
    # Same emission-gate-vs-data-contradiction rule as HSA: emit when
    # EITHER plan_allows_after_tax OR after_tax_ytd > 0. A user who
    # contributed after-tax to a plan that doesn't allow it has all-excess
    # contributions — silently skipping would hide the corrective signal.
    if plan_allows_after_tax or after_tax_ytd > 0:
        if plan_allows_after_tax:
            total_annual = _require_tax_law_amount(
                tax_law, "federal", "retirement_401k", "total_annual_limit"
            )
            # Per IRC §415(c) + §414(v): catch-up contributions are EXCLUDED
            # from the §415(c) annual-additions limit. So when computing
            # after-tax space, only the NON-catch-up portion of YTD 401(k)
            # consumes the §415(c) budget — the catch-up portion sits on top.
            #
            # The §414(v) exclusion applies ONLY to age-eligible catch-up
            # dollars. An under-50 taxpayer who somehow contributed above
            # the base elective limit has EXCESS elective deferral — not
            # catch-up — and that excess IS an annual addition until
            # corrected via distribution. SECURE 2.0: age 60-63 super
            # catch-up SUPERSEDES (does not stack with) the standard 50+
            # catch-up; mirrors the rule in compute_401k_employee_limit.
            # PR #20 round-12 finding 1: the prior `min(ytd_401k,
            # base_elective)` formulation treated EVERY dollar above
            # base as if it were catch-up — overstating Mega Backdoor
            # space precisely in the over-contribution scenario the
            # dashboard exists to surface.
            # `base_elective` and `catchup_amount` were already resolved in
            # the 401(k) section above (same tax_law, same age flags) — reuse
            # them rather than re-fetching. `catchup_amount` is the age-
            # eligible catch-up max per compute_401k_catchup_amount (0 when
            # not catch-up eligible). BUT when catch-up is UNAVAILABLE (a §603
            # high earner whose plan has no Roth source), no dollars above
            # base can be legal catch-up — they're excess deferrals that
            # consume §415(c) annual-additions space, so the eligible catch-up
            # max is 0 and the after-tax room is correctly reduced (Codex P20).
            eligible_catchup_max = 0.0 if catchup_unavailable else catchup_amount
            excess_above_base = max(0.0, ytd_401k - base_elective)
            legal_catchup_used = min(excess_above_base, eligible_catchup_max)
            # The §415(c)-consuming portion is everything EXCEPT the
            # legal catch-up — i.e. base elective + any illegal excess
            # deferral above the eligible catch-up max.
            non_catchup_ytd_401k = ytd_401k - legal_catchup_used
            # The Mega Backdoor cap is the §415(c) space available to
            # after-tax contributions, INDEPENDENT of the after-tax YTD.
            # §415(c) caps annual additions at the LESSER of the dollar
            # limit or 100% of compensation, so a low-comp / partial-year
            # participant has less room than the dollar limit alone implies.
            # Cap by taxable_compensation (the closest available §415(c)
            # comp proxy; §415 comp is per-participant, so NOT the §219(c)
            # spouse-combined figure) when provided; warn when absent so we
            # don't lead a low-comp saver into an excess annual addition
            # (Codex PR #20).
            annual_additions_limit = total_annual
            if taxable_compensation is not None:
                annual_additions_limit = min(total_annual, taxable_compensation)
            after_tax_cap = max(
                0.0, annual_additions_limit - non_catchup_ytd_401k - ytd_match
            )
            mega_note = (
                "After-tax 401(k) — no current-year deduction; tax-free "
                "growth via in-service conversion."
            )
            if taxable_compensation is None:
                mega_note += (
                    " NOTE: §415(c) caps annual additions at the LESSER of "
                    "the dollar limit or 100% of compensation. Without "
                    "retirement_ytd.taxable_compensation this room is the "
                    "dollar limit only and may be OVERSTATED for a low-comp "
                    "or partial-year participant — provide compensation for "
                    "an accurate §415(c) cap."
                )
            elif taxable_compensation < total_annual:
                mega_note += (
                    f" Capped at 100% of compensation "
                    f"(${taxable_compensation:,.0f}) per the §415(c) "
                    f"annual-additions limit (lesser of the dollar limit or "
                    f"compensation)."
                )
        else:
            # Contradiction: after_tax_ytd > 0 but plan_allows=False.
            # Every after-tax dollar is excess against an unauthorized
            # account type — corrective action required.
            after_tax_cap = 0.0
            mega_note = (
                "After-tax 401(k) contributions reported but "
                "`plan_allows_after_tax_401k` is False — every dollar is "
                "excess against an unauthorized account type. Verify with "
                "your plan administrator. If the plan DOES allow it, set "
                "`plan_allows_after_tax_401k` to True and re-run. If it "
                "doesn't, this is an excess §415(c) annual addition — "
                "coordinate a correction with the plan administrator "
                "(typically via EPCRS); the returned after-tax amount plus "
                "allocable earnings is included in income. NOTE: §415(c) "
                "excess annual additions are NOT subject to the §4973 6% "
                "excise tax that applies to excess IRA/HSA contributions, "
                "and there is no individual April-15 deadline — correction "
                "runs through the plan."
            )
        accounts.append(AccountStatus(
            name="Mega Backdoor",
            ytd_contributed=after_tax_ytd,
            annual_limit=round(after_tax_cap, 2),
            marginal_fed_rate=fed_rate,
            marginal_state_rate=state_rate,
            kind="after_tax",
            note=mega_note,
        ))

    return DashboardReport(
        year=tax_year or profile_year or 0,
        filing_status=filing_status,
        state=state_code or "",
        marginal_fed_rate=fed_rate,
        marginal_state_rate=state_rate,
        modified_agi=magi,
        accounts=[replace(a, note=_own_names(a.note, person)) for a in accounts],
        own_compensation=taxable_compensation,
        household_compensation=None if taxable_compensation is None else available_compensation,
        person=person, other_on_file=other_ytd is not None,
        couple_ira_left=couple_left if math.isfinite(couple_left) else None,
        couple_pay_is_short=couple_left < 2 * ira_statutory_limit,
        other_hsa=_paid_in(other_ytd, other, ("hsa_employee", "hsa_employer")) > 0,
    )


# ---------------------------------------------------------------------------
# Markdown renderer
# ---------------------------------------------------------------------------

def _money(n: float) -> str:
    return f"${n:,.0f}"


def _pct(f: float) -> str:
    return f"{f * 100:.0f}%"


def _saved(n: "float | None") -> str:
    return "not worked out" if n is None else _money(n)


def _pricing_caveats(report: DashboardReport) -> "list[str]":
    if report.priced_together is None:
        return ["- Marginal rates assume the next dollar contributed stays inside the",
                "  current bracket. Large contributions may straddle brackets.",
                "  `--start` works out each saving instead."]
    return ["- The totals price every account together. They can be less than the rows",
            "  added up, because the money reaches into lower brackets.",
            "- A 401(k) deferral comes out of pay that is still to come this year. Money that",
            "  the start file already counts, such as a deferral that goes on until",
            "  December, saves nothing more than the start file shows.",
            *(note if note.startswith("- ") else f"- {note}" for note in report.pricing_notes)]


def _person_lines(report: DashboardReport) -> "list[str]":
    """Whose accounts these are. On a joint return the other spouse has limits of their own."""
    if _status(report.filing_status) != "MFJ":
        return []
    apart = (" Each page prices its own accounts alone, so both together can save less than the two pages added up."
             " Both IRAs together cannot take more than the pay of the couple"
             + (f": {_money(report.couple_ira_left or 0)} more for the two pages together." if report.couple_pay_is_short else "."))
    if report.person == "spouse":
        return ['- **This page covers the accounts of your spouse.** Here "you" is your spouse, and "your spouse" is you.' + apart]
    how = ("run this again with `--person spouse`." + apart if report.other_on_file else
           "fill `spouse_retirement_ytd` in `projection_inputs.json` and run this again with `--person spouse`.")
    return [f"- **This page covers one person: the primary on the profile.** Your spouse has own limits for an IRA and a 401(k). For them, {how}"]


def _closed_lines(report: DashboardReport) -> "list[str]":
    """Which money is too late for the year, and which still counts."""
    last_day = _last_days(report.year)
    closed: "dict[datetime.date, list[str]]" = {}
    for a in report.accounts:
        if a.closed:
            closed.setdefault(last_day[_kind(a)], []).append(a.name)
    lines = [f"- **Closed for {report.year}:** {', '.join(names)}. The last day was {day.isoformat()}, so the page shows no room and no saving there."
             for day, names in closed.items()]
    still = [a.name for a in report.accounts if not a.closed]
    if lines and still:
        lines.append(f"- Still open for {report.year}, until {max(last_day.values()).isoformat()}: {', '.join(still)}.")
    return lines


def render_markdown(report: DashboardReport) -> str:
    lines = [
        f"# Retirement Contribution Dashboard — TY{report.year}",
        "",
        *report.banner,
        f"- Filing status: {report.filing_status}",
        f"- State: {report.state or '(unspecified)'}",
        f"- Modified AGI: {_money(report.modified_agi)}",
        ("- Savings: worked out from the start file, each account alone" if report.priced_together is not None else
         f"- Marginal rates: federal {_pct(report.marginal_fed_rate)} / "
         f"state {_pct(report.marginal_state_rate)}"),
        *_person_lines(report),
        *_closed_lines(report),
        "",
        "## Per-account status",
        "",
        "| Account | YTD | Limit | Remaining | Used | Fed $ saved | State $ saved | Note |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for a in report.accounts:
        lines.append(
            f"| {a.name} | {_money(a.ytd_contributed)} | {_money(a.annual_limit)} "
            f"| {_money(a.remaining)} | {_pct(a.pct_used)} "
            f"| {_money(a.marginal_fed_saved)} | {_saved(a.marginal_state_saved)} "
            f"| {a.note} |"
        )
    lines += [
        "",
        "## Total potential savings",
        "",
        f"- Total remaining capacity: **{_money(report.total_remaining)}**",
        f"- Total potential federal savings (if maxed): "
        f"**{_money(report.total_potential_fed_saved)}**",
        f"- Total potential state savings (if maxed): "
        f"**{_saved(report.total_potential_state_saved)}**",
    ]
    # Surface pool over-contributions as a top-level warning since they
    # require corrective action (6% excise tax per year until withdrawn).
    seen_pool_excess = set()
    for a in report.accounts:
        if (a.shared_pool_id is not None and a.pool_over_contributed > 0
                and a.shared_pool_id not in seen_pool_excess):
            seen_pool_excess.add(a.shared_pool_id)
            lines += [
                "",
                f"## ⚠ {a.shared_pool_id.upper()} pool over-contributed",
                "",
                f"- Excess: **{_money(a.pool_over_contributed)}**",
                "- Corrective distribution required before April 15 (or "
                "October 15 with extension) to avoid the 6% excise tax",
                "  per year on the excess.",
            ]
    # Surface per-account over-contributions too — over_contributed is
    # otherwise invisible in the table (an over-funded account renders as
    # Remaining $0 / Used 100%, indistinguishable from being exactly maxed),
    # hiding the corrective signal the skill promises (Codex PR #20).
    for a in report.accounts:
        if a.shared_pool_id is None:
            # Non-pooled (401(k) / HSA / Mega Backdoor): the bucket cap is
            # the only cap, so any over_contributed is a real excess.
            excess = a.over_contributed
        else:
            # Pooled (IRA): the pool banner above already covers the pool
            # excess. Surface a bucket-specific excess only when it EXCEEDS
            # the pool excess. For Traditional the bucket cap IS the pool cap
            # so over_contributed <= pool_over_contributed and this never
            # fires (no double-report). For Roth the MAGI-reduced cap can sit
            # BELOW the pool cap, so a direct Roth above it is a distinct
            # excess contribution even when the combined pool is under the
            # annual limit (e.g. high MAGI → $0 Roth limit, $1k Roth YTD,
            # $0 Traditional → pool $1k < $7k cap but Roth is $1k over).
            excess = (
                a.over_contributed
                if a.over_contributed > a.pool_over_contributed else 0.0
            )
        if excess > 0:
            lines += [
                "",
                f"## ⚠ {a.name} over its limit",
                "",
                f"- Excess: **{_money(excess)}**",
            ]
            if a.shared_pool_id is not None:
                lines.append(
                    "- This exceeds the account's own limit (e.g. the "
                    "MAGI-reduced direct Roth limit) even though the combined "
                    "IRA pool may be within the annual cap. Recharacterize or "
                    "withdraw the excess before the filing deadline to avoid "
                    "the 6% excise tax per year."
                )
            elif a.kind == "after_tax":
                # After-tax 401(k) = §415(c) annual addition, NOT an IRA/HSA
                # §4973 excess — different correction path and no 6% excise.
                lines.append(
                    "- This exceeds the account's annual limit as an excess "
                    "§415(c) annual addition — corrected through the plan "
                    "(typically EPCRS); the returned after-tax amount plus "
                    "earnings is included in income. NOT subject to the §4973 "
                    "6% excise tax (that applies to excess IRA/HSA "
                    "contributions). Confirm with your plan administrator."
                )
            else:
                lines.append(
                    "- This exceeds the account's annual limit. An excess "
                    "401(k) elective deferral must be corrected by April 15 to "
                    "avoid double taxation; an excess HSA contribution incurs "
                    "a 6% excise tax per year until withdrawn. Confirm the "
                    "correction path with your plan administrator."
                )
    lines += [
        "",
        "## Caveats",
        "",
        *_pricing_caveats(report),
        "- IRA Traditional deductibility depends on whether you or your spouse",
        "  are covered by an employer retirement plan (set",
        "  `flags.has_employer_retirement_plan` for the primary and",
        "  `flags.has_employer_retirement_plan_spouse` for the spouse in `taxpayer_profile.json`).",
        "- State savings require current-year, source-pinned per-account conformity.",
        "  Unverified or non-conforming treatment shows $0; federal benefit still applies.",
        "- Roth contributions yield $0 current-year deduction (the benefit",
        "  is tax-free growth + withdrawal, not modeled here). Mega Backdoor",
        "  after-tax contributions are similar.",
        "- This dashboard is a planning aid, not a filed return. Cross-check",
        "  account-specific limits against the plan administrator and",
        "  IRS Publications 590-A/B (IRAs) and 969 (HSAs).",
        "",
    ]
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise RetirementError(f"{redact(path)} is not valid JSON: {redact(e)}") from e
    except UnicodeDecodeError as e:
        raise RetirementError(f"{redact(path)} is not valid UTF-8 text: {redact(e)}") from e
    except OSError as e:
        raise RetirementError(f"could not read {redact(path)}: {redact(e)}") from e


def _main(argv: "list[str]") -> int:
    parser = argparse.ArgumentParser(prog="agents.lib.retirement_dashboard")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--inputs", required=True,
                        help="path to projection_inputs.json")
    parser.add_argument("--tax-law", required=True,
                        help="path to tax_law_<year>.json")
    add_workspace_argument(parser)
    parser.add_argument("--year", required=True)
    parser.add_argument("--start", help="this year's result.json or saved projection: work out each saving from it, "
                        "in place of the two rates")
    parser.add_argument("--marginal-fed", type=float,
                        help="federal marginal rate as decimal (e.g. 0.24)")
    parser.add_argument("--marginal-state", type=float,
                        help="state marginal rate as decimal (e.g. 0.093 for CA)")
    parser.add_argument("--magi", required=True, type=float,
                        help="modified AGI for phase-out computations")
    parser.add_argument("--person", choices=("primary", "spouse"), default="primary",
                        help="whose accounts, on a joint return: each spouse has limits of their own")
    parser.add_argument("--json", action="store_true",
                        help="emit JSON instead of markdown")
    args = parser.parse_args(argv)

    try:
        rates = (args.marginal_fed, args.marginal_state)
        if (rates != (None, None)) if args.start else (None in rates):
            raise RetirementError("Give --start with this year's return or saved projection, or both --marginal-fed and --marginal-state.")
        year = _validate_year_arg(args.year)
        # `resolve_workspace` refuses a path that is not a usable directory,
        # so the local existence check that stood here is gone with it — one
        # answer to "is this a workspace", in the module that also decides
        # WHICH directory it is.
        workspace = resolve_workspace(args.workspace).resolve()
        try:
            # Relative to the WORKSPACE, not the process CWD: the skills run
            # from the checkout now and `--profile taxpayer_profile.json`
            # means the profile in the taxpayer's directory.
            profile_path = resolve_under_workspace(args.profile, workspace)
            inputs_path = resolve_under_workspace(args.inputs, workspace)
            law_path = resolve_under_workspace(args.tax_law, workspace)
            start_path = resolve_under_workspace(args.start, workspace) if args.start else None
        except RolloverError as e:
            raise RetirementError(str(e)) from e

        profile = whole_interview(_read_json(profile_path))
        inputs = _read_json(inputs_path)
        law = _read_json(law_path)
        def build(person: str) -> DashboardReport:
            try:
                return build_dashboard(profile, inputs, law, marginal_fed_rate=args.marginal_fed or 0.0, person=person,
                                       marginal_state_rate=args.marginal_state or 0.0, modified_agi=args.magi, tax_year=year)
            except RetirementError as e:
                raise RetirementError(_own_names(str(e), person)) from None

        report = build(args.person)
        if report.other_on_file:
            other = build("spouse" if args.person == "primary" else "primary")
            report = replace(report, other_ira_deducted=sum(a.deducted for a in other.accounts))
        today = datetime.date.today()
        if start_path is not None:
            report = price_dashboard(report, _read_json(start_path), profile, law, today)
        report = close_accounts(report, today)
    except (WorkspaceError, RetirementError, RolloverError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    if args.json:
        payload = {
            "year": report.year,
            "person": report.person,
            "couple_ira_left": report.couple_ira_left,
            "filing_status": report.filing_status,
            "state": report.state,
            "priced_from_start": args.start is not None,
            "marginal_fed_rate": args.marginal_fed,
            "marginal_state_rate": args.marginal_state,
            "projected": report.projected,
            "pricing_notes": report.pricing_notes,
            "modified_agi": report.modified_agi,
            "accounts": [
                {
                    "name": a.name,
                    "ytd_contributed": a.ytd_contributed,
                    "annual_limit": a.annual_limit,
                    "remaining": a.remaining,
                    "closed": a.closed,
                    "pct_used": a.pct_used,
                    "marginal_fed_saved": a.marginal_fed_saved,
                    "marginal_state_saved": a.marginal_state_saved,
                    "over_contributed": a.over_contributed,
                    "pool_over_contributed": a.pool_over_contributed,
                    "kind": a.kind,
                    "note": a.note,
                }
                for a in report.accounts
            ],
            "total_remaining": report.total_remaining,
            "total_potential_fed_saved": report.total_potential_fed_saved,
            "total_potential_state_saved": report.total_potential_state_saved,
        }
        print(json.dumps(payload, indent=2))
    else:
        print(render_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
