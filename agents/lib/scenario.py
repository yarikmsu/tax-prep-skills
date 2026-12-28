#!/usr/bin/env python3
"""Scenario modeling for /tax-scenario.

Forks the computed baseline in result.json, applies one or more signed income
deltas, recomputes the FEDERAL tax effect, and reports the marginal cost and the
movement in AGI / taxable income / effective rate. Scenarios are stackable via
--base scenarios/<other>.json.

Never mutates result.json or taxpayer_profile.json. Writes ONLY under
workspace/scenarios/. Pure compute + markdown renderer + guarded writer + CLI.
Reuses tax_computations.compute_scenario (the keystone), projection helpers,
and rollover.py path/year validation.
"""

import datetime
import hashlib
import json
import math
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent.parent))
from agents.lib.irs_dates import next_business_day  # noqa: E402
from agents.lib.projection import (  # noqa: E402
    SOLO_401K_PARTS,
    ProjectionError,
    _binary_status_key,
    joint_return_key,
    additional_medicare_threshold,
    capital_gains_limits,
    _capital_loss_limit,
    _full_status_key,
    _money,
    _num,
    _read_json,
    _validate_tax_law_year,
    active_qbi_minimum,
    num_other_dependents,
)
from agents.lib.rollover import (  # noqa: E402
    RolloverError,
    _validate_subpath,
    _validate_year_arg,
    projection_refusal,
)
from agents.lib.secure_fs import atomic_write, redact, secure_path  # noqa: E402
from agents.lib.tax_computations import (  # noqa: E402
    child_age_problem,
    SCENARIO_INPUT_KEYS,
    _medical_deductible,
    _coerce_numeric,
    _qbi_phase_in_range,
    _scenario_se,
    compute_charitable_non_itemizer,
    compute_scenario,
    compute_taxable_ss,
    net_capital_gains,
    rerun_schedule_a,
)
from agents.lib.tax_computations._shared import SCHEDULE_3A_NOTE, _normalize_filing_status, filing_status_conflict, qbi_status_key  # noqa: E402
from agents.lib.tax_computations.federal import government_benefits, misc_income, salt  # noqa: E402
from agents.lib.tax_computations.federal.business_deductions import EMPLOYER_SHARE, owner_plan_room  # noqa: E402
from agents.lib.tax_computations.federal.gambling_income import WORKSHEET_NOTE  # noqa: E402
from agents.lib.tax_computations.federal.schedule_c import (  # noqa: E402
    has_business_activity,
    tied_line_31,
)
from agents.lib.tax_computations.state.planning import _shares_residency, no_state_income_tax, price_state_points  # noqa: E402
from agents.lib.tie_out import (  # noqa: E402
    ca_values_agree,
    government_workpaper_is_scaffold,
    schedule1_other_is_scaffold,
)
from agents.lib.tax_law_fetcher import SAVERS_CREDIT_LAST_YEAR, check_savers_credit  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_argument,
    resolve_under_workspace as _resolve_under,
    resolve_workspace,
    whole_interview,
)


class ScenarioError(Exception):
    """Raised when /tax-scenario cannot safely proceed."""


# Delta keys the user may type. roth_conversion is an alias: a Roth conversion is
# taxable ordinary income, modeled as an IRA distribution.
DELTA_ALIASES = {"roth_conversion": "ira_distribution"}
DELTA_KEYS = set(SCENARIO_INPUT_KEYS) | set(DELTA_ALIASES) | {"short_term_gain", "sep_ira", "solo_deferral", "solo_catch_up", "solo_employer", "cash_gift", "property_tax", "mortgage_interest", "state_income_tax"}
PAID_EARLY = ("property_tax", "mortgage_interest", "state_income_tax")
SCHEDULE_A_MOVES = (*PAID_EARLY, "cash_gift")
NO_AMT_DEDUCTION = ("property_tax", "state_income_tax")  # the alternative minimum tax does not take them
DEFERRAL_KEYS = {"solo_deferral", "solo_catch_up"}  # the owner's own money; the second is the extra from age 50
SOLO_KEYS = DEFERRAL_KEYS | {"solo_employer"}
PLAN_KEYS = {"sep_ira"} | SOLO_KEYS  # the retirement plans of a business, Schedule 1 line 16

# Earlier anchors may carry Schedule C in both self_employment_net and other_income.
# Version 1 left out the return's other adjustments and NIIT. Version 2 priced
# NIIT with no net capital loss, and for a claimed foreign income exclusion.
# Version 4 gave a surviving spouse the child credit limit of a joint return.
SCENARIO_INCOME_VERSION = 5

GIFT_NOTE = ("- **A cash gift costs more than it saves.** It counts only when it is paid by December 31, in money, straight to a public "
             "charity. A gift to a donor-advised fund or a supporting organization is not priced here: beside the standard deduction it does not count. A gift "
             "of $250 or more needs the charity's letter. A gift that is already in the projection (`charitable_cash_gifts`, `schedule_a_inputs`, "
             "`state_itemized_deductions`) must not be entered again. Beside the federal standard deduction only a yearly limit counts. A state where the "
             "filer itemizes can save more; that is priced only from a California projection that holds the state's itemized total.")
PROPERTY_TAX_NOTE = ("- **A property tax paid early moves a deduction, it does not add one.** It leaves next year's deduction, so it pays only if this "
                     "year's saving is larger. It counts only for a tax that the county has already billed, paid by December 31. The alternative "
                     "minimum tax takes no deduction for it. Where the projection has no worksheet for that tax (`amt_projection`), the federal saving can be smaller.")
PROPERTY_TAX_QUESTION = ("confirm the property tax: the county has already billed it (the second half of this year's bill counts, next year's bill does "
                         "not); it is a tax on the value of the home, with no fixed charges or special assessments; the home is the user's own, not a "
                         "rental or an office; the user pays the county directly, not through the lender; and this payment is not yet in the "
                         "projection, in `real_estate_taxes` or in the state's total (`state_itemized_deductions`)")
MORTGAGE_NOTE = ("- **The January mortgage payment, made in December, moves a deduction.** Next year then holds one payment less, unless the user does "
                 "the same next December. Pay early enough that the lender books it by December 31, and check box 1 of Form 1098.")
MORTGAGE_QUESTION = ("confirm the mortgage interest: the January payment pays for the days until December 31, and only that interest is entered, with no "
                     "principal and no escrow; the lender will book it this year, on this year's Form 1098; the loan paid for the user's own "
                     "home, not a rental or an office; and this payment is not yet in the projection, in `mortgage_interest` or in the state's total "
                     "(`state_itemized_deductions`)")
STATE_TAX_NOTE = ("- **State income tax paid by December 31 moves a deduction, it does not add one.** It leaves next year's deduction, so it pays only "
                  "if this year's saving is larger. Only tax that the user will still owe for this year counts: a payment that comes back as a "
                  "refund had no reasonable basis, and it is not deductible (Publication 17). A refund of deducted tax can be income next year. "
                  "The alternative minimum tax takes no deduction for it. Where the projection has no worksheet for that tax (`amt_projection`), "
                  "the federal saving can be smaller.")
STATE_TAX_QUESTION = ("confirm the state income tax: the user will still owe at least this much for this year after everything withheld and paid, so none "
                      "of it comes back as a refund; the user pays the state directly, for this tax year; and this payment is not yet in the projection, "
                      "in `state_local_income_taxes` or in `estimated_payments_made`")
CONFIRMED = {"property_tax": PROPERTY_TAX_QUESTION, "mortgage_interest": MORTGAGE_QUESTION, "state_income_tax": STATE_TAX_QUESTION}
EARLY_NOTES = {"property_tax": PROPERTY_TAX_NOTE, "mortgage_interest": MORTGAGE_NOTE, "state_income_tax": STATE_TAX_NOTE}
SCHEDULE_A_NEEDED = ("A property tax, state income tax or mortgage payment, or a gift of a filer who itemizes, changes Schedule A. Price it from a saved projection (/tax-project "
                     "step 8) that holds `schedule_a_inputs`, not only a total, and no investment interest.")

YEAR_END_SCHEMA = "tax-year-end/v1"
MOVE_KEYS = {"name", "changes", "by", "cash", "later", "missing", "state_follows", "sep_confirmed", "solo_confirmed",
             "deferrals_elsewhere", "deferral_choice", "owner_age", "gift_is_new", *(f"{key}_confirmed" for key in CONFIRMED)}
SOLO_ANSWERS = ("solo_confirmed", "deferrals_elsewhere", "deferral_choice", "owner_age")
ANSWERS = (*SOLO_ANSWERS, "sep_confirmed", "gift_is_new", *(f"{key}_confirmed" for key in CONFIRMED))  # what the person said about a move: the saved page keeps it
DEFERRAL_CHOICES = ("made", "by_december_31", "plan_opens_next_year")  # only a plan opened after the year may choose after it
# What shares the owner's yearly limit of elective deferrals (IRC 402(g)(3)).
JOB_PLANS = "401(k), 403(b), SIMPLE IRA or Thrift Savings Plan"
SEP_PAID = "what is already paid into it for this year is in the projection (`sep_ira_deduction`)"
SEP_NOT_PAID = "nothing is paid yet into it for this year"  # a finished return never reads the projection
SEP_QUESTION = ("confirm the SEP-IRA: {paid}; nothing is "
                "paid into a solo 401(k) or another plan of the business, which would share its limit; one person owns the whole profit; the business has no employees")
SOLO_PAID = ("what is already paid into this plan for this year is in the projection (`solo_401k_paid`), with no Roth money, which "
             "uses up the same limits; nothing is paid into another plan of the business")
SOLO_NOT_PAID = "nothing is paid yet for this year into this plan or another plan of the business"
SOLO_QUESTION = ("confirm the solo 401(k): one person owns the whole business, with no employees; {solo}; {paid}, and that SEP-IRA is not on Form 5305-SEP, which allows no other plan")


@dataclass(frozen=True)
class Outcome:
    gross_income: float
    adjustments: float
    agi: float
    taxable_income: float
    tax_before_credits: float
    ctc: float
    se_tax: float
    additional_medicare: float
    total_federal_tax: float
    used_qdcg: bool
    taxable_ss: float = 0.0
    niit: float = 0.0
    qbi_limit: str = ""      # "recorded" or "assumed": whose wages limit the business deduction
    ctc_refund: float = 0.0  # Schedule 8812: the child credit that comes back, already off the total


@dataclass(frozen=True)
class ScenarioDiff:
    delta_income: float
    delta_agi: float
    delta_taxable_income: float
    delta_total_tax: float
    marginal_rate: "float | None"  # None when delta_income == 0
    baseline_anchored_total_tax: float  # anchored tax of the IMMEDIATE base (== line_24 when unstacked)
    anchored_scenario_total_tax: float
    baseline_effective_rate: "float | None"
    scenario_effective_rate: "float | None"


@dataclass(frozen=True)
class ScenarioReport:
    schema: str
    name: str
    tax_year: int
    created: str
    base: str
    filing_status: "str | None"
    applied_deltas: "list[dict]"
    anchor: dict  # {"line_24": float, "baseline_recompute_total": float}
    inputs: dict  # resolved post-delta normalized inputs (for stacking)
    base_outcome: Outcome
    scenario_outcome: Outcome
    diff: ScenarioDiff
    salt_cap_may_move: bool = True  # gates salt_phasedown_caveat
    medical_floor_may_move: bool = True  # gates medical_floor_caveat
    # AA23: Schedule A re-priced at each AGI from the return's recorded inputs.
    schedule_a_repriced: bool = False
    # What the re-pricing held rather than priced: the re-run's own notes.
    schedule_a_held: "list[str]" = field(default_factory=list)
    state_effect: dict = field(default_factory=dict)
    niit_modeled: bool = True
    niit_gap: str = ""  # why NIIT is not modeled
    # What the change costs on top, if `other_income` is investment income.
    niit_if_investment_income: float = 0.0
    # And, beside a business, if the wage change moves the owner's box 3 too.
    se_tax_if_pay_moves: float = 0.0
    projected: "dict | None" = None  # a saved projection, not a return, is the start
    savers_note: str = ""  # the credit for savers at the income before and after the change
    savers_most: "tuple[float, float]" = (0.0, 0.0)  # the most that it can be there


def parse_deltas(tokens: "list[str]") -> dict:
    """Parse ['KEY=AMOUNT', ...] into a normalized signed-additive delta dict.

    Resolves aliases, validates keys, coerces amounts, and sums repeated keys.
    """
    if not tokens:
        raise ScenarioError(
            "No deltas given. Provide at least one KEY=AMOUNT "
            f"(valid keys: {', '.join(sorted(DELTA_KEYS))})."
        )
    out: dict = {}
    for tok in tokens:
        if "=" not in tok:
            raise ScenarioError(f"Delta {redact(repr(tok))} is not KEY=AMOUNT.")
        key, _, raw = tok.partition("=")
        key = key.strip().lstrip("+")  # allow a leading +KEY for readability
        raw = raw.strip()
        if key not in DELTA_KEYS:
            raise ScenarioError(
                f"Unknown delta key {redact(repr(key))}. "
                f"Valid keys: {', '.join(sorted(DELTA_KEYS))}."
            )
        amount = _coerce_numeric(raw, default=None)
        if amount is None:
            raise ScenarioError(
                f"Delta amount for {redact(repr(key))} is not numeric: "
                f"{redact(repr(raw))}")
        resolved = DELTA_ALIASES.get(key, key)
        out[resolved] = round(out.get(resolved, 0.0) + amount, 2)
    return out


def _get(d: dict, dotted: str, default=0):
    cur = d
    for seg in dotted.split("."):
        if not isinstance(cur, dict) or seg not in cur:
            return default
        cur = cur[seg]
    return cur


def projected_start(result: dict) -> "dict | None":
    """The projection that stands in for the return: its date, its own warnings and an
    id of its figures. None for a finished return."""
    meta = result.get("meta") or {}
    if meta.get("projected_as_of") is None:
        return None
    figures = json.dumps(result, sort_keys=True, default=str).encode()
    return {"as_of": meta["projected_as_of"], "notes": list(meta.get("projection_notes") or []),
            "id": hashlib.sha256(figures).hexdigest()}


def projection_banner(projected: "dict | None") -> "list[str]":
    """What a plan that starts from a projection says first, or nothing for a finished return."""
    if projected is None:
        return []
    notes = [line for note in projected["notes"] for line in ("> ", f"> - {note}")]
    return [f"> **BASED ON A PROJECTION as of {projected['as_of']}, not on a finished return.** Every starting figure is "
            "`/tax-project`'s full-year estimate; where this report says `result.json` or the return, read that "
            "estimate. It holds only the income and deductions entered there. If they change before December 31, run "
            "`/tax-project` again, then this report.", *notes, ""]


def read_tax_year(result: dict, year: int, *, projection_allowed: bool = False) -> None:
    """Validate result.json is for `year` and has a computed line 24.

    A saved projection is refused unless the caller prints `projection_banner`."""
    if not projection_allowed and (refusal := projection_refusal(result)):
        raise ScenarioError(refusal)
    result_year = (result.get("meta", {}) or {}).get("tax_year")
    if result_year != year:
        raise ScenarioError(
            f"result.json is for TY{result_year}, not TY{year}. "
            f"Pass --year {result_year} or recompute for {year}."
        )
    line24 = _get(result.get("form_1040", {}) or {}, "line_24_total_tax", default=None)
    if line24 is None:
        raise ScenarioError(
            "result.json has no form_1040.line_24_total_tax — run /tax-compute first."
        )


# Netting logic lives in tax_computations.net_capital_gains so projection
# (which scenario.py imports FROM — importing scenario there would be circular)
# can reuse the identical character-preservation rules. This private alias is the
# stable name loss_harvest.py and the tests import.
_net_capital_gains = net_capital_gains


def _deducted_se_tips(result: dict, se_net: float) -> float:
    section = result.get("schedule_1a") or {}
    if not isinstance(section, dict):
        raise ScenarioError("schedule_1a must be an object")
    tips = section.get("tips") or {}
    if not isinstance(tips, dict):
        raise ScenarioError("schedule_1a.tips must be an object")
    allowed = _num(tips.get("allowed"), "tips.allowed")
    if allowed < 0:
        raise ScenarioError("tips.allowed must be non-negative")
    raw = section.get("se_tips_deducted")
    if raw is None:
        if se_net > 0 and allowed > 0:
            raise ScenarioError("Record schedule_1a.se_tips_deducted with /tax-compute: "
                                "a tipped return with business income needs its deducted SE-tip split")
        return 0.0
    deducted = _num(raw, "se_tips_deducted")
    if deducted < 0 or deducted > allowed:
        raise ScenarioError("se_tips_deducted must be non-negative and no greater than tips.allowed")
    return round(deducted, 2)


def _workpaper_year(sheet: dict, result: dict, error: str, reviewed: frozenset[int]) -> int:
    year = sheet.get("computed_tax_year")
    return_year = _get(result, "meta.tax_year", default=None)
    if type(year) is not int or type(return_year) is not int or year != return_year:
        raise ScenarioError(error)
    if year not in reviewed:
        # The builder refuses the year too, so /tax-compute is no remedy.
        raise ScenarioError(f"Schedule 1 has not been reviewed for tax year {year}, "
                            "so this return cannot be modeled.")
    return year


def _verify_benefit_routes(sheet: dict, result: dict, error: str) -> None:
    """Reconcile the builder's two reporting routes independently of line 8."""
    def amount(key: str) -> float:
        value = _known_non_negative(sheet.get(key))
        if value is None:
            raise ScenarioError(error)
        return round(value, 2)

    year = _workpaper_year(sheet, result, error, government_benefits.REVIEWED_YEARS)
    schedule_a = result.get("schedule_a") or {}
    reduction = amount("unemployment_contribution_reduction")
    if reduction and (not isinstance(schedule_a, dict) or schedule_a.get("use_itemized") is True):
        raise ScenarioError(error)
    taxable_ui = round(amount("unemployment_gross") - amount("unemployment_repaid") - reduction, 2)
    family = amount("family_leave_gross")
    # Legacy family leave may share line 7 with UI. The balance must
    # appear as other income, and all taxable UI must stay on line 7.
    family_on_7 = round(amount("schedule1_line_7") - taxable_ui, 2)
    if (taxable_ui != amount("unemployment_taxable")
            or family != amount("family_leave_taxable")
            or family_on_7 < 0
            or (year != 2025 and family_on_7 != 0)
            or round(family_on_7 + amount("family_leave_other_income"), 2) != family):
        raise ScenarioError(error)


# compute_schedule1_other and compute_qtp_coordination write these unsigned;
# the remainder, the business and rentals may be losses.
_NONNEGATIVE_SCHEDULE_1_COMPONENTS = frozenset(
    ("miscellaneous_other_income", "gambling_income", "qtp_taxable_earnings_on_return"))


def _verify_schedule_c_in_line_8(result: dict, se_net: float, line_8: float | None) -> None:
    # AGI can reconcile even if the same income was omitted from both lines 8
    # and 11. The builder's Schedule 1 workpaper records the business component.
    error = ("Cannot verify that Form 1040 line 8 includes Schedule C line 31. "
             "Run /tax-compute before modeling this return.")
    other = result.get("schedule_1_other_income")
    if (not isinstance(other, dict)
            or other.get("schedule_c_excluded_from_remaining") is not True
            # The builder refuses an unconfirmed remainder, which may still
            # be an older line 8 that already holds the business.
            or other.get("remaining_income_confirmed") is not True
            or not ca_values_agree(other.get("schedule_1_line_3_business_income"), se_net)):
        raise ScenarioError(error)

    _workpaper_year(other, result, error, misc_income.REVIEWED_YEARS)

    def verified_total(sheet: dict, *components: str) -> float:
        subtotal = 0.0
        for key in components:
            read = _known_non_negative if key in _NONNEGATIVE_SCHEDULE_1_COMPONENTS else _known_amount
            amount = read(sheet.get(key))
            if amount is None:
                raise ScenarioError(error)
            subtotal += round(amount, 2)
        if not ca_values_agree(sheet.get("total"), subtotal):
            raise ScenarioError(error)
        return round(subtotal, 2)

    # The builder refuses each separate component unless the remainder was
    # confirmed without it; an older remainder may still hold it. A reviewed
    # gambling worksheet counts even at zero totals: the remainder may still
    # hold the winnings it took out. The builder marks it with WORKSHEET_NOTE.
    gambling_active = (any(other.get(key) for key in
                           ("gambling_winnings", "gambling_income", "gambling_business_gross"))
                       or other.get("source_note") == WORKSHEET_NOTE)
    if ((gambling_active and other.get("w2g_excluded_from_remaining") is not True)
            or ("qtp_taxable_earnings_on_return" in other
                and other.get("qtp_earnings_excluded_from_remaining") is not True)
            or ("rental_income" in other and other.get("rentals_excluded_from_remaining") is not True)):
        raise ScenarioError(error)

    # Mirror derive_schedule1_other_workpaper. Signed offsets can legitimately
    # make the subtotal smaller than the business profit, even zero.
    optional = ("qtp_taxable_earnings_on_return", "rental_income")
    total = verified_total(
        other, "remaining_income", "miscellaneous_other_income", "gambling_income",
        "schedule_1_line_3_business_income", *(key for key in optional if key in other))
    benefits = result.get("schedule_1_government_benefits")
    if benefits is not None and not isinstance(benefits, dict):
        # Skipped as absent, its taxable benefits would drop out of line 8.
        raise ScenarioError(error)
    # Active exactly where the builder treats it as active: a scaffold it
    # leaves untouched prices line 8 without it, whatever else it holds.
    if isinstance(benefits, dict) and not government_workpaper_is_scaffold(benefits):
        # When that workpaper is active, it adds benefits to the first total.
        if not ca_values_agree(benefits.get("other_income"), total):
            raise ScenarioError(error)
        _verify_benefit_routes(benefits, result, error)
        total = verified_total(benefits, "other_income", "schedule1_line_7", "family_leave_other_income")
    if not ca_values_agree(line_8, total):
        raise ScenarioError(error)


def _business_line_31(section: dict) -> float:
    """Line 31 only as the builder reads it: tied to lines 1-30. A stale line
    31 that Schedule 1 repeats would otherwise reconcile and drop the profit
    and its SE tax from every scenario."""
    if section.get("line_31_net") is None:
        # Read as zero, the business and its SE tax would drop out silently.
        raise ScenarioError("Schedule C shows business activity but no line 31 net profit "
                            "or loss. Run /tax-compute before modeling this return.")
    try:
        return tied_line_31(section)
    except ValueError:
        # Planning names the remedy; /tax-compute names the field.
        raise ScenarioError("Schedule C lines 1-31 do not tie as /tax-compute writes them. "
                            "Run /tax-compute before modeling this return.") from None


def extract_baseline_inputs(result: dict) -> dict:
    """Map a computed result.json into the normalized income input set."""
    f = result.get("form_1040", {}) or {}
    wages = _num(f.get("line_1z_total_wages") or f.get("line_1a_wages"), "wages")
    # Capital gains, in order of fidelity:
    #  1. Schedule D with short/long detail → net the two, preserving rate character
    #     (LT gain → preferential QDCG; ST gain → ordinary; net loss → capped in keystone).
    #  2. Schedule D with only the combined line 16 (e.g. rollover-shaped results) →
    #     treat combined as net LTCG (can't split character without the detail).
    #  3. No Schedule D → fall back to 1040 line 7 (combined), same simplification.
    ordinary_short = 0.0
    sd = result.get("schedule_d")
    if isinstance(sd, dict) and ("part_i_short_term" in sd or "part_ii_long_term" in sd):
        net_lt = _num(
            _get(sd, "part_ii_long_term.line_15_net_long_term", default=0), "capital_gains"
        )
        net_st = _num(
            _get(sd, "part_i_short_term.line_7_net_short_term", default=0), "short_term_gain"
        )
        net_ltcg, ordinary_short = _net_capital_gains(net_st, net_lt)
    elif isinstance(sd, dict) and sd.get("line_16_combined") is not None:
        net_ltcg = _num(sd.get("line_16_combined"), "capital_gains")
    else:
        net_ltcg = _num(f.get("line_7_capital_gain"), "capital_gains")
    se_net = 0.0
    sc = result.get("schedule_c")
    if sc is not None and not isinstance(sc, dict):
        # schedule_c_net refuses it too. Skipped as absent, a sheet wrapped in
        # a list planned with no business income and no SE tax.
        raise ScenarioError("Schedule C is not one object with its lines. "
                            "Run /tax-compute before modeling this return.")
    raw_line_8 = f.get("line_8_schedule1_other")
    other = result.get("schedule_1_other_income")
    # The builder writes Schedule 1 line 3 only from a Schedule C it tied, so
    # a line 3 it recorded, zero included, ties here too, whatever lines of
    # Schedule C has_business_activity reads.
    records_business = (isinstance(other, dict) and not schedule1_other_is_scaffold(other)
                        and other.get("schedule_1_line_3_business_income") is not None)
    if records_business and not isinstance(sc, dict):
        # schedule_c_net ties a Schedule C object before line 3 is written.
        # Without one, a stale line 3 of 0 matches the default profit below.
        raise ScenarioError("Schedule 1 records business income but no Schedule C. "
                            "Run /tax-compute before modeling this return.")
    if isinstance(sc, dict):
        se_net = _business_line_31(sc) if has_business_activity(sc) or records_business else _num(
            sc.get("line_31_net"), "self_employment_net")
    # The builder publishes line 3 even for a break-even business. Its flag
    # alone still counts, except on an untouched scaffold: with no business
    # activity the builder leaves that scaffold as it is, line 31 0 or null
    # and a line 3 of null or 0 included.
    flagged = (isinstance(other, dict) and other.get("schedule_c_excluded_from_remaining") is True
               and not schedule1_other_is_scaffold(other))
    if ((isinstance(sc, dict) and has_business_activity(sc))
            or (isinstance(other, dict) and "schedule_1_line_3_business_income" in other
                and not schedule1_other_is_scaffold(other))
            or flagged):
        _verify_schedule_c_in_line_8(result, se_net, _known_amount(raw_line_8))
    nonbusiness_income = _num(raw_line_8, "other_income")
    if se_net != 0:
        # Price and subtract the profit at the cent precision it was verified
        # at: the return carries that amount to Schedule SE, not a raw float.
        se_net = round(se_net, 2)
        nonbusiness_income = round(nonbusiness_income, 2) - se_net
    inputs: dict = {
        "wages": wages,
        "taxable_interest": _num(f.get("line_2b_taxable_interest"), "taxable_interest"),
        "ordinary_dividends": _num(f.get("line_3b_ordinary_dividends"), "ordinary_dividends"),
        "qualified_dividends": _num(f.get("line_3a_qualified_dividends"), "qualified_dividends"),
        "capital_gains": net_ltcg,
        "ira_distribution": round(
            _num(f.get("line_4b_taxable_ira"), "line_4b_taxable_ira")
            + _num(f.get("line_5b_taxable_pensions"), "line_5b_taxable_pensions"), 2),
        "self_employment_net": se_net,
        # other_income is the ordinary catch-all: Schedule 1 excluding Schedule C + net short-term gain +
        # taxable Social Security (line 6b). The keystone replaces its baseline
        # taxable portion with the repriced amount from the recorded worksheet.
        "other_income": round(
            nonbusiness_income + ordinary_short
            + _num(f.get("line_6b_taxable_ss"), "taxable_ss"), 2),
        # OBBBA below-AGI deductions the keystone subtracts before QBI so
        # marginal deltas are priced from the correct taxable-income position
        # (not delta-able income fields): Schedule 1-A total (line 13b) PLUS the
        # §170(p) non-itemizer charitable deduction (line 13c). Both sit in the
        # line-13 region below AGI and reduce the QBI cap base identically, so
        # they combine into the single fixed `schedule_1a_deduction` input.
        "schedule_1a_deduction": round(
            _num(f.get("line_13b_schedule_1a_deductions"),
                 "schedule_1a_deduction")
            + _num(f.get("line_13c_charitable_non_itemizer"),
                   "charitable_non_itemizer"), 2),
        "schedule_1a_se_tips": _deducted_se_tips(result, se_net),
    }
    benefits = _num(f.get("line_6a_social_security"), "Social Security benefits")
    taxable = _num(f.get("line_6b_taxable_ss"), "taxable Social Security")
    if benefits != 0 or taxable != 0:
        evidence = result.get("social_security_worksheet")
        if not isinstance(evidence, dict) or evidence.get("regular_worksheet_confirmed") is not True:
            raise ScenarioError("Social Security benefits require recorded regular-worksheet inputs; "
                                "never infer gross benefits from line 6b")
        worksheet = evidence.get("inputs")
        required = {"ss_benefits", "other_income", "tax_exempt_interest", "adjustments",
                    "filing_status", "lived_apart_from_spouse_all_year",
                    "lump_sum_prior_year_benefits", "excluded_income_addbacks"}
        if not isinstance(worksheet, dict) or set(worksheet) != required:
            raise ScenarioError("Social Security requires every original worksheet input")
        expected_other = sum(_num(f.get(k), k) for k in
                             ("line_1z_total_wages", "line_2b_taxable_interest",
                              "line_3b_ordinary_dividends", "line_4b_taxable_ira",
                              "line_5b_taxable_pensions", "line_7_capital_gain", "line_8_schedule1_other"))
        try:
            computed = compute_taxable_ss(**worksheet)
            if (benefits <= 0 or worksheet["lump_sum_prior_year_benefits"] != 0
                    or isinstance(evidence.get("tax_year"), bool)
                    or not isinstance(evidence.get("tax_year"), int)
                    or worksheet["ss_benefits"] != benefits
                    or worksheet["other_income"] != round(expected_other, 2)
                    or worksheet["tax_exempt_interest"] != _num(f.get("line_2a_tax_exempt_interest"), "line 2a")
                    or worksheet["adjustments"] != _num(f.get("line_10_adjustments"), "line 10")
                    or computed["taxable_ss"] != taxable
                    or evidence.get("tax_year") != (result.get("meta") or {}).get("tax_year")
                    or _full_status_key(worksheet["filing_status"]) != _full_status_key(
                        (result.get("meta") or {}).get("filing_status"))
                    or (worksheet["filing_status"].strip().upper() == "MFJ") != (
                        ((result.get("meta") or {}).get("filing_status") or "").strip().upper() == "MFJ")):
                raise ValueError("inconsistent worksheet")
        except (ValueError, TypeError, ProjectionError, AttributeError):
            raise ScenarioError("Social Security worksheet does not reproduce the return or uses "
                                "a lump-sum/repayment method; obtain reviewed evidence") from None
        inputs["social_security"] = {"regular_worksheet_confirmed": True,
                                     "worksheet": dict(worksheet),
                                     "origin": {k: inputs[k] for k in SCENARIO_INPUT_KEYS}}
    inputs["held"] = _held_from_return(result, inputs)
    # Ordinary income to the brackets, investment income to the 3.8% tax.
    inputs["held"]["short_term_gain"] = max(0.0, ordinary_short)
    inputs["held"]["other_income_at_start"] = inputs["other_income"]
    return inputs


def _recorded_qbi_component(result: dict) -> dict:
    """The QBI deduction as the return worked it, for one a plan cannot rework."""
    business, reit, on_8995_a = (
        _num(_get(result, f"form_8995_qbi.{line}", default=0), f"Form 8995 {line}")
        for line in ("line_5_qbi_component", "line_9_reit_component", "line_31_reit_component"))
    line_13a, line_15 = (_num(_get(result, f"form_1040.{line}", default=0), line)
                         for line in ("line_13a_qbi_deduction", "line_15_taxable_income"))
    total = max(0.0, business + reit, line_13a)
    loss = max(abs(_num(_get(result, f"form_8995_qbi.{line}", default=0), f"Form 8995 {line}"))
               for line in ("line_3_prior_loss", "schedule_c_prior_loss"))
    return {"qbi_component": total, "qbi_component_income": line_15 + line_13a, "qbi_component_prior_loss": loss,
            # The income limit leaves the REIT part alone.
            "qbi_component_limited": max(0.0, total - max(0.0, reit, on_8995_a))}


QBI_WAGES_NOTE = (
    "Taxable income goes over the limit where the deduction for a business depends on the wages and property of that "
    "business, and the return does not record them. This plan counts none, so the cost of more income can read too "
    "high. For one business of your own, record `w2_wages`, `ubia` and `is_sstb` in `qbi_inputs.trades`. For a K-1, "
    "price the change with /tax-compute on a copy of the return.")


def _worked_trades(result: dict) -> "list[dict]":
    """The trades of a Form 8995 that the builder worked, not of a reviewed separate form."""
    form = result.get("form_8995_qbi")
    if not isinstance(form, dict) or form.get("computed_tax_year") is None or not isinstance(form.get("trades"), dict):
        return []
    rows = list(form["trades"].values())
    return rows if all(isinstance(row, dict) and _known_amount(row.get("net")) is not None for row in rows) else []


def qbi_trade(result: dict) -> "dict | None":
    """What Form 8995-A asks about the return's business: one, with every answer recorded."""
    trades = _get(result, "qbi_inputs.trades", default=None)
    # A projection has one business and no worked Form 8995.
    projected = _get(result, "meta.projected_as_of", default=None) is not None
    if (len(_worked_trades(result)) != 1 and not projected) or not isinstance(trades, dict) or len(trades) != 1:
        return None
    [row] = trades.values()
    paid = {name: _known_non_negative(_get(row, name, default=None)) for name in ("w2_wages", "ubia")}
    sstb = _get(row, "is_sstb", default=None)
    return None if None in paid.values() or type(sstb) is not bool else {**paid, "is_sstb": sstb}


def _recorded_business_income(result: dict) -> dict:
    """The business income and REIT dividends behind the return's QBI deduction,
    each less the loss from an earlier year, or empty when it records neither.

    A loss is negative as the form prints it."""
    qbi = result.get("form_8995_qbi")
    if not isinstance(qbi, dict):
        return {}
    trades = _worked_trades(result) if qbi.get("form") == "8995-A" else []
    if trades:
        if qbi.get("schedule_c_prior_loss") is None:
            raise ScenarioError("Form 8995-A does not record the earlier year's loss it took off. Run /tax-compute again.")
        current = sum(_num(row["net"], "Form 8995-A business income") for row in trades)
        prior, dividends, prior_dividends = "schedule_c_prior_loss", "line_28_reit_dividends", "line_29_prior_reit_ptp_loss"
    elif _known_amount(qbi.get("line_2_total_qbi")) or _known_amount(qbi.get("line_6_reit_dividends")):
        current = _num(qbi.get("line_2_total_qbi"), "Form 8995 line 2")
        prior, dividends, prior_dividends = "line_3_prior_loss", "line_6_reit_dividends", "line_7_prior_reit_ptp_loss"
    else:
        return {}
    loss = abs(_num(qbi.get(prior), prior))
    reit = _num(qbi.get(dividends), dividends) - abs(_num(qbi.get(prior_dividends), prior_dividends))
    return {"qbi_income": round(current - loss, 2), "qbi_prior_loss": loss, "reit_dividends": max(0.0, reit)}


def _held_from_return(result: dict, inputs: dict) -> dict:
    """What the return recorded beside its income, for the keystone to hold.

    Without these a plan started from another return: an HSA or SEP deduction
    was missing from its AGI, and an employee's wages filled the Social
    Security limit of a freelancer married to them."""
    form = result.get("form_1040") or {}
    medicare = result.get("form_8959_additional_medicare")
    lines = medicare if isinstance(medicare, dict) else {}
    # Not `w2_summary`: it can describe one employer of several. Box 1 stands in
    # for a Form 8959 with no wages, and a cut still does not lower it.
    known = _known_non_negative(lines.get("line_4_total_medicare_wages"))
    # The projection writes its own zero. In a return a zero can be a line that nobody filled in.
    projected = known is not None and (result.get("meta") or {}).get("projected_as_of")
    held: dict = {"wages": inputs["wages"], "medicare_wages": known if projected else (
        known
        or sum(_known_non_negative(lines.get(key)) or 0.0 for key in (
            "line_1_medicare_wages", "line_2_unreported_tips", "line_3_form_8919_wages"))
        or max(0.0, inputs["wages"]))}
    held["schedule_2_part_1"] = max(0.0, _num(form.get("line_17_schedule2_part1"), "Form 1040 line 17"))
    held["schedule_3_credits"] = max(0.0, _num(form.get("line_20_schedule3_line8"), "Form 1040 line 20"))
    line_10 = max(0.0, _num(form.get("line_10_adjustments"), "Form 1040 line 10"))
    sheet = result.get("schedule_se")
    rows = sheet.get("by_owner") if isinstance(sheet, dict) else None
    if not isinstance(sheet, dict) or not isinstance(rows, dict) or not rows:
        if inputs["self_employment_net"] <= 0:
            held["other_adjustments"] = line_10
            held.update(_recorded_qbi_component(result))
        return held
    trades = _get(result, "schedule_c.activities", default=None)
    in_business = {row.get("person") for row in trades if isinstance(row, dict)} if isinstance(trades, list) else set()
    half = _num(sheet.get("schedule_1_line_15_deductible_se_tax"), "Schedule 1 line 15")
    held.update(
        other_adjustments=round(max(0.0, line_10 - half), 2), se_half=half, se_net=inputs["self_employment_net"],
        # The builder also writes a row for a spouse confirmed with no business.
        se_owners=[owner for person, owner in (
            (person, {"net": round(_num(row.get("schedule_c_net_subject_to_se"), "Schedule SE profit")
                                   + _num(row.get("other_net_profit"), "other Schedule SE profit"), 2),
                      "ss_wages": _num(row.get("line_8d_social_security_wages"), "Schedule SE line 8d"),
                      "exempt": bool(row.get("approved_form_4361"))})
            for person, row in rows.items()) if owner["net"] or person in in_business])
    held["qbi_trade"] = qbi_trade(result)
    recorded = _recorded_business_income(result)
    held.update(recorded)
    if not recorded:
        # Form 8995 line 2 is already net of the plan of the business. The profit is not.
        held["planned_sep"] = _known_non_negative(sheet.get("schedule_1_line_16_retirement")) or 0.0
    if not recorded and inputs["self_employment_net"] <= 0:
        # What is on line 13a is not from this business.
        held.update(_recorded_qbi_component(result))
    return held


def require_the_qbi_limit(outcome: dict) -> None:
    if outcome["qbi_limit"] == "unknown":
        raise ScenarioError("A business needs the fetched `federal.qbi_threshold`, the income limit of its deduction. "
                            "Run /tax-setup to fetch it.")


def require_a_known_start(outcome: dict) -> None:
    """Refuse to measure a change from a business deduction that is a guess.

    Counting no wages is the least the deduction can be. At the start of a
    change it can hide a deduction lost, or show one won back that never went."""
    require_the_qbi_limit(outcome)
    if outcome["qbi_limit"] == "assumed":
        raise ScenarioError(
            "Before any change, taxable income is already over the limit where the deduction for a business depends on "
            "the wages and property of that business. A plan prices one business there: record its `w2_wages`, `ubia` "
            "and `is_sstb` in `qbi_inputs.trades` and run /tax-compute. It does not price several businesses, a "
            "separately worked Form 8995-A or a business that does not qualify. With a K-1, price the whole change in "
            "one scenario from result.json.")


def require_the_return(result: dict, base_out: dict) -> None:
    """Refuse a return the plan cannot reproduce with nothing changed.

    An income, a deduction, a wage base or a QBI limit that the plan does not
    hold moves its bracket, so every saving it prices is off."""
    require_a_known_start(base_out)
    form = result.get("form_1040") or {}
    for name, recorded, planned in (
            ("Form 1040 line 11 (AGI)", form.get("line_11_agi"), signed_agi(base_out)),
            ("Form 1040 line 15 (taxable income)", form.get("line_15_taxable_income"), base_out["taxable_income"]),
            ("Schedule 2 line 4 (self-employment tax)",
             _get(result, "schedule_se.schedule_2_line_4_se_tax", default=None), base_out["se_tax"])):
        amount = _known_amount(recorded)
        if amount is not None and abs(amount - planned) >= 1:
            raise ScenarioError(
                f"Planning does not reproduce this return: with no change it has {_money(planned)} for "
                f"{name}, and the return has {_money(amount)}. Run /tax-compute again; if they still differ, price "
                "the change with /tax-compute on a copy of the return.")


def _se_tax_if_pay_moves(inputs: dict, ss_wage_base: "float | None") -> float:
    """The most a business owner's SE tax moves when a wage change is their own pay.

    `wages` is priced as a 401(k) deferral, which leaves box 3 alone. Lost pay
    also frees Social Security limit for the business, so its saving reads high
    by this much; a raise uses the limit up, so its cost does, and this is
    below zero."""
    held = inputs["held"]
    cut = held["wages"] - _num(inputs["wages"], "wages")
    if not held.get("se_owners"):
        return 0.0
    freed = {**held, "se_owners": [{**owner, "ss_wages": max(0.0, owner["ss_wages"] - cut)}
                                   for owner in held["se_owners"]]}
    net = _num(inputs["self_employment_net"], "self_employment_net")
    now, after = (_scenario_se(point, net, 0.0, ss_wage_base)["se_tax"] for point in (held, freed))
    return round(after - now, 2)


def _foreign_income_gap(flags: dict) -> str:
    """Why MAGI may lack excluded foreign income. As the Roth ladder reads it: an
    unanswered `lives_abroad` is not a no."""
    from agents.lib.capabilities import CapabilityError, _flag_value

    try:
        if any(_flag_value(flags, name) for name in (
                "lives_abroad", "moved_abroad_this_year", "claims_foreign_earned_income_exclusion")):
            return "its income limit counts excluded foreign income, which this plan does not have"
    except CapabilityError as exc:
        raise ScenarioError(str(exc)) from None
    if flags.get("lives_abroad") is None:
        return ("the profile does not answer `lives_abroad`, and its income limit counts excluded "
                "foreign income")
    return ""


def _niit_params(tax_law: dict, filing_status: "str | None") -> "tuple[float | None, float]":
    """(threshold, rate) for NIIT from tax_law; threshold None → NIIT not modeled."""
    niit = (tax_law.get("federal", {}) or {}).get("niit", {}) or {}
    tmap = niit.get("threshold") or {}
    threshold = tmap.get(_full_status_key(filing_status)) or tmap.get(_binary_status_key(filing_status))
    rate = niit.get("rate", 0.038)
    return threshold, rate


def child_refund_caveat(year: int, *refunds: float) -> "list[str]":
    """What a reader must know where a priced point has a refund of the child credit."""
    if not any(refunds):
        return []
    lines = [f"- **The refund of the child credit goes from {_money(refunds[0])} to {_money(refunds[-1])}** (Schedule 8812). "
             "Every federal total here is line 24 less that refund."]
    if year >= 2026:
        lines[0] += f" {SCHEDULE_3A_NOTE} If nobody on the return has such a status, a saving that raises the refund can be too large here."
    return lines


def _num_ctc_children(profile: dict) -> int:
    deps = profile.get("dependents") or []
    return sum(1 for d in deps if isinstance(d, dict) and d.get("ctc_eligible"))


def return_deduction(result: dict) -> float:
    """The return's line 12, standard or itemized — the deduction every
    planning tool holds across the baseline and the scenario.

    It was the cache's standard deduction for every filer, so an itemizer was
    priced from a taxable-income position too high by the difference, and a
    delta could land a bracket too high: a harvest or PTET saving over-stated,
    the direction AGENTS.md §4 makes a hard error (AA20). The age-65/blind
    add-on rides along, since line 12 carries it.

    Missing or corrupt, it refuses rather than falling back to the cache: that
    fallback is the over-statement this replaces.
    """
    value = (result.get("form_1040", {}) or {}).get("line_12_standard_deduction")
    if value is None:
        raise ScenarioError(
            "result.json has no form_1040.line_12_standard_deduction: the "
            "planning tools price from the deduction the return took. Run "
            "/tax-compute first.")
    if _known_non_negative(value) is None:
        raise ScenarioError(
            "result.json form_1040.line_12_standard_deduction must be a finite, "
            f"non-negative number, got {type(value).__name__}")
    # Zero is the template's placeholder. The only return that deducts
    # nothing is one §63(c)(6)(A) forced to itemize, an MFS filer whose spouse
    # itemizes, with nothing to itemize; anything else priced on $0 over-states
    # more than the cache fallback this replaced.
    sched = result.get("schedule_a")
    forced_to_nothing = (isinstance(sched, dict)
                         and sched.get("use_itemized") is True
                         and _known_amount(sched.get("itemized_total")) == 0)
    if value == 0 and not forced_to_nothing:
        raise ScenarioError(
            "result.json form_1040.line_12_standard_deduction is 0, the "
            "template's placeholder: only a return forced to itemize with "
            "nothing to itemize deducts nothing. Run /tax-compute first.")
    return round(float(value), 2)


def _rate_kwargs(profile: dict, tax_law: dict, filing_status: "str | None",
                 result: dict) -> dict:
    """The compute_scenario kwargs: the cache's rates for this filing status,
    and the return's own deduction (`return_deduction`), read last so a
    missing status or rate refuses first."""
    if conflict := filing_status_conflict(result, profile):
        raise ScenarioError(conflict)
    full_key = _full_status_key(filing_status)
    ss = result.get("social_security_worksheet")
    if isinstance(ss, dict) and ss.get("regular_worksheet_confirmed") is True:
        worksheet_year = ss.get("tax_year")
        if isinstance(worksheet_year, bool) or not isinstance(worksheet_year, int):
            raise ScenarioError("Social Security worksheet needs its covered tax year")
        _validate_tax_law_year(tax_law, worksheet_year)
        saved = ss.get("inputs")
        saved_status = saved.get("filing_status") if isinstance(saved, dict) else None
        if (_full_status_key(saved_status, "Social Security worksheet") != full_key
                or (str(saved_status).strip().upper() == "MFJ") != (str(filing_status).strip().upper() == "MFJ")):
            raise ScenarioError("Social Security worksheet filing status differs from the planner")
    fed = tax_law.get("federal", {}) or {}
    fstatus = (fed.get("filing_statuses", {}) or {}).get(full_key, {}) or {}
    brackets = fstatus.get("brackets") or []
    if not brackets:
        raise ScenarioError(
            f"No federal brackets for status '{full_key}' in tax_law. Run /tax-setup to fetch."
        )
    cg_zero, cg_fifteen = capital_gains_limits(tax_law, filing_status, "scenario")
    niit_threshold, niit_rate = _niit_params(tax_law, filing_status)
    ctc_cfg = fed.get("child_tax_credit", {}) or {}
    addl_cfg = fed.get("additional_medicare_tax", {}) or {}
    qbi_column = qbi_status_key(filing_status)
    joint_key = joint_return_key(filing_status)
    phase_out_start = (ctc_cfg.get("phase_out_start") or {}).get(joint_key)
    if problem := child_age_problem(profile, tax_law.get("tax_year")):
        raise ScenarioError(problem)
    if phase_out_start is None and (_num_ctc_children(profile) and ctc_cfg.get("amount_per_child") or num_other_dependents(profile)):
        raise ScenarioError(f"Fetch federal.child_tax_credit.phase_out_start.{joint_key} with /tax-setup: without it the credit for dependents would shrink from the first dollar.")
    return {
        "brackets": brackets,
        "cg_zero_limit": cg_zero,
        "cg_fifteen_limit": cg_fifteen,
        "ss_wage_base": (fed.get("social_security", {}) or {}).get("wage_base"),
        "qbi_rate": fed.get("qbi_deduction_rate", 0.20),
        "num_ctc_children": _num_ctc_children(profile),
        "num_other_dependents": num_other_dependents(profile),
        "ctc_per_child": ctc_cfg.get("amount_per_child"),
        "ctc_phase_out_start": phase_out_start,
        # A return with Form 2555 gets no refund of the credit (IRC 24(d)(3)).
        "ctc_refundable_limit": (0 if (profile.get("flags") or {}).get("claims_foreign_earned_income_exclusion") is True
                                 else ctc_cfg.get("refundable_limit")),
        "addl_medicare_threshold": additional_medicare_threshold(tax_law, filing_status),
        "addl_medicare_rate": addl_cfg.get("rate", 0.009),
        "capital_loss_limit": _capital_loss_limit(filing_status, "scenario"),
        "qbi_minimum": active_qbi_minimum(profile, tax_law),
        "niit_threshold": niit_threshold,
        "niit_rate": niit_rate,
        "qbi_threshold": (fed.get("qbi_threshold") or {}).get(qbi_column),
        "qbi_phase_in_range": _qbi_phase_in_range(
            tax_law.get("tax_year"), qbi_column == "mfj",
            (fed.get("qbi_phase_in_range") or {}).get("mfj" if qbi_column == "mfj" else "other")),
        "deduction": return_deduction(result),
    }


def _outcome(d: dict) -> Outcome:
    return Outcome(
        gross_income=d["gross_income"], adjustments=d["adjustments"], agi=signed_agi(d),
        taxable_income=d["taxable_income"], tax_before_credits=d["tax_before_credits"],
        ctc=d["ctc"], se_tax=d["se_tax"], additional_medicare=d["additional_medicare"],
        total_federal_tax=d["total_federal_tax"], used_qdcg=d["used_qdcg"],
        taxable_ss=d.get("taxable_ss", 0.0), niit=d.get("niit", 0.0), qbi_limit=d.get("qbi_limit", ""),
        ctc_refund=d.get("ctc_refund", 0.0),
    )


def _eff_rate(tax: float, agi: float) -> "float | None":
    # Undefined for non-positive AGI; also suppress a negative rate, which can
    # arise only in the degenerate case where modeled savings exceed the real tax.
    return round(tax / agi, 4) if (agi > 0 and tax >= 0) else None


def _require_the_same_deduction(anchor: dict, deduction: float) -> None:
    """A stacked base carries the anchor it was priced with, and
    `build_report` re-prices its inputs on the CURRENT deduction. Two
    deductions in one `line_24 + (base - anchor)` moved a saved baseline from
    $27,000 to $15,800 with no warning. A base saved before AA20 was priced on
    the cache's standard deduction and records none."""
    saved = anchor.get("deduction")
    if saved is None:
        raise ScenarioError(
            "--base scenario was saved before the planning tools priced from "
            "the return's line 12, so its figures rest on another deduction. "
            "Re-run it from result.json, then stack on the new file.")
    if (isinstance(saved, bool) or not isinstance(saved, (int, float))
            or not math.isfinite(saved)):
        raise ScenarioError(
            f"--base scenario anchor.deduction is not numeric: {redact(repr(saved))}")
    if round(float(saved), 2) != round(deduction, 2):
        raise ScenarioError(
            f"--base scenario was priced on a ${saved:,.2f} deduction, and the "
            f"return's line 12 is now ${deduction:,.2f}. Re-run it from "
            "result.json, then stack on the new file.")


def resolve_base(result: dict, base_scenario: "dict | None", year: int,
                 filing_status: "str | None") -> dict:
    """Return {inputs, anchor, applied_deltas, base_label} for the chosen base.

    base=result.json → inputs from result, anchor recomputed against result line 24.
    base=a prior scenario file → carry its resolved inputs, anchor, and deltas.
    """
    if base_scenario is None:
        return {
            "inputs": extract_baseline_inputs(result),
            "anchor": None,  # filled by build_report after the zero-delta recompute
            "applied_deltas": [],
            "base_label": "result.json",
        }
    if base_scenario.get("schema") == YEAR_END_SCHEMA:
        raise ScenarioError("--base names a year-end report, which holds several plans. Stack on a single scenario.")
    if base_scenario.get("schema") != "tax-scenario/v1":
        raise ScenarioError("--base file is not a tax-scenario/v1 scenario.")
    # A base from a different tax year carries that year's baseline numbers, which
    # would be recomputed with the CURRENT year's tax law — silently wrong. Refuse.
    base_year = base_scenario.get("tax_year")
    if base_year != year:
        raise ScenarioError(
            f"--base scenario is for TY{base_year}, not TY{year}. Cannot stack across tax years."
        )
    # Likewise refuse a base built under a different filing status: its anchor was
    # computed with that status's brackets, but build_report recomputes the carried
    # inputs with the CURRENT status — mixing the two is silently wrong. MFJ and QSS
    # share brackets and not the limit of the child credit, so both keys must agree.
    base_fs = base_scenario.get("filing_status")
    try:
        base_key = _full_status_key(base_fs, "--base scenario")
    except ProjectionError:
        # `_canonical_status`'s remedy names result.json and
        # taxpayer_profile.json, which is right for every OTHER caller and
        # wrong here: this status was read out of the stored scenario passed
        # as --base, and sending the reader to two files that are both fine is
        # worse than the silent "single" this replaced. The value is not
        # echoed — a hand-edited scenario can carry misplaced data.
        raise ScenarioError(
            "--base scenario file has no usable `filing_status`: it must be "
            "one of Single/MFJ/MFS/HoH/QSS. Re-save the base scenario with "
            "/tax-scenario, or correct that field in the scenario file by "
            "hand — result.json and taxpayer_profile.json are not at fault."
        ) from None
    if (base_key, joint_return_key(base_fs)) != (_full_status_key(filing_status, "scenario"), joint_return_key(filing_status)):
        raise ScenarioError(
            f"--base scenario filing status ({base_fs}) differs from current "
            f"({filing_status}). Cannot stack across filing statuses."
        )
    inputs = base_scenario.get("inputs")
    anchor = base_scenario.get("anchor")
    if not isinstance(inputs, dict) or not isinstance(anchor, dict):
        raise ScenarioError("--base scenario is missing 'inputs' or 'anchor'.")
    # The anchored-tax arithmetic does raw subtraction on these, so a hand-edited
    # string/None must fail with a controlled error, not a TypeError traceback.
    for key in ("line_24", "baseline_recompute_total"):
        val = anchor.get(key)
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ScenarioError(
                f"--base scenario anchor.{key} is not numeric: "
                f"{redact(repr(val))}")
    return {
        "inputs": dict(inputs),
        "anchor": anchor,
        "applied_deltas": list(base_scenario.get("applied_deltas") or []),
        "base_label": f"scenarios/{base_scenario.get('name', 'unknown')}.json",
    }


def _merged_inputs(inputs: dict, deltas: dict) -> dict:
    merged = dict(inputs)
    for key, amount in deltas.items():
        merged[key] = round(_coerce_numeric(merged.get(key, 0), default=0) + amount, 2)
    return merged


def _net_by_term(result: dict, inputs: dict, deltas: dict) -> "tuple[dict, dict, float]":
    """Price a `short_term_gain` change as Schedule D does: by term, then one against the other.

    Returns the inputs with the short-term gain that is left, the changes in the engine's own
    keys, and how much of `other_income` moved because of it."""
    if "short_term_gain" not in deltas:
        return inputs, deltas, 0.0
    recorded = result.get("schedule_d")
    sched: dict = recorded if isinstance(recorded, dict) else {}
    nets = [_get(sched, line, default=None) for line in (
        "part_i_short_term.line_7_net_short_term", "part_ii_long_term.line_15_net_long_term")]
    # Neither term is a year with no sale, unless a total is on record: one of 0 can hide two terms.
    if None in nets and (nets != [None, None] or inputs["capital_gains"] or sched.get("line_16_combined") is not None):
        raise ScenarioError("Schedule D does not give both the short-term and long-term result (lines 7 and 15), so a "
                            "`short_term_gain` change cannot be netted. Run /tax-compute with both lines, 0 if none.")
    short, long = (_num(net or 0, name) for net, name in zip(nets, ("short_term_gain", "capital_gains"), strict=True))
    before, before_short = _net_capital_gains(short, long)
    after, after_short = _net_capital_gains(short + deltas["short_term_gain"], long + deltas.get("capital_gains", 0.0))
    moved = round(after_short - before_short, 2)
    held = inputs["held"]
    priced = {key: amount for key, amount in deltas.items() if key != "short_term_gain"}
    priced |= {"capital_gains": round(after - before, 2),
               "other_income": round(deltas.get("other_income", 0.0) + moved, 2)}
    return {**inputs, "held": {**held, "short_term_gain": round(after_short, 2), "gains_at_start": held}}, priced, moved


def _ny_pension(result: dict) -> bool:
    """New York would read a deduction, which this module prices as a smaller IRA distribution, as a smaller pension."""
    planned = result.get("state_planning_inputs") or {}
    excluded = (planned.get("ny") or {}).get("subtractions") or {}
    return bool((planned.get("income_treatment") or {}).get("ira_distribution") == "ny_pension"
                or excluded.get("pension_annuity") or excluded.get("government_pensions"))


def _earned(held: dict, profit: float, ss_wage_base: "float | None") -> float:
    """The owner's profit, less its part of half the self-employment tax."""
    if profit <= 0:
        return 0.0
    half = _scenario_se(held, profit, 0.0, ss_wage_base)["deductible_half"]
    # Income from a partnership has its own part of half the tax, and is not this business's.
    everything = max(profit, round(held["se_owners"][0]["net"] + profit - held["se_net"], 2))
    return profit - half * profit / everything


def _require_room_in_the_profit(result: dict, inputs: dict, deltas: dict, ss_wage_base: "float | None") -> None:
    """Refuse a cost or a SEP-IRA that would shrink a deduction which the plan holds.

    The deductions for the owner's health insurance (Form 7206) and plan stop at the profit. Held above
    that limit, they would show a saving that the return does not give."""
    held, paid = inputs["held"], -sum(deltas.get(key, 0.0) for key in PLAN_KEYS)
    profit = round(inputs["self_employment_net"] + deltas.get("self_employment_net", 0.0), 2)
    # From the return's own profit: a stacked change counts with the ones before it.
    if len(held.get("se_owners") or []) != 1 or (profit >= held["se_net"] and paid <= 0):
        return
    sheet = result.get("schedule_se") or {}
    after = _earned(held, profit, ss_wage_base)
    if _known_non_negative(sheet.get("schedule_1_line_17_health")):
        forms = sheet.get("forms_7206") or []
        room = min((_num(form.get("line_13_limit"), "Form 7206 line 13") - _num(form.get("line_14_deduction"), "Form 7206 line 14")
                    for form in forms), default=0.0)
        if _earned(held, held["se_net"], ss_wage_base) - after + paid > room + .01:
            raise ScenarioError("This change lowers the deduction for the owner's health insurance, which cannot pass the profit "
                                "(Form 7206), so the real saving is smaller. Price it with /tax-compute on a copy of the return.")
    plans, solo = _known_non_negative(sheet.get("schedule_1_line_16_retirement")) or 0.0, _solo_paid(result)
    owner = solo["deferral"] + solo["catch_up"]
    most = owner_plan_room(after, solo["deferral"], plans - owner)
    # Without the parts, as on a finished return, all of it counts as paid by the business.
    if plans > after * EMPLOYER_SHARE + 1 if not owner else any(
            paid > most[part] + 1 for part, paid in (solo | {"employer": plans - owner}).items()):
        raise ScenarioError("After this change the retirement plan of the business can pass its limit (Schedule 1 line 16), so the "
                            "real saving is smaller. Price it with /tax-compute on a copy of the return.")


def _limits_of(tax_law: dict, *names: str) -> "list[float]":
    """The fetched yearly limits of a retirement plan, or a refusal that names the missing one."""
    found = [_known_amount(_get(tax_law, f"federal.retirement_401k.{name}", default=None)) for name in names]
    for name, amount in zip(names, found):
        if not amount:
            raise ScenarioError(f"A retirement plan of a business needs the fetched yearly limit, `federal.retirement_401k.{name}`. "
                                "Run /tax-setup to fetch it.")
    return [amount for amount in found if amount]


def _solo_paid(result: dict) -> "dict[str, float]":
    """What a projection holds as already paid into a solo 401(k). A finished return does not say the parts."""
    parts = _get(result, "schedule_se.projected_solo_401k", default=None) if projected_start(result) else None
    return {part: _known_amount((parts or {}).get(part)) or 0.0 for part in SOLO_401K_PARTS}


def _deferred_at_jobs(result: dict) -> float:
    """What the projection was told about the same owner's deferrals at other jobs."""
    return _known_amount(_get(result, "schedule_se.projected_solo_401k.deferrals_elsewhere", default=None)) or 0.0


def _require_plan_limits(deltas: dict, tax_law: dict, earned: float, already: float, solo: "dict[str, float]", elsewhere: float) -> None:
    """Publication 560's deduction worksheet for the self-employed. `already` is all that the start holds, and `solo` its parts.
    `elsewhere` is what the projection knows about other jobs.

    The business pays at most 20% of `earned`, what the deferral leaves of the yearly limit, and half of what the
    deferral leaves of `earned` (steps 7, 10 and 12). The extra deferral from age 50 is outside those limits, and takes at
    most what all the rest leaves of `earned` (steps 16 to 18)."""
    sep, deferral, extra, employer = (-deltas.get(key, 0.0) for key in ("sep_ira", "solo_deferral", "solo_catch_up", "solo_employer"))
    [yearly] = _limits_of(tax_law, "total_annual_limit")
    more = " more" if already else ""
    # A SEP-IRA is a contribution of the business too.
    business = already - solo["deferral"] - solo["catch_up"]
    deferred = solo["deferral"] + deferral

    def require(paid: float, most: float, what: str, why: str) -> None:
        if paid > max(0.0, most) + .005:
            raise ScenarioError(f"{what} can take at most {_money(math.floor(max(0.0, most)))}{more} at this profit: {why} Enter that or less.")
    if deferral or extra:
        [elective] = _limits_of(tax_law, "elective_deferral")
        require(deferral, min(elective - elsewhere, yearly - business, earned - 2 * business) - solo["deferral"],
                "The deferral into a solo 401(k)",
                "never more than the year's limit for one person, or than the net profit less half the self-employment tax.")
    room = owner_plan_room(earned, deferred, business + employer)
    most = min(room["employer"], yearly - deferred, earned - deferred - solo["catch_up"]) - business
    require(sep or employer, most, "A SEP-IRA" if sep else "The part that the business pays into a solo 401(k)",
            "20% of the net profit less half the self-employment tax, less where a deferral uses up the profit or the year's limit.")
    if extra:
        # Only the page prices this, and it holds the amount to the owner's age. This bound is for every age.
        highest = max(_limits_of(tax_law, "catch_up_50_plus")[0],
                      _known_amount(_get(tax_law, "federal.retirement_401k.catch_up_60_63", default=None)) or 0.0)
        require(extra, min(highest, room["catch_up"]) - solo["catch_up"], "The extra deferral from age 50",
                "never more than the year's limit for it, or than what the other contributions leave of the profit.")


def _with_a_plan(result: dict, inputs: dict, deltas: dict, tax_law: dict, ss_wage_base: "float | None") -> "tuple[dict, dict]":
    """Price a SEP-IRA or solo 401(k) contribution: a deduction above the line that also lowers the income of the business.

    A plain deduction would keep the 20% deduction too high, and show a saving that is too large."""
    given = PLAN_KEYS & set(deltas)
    if not given:
        return inputs, deltas
    held, owners = inputs["held"], inputs["held"].get("se_owners") or []
    if "sep_ira" in given and len(given) > 1:
        raise ScenarioError("A new SEP-IRA contribution and a solo 401(k) share their limits. Price one of them at a time.")
    if any(deltas[key] > 0 for key in given):
        raise ScenarioError("A SEP-IRA or solo 401(k) contribution lowers income, so its amount is below zero.")
    if len(owners) != 1 or owners[0]["exempt"]:
        raise ScenarioError("A SEP-IRA or solo 401(k) contribution is priced for one owner who pays the self-employment tax on the "
                            "profit of the business. Work this one out with /tax-compute on a copy of the return.")
    already = _known_amount(_get(result, "schedule_se.schedule_1_line_16_retirement", default=None)) or 0.0
    if already and not projected_start(result):
        raise ScenarioError("The return already deducts a retirement plan of the business (Schedule 1 line 16), and it shares "
                            "the limit of a SEP-IRA or solo 401(k). Change that plan with /tax-compute on a copy of the return.")
    if _ny_pension(result):
        raise ScenarioError("New York's pension exclusion would move with a SEP-IRA or solo 401(k) contribution. Work it out with "
                            "/tax-compute on a copy of the return.")
    solo = _solo_paid(result)
    if "sep_ira" in given and any(solo.values()):
        raise ScenarioError("The projection already holds money in a solo 401(k), and a new SEP-IRA contribution shares its limits. Price "
                            "more money into the solo 401(k) instead.")
    earned = _earned(held, round(inputs["self_employment_net"] + deltas.get("self_employment_net", 0.0), 2), ss_wage_base)
    _require_plan_limits(deltas, tax_law, earned, already, solo, _deferred_at_jobs(result))
    paid = -sum(deltas[key] for key in given)
    priced = {key: amount for key, amount in deltas.items() if key not in given}
    priced["ira_distribution"] = round(priced.get("ira_distribution", 0.0) - paid, 2)
    return {**inputs, "held": {**held, "planned_sep": held.get("planned_sep", 0.0) + paid}}, priced


def _worked_schedule_a(result: dict) -> dict:
    """The Schedule A inputs of a projection, which a move can change. A finished return has a state return to change with them."""
    sched = result.get("schedule_a")
    inputs = sched.get("inputs") if isinstance(sched, dict) and projected_start(result) else None
    return inputs if isinstance(inputs, dict) else {}


def _with_payments_made_early(result: dict, inputs: dict, deltas: dict) -> "tuple[dict, dict]":
    """A property tax bill, mortgage interest and state income tax paid this year. `reprice_outcomes` adds them to Schedule A, under its limits."""
    planned = {key: -deltas[key] for key in PAID_EARLY if key in deltas}
    if not planned:
        return inputs, deltas
    for key, paid in planned.items():
        if paid < 0:
            raise ScenarioError(f"This payment is a deduction, so `{key}` is below zero.")
    worked = _worked_schedule_a(result)
    if not worked:
        raise ScenarioError(SCHEDULE_A_NEEDED)
    if "mortgage_interest" in planned and not (worked.get("average_mortgage_balance") or 0) > 0:
        raise ScenarioError("Interest counts only up to a limit of the loan, and the projection does not hold `average_mortgage_balance`. Work "
                            "`schedule_a_inputs` again with it (/tax-project).")
    return ({**inputs, "held": {**inputs["held"], **{f"planned_{key}": paid for key, paid in planned.items()}, "needs_schedule_a": True}},
            {key: amount for key, amount in deltas.items() if key not in planned})


def _state_itemized_total(result: dict) -> float:
    """What the projection holds as the state's own itemized total."""
    return _known_amount(_get(result, "projected_state.inputs.state_itemized_deductions", default=None)) or 0.0


def _state_effect_alone(result: dict, profile: dict, tax_law: dict, year: int, filing_status: "str | None", rate_kwargs: dict, start: dict,
                        changes: dict) -> dict:
    """The state's own tax after these changes, with no federal limit or election in between.

    Where the projection holds no itemized total of the state, nobody knows if a payment or a gift counts there. It is taken as counted in full."""
    income = {key: amount for key, amount in changes.items() if key not in SCHEDULE_A_MOVES}
    itemized = {key: -changes[key] for key in SCHEDULE_A_MOVES if key in changes}
    if itemized and not _state_itemized_total(result):
        income["other_income"] = income.get("other_income", 0.0) - sum(itemized.values())
        itemized = {}
    moved, priced, _ = _net_by_term(result, start, income)
    moved, priced = _with_a_plan(result, moved, priced, tax_law, rate_kwargs["ss_wage_base"])
    before, after = compute_scenario(start, {}, **rate_kwargs), compute_scenario(moved, priced, **rate_kwargs)
    point = {**_merged_inputs(moved, priced), "held": start["held"]}
    return price_state_points(result, tax_law, year, filing_status, start, before, [(start, before), (point, after)], profile=profile,
                              itemized_moves=itemized)


def _require_tax_still_to_pay(result: dict, profile: dict, year: int, changes: dict, payment: float, state_effect: "Callable[[dict], dict]") -> None:
    """Refuse a payment of more state income tax than the projection leaves to pay: Publication 17 gives no deduction for it.

    `changes`: the others of the run that the state follows. A raise brings withholding of about its own tax. A pay cut may not lower it: the
    employer can withhold the same on the last paycheck, and the federal deduction here holds it too. `state_effect` prices the state's tax after some changes.
    Outside California no tax is held here, and only the user can say it (`STATE_TAX_QUESTION`)."""
    address = profile.get("address")
    code = address.get("state") if isinstance(address, dict) else None
    if code == "WA" and not _shares_residency(profile) or no_state_income_tax(profile, year):
        raise ScenarioError(f"{code} has no income tax to pay early. A payment to another state is priced with that state's own return.")
    start = result.get("projected_state")
    if not isinstance(start, dict) and code != "CA":
        return
    after, pay = state_effect(changes), state_effect({key: changes[key] for key in changes if key == "wages"})
    if not after["modeled"] or not isinstance(start, dict):
        raise ScenarioError("Nothing here shows how much state income tax is still to pay, so a payment cannot be priced with these changes. "
                            + " ".join(after["limitations"]))
    # A baseline saved before this answer was kept says nothing.
    if start.get("exemption_left_out", True):
        raise ScenarioError("The projection's California tax can read high, because it does not say that the exemption credits are counted. A payment "
                            "of tax that is not owed gives no deduction. Fetch last year's credits into last year's tax-law file (/tax-setup), "
                            "and save the projection again (/tax-project step 8).")
    paid = start["inputs"]
    withheld = paid["state_withholding"] + max(0, pay["points"][-1]["total_tax"] - start["tax"])
    left = after["points"][-1]["total_tax"] - withheld - paid["estimated_state_paid"]
    most = max(0, math.ceil(round(left, 2)))
    if payment > most:
        raise ScenarioError(f"With the other changes of this run, the projection shows {_money(most) if most else 'nothing'} of state income tax still to pay for "
                            f"the year. A larger payment has no reasonable basis, and it is not deductible (Publication 17). "
                            f"{'Enter that or less. ' if most else ''}If another move adds the tax, put both in one move."
                            + (" The pay cut is taken as leaving the state withholding as it is. If the employer will withhold less, put the cut and the new "
                               "withholding into the projection, save it again (/tax-project), and take it off this list, or it counts twice." if changes.get("wages", 0) < 0 else "")
                            + ("" if _state_itemized_total(result) or not set(SCHEDULE_A_MOVES) & set(changes) else
                               " The projection holds no California itemized total, so the other payments and gifts here are taken as saving "
                               "California tax in full. To see what they save, enter it (`forecast_overrides.state_itemized_deductions`)."))


def _require_room_under_the_minimum_tax(result: dict, before: dict, without_those: dict, after: dict, allowed: float) -> None:
    """Refuse a payment or a gift that the alternative minimum tax can take back.

    That tax takes no deduction for property tax or state income tax. The other changes move it too, so its new level is held to the most it can be: more income
    raises it by up to 42% (28%, and half as much again while its exemption shrinks), and what it does allow, a gift or mortgage interest
    (`allowed`), lowers it by at least 26%."""
    from agents.lib.projection.exposure import AMT_HELD
    room = _known_amount(result.get("minimum_tax_room"))
    if room is None:
        if AMT_HELD in (result["meta"].get("projection_notes") or []):
            raise ScenarioError("This projection was saved before it kept how close the alternative minimum tax is. Save it again "
                                "(/tax-project step 8).")
        return
    more_income = signed_agi(without_those) - signed_agi(before)
    # Less income can also shrink the cut of itemized deductions at the top rate, which the minimum tax does not have: only `allowed` counts.
    counted = min(allowed, max(0.0, before["taxable_income"] - without_those["taxable_income"] + more_income))
    rise = .42 * max(0.0, more_income) - .26 * counted
    if before["tax_before_credits"] - after["tax_before_credits"] + rise > room + .005:
        raise ScenarioError("The alternative minimum tax can take back a part of this saving: it takes no deduction for property tax or state income tax, and the "
                            f"regular tax is only {_money(room)} above it. Enter less, or project the year with the change and a new "
                            "`amt_projection` (/tax-project).")


def _over_the_gift_limit(room: float, already: float) -> ScenarioError:
    return ScenarioError(f"A cash gift can save tax on at most {_money(math.floor(room))}{' more' if already else ''} beside the standard "
                         "deduction this year. Enter that or less.")


def _with_a_gift(result: dict, inputs: dict, deltas: dict, tax_law: dict, year: int, filing_status: "str | None") -> "tuple[dict, dict]":
    """Price a cash gift, never off AGI. Beside the standard deduction it counts up to a yearly limit (IRC 170(p)).

    With worked Schedule A inputs, `reprice_outcomes` puts the whole gift there and weighs both sides."""
    if "cash_gift" not in deltas:
        return inputs, deltas
    gift, sched, worked, itemizes = -deltas["cash_gift"], result.get("schedule_a"), _worked_schedule_a(result), False
    if gift < 0:
        raise ScenarioError("A cash gift lowers taxable income, so `cash_gift` is below zero.")
    if isinstance(sched, dict) and sched.get("use_itemized") is not False and not line_13c_claimed(result):
        if not worked:
            raise ScenarioError(SCHEDULE_A_NEEDED)
        itemizes = True
    already = (_known_amount(worked.get("non_itemizer_charitable"))
               or _known_amount(_get(result, "form_1040.line_13c_charitable_non_itemizer", default=None)) or 0.0)
    fetched = _get(tax_law, "federal.charitable_non_itemizer", default=None)
    caps = fetched if isinstance(fetched, dict) else {}
    try:
        allowed = compute_charitable_non_itemizer(already + gift, str(filing_status), year, itemizes=False, amount=caps.get("amount"),
                                                  joint_amount=caps.get("joint_amount"))["allowed"]
    except ValueError as error:
        raise ScenarioError(f"A cash gift needs the fetched yearly limit: {redact(error)}") from None
    room = max(0.0, allowed - already)
    over, in_state = gift > room + .005, _state_itemized_total(result) > 0
    if over and not worked and not in_state:
        raise _over_the_gift_limit(room, already)
    counted, held = min(gift, room), inputs["held"]
    return ({**inputs, "schedule_1a_deduction": round(inputs["schedule_1a_deduction"] + counted, 2),
             "held": {**held, "planned_gift": gift, "planned_gift_beside_standard": counted, "gift_counts_in_state": in_state,
                      "needs_schedule_a": itemizes or over and not in_state or held.get("needs_schedule_a", False)}},
            {key: amount for key, amount in deltas.items() if key != "cash_gift"})


def build_report(result: dict, profile: dict, tax_law: dict, year: int, name: str,
                 deltas: dict, base_scenario: "dict | None",
                 today: datetime.date, in_state: "dict | None" = None) -> ScenarioReport:
    """`in_state`: the changes that the state follows, where it does not follow all of them."""
    from agents.lib.tax_computations.federal.rentals import rental_planning_block
    if rental_planning_block(profile, result):
        raise ScenarioError("Residential rental passive-loss limits and depreciation are not repriced by scenarios; recompute the return with revised inputs instead")
    filing_status = ((result.get("meta", {}) or {}).get("filing_status")
                     or profile.get("filing_status"))
    rate_kwargs = _rate_kwargs(profile, tax_law, filing_status, result)
    niit_gap = "" if rate_kwargs["niit_threshold"] else "the tax-law cache has no `federal.niit.threshold`"
    foreign = _foreign_income_gap(profile.get("flags") or {})
    if foreign:
        # MAGI adds back excluded foreign income, which the return's lines do not show.
        rate_kwargs["niit_threshold"], niit_gap = None, foreign
    base = resolve_base(result, base_scenario, year, filing_status)
    if base_scenario is not None and (base_scenario.get("projected") or {}).get("id") != (
            projected_start(result) or {}).get("id"):
        raise ScenarioError("The --base scenario did not start from this file: one of them is a projection, or the "
                            "projection has changed. Run the base scenario again from this file, then stack on it.")
    if base["anchor"] is not None:
        _require_the_same_deduction(base["anchor"], rate_kwargs["deduction"])
        if base["anchor"].get("ctc_refundable_limit") != rate_kwargs["ctc_refundable_limit"]:
            raise ScenarioError("The refund limit of the child credit has changed since the --base scenario was saved. "
                                "Re-run it from result.json, then stack on the new file.")
        version = base["anchor"].get("income_version")
        if type(version) is not int or version != SCENARIO_INCOME_VERSION:
            raise ScenarioError(
                "--base scenario uses an incompatible income calculation. "
                "Re-run it from result.json, then stack on the new file.")
    base_inputs = base["inputs"]
    original_inputs = base_inputs if base_scenario is None else extract_baseline_inputs(result)
    if base_inputs.get("social_security") is not None:
        read_tax_year(result, year)
    if base_scenario is not None and base_inputs.get("social_security") != original_inputs.get("social_security"):
        raise ScenarioError("The base scenario used different or missing Social Security evidence; "
                            "re-run it from result.json before stacking")
    # The stacked change is measured from the return, so what it holds comes
    # from the return and never from the saved file.
    base_inputs["held"] = original_inputs["held"]
    if base_scenario is not None and "short_term_gain" in {*deltas, *(d.get("key") for d in base["applied_deltas"])}:
        raise ScenarioError("A `short_term_gain` change is netted with every other sale of the year, so it cannot be stacked. "
                            "Give all the changes in one run, without --base.")
    if base_scenario is not None and PLAN_KEYS & {*deltas, *(d.get("key") for d in base["applied_deltas"])}:
        raise ScenarioError("A SEP-IRA or a solo 401(k) depends on the whole profit of the year, so it cannot be stacked. Give all the changes in "
                            "one run, without --base.")
    moved_inputs, priced_deltas, short_moved = _net_by_term(result, base_inputs, deltas)
    _require_room_in_the_profit(result, moved_inputs, priced_deltas, rate_kwargs["ss_wage_base"])
    moved_inputs, priced_deltas = _with_a_plan(result, moved_inputs, priced_deltas, tax_law, rate_kwargs["ss_wage_base"])
    if base_scenario is not None and set(SCHEDULE_A_MOVES) & {*deltas, *(d.get("key") for d in base["applied_deltas"])}:
        raise ScenarioError("A cash gift, a property tax or state income tax payment and mortgage interest have yearly limits, so they cannot be stacked. Give all the changes in one "
                            "run, without --base.")
    moved_inputs, priced_deltas = _with_payments_made_early(result, moved_inputs, priced_deltas)
    if "state_income_tax" in deltas:
        others = {key: amount for key, amount in (deltas if in_state is None else in_state).items() if key != "state_income_tax"}
        _require_tax_still_to_pay(result, profile, year, others, -deltas["state_income_tax"], lambda changes: _state_effect_alone(
            result, profile, tax_law, year, filing_status, rate_kwargs, original_inputs, changes))
    moved_inputs, priced_deltas = _with_a_gift(result, moved_inputs, priced_deltas, tax_law, year, filing_status)
    if (base_scenario is not None
            and base_inputs.get("schedule_1a_se_tips", 0)
            != original_inputs["schedule_1a_se_tips"]):
        raise ScenarioError("The base scenario used a different deducted SE-tip split; "
                            "re-run it from result.json before stacking")

    # Deltas are applied verbatim (no derived adjustments), so every delta is exactly
    # reversible when stacking. `qualified_dividends` is the qualified SPLIT of ordinary
    # dividends — it never changes gross on its own; the keystone clamps it to <=
    # ordinary. To add dividend income, raise `ordinary_dividends` (with an optional
    # `qualified_dividends` portion), mirroring 1040 lines 3b/3a.

    # Outcome of the immediate base (zero further delta) and of the new scenario.
    base_out = compute_scenario(base_inputs, {}, **rate_kwargs)
    scen_out = compute_scenario(moved_inputs, priced_deltas, **rate_kwargs)
    # The keystone's AGI for the return itself: the frame every held-deduction
    # check is measured in, which a stacked base has already moved away from.
    original_out = base_out if base_scenario is None else compute_scenario(original_inputs, {}, **rate_kwargs)
    return_agi = signed_agi(original_out)
    priced = [signed_agi(base_out), signed_agi(scen_out)]
    require_the_return(result, original_out)
    require_a_known_start(base_out)
    require_the_qbi_limit(scen_out)
    # AA23: Schedule A re-priced at each AGI where the return recorded what a
    # re-run needs. AGI does not depend on the deduction, so each side is
    # priced again at the AGI it already has; anywhere the re-run refuses,
    # both stay held and the disclosures below apply as before.
    (base_out, scen_out), repriced, held_notes = reprice_outcomes(
        result, rate_kwargs, return_agi,
        [(base_inputs, {}), (moved_inputs, priced_deltas)], [base_out, scen_out])
    if moved_inputs["held"].get("needs_schedule_a") and not repriced:
        raise ScenarioError(SCHEDULE_A_NEEDED)
    if set(SCHEDULE_A_MOVES) & set(deltas) and projected_start(result):
        others = {**moved_inputs, "held": {**moved_inputs["held"], **{f"planned_{key}": 0.0 for key in NO_AMT_DEDUCTION},
                                             # Beside the standard deduction a part of the gift saves nothing, and this run only finds what does.
                                             "gift_counts_in_state": True}}
        held_out = compute_scenario(others, priced_deltas, **rate_kwargs)
        [without], _, _ = reprice_outcomes(result, rate_kwargs, return_agi, [(others, priced_deltas)], [held_out])
        _require_room_under_the_minimum_tax(result, base_out, without, scen_out,
                                             -deltas.get("cash_gift", 0.0) - deltas.get("mortgage_interest", 0.0))
    # Binding caps can be re-priced only with confirmed donation classes.
    refuse_where_the_charity_cap_moves(result, return_agi, priced, repriced=repriced)

    resolved_inputs = _merged_inputs(moved_inputs, priced_deltas)
    added = max(0.0, round(resolved_inputs["other_income"] - original_inputs["other_income"] - short_moved, 2))
    invested = {**moved_inputs, "held": {**moved_inputs["held"], "net_investment_income":
                                         scen_out["net_investment_income"] + added}}
    niit_if_investment = round(compute_scenario(invested, priced_deltas, **rate_kwargs)["niit"] - scen_out["niit"], 2)

    # Anchor is constant across a stack: original result.json line 24 + the zero-delta
    # recompute of the ORIGINAL inputs. For base=result.json we establish it here.
    if base["anchor"] is None:
        line24 = _num(_get(result.get("form_1040", {}) or {}, "line_24_total_tax"), "line_24")
        anchor = {"line_24": round(line24, 2),
                  # Line 24 is before the refund of the child credit, and each total here is after it.
                  "baseline_recompute_total": round(base_out["total_federal_tax"] + base_out["ctc_refund"], 2),
                  "ctc_refundable_limit": rate_kwargs["ctc_refundable_limit"],
                  "income_version": SCENARIO_INCOME_VERSION,
                  "deduction": rate_kwargs["deduction"],
                  "schedule_a_repriced": repriced}
    else:
        anchor = base["anchor"]
        # A stack priced one way and extended the other mixes a re-priced
        # deduction with a held one in a single `line_24 + (base - anchor)`.
        if bool(anchor.get("schedule_a_repriced", False)) != repriced:
            raise ScenarioError(
                "The base scenario was priced with Schedule A "
                f"{'re-priced' if anchor.get('schedule_a_repriced') else 'held'}"
                f", and this change {'re-prices' if repriced else 'holds'} it: "
                "a stack must price its deduction one way throughout. Re-run "
                "the stack from result.json.")

    # Anchor BOTH the immediate base and the scenario to the original line 24 so the
    # rendered table is self-consistent for stacked runs (baseline + Δ == scenario).
    # For an unstacked run base_out == the zero-delta recompute, so base_anchored == line_24.
    base_anchored = round(anchor["line_24"]
                          + (base_out["total_federal_tax"] - anchor["baseline_recompute_total"]), 2)
    anchored = round(anchor["line_24"]
                     + (scen_out["total_federal_tax"] - anchor["baseline_recompute_total"]), 2)
    delta_income = round(scen_out["gross_income"] - base_out["gross_income"]
                         - (scen_out["taxable_ss"] - base_out["taxable_ss"]), 2)
    delta_tax = round(scen_out["total_federal_tax"] - base_out["total_federal_tax"], 2)
    diff = ScenarioDiff(
        delta_income=delta_income,
        delta_agi=round(signed_agi(scen_out) - signed_agi(base_out), 2),
        delta_taxable_income=round(scen_out["taxable_income"] - base_out["taxable_income"], 2),
        delta_total_tax=delta_tax,
        marginal_rate=(round(delta_tax / delta_income, 4) if delta_income else None),
        baseline_anchored_total_tax=base_anchored,
        anchored_scenario_total_tax=anchored,
        baseline_effective_rate=_eff_rate(base_anchored, base_out["agi"]),
        scenario_effective_rate=_eff_rate(anchored, scen_out["agi"]),
    )

    _, [agi_before, agi_after] = _return_frame(result, return_agi, priced)
    applied = list(base["applied_deltas"]) + [
        {"key": k, "amount": v} for k, v in deltas.items()
    ]
    state_effect = price_state_points(
        result, tax_law, year, filing_status, original_inputs, original_out,
        # A state reads the kind of income that changed: this part is a capital gain.
        # A gift stays below AGI, where every modeled state starts: only California's own itemized total can hold it.
        [(base_inputs, base_out), (_merged_inputs({**resolved_inputs, "held": base_inputs["held"], "schedule_1a_deduction": round(
            resolved_inputs["schedule_1a_deduction"] - moved_inputs["held"].get("planned_gift_beside_standard", 0.0), 2)}, {
            "other_income": -short_moved, "capital_gains": short_moved}), scen_out)], profile=profile,
        itemized_moves={key: -deltas[key] for key in SCHEDULE_A_MOVES if key in deltas})
    if base_scenario is not None:
        prior = base_scenario.get("state_effect") or {}
        if (prior.get("modeled", False) != state_effect["modeled"]
                or prior.get("fingerprint") != state_effect["fingerprint"]):
            raise ScenarioError("State evidence/law changed or was absent in the saved scenario; re-run the stack from result.json")
    if state_effect["modeled"]:
        state_delta = round(state_effect["points"][1]["anchored_total_tax"]
                            - state_effect["points"][0]["anchored_total_tax"], 2)
        state_effect["delta_total_tax"] = state_delta
        state_effect["combined_delta_tax"] = round(delta_tax + state_delta, 2)
        state_effect["combined_marginal_rate"] = (
            round((delta_tax + state_delta) / delta_income, 4) if delta_income else None)
    return ScenarioReport(
        schema="tax-scenario/v1", name=name, tax_year=year,
        created=today.isoformat(), base=base["base_label"], filing_status=filing_status,
        applied_deltas=applied, anchor=anchor, inputs=resolved_inputs,
        base_outcome=_outcome(base_out), scenario_outcome=_outcome(scen_out), diff=diff,
        salt_cap_may_move=(not repriced and salt_cap_may_move(
            result, tax_law, year, filing_status, return_agi, priced)),
        medical_floor_may_move=(not repriced and medical_floor_may_move(
            result, return_agi, priced)),
        schedule_a_repriced=repriced,
        schedule_a_held=held_notes,
        state_effect=state_effect, niit_modeled=not niit_gap, niit_gap=niit_gap,
        niit_if_investment_income=niit_if_investment,
        se_tax_if_pay_moves=_se_tax_if_pay_moves(resolved_inputs, rate_kwargs["ss_wage_base"]),
        projected=projected_start(result),
        savers_note=_savers_note(tax_law, filing_status, year, agi_before, agi_after, bool(foreign),
                                 original_inputs["held"].get("schedule_3_credits", 0.0)),
        savers_most=savers_credit_steps(tax_law, filing_status, year, agi_before, agi_after)[:2],
    )


def _report_to_dict(r: ScenarioReport) -> dict:
    return {
        "schema": r.schema, "name": r.name, "tax_year": r.tax_year, "created": r.created,
        "projected": r.projected, "base": r.base, "filing_status": r.filing_status, "applied_deltas": r.applied_deltas,
        "anchor": r.anchor, "inputs": r.inputs,
        "base_outcome": vars(r.base_outcome), "scenario_outcome": vars(r.scenario_outcome),
        "diff": vars(r.diff), "salt_cap_may_move": r.salt_cap_may_move,
        "medical_floor_may_move": r.medical_floor_may_move,
        "schedule_a_repriced": r.schedule_a_repriced,
        "schedule_a_held": r.schedule_a_held,
        "state_effect": r.state_effect,
        "niit_modeled": r.niit_modeled,
        "niit_if_investment_income": r.niit_if_investment_income,
        "se_tax_if_pay_moves": r.se_tax_if_pay_moves,
        "savers_note": r.savers_note,
    }


def _pct(v) -> str:
    return "—" if v is None else f"{v:.1%}"


def _known_amount(value) -> "float | None":
    """A finite number, or None — for a gate where unknown means say it."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        # A JSON integer past float range raises here rather than reading as inf.
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _known_non_negative(value) -> "float | None":
    """`_known_amount`, and not below zero: a negative tax or expense total is
    corrupt, and read as known it silenced the caveat it gates."""
    amount = _known_amount(value)
    return amount if amount is not None and amount >= 0 else None


def line_13c_claimed(result: dict) -> bool:
    """Whether the return claims §170(p)'s line-13c deduction, which only a
    standard-deduction filer can. It is the election the return actually
    made. Since AA23 `compute_schedule_a` weighs §170(p) in its own election,
    but a result.json written before that came from a by-hand tilt that could
    move a return to standard after `schedule_a.use_itemized` was recorded."""
    amount = _known_amount((result.get("form_1040", {}) or {}).get(
        "line_13c_charitable_non_itemizer"))
    return amount is not None and amount > 0


def signed_agi(outcome: dict) -> float:
    """Preserve losses when carrying an income change to Form 1040 line 11."""
    return round(outcome["gross_income"] - outcome["adjustments"], 2)


def _return_frame(result: dict, keystone_agi: float,
                  priced_agis: "list[float]") -> "tuple[float, list[float]]":
    """The return's own AGI, and each priced keystone AGI carried to it.

    The keystone models half the SE tax as its only adjustment, so its AGI
    sits off line 11 by every other line-10 adjustment — an IRA deduction, an
    HSA, student-loan interest. Its DIFFERENCES are right and its levels are
    not, so a priced AGI is line 11 plus how far the keystone moved from its
    recompute of the return itself, `keystone_agi`. Comparing levels dropped
    the caveat where it applied and showed it where it did not.
    """
    line_11 = _known_amount((result.get("form_1040", {}) or {}).get("line_11_agi"))
    anchor = keystone_agi if line_11 is None else line_11
    # Kept to the cent: float residue (-60,000 + 60,000.000000000007) would
    # otherwise read as an AGI above zero at the gates that floor it there.
    return round(anchor, 2), [round(anchor + (a - keystone_agi), 2) for a in priced_agis]


def _held_deduction_may_move(result: dict, keystone_agi: float,
                             priced_agis: "list[float]",
                             deduction_at: "Callable[[float], float] | None",
                             *, floor_at_zero: bool = False) -> bool:
    """Whether a deduction the keystone holds at the return's can move anywhere
    a report prices: the shape both gates below share, each passing only
    `deduction_at`, the deduction at an AGI in the return's frame, or None
    where the return does not record enough to price it. Anything not known
    is True:

    - no `schedule_a`: the standard deduction, since the template includes
      the section only for an itemizer or a margin within $500, with nothing
      to price, so only a lower AGI can matter, by growing a deduction until
      itemizing wins;
    - a return with the section that took the standard deduction, or claims
      line 13c: the same, priced — only where the deduction would rise;
    - an itemizer: wherever the deduction differs from the return's.
    """
    return_agi, in_play = _return_frame(result, keystone_agi, priced_agis)
    if floor_at_zero:
        # A deduction measured on max(0, AGI) sees no move that stays at or
        # below zero, even where the return does not record enough to price it.
        return_agi, in_play = max(0.0, return_agi), [max(0.0, a) for a in in_play]
    lower = any(a < return_agi for a in in_play)
    sched = result.get("schedule_a")
    if not isinstance(sched, dict):
        return lower
    standard = sched.get("use_itemized") is False or line_13c_claimed(result)
    if deduction_at is None:
        return lower if standard else any(a != return_agi for a in in_play)
    at_return = deduction_at(return_agi)
    elsewhere = [deduction_at(a) for a in in_play]
    if standard:
        return any(d > at_return for d in elsewhere)
    return any(d != at_return for d in elsewhere)


def salt_cap_may_move(result: dict, tax_law: dict, tax_year: int,
                      filing_status: "str | None", keystone_agi: float,
                      priced_agis: "list[float]") -> bool:
    """Whether §164(b)(7)(B) can move the return's SALT deduction anywhere a
    report prices — the gate on `salt_phasedown_caveat`.

    It asks whether min(tax, cap) changes, not whether MAGI crosses the
    threshold: a cap at the floor throughout, or above the tax throughout,
    moves nothing however far MAGI goes. MAGI is an AGI in the return's frame
    plus its own add-back, `modified_agi` less line 11; the amount is the
    cache's, as the return used, or the statute's where the cache has none.
    Everything else is `_held_deduction_may_move`.
    """
    mfs = _full_status_key(filing_status, "SALT caveat") == "mfs"
    if not salt.phasedown_applies(tax_year):
        return False
    sched = result.get("schedule_a")
    sched = sched if isinstance(sched, dict) else {}
    salt_total = _known_non_negative(sched.get("salt_before_cap"))
    magi = _known_amount(sched.get("modified_agi"))
    line_11 = _known_amount((result.get("form_1040", {}) or {}).get("line_11_agi"))
    cfg = ((tax_law.get("federal", {}) or {}).get("salt_cap") or {})
    base = (_known_non_negative(cfg.get("mfs_amount" if mfs else "amount"))
            if isinstance(cfg, dict) else None)
    deduction_at: "Callable[[float], float] | None" = None
    if salt_total is not None and magi is not None and line_11 is not None:
        tax, added_back = salt_total, magi - line_11

        def salt_deduction(agi: float) -> float:
            return min(tax, salt.salt_cap(tax_year, mfs, base, agi + added_back))
        deduction_at = salt_deduction
    return _held_deduction_may_move(result, keystone_agi, priced_agis, deduction_at)


def medical_floor_may_move(result: dict, keystone_agi: float,
                           priced_agis: "list[float]") -> bool:
    """Whether the medical-expense floor, a share of AGI, can move the
    return's deduction anywhere a report prices — the gate on
    `medical_floor_caveat`.

    The keystone holds the return's line 12, and the part of Schedule A that
    moves with AGI in EVERY year is the medical floor: a delta that raises AGI
    shrinks the deduction and one that lowers it grows it. Priced on the gross
    `compute_schedule_a` records, by the engine's own rule. Everything else is
    `_held_deduction_may_move`.
    """
    sched = result.get("schedule_a")
    expenses = (_known_non_negative(sched.get("medical_expenses"))
                if isinstance(sched, dict) else None)
    deduction_at: "Callable[[float], float] | None" = None
    if expenses is not None:
        gross = expenses

        def medical_deduction(agi: float) -> float:
            return _medical_deductible(gross, agi)
        deduction_at = medical_deduction
    return _held_deduction_may_move(result, keystone_agi, priced_agis, deduction_at,
                                    floor_at_zero=True)


def reprice_outcomes(result: dict, rate_kwargs: dict, keystone_agi: float,
                     runs: "list[tuple[dict, dict]]", held: "list[dict]",
                     ) -> "tuple[list[dict], bool, list[str]]":
    """Price complete Schedule A inputs at every run's AGI, or hold all runs.

    Provisional QBI is computed before the §68 haircut, then final QBI is
    recomputed after it. An election change uses the recorded standard side
    rather than carrying an itemizer's offset into it. Legacy offsets whose
    regime cannot be identified still refuse a flip. Binding charitable caps
    require explicit confirmation of the engine's donation classifications.
    """
    sched = result.get("schedule_a")
    if not isinstance(sched, dict):
        return held, False, []
    inputs = sched.get("inputs")
    if not isinstance(inputs, dict):
        return held, False, []
    meta = result.get("meta", {}) or {}
    if (inputs.get("tax_year") != meta.get("tax_year")
            or _full_status_key(inputs.get("filing_status"), "Schedule A")
            != _full_status_key(meta.get("filing_status"), "return")):
        raise ScenarioError("Schedule A inputs must match the return's year and filing status")
    if (sched.get("charitable_carryforward", 0)
            and sched.get("charitable_limits_confirmed") is not True):
        return held, False, []
    brackets = rate_kwargs["brackets"]
    top = max(brackets, key=lambda b: b.get("rate", 0), default=None)
    top_min = _known_amount(top.get("min")) if isinstance(top, dict) else None
    if top_min is None:
        return held, False, []
    f = result.get("form_1040", {}) or {}
    line_12 = return_deduction(result)
    line_13c = _known_amount(f.get("line_13c_charitable_non_itemizer")) or 0.0
    return_agi, _ = _return_frame(result, keystone_agi, [])
    charity = inputs.get("non_itemizer_charitable")
    if charity is None and line_13c > 0:
        charity = line_13c

    def deductions(out: dict) -> tuple[float, float]:
        if (not out["use_itemized"] and inputs.get("charitable_cash")
                and out["non_itemizer_charitable_weighed"] is None):
            raise ScenarioError("A standard-deduction outcome needs the provisional §170(p) "
                                "amount; re-run /tax-compute to record it in Schedule A inputs.")
        return (out["itemized_total"] if out["use_itemized"] else out["standard_deduction"],
                0.0 if out["use_itemized"] else
                (out["non_itemizer_charitable_weighed"] or 0.0))

    def at(income: dict, delta: dict, raw: dict, offset: float = 0.0,
           regime: "bool | None" = None) -> tuple[dict, dict, float]:
        # The same cent-rounded frame the report and its gates use: float
        # residue here could buy a one-cent medical deduction and flip the election.
        agi = _return_frame(result, keystone_agi, [signed_agi(raw)])[1][0]
        # A planned gift counts on both sides of the election, beside the gifts of the return.
        gift, *early = (income["held"].get(f"planned_{key}", 0.0) for key in ("gift", *PAID_EARLY))
        counted = income["held"].get("planned_gift_beside_standard", 0.0)
        given = (charity or 0.0) + counted if gift else charity
        own = {**inputs, **{key: _coerce_numeric(inputs.get(key), default=0) + more
                            for key, more in zip(("charitable_cash", "real_estate_taxes", "mortgage_interest", "state_local_income_taxes"),
                                                 (gift, *early), strict=True) if more}}
        unreduced = rerun_schedule_a(own, agi, top_bracket_income=0.0,
                                    non_itemizer_charitable=given)
        # Beside the standard deduction, a limit of Schedule A that the planned gift passes changes nothing.
        if (unreduced["charitable_carryforward"] and (unreduced["use_itemized"] or not gift)
                and sched.get("charitable_limits_confirmed") is not True):
            raise ScenarioError("The projected charitable cap binds; confirm public-charity "
                                "cash and appreciated-property noncash gifts with /tax-compute.")
        d, c = deductions(unreduced)
        # The normalized input bundles lines 13b and 13c. Replace only 13c;
        # retain explicit below-AGI deltas once, in the caller's delta dict.
        below = _coerce_numeric(income.get("schedule_1a_deduction"), default=0) - line_13c - counted
        provisional = compute_scenario(
            {**income, "schedule_1a_deduction": below + c}, delta,
            **{**rate_kwargs, "deduction": d + (offset if regime == unreduced["use_itemized"] else 0)})
        base = max(0.0, agi - provisional["qbi_deduction"] - below
                   - _coerce_numeric(delta.get("schedule_1a_deduction"), default=0) - top_min)
        out = rerun_schedule_a(own, agi, top_bracket_income=base,
                              non_itemizer_charitable=given)
        d, c = deductions(out)
        if (gift or any(early)) and out["use_itemized"] != regime and _full_status_key(meta.get("filing_status"), "return") == "mfs":
            raise ScenarioError("This move changes the choice between the standard deduction and itemizing, and a married person who files "
                                "separately must make the same choice as the spouse. Work out both returns with it (/tax-project).")
        if not out["use_itemized"] and counted < gift and not income["held"]["gift_counts_in_state"]:
            raise _over_the_gift_limit(counted, charity or 0.0)
        if regime is not None and out["use_itemized"] != regime and offset != 0:
            raise ValueError("an unclassified line-12 offset cannot cross the election")
        applied = d + (offset if out["use_itemized"] == regime else 0.0)
        computed = compute_scenario(
            {**income, "schedule_1a_deduction": below + c}, delta,
            **{**rate_kwargs, "deduction": applied})
        return computed, out, d

    try:
        baseline_inputs = extract_baseline_inputs(result)
        raw_base = compute_scenario(baseline_inputs, {}, **rate_kwargs)
        _, original, original_d = at(baseline_inputs, {}, raw_base)
        offset = round(line_12 - original_d, 2)
        regime = original["use_itemized"]
        priced = [at(i, d, raw, offset, regime)
                  for (i, d), raw in zip(runs, held)]
    except ValueError:
        return held, False, []
    notes = list(dict.fromkeys(n for _, out, _ in priced for n in out["rerun_notes"]))
    return [out for out, _, _ in priced], True, notes


def schedule_a_caveat(repriced: bool, held_notes: "list[str]") -> "list[str]":
    """The deduction bullet the three re-pricing reports (/tax-scenario,
    /tax-roth-convert, /tax-harvest) print: re-priced
    from Schedule A's recorded inputs, with what that still held, or the
    return's line 12 held throughout."""
    if not repriced:
        return ["- The deduction is the return's own line 12, standard or "
                "itemized, held at the baseline."]
    return (["- The deduction is the return's own line 12, re-priced at each "
             "AGI from the inputs its Schedule A recorded: the medical floor, "
             "the SALT phasedown and confirmed charitable AGI caps "
             "(as gifts to public charities, as the return computed them) "
             "move with it, including the itemize-or-standard election and the "
             "top-bracket haircut. Legacy inputs that cannot price a change stay held."]
            + [f"- {note}" for note in held_notes])


def refuse_where_the_charity_cap_moves(result: dict, keystone_agi: float,
                                       priced_agis: "list[float]", *, repriced: bool = False) -> None:
    """Refuse wherever a charitable deduction capped at a share of AGI moves.

    §170(b) caps a gift at a share of AGI, and a carryforward above zero is the
    cap binding. Any priced AGI other than the return's moves that cap, unless
    both sit at or below 0, where every cap is 0. The keystone holds the
    deduction, so the figure reads high whichever way AGI goes: a lower AGI allows less of the gift, so a saving is smaller than
    shown, and a higher one allows more, so a cost is. Over-stating is
    AGENTS.md §4's hard error, which no caveat may stand in for, and pricing it
    needs the split between cash and appreciated gifts that the return does
    not record. So it stops.
    """
    sched = result.get("schedule_a")
    if not isinstance(sched, dict) or sched.get("charitable_carryforward") is None:
        return
    carry = sched["charitable_carryforward"]
    if (isinstance(carry, bool) or not isinstance(carry, (int, float))
            or not math.isfinite(carry) or carry < 0):
        raise ScenarioError(
            "result.json schedule_a.charitable_carryforward must be a finite, "
            f"non-negative number, got {type(carry).__name__}")
    if carry == 0 or (repriced and sched.get("charitable_limits_confirmed") is True):
        return
    return_agi, in_play = _return_frame(result, keystone_agi, priced_agis)
    # compute_schedule_a caps on max(0, AGI): at or below 0 every cap is 0,
    # so a change that stays there moves nothing.
    if any(max(0.0, a) != max(0.0, return_agi) for a in in_play):
        raise ScenarioError(
            "The return's charitable deduction is capped at a share of AGI "
            "(schedule_a.charitable_carryforward is above zero), and this change "
            "moves AGI and with it the cap. The planning tools hold the "
            "deduction, so the figure would read high. Price the change on the "
            "return itself with /tax-compute.")


def medical_floor_sentence(effect: str) -> str:
    """The one wording of the medical-floor caveat: the three reports print it
    as a bullet, and /tax-ptet as a note. /tax-ptet's own sentence dropped the
    "If you itemize" and read as a statement of fact on a standard return."""
    return ("If you itemize, your medical-expense deduction is held at the "
            "baseline: its floor is a share of AGI, and that is not re-computed "
            f"here, so {effect} The filed /tax-compute return applies it exactly.")


def medical_floor_caveat(may_move: bool, effect: str) -> "list[str]":
    """The caveat a `compute_scenario` report owes wherever the medical floor
    can move the deduction; `medical_floor_may_move` decides where. Held
    without a word until AA20."""
    return [f"- {medical_floor_sentence(effect)}"] if may_move else []


def salt_phasedown_caveat(may_move: bool, effect: str) -> "list[str]":
    """The caveat a `compute_scenario` report owes wherever §164(b)(7)(B) can
    move the SALT cap; `salt_cap_may_move` decides where.

    The keystone holds deductions at the baseline, and since AA16 the return's
    cap moves with modified AGI, so a delta that raises it can cost more than
    the keystone says and one that lowers it can save more. Both under-state,
    which AGENTS.md §4 lets degrade with a banner and not in silence. Where
    the cap cannot move it would describe nothing, and a caveat about nothing
    teaches a reader to skip the ones that are real.
    """
    if not may_move:
        return []
    return ["- If you itemize, your SALT cap is held at the baseline: "
            "§164(b)(7)(B) lowers it as modified AGI rises past the year's "
            f"threshold, and that is not re-computed here, so {effect} The "
            "filed /tax-compute return applies it exactly."]


def _require_one_deferral_limit(name: str, changes: dict, move: dict, tax_law: dict, solo: "dict[str, float]", at_jobs: float) -> None:
    """The deferral limit belongs to the person, over every job and plan of the year (IRC 402(g)).

    The extra from age 50 starts where the normal limit is used up, and what another job took over that limit comes off it.
    `solo` is what the projection already holds in this plan, and `at_jobs` what it was told: the higher answer counts."""
    deferral, extra = (-changes.get(key, 0.0) for key in ("solo_deferral", "solo_catch_up"))
    elsewhere, age = move.get("deferrals_elsewhere"), move.get("owner_age")
    if isinstance(elsewhere, bool) or not isinstance(elsewhere, (int, float)) or not math.isfinite(elsewhere) or elsewhere < 0:
        raise ScenarioError(f"{name}: say in `deferrals_elsewhere` what the owner puts this year into the {JOB_PLANS} of every job, "
                            "Roth money and what is still planned too, 0 if none. All of it shares one limit.")
    elsewhere = max(elsewhere, at_jobs)
    limits = _get(tax_law, "federal.retirement_401k", default=None) or {}
    elective = _known_amount(limits.get("elective_deferral"))
    if not elective:
        return  # the pricing names the missing limit, on this row only
    normal = max(0.0, elective - elsewhere - solo["deferral"])
    if deferral > normal + .005:
        raise ScenarioError(f"{name}: the deferral can be at most {_money(math.floor(normal))} after what the owner puts into the plans of "
                            "other jobs and has already paid into this one.")
    if "solo_catch_up" not in changes:
        return
    if isinstance(age, bool) or not isinstance(age, int) or not 0 < age < 120:
        raise ScenarioError(f"{name}: say in `owner_age` how old the owner is on December 31, a whole number: the extra deferral depends on it.")
    if deferral < normal - .005:
        raise ScenarioError(f"{name}: fill `solo_deferral` first, up to the normal limit of {_money(elective)} over every job. The extra "
                            "deferral starts after it.")
    limit = _known_amount(limits.get("catch_up_50_plus")) if age >= 50 else 0.0
    if 60 <= age <= 63:
        limit = _known_amount(limits.get("catch_up_60_63")) or limit
    if limit is None:
        return  # the same
    room = max(0.0, limit - max(0.0, elsewhere + solo["deferral"] - elective) - solo["catch_up"])
    if extra > room + .005:
        raise ScenarioError(f"{name}: the extra deferral can be at most {_money(math.floor(room))} at this age, after what the owner puts "
                            "into the plans of other jobs and has already paid into this one.")


def _read_move(move, year: int, today: datetime.date, from_projection: bool, tax_law: dict, given: float, solo: "dict[str, float]",
               at_jobs: float, state_total: float) -> dict:
    """One move of a year-end report, checked. What is not known stays not known."""
    if not isinstance(move, dict) or not isinstance(move.get("name"), str) or not move["name"].strip():
        raise ScenarioError("Each move needs a name, in words.")
    name = redact(move["name"])
    unknown = set(move) - MOVE_KEYS
    if unknown:
        raise ScenarioError(f"{name}: unknown key {', '.join(sorted(map(redact, unknown)))}. Use {', '.join(sorted(MOVE_KEYS))}.")
    changes = move.get("changes")
    if not isinstance(changes, dict):
        raise ScenarioError(f"{name}: `changes` must hold KEY: AMOUNT pairs, or be empty when the tax does not change.")
    try:
        by = datetime.date.fromisoformat(move["by"])
    except (KeyError, TypeError, ValueError):
        raise ScenarioError(f"{name}: `by` must be the last day to act, as YYYY-MM-DD.") from None
    if by < today:
        raise ScenarioError(f"{name}: its last day, {by}, has passed.")
    if DEFERRAL_KEYS & set(changes) and move.get("deferral_choice") not in DEFERRAL_CHOICES:
        raise ScenarioError(f"{name}: say in `deferral_choice` when the owner chooses the deferral: `made` if it is done in writing this "
                            "year, `by_december_31` for a plan that is open or opens this year, or `plan_opens_next_year`. Only a new plan "
                            "opened after the year can take the choice later, until the filing deadline with no extension.")
    if DEFERRAL_KEYS & set(changes) and move["deferral_choice"] == "plan_opens_next_year" and any(solo.values()):
        raise ScenarioError(f"{name}: `plan_opens_next_year` is for a new plan, and the projection already holds money in this one "
                            f"(`solo_401k_paid`). Its deferral must be chosen by December 31, {year}: enter `made` or `by_december_31`.")
    # The filing deadline; the extended one for what a business pays. The deferral goes first: it sets the day of a move with both.
    later_days = {"deduction": (4, 15), "sep_ira": (10, 15), "solo_deferral": (4, 15), "solo_catch_up": (4, 15),
                  "solo_employer": (10, 15)}
    late = next((key for key in later_days if key in changes), "")
    if late and len(changes) > 1 and not set(changes) <= SOLO_KEYS:
        raise ScenarioError(f"{name}: a `{late}` has a later last day than other changes. Give it a move of its own.")
    this_year = not late or late in DEFERRAL_KEYS and move["deferral_choice"] == "by_december_31"
    last = datetime.date(year, 12, 31) if this_year else next_business_day(datetime.date(year + 1, *later_days[late]))
    if changes and by > last:
        raise ScenarioError(f"{name}: a move after {last} does not count for {year}.")
    if not isinstance(move.get("later"), str) or not move["later"].strip():
        raise ScenarioError(f"{name}: `later` must say what the move does to the tax of later years.")
    missing, follows = move.get("missing", []), move.get("state_follows", True)
    if not isinstance(missing, list) or not all(isinstance(item, str) and item.strip() for item in missing):
        raise ScenarioError(f"{name}: `missing` must list what is still not known, in words.")
    if not isinstance(follows, bool):
        raise ScenarioError(f"{name}: `state_follows` must be true or false.")
    for key, amount in [*changes.items(), *([("cash", move["cash"])] if "cash" in move else [])]:
        if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount):
            raise ScenarioError(f"{name}: {redact(key)} must be a number.")
    if late and max(changes.values()) > 0:
        raise ScenarioError(f"{name}: a deduction lowers income, so its amount is below zero.")
    if late and "state_follows" not in move:
        raise ScenarioError(f"{name}: say in `state_follows` if the state allows this deduction. California does not allow an HSA, "
                            "and it allows a SEP-IRA and a solo 401(k).")
    if changes.get("self_employment_net", 0) < 0 and "state_follows" not in move:
        raise ScenarioError(f"{name}: say in `state_follows` if the state allows this cost in full this year. Equipment written off "
                            "at once can save less there: California has no bonus depreciation and a lower limit.")
    cost = set(changes) == {"self_employment_net"} and changes["self_employment_net"] < 0
    if not follows and not late and not cost:
        raise ScenarioError(f"{name}: only a deduction or a business cost can have `state_follows` false.")
    if "sep_confirmed" in move and "sep_ira" not in changes:
        raise ScenarioError(f"{name}: `sep_confirmed` belongs to a `sep_ira` move only.")
    if "gift_is_new" in move and "cash_gift" not in changes:
        raise ScenarioError(f"{name}: `gift_is_new` belongs to a `cash_gift` move only.")
    for key, question in CONFIRMED.items():
        if f"{key}_confirmed" in move and key not in changes:
            raise ScenarioError(f"{name}: `{key}_confirmed` belongs to a `{key}` move only.")
        if key in changes and move.get(f"{key}_confirmed") is not True:
            missing = [*missing, question]
    if "cash_gift" in changes and (given or state_total) and move.get("gift_is_new") is not True:
        holds = " or ".join([*([f"the {_money(given)} of gifts"] if given else []),
                             *([f"the {_money(state_total)} of state itemized deductions"] if state_total else [])])
        missing = [*missing, f"confirm that this gift is not in {holds} that the start already holds: the same gift would count twice here"]
    paid = SEP_PAID if from_projection else SEP_NOT_PAID
    if "sep_ira" in changes and move.get("sep_confirmed") is not True:
        missing = [*missing, SEP_QUESTION.format(paid=paid)]
    if not SOLO_KEYS & set(changes) and set(SOLO_ANSWERS) & set(move):
        raise ScenarioError(f"{name}: {', '.join(f'`{key}`' for key in SOLO_ANSWERS)} belong to a solo 401(k) move only.")
    if DEFERRAL_KEYS & set(changes):
        _require_one_deferral_limit(name, changes, move, tax_law, solo, at_jobs)
    if SOLO_KEYS & set(changes) and move.get("solo_confirmed") is not True:
        missing = [*missing, SOLO_QUESTION.format(solo=SOLO_PAID if from_projection else SOLO_NOT_PAID, paid=paid.replace("into it", "into a SEP-IRA"))]
    # A deduction above the line lowers ordinary income, like a smaller IRA distribution.
    tokens = [f"{'ira_distribution' if key == 'deduction' else key}={amount!r}" for key, amount in changes.items()]
    return {"name": name, "by": by.isoformat(), "cash": move.get("cash"), "later": redact(move["later"]),
            "missing": [redact(item) for item in missing], "state_follows": follows,
            "is_deduction": bool(late), "changes": parse_deltas(tokens) if tokens else {},
            "answers": {key: move[key] for key in ANSWERS if _is_plain_answer(move.get(key))}}


def _is_plain_answer(value) -> bool:
    """Yes or no, an age or an amount, or a known choice. Free text can hold private data, so the page does not keep it."""
    if isinstance(value, str):
        return value in DEFERRAL_CHOICES
    return isinstance(value, bool) or isinstance(value, (int, float)) and 0 <= value < 1_000_000


def _add_changes(moves: "list[dict]") -> dict:
    total: dict = {}
    for move in moves:
        for key, amount in move["changes"].items():
            total[key] = round(total.get(key, 0) + amount, 2)
    return total


def _price_moves(moves: "list[dict]", price, tax_free: str, pension: bool) -> dict:
    """Federal and state tax of these moves together. No state price leaves the total open.

    `tax_free` says why there is no state income tax, when there is none. `pension`: New York would
    read a deduction, which this module prices as a smaller IRA distribution, as a smaller pension."""
    out: dict = {"federal": 0.0, "state": 0.0, "total": 0.0, "problem": "", "state_notes": [], "notes": [], "savers_most": None, "agi_change": 0.0,
                 "household_change": 0.0}
    if not any(move["changes"] for move in moves):
        return out
    unknown = {"federal": None, "state": None, "total": None}
    if pension and any(move["is_deduction"] and move["state_follows"] for move in moves):
        return out | unknown | {"problem": "New York's pension exclusion would move with this deduction. Work it out with "
                                           "/tax-compute on a copy of the return."}
    in_state = _add_changes([move for move in moves if move["state_follows"]])
    try:
        whole, followed = price(_add_changes(moves), in_state), price(in_state, None)
    except (ScenarioError, ProjectionError, ValueError) as e:
        return out | unknown | {"problem": redact(e)}
    out["federal"], out["notes"], out["savers_most"] = whole.diff.delta_total_tax, _open_points(whole), whole.savers_most
    out["agi_change"] = whole.diff.delta_agi
    # Household income counts all of the Social Security, so a part that only becomes taxable changes nothing.
    out["household_change"] = round(whole.diff.delta_agi - (whole.scenario_outcome.taxable_ss - whole.base_outcome.taxable_ss), 2)
    state = followed.state_effect
    if tax_free:
        out["state_notes"] = [tax_free]
    elif in_state:
        out["state_notes"] = state.get("limitations", [])
        out["state"] = state["delta_total_tax"] if state["modeled"] else None
    out["total"] = None if out["state"] is None else round(out["federal"] + out["state"], 2)
    return out


NOT_COUNTED = ("The alternative minimum tax, Medicare premiums, the earned income credit, the credit for savers (Form 8880) and other "
               "credits. The child credit and its refund are counted.")


def move_pricer(result: dict, profile: dict, tax_law: dict, year: int, today: datetime.date):
    """Prices a list of moves together from this return or saved projection. A move is `changes`, `state_follows` and `is_deduction`."""
    return_deduction(result)  # the template has no pay, so no move is ever priced from it and each one would show 0

    def price(changes: dict, in_state: "dict | None") -> ScenarioReport:
        return build_report(result, profile, tax_law, year, "year-end", changes, None, today, in_state)
    tax_free, pension = no_state_income_tax(profile, year), _ny_pension(result)
    return lambda moves: _price_moves(moves, price, tax_free, pension)


def _page_notes(start: ScenarioReport, moves: "list[dict]", has_plan: bool, year: int, has_deferral: bool = False) -> "list[str]":
    """What this start or this list of moves can make wrong, beside the engine's own notes."""
    notes = [f"- {NOT_COUNTED}"]
    if start.inputs["schedule_1a_deduction"]:
        notes += ["- The deductions for seniors, tips, overtime and car loans stay as they are. A move that raises income can "
                  "shrink them, so it can cost more than shown."]
    if start.inputs["capital_gains"] > 0 and start.inputs["held"]["short_term_gain"] > 0 and any(
            move["changes"].get("capital_gains", 0) < 0 for move in moves):
        notes += ["- A loss entered as `capital_gains` is a long-term loss, so it comes off the long-term gain first. A short-term "
                  "loss can save more: enter that part as `short_term_gain`."]
    if any("cash_gift" in move["changes"] for move in moves):
        notes += [GIFT_NOTE]
    notes += [note for key, note in EARLY_NOTES.items() if any(key in move["changes"] for move in moves)]
    deadline = next_business_day(datetime.date(year + 1, 4, 15)).isoformat()
    if any(move["changes"] and move["by"] > deadline for move in moves):
        notes += [f"- **A day after {deadline} needs an extension.** File it by {deadline}. Without it, the money must be paid by that day too, "
                  "or the saving is lost."]
    if (has_deferral or any(DEFERRAL_KEYS & set(move["changes"]) for move in moves)) and any(move["changes"].get("wages", 0) < 0 for move in moves):
        notes += ["- **A pay cut stands beside a deferral into a solo 401(k).** If it is the same person's 401(k) at a job, both use the same limit: "
                  "`deferrals_elsewhere` must hold that money too, and what is already paid counts, or this page shows too much saving."]
    if any(PLAN_KEYS & set(move["changes"]) or has_plan and move["is_deduction"] for move in moves):
        notes += ["- **A SEP-IRA or a solo 401(k) counts as a plan at work.** Beside a deduction for a traditional IRA, on this list or already in the "
                  "figures, work out the deductible part of that IRA again: it can shrink to nothing."]
    if any(move["is_deduction"] and not PLAN_KEYS & set(move["changes"]) for move in moves) and any(sum(move["changes"].values()) > 0 for move in moves):
        notes += ["- **A deduction stands beside a move that raises income.** An IRA deduction can shrink at the higher income. "
                  "Work out its deductible part again at the combined income before you rely on the last row."]
    return notes


def build_year_end(result: dict, profile: dict, tax_law: dict, year: int, moves: "list[dict]",
                   today: datetime.date) -> dict:
    """Price each move alone and all of them together, with the engine of a single scenario.

    Moves change each other's tax, so the total is a run of its own and never a sum.
    """
    # The start can hold a gift on line 13c, or only in the Schedule A that it was weighed against.
    given = max(_known_amount(_get(result, path, default=None)) or 0.0 for path in (
        "form_1040.line_13c_charitable_non_itemizer", "schedule_a.inputs.charitable_cash"))
    solo = _solo_paid(result)
    read = [_read_move(move, year, today, projected_start(result) is not None, tax_law, given, solo, _deferred_at_jobs(result),
                       _state_itemized_total(result)) for move in moves]
    if not read:
        raise ScenarioError("No moves given.")
    if sum(bool(DEFERRAL_KEYS & set(move["changes"])) for move in read) > 1:
        raise ScenarioError("Enter the whole deferral into the solo 401(k) as one move: it has one yearly limit.")
    names = [move["name"] for move in read]
    if len(set(names)) < len(names):
        raise ScenarioError("Two moves have the same name, or one is listed twice.")

    start = build_report(result, profile, tax_law, year, "year-end", {}, None, today)
    price = move_pricer(result, profile, tax_law, year, today)
    rows = []
    for move in read:
        priced = price([move])
        rows.append(move | priced | {"ready": priced["total"] is not None and not move["missing"]})
    together = price(read)
    cash = [move["cash"] for move in read]
    together["cash"] = None if None in cash else round(sum(cash), 2)
    rows.sort(key=lambda row: (row["total"] is None, row["total"] or 0))
    return {"schema": YEAR_END_SCHEMA, "tax_year": year, "created": today.isoformat(), "projected": projected_start(result),
            "state": start.state_effect.get("state") or "", "start_federal_tax": start.anchor["line_24"],
            "start_agi": _known_amount(_get(result, "form_1040.line_11_agi", default=None)),
            "start_household_income": _household_income(result),
            # A projection has no line 2a: no answer is not a zero.
            "exempt_interest_known": _known_amount(_get(result, "form_1040.line_2a_tax_exempt_interest", default=None)) is not None,
            "dependent_income_known": _dependent_income(result) is not None,
            "health_credit": health_credit_facts(profile, tax_law, year), "moves": rows, "together": together, "notes": _page_notes(
                start, read, bool(_known_amount(_get(result, "schedule_se.schedule_1_line_16_retirement", default=None))),
                year, bool(solo["deferral"] or solo["catch_up"]))}


def health_credit_facts(profile: dict, tax_law: dict, year: int) -> "dict | None":
    """The income where the premium tax credit ends, None for a household that needs no Form 8962.

    IRC 36B(c)(1): no credit above 400% of the poverty line. The years 2021 to 2025 had no such end, 36B(c)(1)(E). `limit` is None in those
    years and when the file has no poverty lines."""
    from agents.lib.capabilities import CapabilityError, _form_8962_required
    from agents.lib.return_builder import POVERTY_LINES, confirmed_dependents, poverty_region

    try:
        if not _form_8962_required(profile.get("flags") or {}):
            return None
    except CapabilityError as exc:
        raise ScenarioError(str(exc)) from None
    try:
        dependents = confirmed_dependents(profile.get("dependents") or [])
        people = 1 + (_normalize_filing_status(profile.get("filing_status")) == "MFJ") + dependents
    except ValueError as exc:
        raise ScenarioError(str(exc)) from None
    table = _get(tax_law, f"{POVERTY_LINES}.{poverty_region(profile)}", default=None) or {}
    rows, more = table.get("rows") or [], table.get("each_additional")
    line = rows[people - 1] if people <= len(rows) else rows[-1] + more * (people - len(rows)) if rows and more else None
    ends = not 2021 <= year <= 2025
    return {"people": people, "dependents": dependents, "ends": ends, "limit": 4 * line if ends and line else None}


def _dependent_income(result: dict) -> "float | None":
    """Form 8962 line 2b: the income of the dependents who must file, None when the start does not say."""
    return _known_amount(_get(result, "form_8962.line_2b_dependents_modified_agi", default=None))


def _household_income(result: dict) -> "float | None":
    """IRC 36B(d)(2), from the lines of the return: of the filers, and of the dependents where the start has it."""
    agi, exempt, benefits, taxed = (_known_amount(_get(result, f"form_1040.line_{line}", default=None)) for line in (
        "11_agi", "2a_tax_exempt_interest", "6a_social_security", "6b_taxable_ss"))
    return None if agi is None else round(agi + (exempt or 0) + max(0, (benefits or 0) - (taxed or 0)) + (_dependent_income(result) or 0), 2)


def health_credit_end(facts: "dict | None") -> str:
    """Where the premium tax credit ends, in words. Empty in a year without an end."""
    if facts is None or not facts["ends"]:
        return ""
    end = "four times the poverty line" if facts["limit"] is None else f"{_money(facts['limit'])} (four times the poverty line, tax family of {facts['people']})"
    return (f" Above a household income of {end} there is no credit at all, and what was paid in advance goes back.")


def _health_insurance(report: dict) -> "list[str]":
    """The premium tax credit follows the income, and no row holds it."""
    facts, start, together = report["health_credit"], report["start_household_income"], report["together"]
    if facts is None:
        return []
    lines = ["**The premium tax credit for Marketplace health insurance is not in these figures.** It follows the income: a move that raises income "
             "makes it smaller, and one that lowers income can make it larger. Work out Form 8962 before and after the moves." + health_credit_end(facts)]
    limit, known = facts["limit"], report["exempt_interest_known"]
    without = bool(facts["dependents"]) and not report["dependent_income_known"]  # their income can only be missing, so a warning stays
    if limit is not None and start is not None:
        alone = {row["name"]: round(start + row["household_change"], 2) for row in report["moves"] if not row["problem"]}
        over = [name for name, after in alone.items() if start <= limit < after]
        back = [name for name, after in alone.items() if after <= limit < start]
        if over:
            lines.append(f"**Alone, this goes over that line and loses the credit:** {'; '.join(over)}.")
        if back and known and not without:
            lines.append(f"**Alone, this brings the income back to that line or below it, which can save the whole credit:** {'; '.join(back)}.")
        said = f"The household income is {_money(start)} before the moves"
        if together["problem"]:
            said += ", and there is no figure after all of them."
        else:
            after = round(start + together["household_change"], 2)
            said += f" and {_money(after)} after all of them."
            if after > limit:
                said += " **It stays over that line, so there is no credit.**" if start > limit else " **Together they go over that line and lose the credit.**"
            elif known and without:
                said += " **The income of a dependent who must file is not in it, because this start has no figure for it.** Without such income it " + (
                    "comes back to that line or below it." if start > limit else "does not go over that line.")
            elif known:
                said += " **That brings it back to that line or below it, which can save the whole credit.**" if start > limit else " It does not go over that line."
        said += (" It counts the tax-exempt interest and all of the Social Security of the start." if known else
                 " **Tax-exempt interest is not in it, because this start has no figure for it. Add it before you compare.**")
        lines.append(said + " Add excluded foreign income" + (" and the income of a dependent who must file." if without else "."))
    return [" ".join(lines), ""]


def _change(value: "float | None") -> str:
    return "not worked out" if value is None else ("+" if value > 0 else "") + _money(value)


def _move_lines(row: dict, shown: "set[str]") -> "list[str]":
    """One move under the table, with the notes that only it raises."""
    lines = [f"- **{row['name']}**, by {row['by']}. Later: {row['later']}"]
    if not row["state_follows"]:
        lines.append("  The state does not allow this deduction, so it saves no state tax." if row["is_deduction"] else
                     "  The state does not allow this cost in full this year, so no state saving is counted.")
    if row["problem"]:
        lines.append(f"  **Not priced:** {row['problem']}")
    elif row["state"] is None:
        lines.append(f"  **State tax is not in this row:** {' '.join(row['state_notes'])}")
    lines += [f"  **Still needed:** {item}" for item in row["missing"]]
    before, after = row["savers_most"] or (0, 0)
    hidden = [note for note in row["notes"] if note in shown]
    for note in row["notes"]:
        if note not in shown:
            shown.add(note)
            lines.append("  " + note)
    if before != after and any(SAVERS_STEP in note for note in hidden):
        lines.append(f"  - It crosses a step of the credit for savers: up to {_money(before)} before it, up to {_money(after)} after it.")
    return lines


def _savers_together(rows: "list[dict]", together: dict) -> "list[str]":
    """The credit for savers after the whole list, when a single move ends somewhere else. Its own note would read as the end."""
    most = together["savers_most"]
    if most is None or all(row["savers_most"] in (None, most) for row in rows):
        return []
    return [f"**All moves together: the credit for savers (Form 8880) can be up to {_money(most[0])} before them and up to {_money(most[1])} "
            "after them.** That is not in the figures. A note under a move below is about that move alone.", ""]


def _income_after(report: dict) -> "list[str]":
    """The room for an IRA follows the income, and these moves change it. Said once, for the whole list."""
    change, start = report["together"]["agi_change"], report["start_agi"]
    if start is None or not change or report["together"]["problem"]:
        return []
    return [f"**Adjusted gross income after all moves: {_money(start + change)}, and it was {_money(start)}.** How much can go into a Roth IRA, and how much of a "
            "traditional IRA payment is deductible, depend on the income. If either is near its limit, run `/tax-retirement` again for the income after the moves. "
            "It says what to add back. For the Roth IRA room, leave out the income of a Roth conversion.", ""]


def render_year_end(report: dict) -> str:
    """One page: the moves, what they do together, and what each one still needs."""
    rows, together = report["moves"], report["together"]
    state = f"{report['state']} tax" if report["state"] else "State tax"
    lines = [f"# What you can still do for {report['tax_year']}", "", *projection_banner(report["projected"]),
             "A figure in brackets is tax that you save, and a plus sign is tax that you add. Each row is the move alone.", "",
             f"| Move | Last day | Federal tax | {state} | Total | Cash needed | Ready to act? |", "|---|---|---:|---:|---:|---:|---|"]
    for row in rows:
        cash = "not known" if row["cash"] is None else _money(row["cash"])
        lines.append(f"| {row['name']} | {row['by']} | {_change(row['federal'])} | {_change(row['state'])} | {_change(row['total'])} "
                     f"| {cash} | {'yes' if row['ready'] else 'not yet, see below'} |")
    cash = "not known" if together["cash"] is None else _money(together["cash"])
    lines += [f"| **All together** | | **{_change(together['federal'])}** | **{_change(together['state'])}** | "
              f"**{_change(together['total'])}** | {cash} | |", ""]
    if together["problem"]:
        lines += [f"**There is no figure for all moves together.** Do not add the rows. {together['problem']}", ""]
    elif len(rows) > 1:
        lines += ["The last row is worked out on its own. It is not the sum of the rows, because one move changes what "
                  "another one saves or costs.", ""]
    if together["state"] is None and not together["problem"]:
        lines += ["**The last row is federal tax only.** " + " ".join(together["state_notes"]), ""]
    lines += _health_insurance(report)
    lines += _income_after(report)
    lines += _savers_together(rows, together)
    lines += ["## Each move", ""]
    shown = {*report["notes"], *together["notes"]}
    for row in rows:
        lines += _move_lines(row, shown)
    priced = [run for run in (together, *rows) if run["state"] is not None]
    lines += ["", "## What the figures leave out", "",
              *dict.fromkeys([*report["notes"], *(f"- {note}" for run in priced for note in run["state_notes"]), *together["notes"]]),
              "- This is a planning estimate, not a filed return.", ""]
    return "\n".join(lines)


SAVERS_ABROAD = " Income from abroad that is left out of the return counts for these steps: add it first."


SAVERS_STEP = "This change crosses a step of the credit for savers (Form 8880)"


def savers_credit_steps(tax_law: dict, filing_status: "str | None", year: int, before: float, after: float) -> "tuple[float, float, float]":
    """The most the credit for savers (IRC 25B) can be at each income, and its rate after the change. Zeros without the figures of the year."""
    status = _normalize_filing_status(filing_status)
    block = _get(tax_law, "federal.savers_credit", default=None)
    if not block or year > SAVERS_CREDIT_LAST_YEAR:
        return 0.0, 0.0, 0.0
    try:
        check_savers_credit(block)
    except ValueError as exc:
        raise ScenarioError(f"The tax-law file cannot be used. {exc}. Fetch the block again with /tax-setup.") from None
    limits = block["agi_limits"][{"MFJ": "mfj", "HOH": "hoh"}.get(status, "other")]

    def rate(agi: float) -> float:  # the form is filled in whole dollars
        return next((step for limit, step in zip(limits, block["rates"], strict=True) if math.floor(agi + .5) <= limit), 0.0)
    most = block["max_contribution"] * (2 if status == "MFJ" else 1)
    return round(rate(before) * most, 2), round(rate(after) * most, 2), rate(after)


def _savers_note(tax_law: dict, filing_status: "str | None", year: int, before: float, after: float, foreign: bool,
                 claimed: float) -> str:
    """The planner does not know who may take the credit, so it never prices it. It names a step that the change crosses."""
    old, new, rate = savers_credit_steps(tax_law, filing_status, year, before, after)
    who = (f"It is for the person's own money put into a 401(k) or an IRA, not for a SEP-IRA or what an employer or a business pays in, less what was taken out of such accounts since January 1, {year - 2} (a rollover does "
           "not count), and it is never more than the income tax. A full-time student, a dependent or a person under 18 cannot take it."
           + (SAVERS_ABROAD if foreign else "")
           + (f" The {_money(claimed)} of credits on Form 1040 line 20 stay as they are in both figures. If this credit is already there, do not "
              "add it again: only its change is missing." if claimed else ""))
    if old != new:
        return (f"- **{SAVERS_STEP}.** The credit can be up to {_money(old)} before the change "
                f"and up to {_money(new)} after it. That is not in the figures. {who}")
    if rate and before != after:
        each = _money(tax_law["federal"]["savers_credit"]["max_contribution"])
        return (f"- **The credit for savers (Form 8880) is not in the figures.** At this income it is {rate:.0%} of what each person saves, "
                f"counting up to {each} each: at most {_money(new)} for the return. {who}")
    return ""


def _open_points(r: ScenarioReport) -> "list[str]":
    """The caveats that this start and this change raise, and no standing ones."""
    lines = [] if r.niit_modeled else [f"- **The 3.8% NIIT is NOT modeled**: {r.niit_gap}. Above the limit the tax reads low."]
    if "assumed" in (r.base_outcome.qbi_limit, r.scenario_outcome.qbi_limit):
        lines += [f"- **The business deduction is priced with no wages.** {QBI_WAGES_NOTE}"]
    held_amt = r.inputs["held"].get("schedule_2_part_1", 0.0)
    if held_amt > 0:
        lines += [f"- **The {_money(held_amt)} on Form 1040 line 17 stays as it is.** If that is the alternative minimum tax, it rises "
                  "when the regular tax falls, so a deduction can save much less than shown, or nothing."]
    if r.niit_if_investment_income > 0:
        lines += ["- **`other_income` is priced without the 3.8% NIIT.** If it is investment income, "
                  f"add {_money(r.niit_if_investment_income)}. Enter a short-term gain as `short_term_gain`."]
    if r.se_tax_if_pay_moves < 0:
        lines += ["- **A raise is priced with the self-employment tax held.** If it is the business owner's own "
                  f"pay, that tax falls by up to {_money(-r.se_tax_if_pay_moves)}, so the raise costs less than shown."]
    if r.se_tax_if_pay_moves > 0:
        lines += ["- **The wage cut is priced as a 401(k) deferral.** If the pay itself falls, the business "
                  f"owner's self-employment tax rises by up to {_money(r.se_tax_if_pay_moves)}, which the "
                  "table leaves out."]
    lines += [r.savers_note] if r.savers_note else []
    lines += child_refund_caveat(r.tax_year, r.base_outcome.ctc_refund, r.scenario_outcome.ctc_refund)
    if any(d["key"] == "cash_gift" for d in r.applied_deltas):
        lines += [GIFT_NOTE]
    lines += [note for key, note in EARLY_NOTES.items() if any(d["key"] == key for d in r.applied_deltas)]
    if any(d["key"] == "solo_deferral" for d in r.applied_deltas):
        lines += ["- **The deferral shares one limit with every other 401(k) of the owner this year.** Take off what goes into "
                  f"the {JOB_PLANS} of a job, Roth money too."]
    lines += schedule_a_caveat(r.schedule_a_repriced, r.schedule_a_held)
    lines += salt_phasedown_caveat(
        r.salt_cap_may_move, "a delta that raises modified AGI above the threshold can "
        "cost more than shown, and one that lowers it there can save more.")
    lines += medical_floor_caveat(
        r.medical_floor_may_move, "a delta that raises AGI can cost more than "
        "shown, and one that lowers it can save more.")
    return lines


def render_markdown(r: ScenarioReport) -> str:
    d = r.diff
    deltas_str = ", ".join(f"{x['key']} {'+' if x['amount'] >= 0 else ''}{x['amount']:,.0f}"
                           for x in r.applied_deltas)
    lines = [f"# Tax Scenario \"{r.name}\" — TY{r.tax_year}", "", *projection_banner(r.projected)]

    lines += ["## What this models", "",
              f"- Base: `{r.base}`" if r.projected is None or r.base != "result.json" else f"- Base: the saved projection of {r.projected['as_of']}",
              f"- Applied delta(s): **{deltas_str}**",
              f"- Filing status: {r.filing_status or 'unknown'}",
              "- The federal recompute is a **simplified** model; the absolute scenario "
              f"tax is anchored to {'your real `result.json` line 24' if r.projected is None else 'the tax of the saved projection'} and only the *marginal "
              "effect* of the delta is modeled.", ""]

    lines += ["## Bottom line", "",
              "| Item | Baseline | Scenario | Δ |", "|---|---:|---:|---:|",
              f"| Total federal tax | {_money(d.baseline_anchored_total_tax)} | "
              f"{_money(d.anchored_scenario_total_tax)} | {_money(d.delta_total_tax)} |",
              f"| AGI | {_money(r.base_outcome.agi)} | {_money(r.scenario_outcome.agi)} | "
              f"{_money(d.delta_agi)} |",
              f"| Taxable income | {_money(r.base_outcome.taxable_income)} | "
              f"{_money(r.scenario_outcome.taxable_income)} | {_money(d.delta_taxable_income)} |",
              f"| Effective rate | {_pct(d.baseline_effective_rate)} | "
              f"{_pct(d.scenario_effective_rate)} | |", ""]

    lines += ["## Marginal cost", "",
              f"- Δ income modeled: **{_money(d.delta_income)}**",
              f"- Δ federal tax: **{_money(d.delta_total_tax)}**",
              f"- Marginal rate on this change: **{_pct(d.marginal_rate)}**", ""]

    if r.state_effect.get("modeled"):
        before, after = r.state_effect["points"]
        lines += ["## State and local effects", "",
                  "State liability is repriced independently from the confirmed return inputs. "
                  "Refundable credits, payments, use tax and penalties are excluded.", "",
                  "| Item | Baseline | Scenario | Δ |", "|---|---:|---:|---:|",
                  f"| {r.state_effect['state']} state/local liability | {_money(before['anchored_total_tax'])} | "
                  f"{_money(after['anchored_total_tax'])} | {_money(r.state_effect['delta_total_tax'])} |",
                  f"| Federal + state/local tax change | | | {_money(r.state_effect['combined_delta_tax'])} |", "",
                  f"Combined marginal rate: **{_pct(r.state_effect['combined_marginal_rate'])}**", ""]
    lines += ["## Caveats"]
    lines += [f"- {note}" for note in r.state_effect.get("limitations", [])]
    lines += [
              "- `capital_gains` deltas are long-term gains and losses. Model a short-term "
              "one with `short_term_gain`: `other_income` would leave the 3.8% NIIT on a gain "
              "that is gone. A loss first comes off this year's gains (a `capital_gains` loss "
              "beside a short-term gain is priced apart from a change of `other_income`). The "
              "rest offsets ordinary income only up to $3,000/yr (excess carryforward not modeled).",
              "- Taxable Social Security is recomputed from confirmed regular-worksheet inputs. "
              "Gross benefits, tax-exempt interest, exclusion add-backs and non-SE adjustments "
              "stay fixed; the SE-tax deduction moves with modeled earnings. Lump-sum and "
              "combined IRA worksheets require separate review. The marginal-rate denominator "
              "excludes the additional benefits made taxable by the change.",
              "- OBBBA Schedule 1-A (line 13b) deductions are held at the baseline amount; a "
              "MAGI-increasing delta that would phase OUT more of the tips/overtime/car-loan/"
              "senior deduction near a threshold is not re-computed, so the marginal cost "
              "there may read slightly low.",
              "- Deducted self-employed §224 tips are removed from QBI using the recorded "
              "source split, held with Schedule 1-A; changes to its eligibility are not re-priced. The "
              "§70105 minimum QBI deduction (TY2026+) is applied when the profile's "
              "`qbi_active_trade` is true.",
              "- The other line 10 adjustments (HSA, SEP, self-employed health insurance, an IRA "
              "deduction) stay at the return's amounts, and so do Form 8995's other parts.",
              "- A wage cut leaves the 0.9% Additional Medicare Tax as it is, because a 401(k) "
              "deferral does not lower Medicare wages. For a real pay cut that part of the saving can read low.",
              *(["- NIIT is modeled on interest, ordinary dividends and net gains; rental and "
                 "pass-through income is not counted."] if r.niit_modeled else []),
              "- IRMAA and AMT thresholds are not flagged."]
    lines += _open_points(r)
    lines += ["- This is a planning estimate, not a filed return.", ""]
    return "\n".join(lines) + "\n"


def _validate_name(name: str) -> str:
    """A scenario name must be a single safe path segment (no separators / traversal)."""
    if not name or name in (".", "..") or "/" in name or "\\" in name or name.startswith("."):
        raise ScenarioError(
            f"Invalid scenario name {redact(repr(name))}: must be a single path "
            "segment "
            "(letters, digits, '-', '_'), no separators or leading dot."
        )
    return name


def save_scenario(workspace: Path, name: str, data: dict) -> Path:
    """Write scenarios/<name>.json under workspace, chmod 600. Refuses any other target."""
    name = _validate_name(name)
    workspace = Path(workspace).resolve()
    scen_dir = (workspace / "scenarios").resolve()
    out_path = (scen_dir / f"{name}.json").resolve()
    # Force the write target under workspace/scenarios/ and never over a source-of-truth file.
    _validate_subpath(out_path, workspace)
    if out_path.parent != scen_dir:
        raise ScenarioError(
            f"Refusing to write outside scenarios/: {redact(out_path)}")
    if out_path.name in ("result.json", "taxpayer_profile.json"):
        raise ScenarioError("Refusing to overwrite a source-of-truth file.")
    scen_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 600 on the file leaves the directory listing readable, and a scenario NAME
    # discloses on its own. The chmod is not redundant with `mode`: mkdir ignores
    # it for a directory that already exists, which is the usual case here. A
    # failure here (e.g. an ACL/NFS filesystem where chmod doesn't hold) fails
    # the write rather than continuing into a directory that could not be
    # secured — archive.py and tie_out.py hold the same line for the runtime
    # paths they create (AGENTS.md SECURITY §1).
    try:
        secure_path(scen_dir)
    except OSError as e:
        raise ScenarioError(
            f"Could not secure {redact(scen_dir)} (chmod 700): "
            f"{redact(e)}") from None
    # `mode` on os.open is a create-only argument — POSIX ignores it when
    # out_path already exists (a re-save over a scenario name that predates
    # this hardening, or one restored from a backup), so opening alone does
    # not guarantee 600 the way the comment used to claim. The explicit
    # secure_fd right after open, before any content is written, closes that
    # window instead of leaving new financial data written at the file's old
    # mode until the trailing secure_path below runs. secure_fd prefers
    # fchmod on the open descriptor (immune to the path being replaced in
    # between) where the platform has it; os.fchmod does not exist on
    # Windows, a supported platform (docs/contributing/agents-compat.md), so
    # it falls back there to the same PowerShell-ACL-based enforcement
    # secure_path uses everywhere else on that platform.
    content = json.dumps(data, indent=2, default=str)
    # ONE writer for every runtime artifact (V10, `secure_fs.atomic_write`).
    # This wrote IN PLACE: `O_TRUNC` on the real target, so an interrupted write
    # left a truncated scenario file under a name the next run reads as good.
    # The helper creates the temp owner-only before the first byte — the file
    # holds a projected return — renames it on a clean exit and removes it on
    # any failure.
    try:
        with atomic_write(out_path) as f:
            f.write(content)
    except OSError as e:
        raise ScenarioError(
            f"Could not write {redact(out_path)}: {redact(e)}") from e
    return out_path


def _main(argv: list) -> int:
    import argparse
    parser = argparse.ArgumentParser(prog="agents.lib.scenario")
    parser.add_argument("--result", required=True, help="path to result.json")
    add_workspace_argument(parser)
    parser.add_argument("--year", required=True, help="current tax year")
    parser.add_argument("--name", default="scenario", help="scenario name (single path segment)")
    parser.add_argument("--base", default=None,
                        help="path to a prior scenarios/<name>.json to stack on (default: result.json)")
    parser.add_argument("--today", default=None,
                        help="override today's date as YYYY-MM-DD (testing only)")
    parser.add_argument("--json", action="store_true", help="emit JSON instead of markdown")
    parser.add_argument("--no-save", action="store_true", help="do not write scenarios/<name>.json")
    parser.add_argument("--moves", default=None, help="a JSON file of year-end moves: one page with each move and all together")
    parser.add_argument("deltas", nargs="*", help="one or more KEY=AMOUNT deltas")
    args = parser.parse_args(argv)

    try:
        year = _validate_year_arg(args.year)
        workspace = resolve_workspace(args.workspace).resolve()
        result_path = _resolve_under(args.result, workspace)
        result = _read_json(result_path)
        read_tax_year(result, year, projection_allowed=True)

        profile = whole_interview(_read_json(workspace / "taxpayer_profile.json"))
        tax_law_path = workspace / f"tax_law_{year}.json"
        tax_law = _read_json(tax_law_path) if tax_law_path.exists() else {}

        base_scenario = None
        if args.base:
            base_path = _resolve_under(args.base, workspace)
            base_scenario = _read_json(base_path)

        if args.moves and (args.deltas or args.base):
            raise ScenarioError("--moves holds its own changes. Give no deltas and no --base with it.")
        listed = _read_json(_resolve_under(args.moves, workspace)) if args.moves else None
        moves = listed.get("moves") if isinstance(listed, dict) else None
        if args.moves and not isinstance(moves, list):
            raise ScenarioError("The --moves file must hold a list named `moves`.")
        deltas = {} if args.moves else parse_deltas(args.deltas)
        if "solo_catch_up" in deltas:
            raise ScenarioError("`solo_catch_up` depends on the owner's age and on the plans of every job. Enter it as a move in a --moves "
                                "file, which asks for both.")
        name = _validate_name(args.name)
        if args.moves and _resolve_under(args.moves, workspace) == workspace / "scenarios" / f"{name}.json":
            raise ScenarioError("The report would replace the --moves file. Give another --name.")
        # fromisoformat raises ValueError on a malformed --today — surface it cleanly.
        today = (datetime.date.fromisoformat(args.today) if args.today
                 else datetime.date.today())
    except (WorkspaceError, ScenarioError, RolloverError, ProjectionError,
            ValueError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

    try:
        if moves is not None:
            data = build_year_end(result, profile, tax_law, year, moves, today)
            page = render_year_end(data)
        else:
            report = build_report(result, profile, tax_law, year, name, deltas, base_scenario, today)
            data, page = _report_to_dict(report), render_markdown(report)
    except (ScenarioError, ProjectionError, ValueError) as e:
        print(f"ERROR: {redact(e)}", file=sys.stderr)
        return 1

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
        print(page)
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
