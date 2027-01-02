#!/usr/bin/env python3
"""Form 1040 lines 1-38, DERIVED rather than transcribed (V1).

Every figure on a 1040 is one of two things, and the distinction is the whole
design here:

  A COMPONENT is a JUDGEMENT. Whether a distribution is taxable, whether to
  itemize, which lots are long-term, how much of a 1099-K is a personal-item
  sale, what the CTC's Credit Limit Worksheet allows. Those stay with the agent
  and with the engine functions it calls; nothing in this module decides one.

  A DERIVED line is ARITHMETIC over components. Line 9 is a sum of eight
  numbers. Line 15 is a subtraction and a floor. Line 16 is the Qualified
  Dividends and Capital Gain Tax Worksheet, which is a published algorithm.
  There is exactly one right answer, it does not depend on reading a document,
  and an agent that types it is doing longhand in prose.

This module owns the second kind, plus the eight lines that are a straight
sum of parse records. It is the same line V2 drew through `tax-parse`: the
ASSEMBLY moves, the judgement does not. AA65 additionally owns line 8 when
its government-benefits workpaper applies: confirmed non-benefit income plus
taxable UI and governmental family benefits. The extended workpaper check and
CA check run before a federal scope waiver; the base line roster stays stable.

WHY THIS IS WORTH A MODULE. The 1040's own arithmetic had NO check at all.
`tie_out` proves each document reached a line and `capabilities` proves the
engine can model the situation, but nothing recomputed line 9 from lines 1z-8,
or line 24 from 22 and 23. The skill's own reference file warns, in prose, that
line 6b "is IN the sum; omitting it understates AGI by exactly what the
worksheet just computed" — a warning exists because the sum is done by hand.

WHAT DERIVING THE INCOME LINES DOES TO THE TIE-OUT, stated rather than left to
be discovered. Eight of the gate's category checks (wages, both interest lines,
both dividend lines, gross social security, both withholding lines) compare a result line against the
ledger sum that now PRODUCES it. Those eight are not thereby redundant, and the
reason is worth getting right, because "the gate now catches only an edit after
the build" is the tempting answer and it is wrong — step 12.6 catches that, from
the same ledger, one step earlier and with a message that names the component.

`tie_out` is the SPECIFICATION of those eight lines; this module is a constructor
that satisfies it by construction. The gate stays because it is the CROSS-AGENT
hard gate and has to hold on a workspace where this constructor never ran — an
older workspace, a host running the skill sequentially, an agent that skipped
the step. Those checks are tautological only conditional on the builder having
run, and that is exactly the fact a gate cannot assume about itself. Deleting
them would make the gate weaker on every return the builder did not touch.

STEP 12.6 IS RECEIPTED, under this module's own gate name rather than folded
into the tie-out. `--check` records its verdict through `receipt`, and
`receipt.REQUIRED_GATES` holds all three names, so `/tax-generate
--filing-package` refuses a package whose derived lines were never checked,
were checked against other inputs, or disagreed. Folding `differences()` into
`tie_out` was the other candidate and is the wrong shape twice over: this
module imports `tie_out` for the ledger rules, so the dependency cannot run
both ways, and the two gates do not read the same files — the tie-out reads the
source documents and this one cannot, which `receipt.gate_inputs` says in one
place. A workspace written before these lines existed is refused with the gate
named and re-runs Step 12.6; that is the same one-command migration V8 already
asks of the other two gates, not a new kind of demand.

MAKING THE VERDICT LOAD-BEARING MOVED THE SCOPE TEST TO THE VERY END. While out
of scope exited 2, deciding it first cost nothing. As a PASS it waived every
refusal behind it: a PFIC return with a negative line 23, a null AMT, an
excess-SS double count, a line 7 contradicting Schedule D, or a cache with no
brackets at all came back NOT CHECKED and was certified — on one field read
before the return had been looked at at all. `_check_in_scope` is now asked LAST
in `build`, after `check` and after `_context`, so the waiver is granted only to
a return that is otherwise sound AND that this year's cache can price.

AND THE WAIVER IS ONLY EVER WHOLE-RETURN. A refusal about ONE LINE, raised in
the middle of the build, cannot take it: `ledger_income`'s negative
social-security total is a `Blocked`, because passing there waived the
comparison of every other line and a hand-typed line 35a refund of $5,000 rode
through all three gates into a filing package. That is also what the case did
before this gate was receipted, so nothing regresses — the fix that would let an
SSA-repayment return complete is per-LINE declination, and it is written down in
`docs/contributing/tax-gotchas.md` rather than guessed at here.

THE §1291 PREDICATE IS THE ONE PLACE A FALSE POSITIVE IS THE DANGEROUS
DIRECTION, because it grants that waiver. `_pfic_is_in_play` reads `funds` and
the four totals that MEAN §1291 moved a line this module derives, and nothing
else: the section also records what the return WOULD have been without §1291
(`line_16_regular_tax` and its siblings), and reading those as evidence let a
return with no PFIC at all be waived. `funds` alone was the other error — the
reclassification totals are its SIBLINGS, so a section §1291 had reworked with
an empty fund list read as in scope.

AND SPLIT ONE EXCEPTION IN TWO. `OutOfScope` was
carrying both "this module does not govern this return's lines" (a computed PFIC
fund) and "the cache cannot price this return" (no brackets, no capital-gains
breakpoints). The first has no verdict to give and must not stand between a
correct return and its filing package; the second is a return nobody can compute
yet and must never ride into one. They are `OutOfScope` and `Unpriceable` now,
and only the first passes the check.

A PASS THAT VERIFIED NOTHING IS SAID OUT LOUD. `receipt.verify` returns it as a
NOTE beside the reasons; `/tax-generate` puts it in the page-1 limitations box
and heads the filing package NOT FULLY VERIFIED. Not the draft banner — the
package does describe the workspace and every gate that had a verdict passed —
and not silence, which is what AGENTS.md §4 forbids in those words. A line on
stderr at Step 12.6 is not a disclosure the taxpayer ever sees.

WHAT IS OUT OF SCOPE REFUSES rather than guessing (AGENTS.md §4). A PFIC fund
reclassifies amounts OUT of lines 3a and 3b after the broker reported them, and
this module does not model that; a return carrying one is BLOCKED, not built
with the broker's figures.

LINE 16 IS THE TAX TABLE BELOW ITS CEILING (AA121). Form 1040 requires the Tax
Table when taxable income is under `federal.tax_table.max_taxable_income`
($100,000) and the Tax Computation Worksheet from it up, and both capital-gain
worksheets say the same of each line that taxes ordinary income (QDCG lines 22
and 24, Schedule D Tax Worksheet lines 44 and 46), each on its own amount. A row
prints the bracket tax at its midpoint rounded half up to the dollar, so exact
brackets, the convention this module kept until then, sat a few dollars either
side of the filed figure, and the IRS processed a different return from the one
filed. The worksheet is exact brackets restated, so above the ceiling nothing
changes. Every return now needs the fetched ceiling, the one figure that decides
which method applies, and one whose smallest table-priced amount (line 15 less
the qualified dividends and net capital gain) is under it needs the row segments
and the printed rows the cache pins, each checked in this filer's column. Planning
(`compute_scenario`, `projection`) keeps exact brackets, so a marginal answer has
no $50 steps: the table is passed only here.

THREE LIMITS ARE INHERITED HERE, NOT INTRODUCED, and are written down because a
module that computes line 16 is where a reader will come looking for them.

  - **A qualified dividend the TAXPAYER did not hold long enough** cannot be
    recorded anywhere in this pipeline. Line 3a is derived from the ledger's
    box-1b sum here, and `tie_out` already REQUIRED line 3a to equal that sum —
    the only sanctioned departure is a PFIC reclassification, which has its own
    field. So a holding-period disqualification failed the hard gate before this
    module existed and is refused by it now; the gap is the schema's.
  - **Collectibles (28%) and unrecaptured §1250 gain (25%)** may need the
    Schedule D Tax Worksheet. Where intake sources every line its two rate
    worksheets read (boxes 2b and 2d, the marked 1099-B sales' gain, Schedule
    D lines 7 and 14), this module derives Schedule D lines 18 and 19 and
    computes it, with Form 4952 line 4g as an input. Where it cannot (see
    `special_rate_review`) the draft keeps the QDCG estimate until a reviewed
    worksheet supplies line 16, and filing requires that review.
  - **Form 2555's Foreign Earned Income Tax Worksheet** is not computed: the
    exclusion is a MANUAL capability, and the worksheet's line 5 taxes Form
    2555 line 2c, which no field holds. A filer living abroad gets line 16 on
    line 15 alone, without the worksheet's stacking of the excluded income,
    which under-states it where the exclusion is claimed. A reviewed Schedule
    D worksheet figure there keeps exact brackets less a row each side and a
    dollar for its floor, with no cap.

THE PAYMENTS SIDE (second slice) had the same shape and two lines missing.
Lines 25a and 25b are ledger sums like the income lines — box 2 of a W-2 is a
transcription exactly as box 1 is — and 25d, 33, 34, 35a and 37 are arithmetic.
Line 34 and line 37 are the two sides of ONE comparison, each floored at zero,
so exactly one of them is nonzero on any return; deriving 37 as the negation of
34 would print a negative in the box on every refund. The line 38 penalty is IN
the settlement — added to what is owed, taken out of what is refunded — and
only line 34, the form's "amount overpaid", is taken before it.

What was missing there: `line_28_refundable_actc`, which
`compute_child_tax_credit` COMPUTES and the skill routes to line 28, had no
field — so the number was thrown away, line 33 omitted it, and the refund was
short by it for exactly the families the credit exists for. And
`line_36_applied_to_next_year` had none either, so line 35a equalled line 34 for
every filer who applied part of a refund forward. It is RECORDED, not carried:
`/tax-rollover` still has no reader for it, so next year's line 26 is manual.
Both are fields now. `line_27_eic` is a third, and it is
NOT computed anywhere in this repository — the field exists so the figure has
somewhere to land and reaches line 33, with the gap stated on the field itself.
"""

from __future__ import annotations

import copy
import json
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

_ROOT = str(Path(__file__).resolve().parent.parent.parent)
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
from agents.lib import receipt  # noqa: E402
from agents.lib.projection import _canonical_status, _full_status_key, capital_gains_limits  # noqa: E402
from agents.lib.projection.types import ProjectionError  # noqa: E402
from agents.lib.secure_fs import redact, write_secure  # noqa: E402
from agents.lib.tax_computations import (  # noqa: E402
    check_tax_table,
    compute_bracket_tax,
    compute_rate_gain_lines,
    compute_regular_tax,
    net_capital_gains,
    qdcg_worksheet_applies,
    FederalLaw,
    line_16_tax,
    line_22_tax,
)
from agents.lib.tax_computations.federal import payments as federal_payments  # noqa: E402
from agents.lib.tax_computations.federal import schedule_c  # noqa: E402
from agents.lib.tax_law_fetcher import _get_path, load_tax_law  # noqa: E402
from agents.lib.tie_out import (  # noqa: E402
    derive_ca_schedule_ca,
    ca_values_agree,
    derive_government_workpaper,
    government_workpaper_differences,
    government_workpaper_is_scaffold,
    derive_rental_workpaper,
    rental_workpaper_differences,
    derive_schedule1_other_workpaper,
    schedule1_other_differences,
    derive_other_forms_withholding,
    other_forms_withholding_differences,
    CATEGORY_TARGETS,
    COLLECTIBLES_GAIN,
    TieOutError,
    _SIGNED_CATEGORIES as SIGNED_CATEGORIES,
    category_sums,
    has_special_rate_gains,
    load_ledger,
)
from agents.lib.rollover import _status_code, projection_refusal  # noqa: E402
from agents.lib.workspace import (  # noqa: E402
    WorkspaceError,
    add_workspace_argument,
    hold_workspace,
    resolve_workspace,
)

RESULT_NAME = "result.json"
LEDGER_NAME = "parse_ledger.json"
PROFILE_NAME = "taxpayer_profile.json"

# The name this module's verdict is recorded under in `validation_receipt.json`
# — `receipt.REQUIRED_GATES` holds it, so /tax-generate --filing-package refuses
# a package whose Step 12.6 never ran, ran on other inputs, or failed.
GATE = "return_builder"

# Amounts are compared and written to the cent, like every other engine output.
CENT = 0.005


class ReturnBuilderError(Exception):
    """The return cannot be built from what the workspace holds."""


class Blocked(ReturnBuilderError):
    """Exit 2: the return was read and must not be built from as it stands."""


class OutOfScope(Blocked):
    """...specifically because this module does not GOVERN this return's lines.

    A computed PFIC fund, or a net-negative social security total: the form's
    lines 1-38 stay with the agent, by hand, and this module has no verdict to
    give about them. That is not the same as a refusal, and `--check` does not
    treat it as one — it records `receipt.NOT_APPLICABLE` and exits 0, because a
    gate that blocked a correct return's filing package forever would be firing
    on right answers. BUILDING is still refused: exit 2, write nothing.
    """


class Unpriceable(Blocked):
    """...specifically because the tax-law cache cannot price this return.

    Separated from `OutOfScope` when Step 12.6 became receipted, and the
    separation is the whole point: a cache with no brackets or no capital-gains
    breakpoints is a return nobody can compute yet (AGENTS.md §2), not one this
    module declines to govern. Folded together, an unfetched cache would have
    ridden into a filing package under the out-of-scope pass.
    """


# Every `form_1040` field that is a NUMBERED LINE on the form. This is the
# module's boundary, written out once: `schedule_e_k1_income`,
# `digital_asset_question` and `schedule_3_line_11_excess_ss` sit in the same
# section and are not 1040 lines. A test pins this against
# `result_template.json`, so a `line_*` field added there lands either inside
# the boundary or provably outside it — never in the gap between.
SLICE_FIELDS = frozenset({
    "line_1a_wages", "line_1e_taxable_dependent_care_benefits", "line_1h_other_earned_income", "line_1z_total_wages",
    "line_2a_tax_exempt_interest", "line_2b_taxable_interest",
    "line_3a_qualified_dividends", "line_3b_ordinary_dividends",
    "line_4a_ira_distributions", "line_4b_taxable_ira",
    "line_5a_pensions", "line_5b_taxable_pensions",
    "line_6a_social_security", "line_6b_taxable_ss",
    "line_7_capital_gain", "line_8_schedule1_other",
    "line_9_total_income", "line_10_adjustments", "line_11_agi",
    "line_12_standard_deduction", "line_13a_qbi_deduction",
    "line_13b_schedule_1a_deductions", "line_13c_charitable_non_itemizer",
    "line_14_total_deductions", "line_15_taxable_income", "line_16_tax",
    "line_17_schedule2_part1", "line_18_tax_plus_schedule2",
    "line_19_ctc", "line_20_schedule3_line8", "line_21_total_credits",
    "line_22_tax_minus_credits", "line_23_other_taxes", "line_24_total_tax",
    "line_25a_w2_withholding", "line_25b_1099_withholding",
    "line_25c_other_withholding", "line_25d_total_withholding",
    "line_26_estimated_payments", "line_27_eic", "line_28_refundable_actc",
    "line_29_refundable_aotc", "line_31_schedule3_part2",
    "line_33_total_payments", "line_34_overpayment", "line_35a_refund",
    "line_36_applied_to_next_year", "line_37_amount_owed",
    "line_38_estimated_tax_penalty",
})

# The four refundable credits and other payments that sit between line 25d and
# line 33. Line 32 is the form's own subtotal of 27-31 and has no field: line 33
# sums the parts, so a subtotal would be a second place for the same number to
# be wrong. Excess social security withholding is NOT here — it flows into
# line 31, and adding it again would count it twice (see `_check_the_payments`).
_LINE_33_TERMS = (
    "line_25d_total_withholding", "line_26_estimated_payments", "line_27_eic",
    "line_28_refundable_actc", "line_29_refundable_aotc",
    "line_31_schedule3_part2",
)


def ledger_lines() -> "dict[str, str]":
    """Canonical category -> the 1040 line it IS, for the ones that are a line.

    Read out of `tie_out.CATEGORY_TARGETS` rather than listed again, so the two
    directions cannot disagree about which line a category belongs to. A
    category qualifies only when it names EXACTLY ONE `form_1040` field inside
    this slice: `retirement_gross` names lines 4a and 5a together and the split
    between an IRA and a pension is not recoverable from a sum, and the two
    withholding categories name lines 25a and 25b, which this slice does not
    own. Those stay the agent's, and the gate keeps checking them the way it
    always has.
    """
    out = {}
    for category, (section, fields) in CATEGORY_TARGETS.items():
        if section != "form_1040" or len(fields) != 1:
            continue
        if fields[0] in SLICE_FIELDS:
            out[category] = fields[0]
    return out


# Line 1z is the sum of lines 1a THROUGH 1h, and it is derived from the schema
# rather than listed: `result_template.json` models only 1a, 1e and 1h today, and the
# five others — household-employee wages, unreported tips, Medicaid waiver
# payments, employer adoption benefits, Form 8919 wages
# — have no field at all. Listing the three by hand would leave a fourth silently
# out of the total on the day somebody adds it, which is the failure this whole
# module exists to stop, one level up.
_LINE_1Z_TERMS = tuple(sorted(
    f for f in SLICE_FIELDS
    if re.fullmatch(r"line_1[a-h]_\w+", f) and f != "line_1z_total_wages"))

# The eight terms of line 9, in the order the form prints them. Line 6b — the
# TAXABLE benefit, not line 6a's gross — is in the sum; the reference file
# carries a warning about omitting it, which is what doing this by hand costs.
_LINE_9_TERMS = (
    "line_1z_total_wages", "line_2b_taxable_interest",
    "line_3b_ordinary_dividends", "line_4b_taxable_ira",
    "line_5b_taxable_pensions", "line_6b_taxable_ss",
    "line_7_capital_gain", "line_8_schedule1_other",
)

_LINE_14_TERMS = (
    "line_12_standard_deduction", "line_13a_qbi_deduction",
    "line_13b_schedule_1a_deductions", "line_13c_charitable_non_itemizer",
)


def form_line(field: str) -> str:
    """`line_13a_qbi_deduction` -> `13a`. The form's numbering is IN the name.

    Carrying it as a second field on every entry would be a second copy of a
    fact the field name already states, and the two would part company on the
    first typo.
    """
    return field.split("_")[1]


def _line_order(field: str) -> tuple:
    """Sort key that puts 9 before 11 and 13a before 13b — the printed order."""
    line = form_line(field)
    digits = "".join(c for c in line if c.isdigit())
    return (int(digits or 0), line[len(digits):])


@dataclass(frozen=True)
class Derivation:
    """One derived line: the field, the rule in words, and the rule."""
    field: str
    formula: str
    compute: Callable[[Callable[[str], float], "_Context"], float]


@dataclass(frozen=True)
class _Context:
    """What line 16 needs that the other lines do not: the law and the status.

    `limits` is the 0%/15% breakpoint pair, and it is present EXACTLY when the
    QDCG worksheet runs. One field for both facts rather than two booleans and
    two optionals: "the worksheet applies" and "the breakpoints are loaded" are
    the same question, `qdcg_worksheet_applies` is the one place that answers
    it, and holding them apart is how a caller comes to run half a worksheet.
    """
    brackets: list
    limits: "tuple[float, float] | None"
    qualified_dividends: float
    net_ltcg: float
    # A reviewed `schedule_d.tax_worksheet_tax` that line 16 takes as recorded.
    schedule_d_tax: "float | None" = None
    # Form 2555's line 16 comes from the Foreign Earned Income Tax Worksheet,
    # which stacks the exclusion: the regular tax on line 15 is no cap on it.
    # Keyed on the claim, or on `lives_abroad` for a profile that never answered
    # it, so the floor stays.
    foreign_earned_income: bool = False
    # The computed Schedule D Tax Worksheet's inputs, all but line 1, when
    # Schedule D line 20 sends line 16 to it.
    worksheet: "dict | None" = None
    # A `schedule_d.tax_worksheet_tax` beside a computed return, held to it.
    recorded_tax: "float | None" = None
    # The checked `federal.tax_table`, which prices every amount below its
    # ceiling. `_context` always sets it: None only in a hand-built context.
    tax_table: "dict | None" = None


# A Form 2555 return's line 16 is the Foreign Earned Income Tax Worksheet,
# which takes the Tax Table on two lines, one of them on Form 2555 line 2c,
# which this module does not hold. Its reviewed floor allows half a $50 row on
# each, as the printed table's rows are $50 wide from $3,000 up.
_TAX_TABLE_HALF_ROW = 25


def _whole_dollar_slack(amount: float) -> "tuple[float, float]":
    """The amount and its whole-dollar rounding, either of which a filer may enter."""
    rounded = float(math.floor(amount + 0.5))
    return min(amount, rounded), max(amount, rounded)


def _require_table_rows(amount: float, ctx: "_Context") -> None:
    """Refuse when an amount the return prices sits below the Tax Table
    ceiling and the cache holds only the ceiling: exact brackets there can
    over-state the filed figure as readily as under-state it."""
    table = ctx.tax_table or {}
    ceiling = table.get("max_taxable_income")
    amount = round(amount, 2)  # at the cent, as `compute_regular_tax` reads it
    if ceiling is None or (amount < ceiling and not table.get("row_segments")):
        raise Unpriceable(
            f"Form 1040 line 16 prices {amount:,.2f} with the Tax Table, which applies below "
            f"{'its ceiling' if ceiling is None else f'{ceiling:,}'}, and tax_law federal.tax_table "
            "row_segments and pinned_rows are not fetched. Run /tax-setup.")


def _line_tax(amount: float, ctx: "_Context") -> float:
    """The tax on one amount as Form 1040 figures it: the Tax Table's row
    below its ceiling, the Tax Computation Worksheet from it up."""
    _require_table_rows(amount, ctx)
    return compute_regular_tax(amount, ctx.brackets, ctx.tax_table)


def _check_worksheet_tax(worksheet_tax: float, taxable: float, ctx: "_Context") -> None:
    """The Schedule D Tax Worksheet's own bounds on its line 47.

    Line 47 is the smaller of line 45 and line 46, the tax on line 1 as Form
    1040 figures it, so it never exceeds that tax: the Tax Table's row below
    its ceiling, the Tax Computation Worksheet from it up. It is never below
    the tax on line 18, line 1 less line 10, either: line 10 is at most the
    qualified dividends plus the net capital gain, lines 44 and 46 tax line 21
    and line 1, neither below line 18, and the table never prices a larger
    amount lower. A $0 figure is not a worksheet. Each bound allows the
    whole-dollar rounding of what it compares.

    A Form 2555 return stacks the exclusion: the regular tax on line 15 is no
    cap on it, and its floor keeps exact brackets less a row each side and a
    dollar (`_TAX_TABLE_HALF_ROW`).
    """
    if taxable == 0 and worksheet_tax > 0:
        raise Blocked("Schedule D Tax Worksheet tax exceeds the regular tax on Form 1040 line 15.")
    ordinary = max(0.0, taxable - ctx.qualified_dividends - ctx.net_ltcg)
    if ctx.foreign_earned_income:
        stacked = compute_bracket_tax(max(0.0, ordinary - 2 * _TAX_TABLE_HALF_ROW), ctx.brackets)[0]
        floor = _whole_dollar_slack(stacked)[0] - 1.0
    else:
        floor = _whole_dollar_slack(_line_tax(ordinary, ctx))[0]
    if worksheet_tax < floor:
        raise Blocked("Schedule D Tax Worksheet tax is below the tax on Form 1040 line 15 less the qualified "
                      "dividends and net capital gain, which its line 18 taxes.")
    if not ctx.foreign_earned_income and worksheet_tax > _whole_dollar_slack(_line_tax(taxable, ctx))[1]:
        raise Blocked("Schedule D Tax Worksheet tax exceeds the regular tax on Form 1040 line 15.")


def _tax(g, ctx: "_Context") -> float:
    """Line 16 from the reviewed or computed Schedule D Tax Worksheet, QDCG, or
    the Tax Table and Tax Computation Worksheet.

    Every one of them prices with the Tax Table below its ceiling, each line
    on its own amount. The smallest amount any of them prices is line 15 less
    the qualified dividends and net capital gain (the QDCG worksheet's line 5,
    and never above the Schedule D worksheet's line 21), so the table's rows
    are required whenever that is under the ceiling.

    A figure recorded beside a computed return must be the computed one or its
    whole-dollar rounding: line 16 takes the computed figure either way, and a
    hand figure that differs was worked from something this return does not say.
    """
    taxable = g("line_15_taxable_income")
    _require_table_rows(max(0.0, taxable - ctx.qualified_dividends - ctx.net_ltcg), ctx)
    if ctx.schedule_d_tax is not None:
        _check_worksheet_tax(ctx.schedule_d_tax, taxable, ctx)
        return ctx.schedule_d_tax
    cg_zero, cg_fifteen = ctx.limits or (None, None)
    law = FederalLaw(ctx.brackets, cg_zero_limit=cg_zero, cg_fifteen_limit=cg_fifteen, tax_table=ctx.tax_table)
    try:
        tax, _ = line_16_tax(taxable, ctx.qualified_dividends, ctx.net_ltcg, law,
                             schedule_d_worksheet=ctx.worksheet)
    except ValueError as exc:
        if ctx.worksheet is None:
            raise
        raise Blocked(f"Schedule D Tax Worksheet: {redact(exc)}") from None
    if ctx.recorded_tax is not None:
        low, high = _whole_dollar_slack(tax)
        if not low <= ctx.recorded_tax <= high:
            raise Blocked(
                f"schedule_d.tax_worksheet_tax records {ctx.recorded_tax:,.2f}, and the engine computes "
                f"Form 1040 line 16 as {tax:,.2f} from this return's Schedule D and intake. Line 16 takes "
                "the computed figure: clear the recorded one, or correct the component it disagrees on.")
    return tax


# ORDER IS THE FORM'S ORDER, and it is load-bearing: each entry may read any
# line above it and none below, which is exactly the dependency the printed
# form encodes. Line 18 must exist for line 22 to be right — see the note on
# `line_17_schedule2_part1` in result_template.json.
DERIVATIONS = (
    Derivation("line_1z_total_wages", "the sum of lines 1a through 1h",
               lambda g, c: sum(g(f) for f in _LINE_1Z_TERMS)),
    Derivation("line_9_total_income", "1z + 2b + 3b + 4b + 5b + 6b + 7 + 8",
               lambda g, c: sum(g(f) for f in _LINE_9_TERMS)),
    Derivation("line_11_agi", "9 - 10",
               lambda g, c: g("line_9_total_income") - g("line_10_adjustments")),
    Derivation("line_14_total_deductions", "12 + 13a + 13b + 13c",
               lambda g, c: sum(g(f) for f in _LINE_14_TERMS)),
    Derivation("line_15_taxable_income", "max(0, 11 - 14)",
               lambda g, c: max(0.0, g("line_11_agi") - g("line_14_total_deductions"))),
    Derivation("line_16_tax",
               "the computed or reviewed Schedule D Tax Worksheet, the Qualified Dividends and Capital Gain Tax "
               "Worksheet, or the Tax Table (the Tax Computation Worksheet from its ceiling up) when there is "
               "no preferential income",
               _tax),
    Derivation("line_18_tax_plus_schedule2", "16 + 17",
               lambda g, c: g("line_16_tax") + g("line_17_schedule2_part1")),
    Derivation("line_21_total_credits", "19 + 20",
               lambda g, c: g("line_19_ctc") + g("line_20_schedule3_line8")),
    Derivation("line_22_tax_minus_credits", "max(0, 18 - 21)",
               lambda g, c: line_22_tax(g("line_16_tax"), g("line_17_schedule2_part1"),
                                        g("line_21_total_credits"))),
    Derivation("line_24_total_tax", "22 + 23",
               lambda g, c: g("line_22_tax_minus_credits") + g("line_23_other_taxes")),
    Derivation("line_25d_total_withholding", "25a + 25b + 25c",
               lambda g, c: (g("line_25a_w2_withholding")
                             + g("line_25b_1099_withholding")
                             + g("line_25c_other_withholding"))),
    Derivation("line_33_total_payments", "25d + 26 + 27 + 28 + 29 + 31",
               lambda g, c: sum(g(f) for f in _LINE_33_TERMS)),
    # THE PENALTY IS IN THE SETTLEMENT, and only line 34 is taken before it.
    # Line 34 is the form's "amount overpaid" — payments against tax, full
    # stop. The 1040's line-37 instruction then says to ADD the line 38
    # estimated-tax penalty to the amount owed, and to take it OUT of the
    # refund when there is one; tax software does the same, which is what lets
    # /tax-verify compare like for like. A first draft of this slice left
    # line 38 out of both and shipped a test asserting so — $4,000 of tax
    # against a $275 penalty came back as $4,000 owed, which is the
    # under-statement direction on a figure the taxpayer pays.
    Derivation("line_34_overpayment", "max(0, 33 - 24)",
               lambda g, c: max(0.0, g("line_33_total_payments")
                                - g("line_24_total_tax"))),
    # Available = 33 - 24 - 38, split between the refund and what is carried
    # forward. A penalty larger than the overpayment leaves nothing to refund
    # and turns the remainder into a balance due, which line 37 below picks up
    # from the same three figures.
    Derivation("line_35a_refund", "max(0, 33 - 24 - 38 - 36)",
               lambda g, c: max(0.0, g("line_33_total_payments")
                                - g("line_24_total_tax")
                                - g("line_38_estimated_tax_penalty")
                                - g("line_36_applied_to_next_year"))),
    # NOT `24 - 33` reused with a sign flip. Line 34 and line 37 are the two
    # sides of one comparison and the form floors each at zero, so exactly one
    # of them is nonzero on any return; deriving 37 as `-34` would put a
    # negative in the box on every overpayment.
    Derivation("line_37_amount_owed", "max(0, 24 + 38 - 33)",
               lambda g, c: max(0.0, g("line_24_total_tax")
                                + g("line_38_estimated_tax_penalty")
                                - g("line_33_total_payments"))),
)

# Form 1040 line 17 — Schedule 2 Part I. Derived, but not a derivation: it is
# INJECTED from another section, exactly as the ledger lines are, and computes
# nothing from the lines around it.
AMT_FIELD = "line_17_schedule2_part1"

# Every derived line, in the order the form PRINTS them, which is also the
# order they are reported in. Sorted from the field names rather than listed:
# a hand-kept order is a third copy of the form's numbering, after the field
# name and the sort key, and it is the copy nothing would notice going stale.
DERIVED_ORDER = tuple(sorted(
    set(ledger_lines().values()) | {AMT_FIELD, federal_payments.LINE_26} | {d.field for d in DERIVATIONS},
    key=_line_order))
DERIVED_FIELDS = frozenset(DERIVED_ORDER)
COMPONENT_FIELDS = SLICE_FIELDS - DERIVED_FIELDS

# What each derived line IS, in words, for the report a refusal prints. The
# agent is told to fix the COMPONENT rather than the line, so the message has
# to say which components the line was built from.
RULES = {d.field: d.formula for d in DERIVATIONS}
RULES.update({field: f"the parse ledger's {category} total"
              for category, field in ledger_lines().items()})
RULES[AMT_FIELD] = "Schedule 2 Part I = the Form 6251 AMT plus the Form 8962 excess advance credit repayment"
RULES[federal_payments.LINE_26] = "the reviewed federal estimates and applied overpayment"
RULES[federal_payments.LINE_38] = "the reviewed Form 2210 calculation or IRS assessment"
RULES["line_8_schedule1_other"] = "Schedule 1 income including reviewed Schedule C line 31"
RULES["line_13a_qbi_deduction"] = "Form 8995 or 8995-A allowable QBI deduction"
RULES["line_10_adjustments"] = "remaining Schedule 1 adjustments plus the Schedule SE deduction"
RULES["line_23_other_taxes"] = "remaining Schedule 2 Part II taxes plus Schedule SE tax"


# The only two COMPONENTS that may carry a NEGATIVE figure: a capital LOSS on
# line 7 and a Schedule 1 net loss on line 8. Every other input — every income
# line, every deduction, every credit, every tax — is a magnitude, and a
# negative one flows straight through the sums into a total tax below zero,
# which comes back as a refund the taxpayer is not owed. Type and finiteness
# alone do not catch it: -50,000 is a perfectly good float.
#
# DERIVED lines are not held to this. Line 9 is negative for a large enough
# Schedule 1 loss and line 11 for a taxpayer whose business lost money, both of
# which are returns the IRS accepts; line 15 is where it stops mattering and it
# carries the statutory floor.
MAY_BE_NEGATIVE = frozenset({"line_7_capital_gain", "line_8_schedule1_other"})


def _maybe_num(value) -> "float | None":
    """The amount rounded to the cent, or None if it is not a usable one.

    `json.loads` accepts NaN and Infinity, both of which pass an isinstance
    check and then defeat every comparison they touch — `max(0, nan)` is nan,
    and a nan line 15 prices the whole return at nan without raising anywhere.
    A bool passes `isinstance(x, int)`, which is how `true` reads as $1.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        finite = math.isfinite(value)
    except OverflowError:
        return None
    if not finite:
        return None
    return round(float(value), 2)


def _num(value, where: str) -> float:
    """The same question, answered by refusing instead of by None.

    Which of the two a caller wants is the difference between reading a line
    and reporting on one: an unusable COMPONENT must stop the build, while an
    unusable line already on the return is simply one the build replaces.
    """
    checked = _maybe_num(value)
    if checked is None:
        raise ReturnBuilderError(
            f"{redact(where)} must be a finite number, got "
            f"{redact(repr(value))}")
    # The RAW value, not `_maybe_num`'s rounded one: rounding an INPUT would
    # quietly move a component before anything summed it.
    return float(value)


def _path_num(doc: dict, dotted: str, where: str) -> float:
    """A dotted path into a nested section, absent reading as 0.

    The parameter is `dotted`, not `path`: the redaction sweep in
    `tests/test_secure_fs.py` reads a `{path...}` interpolation as a runtime
    filesystem path reaching a message unredacted, and it is structural on
    purpose — it cannot tell this one apart, and a name that has to be argued
    about is the wrong name.
    """
    node: object = doc
    for part in dotted.split("."):
        if not isinstance(node, dict):
            raise ReturnBuilderError(f"{where}: {dotted} is not a nested object")
        node = node.get(part)
        if node is None:
            return 0.0
    return _num(node, where)


def _amt(result: dict) -> float:
    """The Form 6251 AMT, Schedule 2 line 2 from TY2024 (line 1 before).

    Schedule 2 Part I is line 3: line 1z (additions to tax, of which this slice
    models line 1a, the Form 8962 repayment) plus line 2. `_schedule_2_part_1`
    adds the two; what line 17 must NOT be is checked in `_check_the_amt`.
    """
    return round(_path_num(result, "form_6251.amt", "form_6251.amt"), 2)


# AA120. Form 8962 is not computed: the reviewed form's Part II and III lines
# are recorded in this section and checked against the form's own arithmetic.
FORM_8962 = "form_8962"
_PTC_LINES = ("line_24_total_ptc", "line_25_advance_ptc", "line_26_net_ptc",
              "line_27_excess_advance_ptc", "line_28_repayment_limitation",
              "line_29_excess_advance_ptc_repayment")
# The fetched answer to whether the covered year limits the repayment (Table 5
# for line 28). OBBBA repealed the limit for tax years beginning after 2025;
# the TY2026 draft form reserves lines 28 and 29 and sends line 27 to Schedule
# 2 line 1a. A year switch here would be tax law in code (AGENTS.md §2).
REPAYMENT_LIMITATION = "federal.premium_tax_credit.repayment_limitation_applies"
# Table 5's line 28 amounts by column, lowest household-income band first.
REPAYMENT_LIMITS = "federal.premium_tax_credit.repayment_limitations"
# Form 8962 line 9's two questions. Part IV is refused; Part V moves line 26.
_PTC_PARTS = ("part_iv_allocation", "part_v_alternative_calculation")
# Part I lines 2a-5, required where Table 5 limits the repayment: line 5's
# band picks the line 28 amount, and line 2a is held to the return's AGI.
_PTC_PART_I = ("line_2a_modified_agi", "line_2b_dependents_modified_agi", "line_3_household_income",
               "line_4_federal_poverty_line", "line_5", "line_1_tax_family_size")
# Tables 1-1 to 1-3 (the prior year's poverty lines): eight printed rows and
# the amount added for each person above eight, by region of residence.
POVERTY_LINES = "federal.premium_tax_credit.poverty_lines"
_POVERTY_REGIONS = {"AK": "alaska", "HI": "hawaii"}  # every other state and DC: "contiguous"


def poverty_region(profile: dict) -> str:
    """The poverty table of the state where this household lives."""
    state = (profile.get("address") or {}).get("state")
    return _POVERTY_REGIONS.get(str(state or "").strip().upper(), "contiguous")


# The two cases the line 28 instructions send to Pub. 974, either of which
# can give a limitation above Table 5's (never below it).
PUB_974_REASONS = ("self_employed_health_insurance", "not_lawfully_present")



def _whole_dollars(amount: float) -> float:
    """The Form 1040 instructions' rounding: "drop amounts under 50 cents and
    increase amounts from 50 to 99 cents to the next dollar" (half up)."""
    return float(math.floor(round(amount, 2) + 0.5))


def _in_whole_dollars(section: dict) -> bool:
    """Lines 2a, 2b and 3 all rounded to whole dollars: "If you do round to
    whole dollars, you must round all amounts" (Form 1040 instructions)."""
    return all(_ptc_figure(section, line, signed=True) == _whole_dollars(_ptc_figure(section, line, signed=True))
               for line in _PTC_PART_I[:3])


@dataclass(frozen=True)
class PremiumTaxCredit:
    """The two Form 8962 figures that reach Form 1040, and line 2a where the
    repayment was read off Table 5 (the build holds it to the derived AGI)."""
    net_credit: float  # line 26 -> Schedule 3 line 9 -> line 31
    repayment: float   # line 29, or line 27 without a limitation -> Schedule 2 line 1a -> line 17
    modified_agi: "float | None" = None
    part_i_in_whole_dollars: bool = False  # lines 2a, 2b and 3 all rounded


def _ptc_blank_or_figure(section: dict, line: str, *, blank_ok: bool = True,
                         signed: bool = False) -> "float | None":
    """A Form 8962 line as the worked form records it: an amount to the cent,
    non-negative unless the form combines negatives (lines 2a and 2b). Absent
    is refused, never read as 0; null only where the form leaves it blank."""
    if line not in section:
        raise Blocked(f"form_8962.{line} is missing. Record every line of the worked Form 8962; "
                      "an absent line is not a zero.")
    value = section[line]
    if value is None and blank_ok:
        return None
    amount = _maybe_num(value)
    if amount is None or (value < 0 and not signed) or abs(value - amount) > 1e-9:
        raise Blocked(f"form_8962.{line} must be a{'n' if signed else ' non-negative'} amount in dollars "
                      "and cents" + (", or null where the form leaves it blank" if blank_ok else "") + ".")
    return amount


def _ptc_figure(section: dict, line: str, *, signed: bool = False) -> float:
    amount = _ptc_blank_or_figure(section, line, blank_ok=False, signed=signed)
    return 0.0 if amount is None else amount  # never None: blank_ok=False refuses null


def premium_tax_credit(result: dict, tax_law: "dict | None", filing_status: "str | None" = None,
                       profile: "dict | None" = None) -> "PremiumTaxCredit | None":
    """The reviewed Form 8962, held to the form's own arithmetic. None when the
    return carries no Form 8962 (absent, or the untouched template of nulls).

    Both directions that over-state a refund are refused: a net credit above
    what lines 24 and 25 allow, and a repayment below what lines 27-29 allow.
    """
    section = result.get(FORM_8962)
    if section is None:
        return None
    if not isinstance(section, dict):
        raise Blocked("form_8962 must be an object.")
    if all(section.get(key) is None for key in ("tax_year", *_PTC_PARTS, *_PTC_PART_I, *_PTC_LINES)):
        return None
    year = (result.get("meta") or {}).get("tax_year")
    if type(section.get("tax_year")) is not int or section["tax_year"] != year:
        raise Blocked("form_8962.tax_year must be the return's tax year: a Form 8962 "
                      "worked for another year does not reconcile this one.")
    for part in _PTC_PARTS:
        if type(section.get(part)) is not bool:
            raise Blocked(f"form_8962.{part} must be true or false: Form 8962 line 9 asks whether "
                          "policy amounts are allocated (Part IV) or the alternative calculation "
                          "for year of marriage is elected (Part V).")
    if section["part_iv_allocation"]:
        raise Blocked("Form 8962 Part IV (allocation of policy amounts with another taxpayer) is "
                      "not supported: line 25 then holds only this return's share of each shared "
                      "Form 1095-A, which needs its monthly column C. Work the form outside this "
                      "toolkit; this return can be a draft only.")
    line_24, line_25, line_26, line_27 = (_ptc_figure(section, line) for line in _PTC_LINES[:4])
    line_28, line_29 = (_ptc_blank_or_figure(section, line) for line in _PTC_LINES[4:])
    _check_lines_26_and_27(line_24, line_25, line_26, line_27, section["part_v_alternative_calculation"])
    if line_27 == 0:
        if line_28 is not None or line_29 not in (None, 0):
            raise Blocked("Form 8962 has no excess advance payment to repay (line 27 is 0), so lines "
                          "28 and 29 are skipped: record line 28 as null and line 29 as 0.")
        return PremiumTaxCredit(line_26, 0.0)
    return _repayment(section, line_26, line_27, line_28, line_29, tax_law,
                      filing_status or (result.get("meta") or {}).get("filing_status"), profile)


def _check_lines_26_and_27(line_24: float, line_25: float, line_26: float, line_27: float,
                           part_v: bool) -> None:
    """Lines 26 and 27. The TY2025 instructions, line 26: "If you elected the
    alternative calculation for year of marriage, and line 24 is greater than
    line 25, enter -0- on line 26 and skip lines 27 through 29." """
    alternative = part_v and line_24 > line_25
    net = 0.0 if alternative else max(0.0, line_24 - line_25)
    if abs(line_26 - net) > CENT:
        if alternative:
            raise Blocked(f"Form 8962 line 26 is {line_26:,.2f}. With the Part V alternative "
                          "calculation for year of marriage and line 24 above line 25, line 26 is 0 "
                          "and lines 27 through 29 are skipped.")
        raise Blocked(f"Form 8962 line 26 is {line_26:,.2f}, and lines 24 and 25 give {net:,.2f}: "
                      "the amount by which line 24 exceeds line 25, or 0. A return that elected the "
                      "Part V alternative calculation records part_v_alternative_calculation true.")
    if abs(line_27 - max(0.0, line_25 - line_24)) > CENT:
        raise Blocked(f"Form 8962 line 27 is {line_27:,.2f}, but lines 24 and 25 give "
                      f"{max(0.0, line_25 - line_24):,.2f}: line 27 is line 25 less line 24, "
                      "and 0 when line 25 is not more.")


def _table_5_column(filing_status: "str | None") -> str:
    """Table 5's column: one for single filers, one for any other status."""
    try:
        return "single" if _canonical_status(filing_status, "Form 8962 Table 5") == "SINGLE" else "other"
    except ProjectionError as exc:
        raise Blocked(str(exc)) from None


def _household_income_percentage(section: dict) -> "tuple[float, int]":
    """Form 8962 lines 2a-5: line 2a and line 5, the percentage Table 5 reads.

    Line 3: "Add the amounts on lines 2a and 2b. Combine them even if one or
    both of them are negative. If the total is less than zero, enter -0-."
    Worksheet 2: more than 400% of the poverty line enters 401; otherwise line 3
    over line 4, times 100, with "any numbers after the decimal point" dropped."""
    line_2a, line_2b = (_ptc_figure(section, line, signed=True) for line in _PTC_PART_I[:2])
    line_3, line_4 = (_ptc_figure(section, line) for line in _PTC_PART_I[2:4])
    # To the cent, as recorded: a form rounded to whole dollars rounds 2a and
    # 2b too ("you must round all amounts"), so line 3 is still their sum. A
    # rounded line 3 beside cents in 2a or 2b is mixed rounding, and a
    # half-dollar allowance let line 3 sit under a band's edge.
    if abs(line_3 - max(0.0, line_2a + line_2b)) > CENT:
        raise Blocked(f"Form 8962 line 3 is {line_3:,.2f}, but lines 2a and 2b give "
                      f"{max(0.0, line_2a + line_2b):,.2f}: line 3 is their sum, or 0 when it is negative.")
    if line_4 <= 0:
        raise Blocked("Form 8962 line 4 is the federal poverty line for the family size, from "
                      "Table 1-1, 1-2 or 1-3.")
    cents_3, cents_4 = round(line_3 * 100), round(line_4 * 100)
    expected = 401 if cents_3 > 4 * cents_4 else cents_3 * 100 // cents_4
    line_5 = section.get(_PTC_PART_I[4])
    if _maybe_num(line_5) is None or line_5 != expected:  # the raw value: a whole number
        raise Blocked(f"Form 8962 line 5 must be {expected}, Worksheet 2 of lines 3 and 4: the "
                      "percentage with its decimals dropped, or 401 above 400% of the poverty line.")
    return line_2a, expected


def _poverty_line(tax_law: "dict | None", state: object, family: int) -> float:
    """Line 4: Table 1-1, 1-2 or 1-3 for the family size and state, adding the
    table's amount for each person above eight."""
    if not isinstance(state, str) or len(state.strip()) != 2:
        raise Blocked("Form 8962 line 4 reads the poverty line for the state of residence: record "
                      "the profile's address.state.")
    leaf = f"{POVERTY_LINES}.{_POVERTY_REGIONS.get(state.strip().upper(), 'contiguous')}"
    table = _get_path(tax_law or {}, leaf)
    rows = table.get("rows") if isinstance(table, dict) else None
    extra = _maybe_num(table.get("each_additional")) if isinstance(table, dict) else None
    if not isinstance(rows, list) or len(rows) != 8 or extra is None or any(_maybe_num(row) is None for row in rows):
        raise Blocked(f"Form 8962 line 4 needs the covered year's poverty line table: fetch {leaf} "
                      "from the Form 8962 instructions with tax_law_fetcher.py set.")
    return float(rows[family - 1] if family <= 8 else rows[7] + (family - 8) * extra)


def confirmed_dependents(dependents: object) -> int:
    """How many real dependents the profile has. Every count here reads this,
    so a profile still carrying the placeholder neither adds a California
    exemption nor widens Form 8962's tax family."""
    return len(_real_dependents(dependents))


def _real_dependents(dependents: object) -> list[dict]:
    """The shipped template's placeholder entry (`_template_placeholder: true`)
    is not a dependent."""
    if (not isinstance(dependents, list) or any(not isinstance(d, dict) for d in dependents)
            or any(type(d.get("_template_placeholder", False)) is not bool for d in dependents)):
        raise ValueError("record the confirmed dependent list and boolean template markers")
    return [d for d in dependents if not d.get("_template_placeholder", False)]


def _check_tax_family(section: dict, tax_law: "dict | None", filing_status: "str | None",
                      profile: "dict | None") -> None:
    """Lines 1, 2b and 4 against the return. The tax family "generally includes
    you, your spouse if you are filing a joint return, and your dependents",
    and its exceptions only take people out, so line 1 is at most that count;
    a larger one raises line 4 and lowers line 5's band. Line 2b is the
    dependents' modified AGI (Worksheet 1-2): 0 when there are none."""
    if not isinstance(profile, dict):
        raise Blocked("Form 8962 lines 1, 2b and 4 are read against the taxpayer profile.")
    try:
        dependents = confirmed_dependents(profile.get("dependents", []))
    except ValueError as exc:
        raise Blocked(str(exc)) from None
    joint = _canonical_status(filing_status, "Form 8962 line 1") == "MFJ"
    most = 1 + joint + dependents
    family = section.get(_PTC_PART_I[5])
    if type(family) is not int or not 1 <= family <= most:
        raise Blocked(f"Form 8962 line 1 (tax family size) must be a whole number from 1 to {most}: "
                      "you, your spouse on a joint return, and the dependents the profile lists.")
    if not dependents and _ptc_figure(section, _PTC_PART_I[1], signed=True) != 0:
        raise Blocked("Form 8962 line 2b is the modified AGI of your dependents who must file "
                      "(Worksheet 1-2), and the profile lists no dependents: it is 0.")
    expected = _poverty_line(tax_law, (profile.get("address") or {}).get("state"), family)
    if _ptc_figure(section, _PTC_PART_I[3]) != expected:
        raise Blocked(f"Form 8962 line 4 must be {expected:,.2f}, the poverty line for a tax family "
                      "of line 1's size in the state of residence (Tables 1-1 to 1-3).")


def _check_line_28(section: dict, line_5: int, line_28: "float | None", limit: "float | None") -> None:
    """Line 28 against Table 5. A limitation below the table's under-states the
    repayment and is always refused. One above it, or a blank, comes only from
    the two cases the instructions send to Pub. 974, recorded by name."""
    shown = "blank" if line_28 is None else f"{line_28:,.2f}"
    reason = section.get("line_28_pub_974_reason")
    if reason is not None and reason not in PUB_974_REASONS:
        raise Blocked("form_8962.line_28_pub_974_reason names the Pub. 974 case behind line 28: "
                      f"one of {', '.join(PUB_974_REASONS)}, or null.")
    if limit is None:
        if line_28 is not None:
            raise Blocked(f"Form 8962 line 5 is {line_5}: Table 5 gives no repayment limitation at 400 "
                          "or more, so line 28 stays blank and line 29 is line 27.")
        return
    if line_28 is not None and line_28 < limit:
        raise Blocked(f"Form 8962 line 28 is {shown}, below Table 5's {limit:,.2f} for line 5 of "
                      f"{line_5} and this filing status: a repayment limitation is never less than "
                      "the table's amount.")
    if line_28 != limit and reason is None:
        raise Blocked(f"Form 8962 line 28 is {shown}, and Table 5 gives {limit:,.2f} for line 5 of "
                      f"{line_5} and this filing status. A different limitation comes only from Pub. "
                      "974's worksheets, for a self-employed health insurance deduction or an enrollee "
                      "not lawfully present: record form_8962.line_28_pub_974_reason with that "
                      "worksheet, or work lines 1-5 again.")


def _repayment(section: dict, line_26: float, line_27: float, line_28: "float | None",
               line_29: "float | None", tax_law: "dict | None",
               filing_status: "str | None", profile: "dict | None") -> PremiumTaxCredit:
    """Line 29, or line 27 in a year without the limitation."""
    limited = _get_path(tax_law or {}, REPAYMENT_LIMITATION)
    if type(limited) is not bool:
        raise Blocked(f"Form 8962 line 27 is {line_27:,.2f}, and whether the covered year limits "
                      f"its repayment is not in the cache: fetch {REPAYMENT_LIMITATION} from the "
                      "covered year's Form 8962 instructions with tax_law_fetcher.py set.")
    if not limited:
        if line_28 is not None or line_29 is not None:
            raise Blocked("The covered year has no repayment limitation: its Form 8962 reserves "
                          "lines 28 and 29, and line 27 is the repayment on Schedule 2 line 1a. "
                          "Record lines 28 and 29 as null.")
        return PremiumTaxCredit(line_26, line_27)
    column = _table_5_column(filing_status)
    leaf = f"{REPAYMENT_LIMITS}.{column}"
    allowed = _get_path(tax_law or {}, leaf)
    if (not isinstance(allowed, list) or len(allowed) != 3
            or any(_maybe_num(amount) is None or amount <= 0 for amount in allowed)):
        raise Blocked(f"Form 8962 line 27 is {line_27:,.2f} in a year that limits its repayment, "
                      f"and the cache has no Table 5 amounts for line 28: fetch {leaf} from the "
                      "covered year's Form 8962 instructions with tax_law_fetcher.py set.")
    _check_tax_family(section, tax_law, filing_status, profile)
    modified_agi, line_5 = _household_income_percentage(section)
    # Table 5: less than 200; at least 200 but less than 300; at least 300 but
    # less than 400; 400 or more leaves line 28 blank.
    band = None if line_5 >= 400 else 0 if line_5 < 200 else 1 if line_5 < 300 else 2
    _check_line_28(section, line_5, line_28, None if band is None else float(allowed[band]))
    expected = line_27 if line_28 is None else min(line_27, line_28)
    if line_29 is None or abs(line_29 - expected) > CENT:
        raise Blocked(f"Form 8962 line 29 must be {expected:,.2f}: the smaller of line 27 and "
                      "line 28, or line 27 when line 28 is blank.")
    return PremiumTaxCredit(line_26, line_29, modified_agi, _in_whole_dollars(section))


def _check_modified_agi(modified_agi: float, g: "Callable[[str], float]", whole_dollars: bool) -> None:
    """Worksheet 1-1, line 2a: "1. Enter your AGI from Form 1040 ... line 11a",
    plus "2. ... tax-exempt interest from Form 1040 ... line 2a", "3. ... Form
    2555, lines 45 and 50" and "4. ... If line 6a is more than line 6b, subtract
    line 6b from line 6a". None of lines 2-4 is negative, so a line 2a below
    lines 1, 2 and 4 under-states household income, which picks a lower Table 5
    band and a smaller repayment. Read on the DERIVED lines, after the build.

    The floor rounded half up passes on a form rounded throughout, never beside
    cents in lines 2b or 3: 2a rounded down with 2b in cents moved line 5 from
    200 to 199 (p36)."""
    floor = round(g("line_11_agi") + g("line_2a_tax_exempt_interest")
                  + max(0.0, g("line_6a_social_security") - g("line_6b_taxable_ss")), 2)
    if modified_agi >= floor - CENT:
        return
    if modified_agi == _whole_dollars(floor) and not whole_dollars:
        raise Blocked(f"Form 8962 line 2a is {modified_agi:,.2f}, its {floor:,.2f} floor rounded to whole "
                      "dollars, but line 2b or line 3 carries cents. \"If you do round to whole dollars, "
                      "you must round all amounts\": round lines 2a, 2b and 3 alike, or enter line 2a "
                      "to the cent.")
    if modified_agi != _whole_dollars(floor):
        raise Blocked(f"Form 8962 line 2a (modified AGI) is {modified_agi:,.2f}, below the "
                      f"{floor:,.2f} that Form 1040 lines 11, 2a, 6a and 6b give (Worksheet 1-1): "
                      "line 2a is AGI plus tax-exempt interest and untaxed social security, and "
                      "any Form 2555 exclusion.")


def schedule_2_line_1a(result: dict, tax_law: "dict | None", filing_status: "str | None" = None,
                       profile: "dict | None" = None) -> float:
    """The Form 8962 repayment on Schedule 2 line 1a, for a reader asking how
    much of line 17 is not AMT. 0 when the return has no readable Form 8962,
    so the whole line stays the AMT's to review. The caller passes the status
    the return reads, meta then profile, as the builder does."""
    try:
        ptc = premium_tax_credit(result, tax_law, filing_status, profile)
    except ReturnBuilderError:
        return 0.0
    return ptc.repayment if ptc else 0.0


def _schedule_2_part_1(result: dict, ptc: "PremiumTaxCredit | None") -> float:
    """Form 1040 line 17: Schedule 2 line 3 = line 1z (the Form 8962
    repayment on line 1a) + line 2 (the AMT)."""
    return round(_amt(result) + (ptc.repayment if ptc else 0.0), 2)


def _check_the_amt(result: dict, ptc: "PremiumTaxCredit | None" = None) -> None:
    """A PRESENT `form_6251` whose `amt` is null is not a zero AMT: the section
    is written when the form applies, so a null there is a computation that did
    not finish, and read as zero it drops out of total tax exactly as the
    missing line-17 field used to.

    A recorded line 17 ABOVE the AMT plus the Form 8962 repayment means
    Schedule 2 Part I carries something else, and rebuilding it from those two
    would take the difference out of total tax. Refuse rather than replace.
    BELOW is the ordinary stale-or-not-yet-filled case — the first build pass
    runs before Step 6.5 — and is simply rebuilt, because a gate that fires on
    correct in-progress work is one an agent learns to reason past.
    """
    form_6251 = result.get("form_6251")
    if isinstance(form_6251, dict) and form_6251.get("amt") is None:
        raise Blocked(
            "form_6251 is present and its `amt` is null. The section is written "
            "when the form applies, so a null AMT is an unfinished computation "
            "rather than a zero — and read as zero it drops straight out of "
            "Form 1040 lines 18, 22 and 24.")
    recorded = (result.get("form_1040") or {}).get(AMT_FIELD)
    if recorded is None:
        return
    recorded = _num(recorded, f"form_1040.{AMT_FIELD}")
    part_1 = _schedule_2_part_1(result, ptc)
    if recorded - part_1 > CENT:
        raise Blocked(
            f"Form 1040 line 17 reads {recorded:,.2f} against a Form 6251 "
            f"AMT of {_amt(result):,.2f} and a Form 8962 excess advance credit "
            f"repayment of {(ptc.repayment if ptc else 0.0):,.2f}. Schedule 2 "
            "Part I is those two here, and the other additions to tax on line 1z "
            "are not modeled, so rebuilding line 17 would remove the difference "
            "from total tax. A repayment belongs in form_8962, never typed "
            "into line 17.")


def _recorded_amt_stands(result: dict, regular: float) -> bool:
    """Whether Form 6251 was worked, here or in tax software, and its own totals agree with its `amt`."""
    minimum, income, exemption = (_path_num(result, f"form_6251.{name}", f"form_6251.{name}")
                                  for name in ("tmt", "amti", "exemption_allowed"))
    if not minimum:
        # Line 7 is really 0 where the exemption covers all of the income.
        return _amt(result) > 0 or 0 < income <= exemption
    owed = max(0.0, minimum - regular)
    if abs(owed - _amt(result)) >= 2:  # whole-dollar lines may each drop cents
        raise Blocked(f"form_6251 shows a tentative minimum tax of {minimum:,.2f}. The regular tax for its line 10 is {regular:,.2f}, so "
                      f"`amt` must be {owed:,.2f}, and it reads {_amt(result):,.2f}. Work Step 6.5 again.")
    return True


def _check_the_amt_income(result: dict, expected: float) -> None:
    """A form worked before the deductions or the options changed agrees with itself, so its own `amt` cannot show it."""
    income = _path_num(result, "form_6251.amti", "form_6251.amti")
    if not income:
        raise Blocked("form_6251 has its tax and no `amti`. Copy `amti`, `exemption_allowed` and `tmt` too, or work Step 6.5 again.")
    if abs(income - expected) >= 5:  # each whole-dollar line may drop cents
        raise Blocked(f"form_6251 `amti` is {income:,.2f}, {abs(income - expected):,.2f} {'less' if income < expected else 'more'} than this return's "
                      f"{expected:,.2f}. If the return changed after the form, work Step 6.5 again. If the difference is private-activity bond interest, "
                      "a gain that is smaller for this tax or another adjustment, write it in `form_6251.private_activity_bond_interest`, `form_6251.long_term_gain_adjustment` or `form_6251.other_adjustments`.")


def _amt_additions(result: dict, itemized: bool) -> dict:
    """What Form 6251 lines 2a, 2b, 2i and 3 change in the taxable income, as `compute_form_6251` names it."""
    taxes = cut = 0.0
    if itemized:
        # The section 68 cut is not made for this tax (section 56(b)(1)(E)).
        cut = _path_num(result, "schedule_a.obbba_70111_reduction", "schedule_a.obbba_70111_reduction")
        taxes = _path_num(result, "schedule_a.salt_deductible", "schedule_a.salt_deductible")
        if _section(result, "form_1116_ftc").get("method") == "deduction":  # Schedule A line 6, inside line 7
            taxes += max(_path_num(result, f"form_1116_ftc.{name}", name)
                         for name in ("foreign_tax_paid_usd", "foreign_tax_paid_on_statements_usd"))
    return {"salt_deducted": taxes,
            "iso_bargain_element": _path_num(result, "form_6251.iso_bargain_element", "form_6251.iso_bargain_element"),
            "private_activity_bond_interest": _path_num(result, "form_6251.private_activity_bond_interest", "form_6251.private_activity_bond_interest"),
            "long_term_gain_adjustment": _path_num(result, "form_6251.long_term_gain_adjustment", "form_6251.long_term_gain_adjustment"),
            "other_adjustments": _path_num(result, "form_6251.other_adjustments", "form_6251.other_adjustments")
            - cut - _path_num(result, "form_1040.taxable_state_refund", "form_1040.taxable_state_refund"),
            "senior_deduction": _section_151_add_back(result)}


def _medicare_pay(result: dict, ledger) -> "tuple[float, float, float]":
    """All Medicare wages, the most on one W-2, and box 1 above what a W-2 without box 5 is counted with: its boxes 3 and 7."""
    boxes = [dict(record.key_boxes) for record in ledger if record.skipped is None]
    pay = [row.get("medicare_wages", row.get("ss_wages", 0) + row.get("ss_tips", 0)) for row in boxes]
    reviewed = _section(result, "form_8959_additional_medicare").get("line_4_total_medicare_wages")
    unread = sum(max(0, row.get("wages", 0) - counted) for row, counted in zip(boxes, pay, strict=True) if "medicare_wages" not in row)
    counted = round(sum(pay), 2)
    if reviewed is None:
        return counted, max(pay, default=0), unread
    if isinstance(reviewed, bool) or not isinstance(reviewed, (int, float)) or not math.isfinite(reviewed) or 0 < reviewed < counted - 1:
        raise ValueError(f"Form 8959 line 4 must be a number and at least the {counted:,.2f} of Medicare wages on the W-2s")
    return max(counted, reviewed), max(pay, default=0), unread if reviewed < counted + unread else 0


def _employer_medicare_rate(tax_law: dict) -> float:
    return _maybe_num((((tax_law.get("federal") or {}).get("additional_medicare_tax")) or {}).get("rate")) or 0.0


def _proved_withholding(result: dict, ledger, rate: float) -> "tuple[float, str]":
    """What the W-2s and the Forms W-2G prove on line 25c, and what is wrong with box 6 (`compare_typed_lines`)."""
    from agents.lib.tax_computations import _ROUNDING, _WITHHOLD_ABOVE, additional_medicare_withheld
    boxes = [dict(record.key_boxes) for record in ledger if record.skipped is None]
    missing = any(row.get("medicare_wages", 0) > _WITHHOLD_ABOVE and "medicare_tax_withheld" not in row for row in boxes)
    shown, proved = additional_medicare_withheld(boxes, rate)
    other = _section(result, "other_forms_withholding")
    return round(proved + ((other.get("w2g_withholding") or 0) if other.get("computed_tax_year") else 0), 2), (
        "missing" if missing else "high" if shown > proved + _ROUNDING else "")


def _business_earned_income(result: dict, computed: "dict | None") -> float:
    """The known net profit or loss of a business less half of its tax. A Schedule K-1 can hold more, and no line names it."""
    if computed is not None:
        return round(computed["schedule_1_line_3_business_income"] - computed["schedule_1_line_15_deductible_se_tax"], 2)
    return _section(result, "schedule_c").get("line_31_net") or 0


def _more_investment_income(result: dict, profile: dict) -> bool:
    """Income that Form 8960 can hold beside interest, dividends and the gain on line 7."""
    return bool(_section(result, "schedule_e_rentals").get("computed_tax_year")
                or _section(result, "schedule_1_other_income").get("miscellaneous_other_income")
                or _section(result, "form_1040").get("schedule_e_k1_income") or (profile.get("flags") or {}).get("has_k1_income"))


def _check_the_typed_lines(result: dict, lines: dict, ledger, profile: dict, tax_law: dict, business_tax: "dict | None",
                           medicare: "dict | None") -> None:
    """Only the final check asks: the credits and the other taxes are typed after the first build."""
    from agents.lib.tax_computations import compare_typed_lines
    from agents.lib.tax_computations.federal.source_reconciliation import hsa_additional_tax
    try:
        pay, highest, unread = _medicare_pay(result, ledger)
        proved, box_6 = _proved_withholding(result, ledger, _employer_medicare_rate(tax_law))
        stops, notes = compare_typed_lines(
            lines, profile, tax_law, _filing_status(profile, result), _tax_year(result, profile), medicare_wages=pay,
            highest_medicare_wages=highest, unread_medicare_wages=unread, business_income=_business_earned_income(result, business_tax),
            more_investment_income=_more_investment_income(result, profile), se_tax=(business_tax or {}).get("schedule_2_line_4_se_tax", 0),
            computed_medicare_tax=(medicare or {}).get("line_18_total_additional_tax", 0), proved_withholding=proved, box_6=box_6,
            hsa_tax=hsa_additional_tax(result))
    except (ValueError, TypeError) as exc:
        raise Blocked(f"Form 1040 lines 19, 23, 25c and 28: {redact(exc)}") from None
    for note in notes:
        print(f"NOTE: {note}", file=sys.stderr)
    if stops:
        raise Blocked(" ".join(stops))


def _check_the_amt_figures(result: dict, worked: dict, priced_here: bool) -> None:
    """The exemption of another filing status, or a wrong rate, gives a form that agrees with itself.

    A form of tax software keeps its own tax where this module does not price it; its exemption is the year's all the same."""
    exemption = _path_num(result, "form_6251.exemption_allowed", "form_6251.exemption_allowed")
    # Priced here, a form without this line has its tax compared below. Elsewhere nothing else would look at it.
    if (exemption or not priced_here) and abs(exemption - worked["exemption_allowed"]) >= 5:
        raise Blocked(f"form_6251 `exemption_allowed` is {exemption:,.2f}, and for this filing status, year and income it is "
                      f"{worked['exemption_allowed']:,.2f}. Work Step 6.5 again with `federal.amt` of this filing status.")
    if priced_here and abs(_amt(result) - worked["amt"]) >= 5:
        raise Blocked(f"form_6251 `amt` is {_amt(result):,.2f}, and the income, gains and exemption of this return give {worked['amt']:,.2f}. "
                      "Work Step 6.5 again.")


def _check_schedule_1a(result: dict, lines: dict, profile: dict, tax_law: dict, filing_status: str, year: int) -> None:
    """Each part of line 13b is at most what its own amount, the age answers and the income allow. The parts are copied by hand."""
    from agents.lib.tax_computations import _ROUNDING, compute_schedule_1a
    sheet, flags = _section(result, "schedule_1a"), profile.get("flags") or {}
    held = {part: _path_num(result, f"schedule_1a.{part}.allowed", f"schedule_1a.{part}.allowed") for part in ("tips", "overtime", "car_loan", "senior")}
    raw = {part: _path_num(result, f"schedule_1a.{part}.raw", f"schedule_1a.{part}.raw") for part in ("tips", "overtime", "car_loan")}
    claimed = _path_num(result, "form_1040.line_13b_schedule_1a_deductions", "form_1040.line_13b_schedule_1a_deductions")
    total = _path_num(result, "schedule_1a.total", "schedule_1a.total")
    if abs(claimed - sum(held.values())) > _ROUNDING or total and abs(total - sum(held.values())) > _ROUNDING:
        raise Blocked(f"form_1040.line_13b_schedule_1a_deductions holds {claimed:,.2f}, and the `allowed` parts of schedule_1a add up to {sum(held.values()):,.2f}"
                      f" (its `total` is {total:,.2f}). "
                      "Copy the total of compute_schedule_1a to line 13b, or correct the parts, and run the builder again.")
    recorded = _maybe_num(sheet.get("magi")) or 0.0
    if _claims_form_2555(profile) and recorded <= lines["line_11_agi"]:
        if not any(held.values()):
            return  # the excluded income is not known here, so neither is a deduction left out
        raise Blocked("schedule_1a.magi must be the income of line 11 plus the income that Form 2555 excludes (its lines 45 and 50). "
                      "Without that income the Schedule 1-A deductions are too large. Record it and run compute_schedule_1a again.")
    # The excluded foreign income only adds to AGI, so a smaller recorded MAGI is from before a change.
    magi = max(lines["line_11_agi"], recorded)

    def work(income: float) -> dict:
        return compute_schedule_1a(
            filing_status, year, income, (tax_law.get("federal") or {}).get("schedule_1a") or {}, qualified_tips=raw["tips"],
            overtime_premium=raw["overtime"], car_loan_interest=raw["car_loan"], primary_age_65=flags.get("age_65_plus_primary") is True,
            spouse_age_65=flags.get("age_65_plus_spouse") is True)

    try:
        # A form in whole dollars can stand one step of 1,000 below the income with its cents.
        worked, most = work(magi), work(min(magi, math.floor(magi + 0.5)))
    except ValueError as exc:
        if not any(held.values()):
            return  # nothing is claimed, and the filing check asks for the figures of an older person
        raise Blocked(f"Schedule 1-A: {redact(exc)}") from None
    over = [f"{part} {held[part]:,.2f}, at most {most[part]['allowed']:,.2f}" for part in held if held[part] > most[part]["allowed"] + _ROUNDING]
    if over:
        raise Blocked("Schedule 1-A (line 13b) claims more than this return allows: " + "; ".join(over) + ". `senior` needs a true "
                      "`flags.age_65_plus_primary`, or `age_65_plus_spouse` on a joint return; each other part needs its own amount in `raw`. "
                      "Run compute_schedule_1a again with the current income, and copy its parts.")
    if worked["total"] > sum(held.values()) + _ROUNDING:
        print(f"NOTE: Schedule 1-A allows {worked['total']:,.2f}, and line 13b holds {sum(held.values()):,.2f}. Claim the rest unless the person has no "
              "Social Security number that is valid for work.", file=sys.stderr)


def _check_the_amt_was_worked(result: dict, lines: dict, tax_law: dict, filing_status: str, year: int, *, worked_elsewhere: bool = False) -> None:
    """The template's Form 6251 reads 0, so a return that never ran Step 6.5 looked finished with its AMT missing.

    Only the final check asks: the first build runs before that step. `worked_elsewhere`: Form 2555 or a special-rate gain is on the return."""
    from agents.lib.tax_computations import compute_form_6251
    credit = _path_num(result, "form_1040.schedule_3_line_1_foreign_tax_credit", "schedule_3_line_1_foreign_tax_credit")
    # Form 6251 line 10: Schedule 2 line 1z, the Form 8962 repayment here, counts as regular tax.
    regular_tax = max(0.0, lines["line_16_tax"] + lines[AMT_FIELD] - _amt(result) - credit)
    recorded = _recorded_amt_stands(result, regular_tax)
    itemized = _section(result, "schedule_a").get("use_itemized") is True
    additions = _amt_additions(result, itemized)
    federal, key = tax_law.get("federal") or {}, _full_status_key(filing_status)
    figures, column = federal.get("amt") or {}, "single" if key == "hoh" else key
    exemption, phaseout = ((figures.get(name) or {}).get(column) for name in ("exemption", "phaseout_start"))
    breakpoint_28 = figures.get("rate_28_breakpoint")
    if exemption is None or phaseout is None or breakpoint_28 is None:
        if recorded:
            return
        # The exemption phases out only far inside the 35% bracket, and below it the regular tax is the higher one.
        brackets = ((federal.get("filing_statuses") or {}).get(key) or {}).get("brackets") or []
        high = any(row["rate"] >= 0.35 and lines["line_15_taxable_income"] > row["min"] for row in brackets)
        if high or additions["salt_deducted"] or additions["iso_bargain_element"]:
            raise Blocked("This return can owe the alternative minimum tax: it has a high income, deducts state, local or foreign taxes, or "
                          "holds exercised stock options. The tax-law file does not have `federal.amt`. Run /tax-setup, then Step 6.5.")
        return
    short, long = _schedule_d_nets(result)
    dividends, gain = lines["line_3a_qualified_dividends"], max(0.0, min(long, short + long))
    zero, fifteen = capital_gains_limits(tax_law, filing_status, "Form 6251") if dividends or gain or not recorded else (None, None)
    try:
        worked = compute_form_6251(
            round(lines["line_11_agi"] - lines["line_14_total_deductions"], 2), filing_status, year, regular_tax,
            exemption, phaseout, breakpoint_28, **additions, amt_ftc=credit,
            standard_deduction_taken=0.0 if itemized else lines["line_12_standard_deduction"],
            qualified_dividends=dividends, net_ltcg=gain,
            zero_pct_limit=zero, fifteen_pct_limit=fifteen, exemption_phaseout_rate=figures.get("phaseout_rate"))
    except ValueError as exc:
        raise Blocked(f"Work Form 6251, Step 6.5: {exc}") from None
    special = sum(max(0.0, _path_num(result, path, path)) for path in (
        f"schedule_d.{LINE_18}", f"schedule_d.{LINE_19}", "schedule_a.form_4952_line_4g"))
    if recorded:
        _check_the_amt_income(result, worked["amti"])
        # Form 1116 has a second limit for this tax: it can give a credit here and none against the regular tax. Form 2555 has a second worksheet.
        own_credit = _section(result, "form_1116_ftc").get("method") == "form_1116"
        _check_the_amt_figures(result, worked, not (special or own_credit or worked_elsewhere))
        most = max(0.0, worked["tmt"] + credit - regular_tax)
        if own_credit and not (special or worked_elsewhere) and _amt(result) >= most + 5:
            raise Blocked(f"form_6251 `amt` is {_amt(result):,.2f}, and without any foreign tax credit it is at most {most:,.2f}. Work Form 6251 again.")
        return
    # Priced above at 0%, 15% or 20%. Form 6251 taxes these gains at no more than 28%, and only what the exemption leaves.
    special = min(max(0.0, worked["amti"] - worked["exemption_allowed"]), special)
    if special and worked["tmt"] + 0.28 * special - regular_tax >= 1:
        raise Blocked("This return can owe the alternative minimum tax, and it has gains with a special rate (Schedule D line 18 or 19, or "
                      "Form 4952 line 4g) that Step 6.5 does not work. Work Form 6251 in tax software and copy `amti`, `exemption_allowed`, `tmt` and `amt`.")
    if worked["amt"] >= 1:
        raise Blocked(f"The alternative minimum tax was not worked, and this return owes about {worked['amt']:,.0f} of it. Run Step 6.5, "
                      "record form_6251, and build again.")


def _the_name_meant(typed: str) -> str:
    """What to do with an unknown line. The fields keep the numbers of 2025, and an agent can type those of the 2026 form."""
    from agents.lib.pdf_render import _LINES_2026
    printed = {field: _LINES_2026["form_1040"].get(field, field) for field in SLICE_FIELDS}
    fields = ([field for field, name in printed.items() if name == typed]
              or sorted(field for field, name in printed.items() if form_line(typed) in (form_line(field), form_line(name))))
    if not fields:  # `line_13` for 13a, or `line_12a` for 12; `line_1c` is neither
        number, letter = re.fullmatch(r"(\d*)(.*)", form_line(typed)).groups()  # type: ignore[union-attr]
        fields = sorted(f for f in SLICE_FIELDS if number and (form_line(f) == number if letter else re.fullmatch(number + "[a-z]", form_line(f))))
    if fields:
        return f"{typed}: the name is {' or '.join(fields)}. Move the amount there and remove this line."
    return (f"{typed}: this toolkit has no field for it. Never add the amount to another line. Remove it here, and tell the "
            "person to finish the return in tax software, because the totals here leave the amount out.")


def _check_components(lines: dict) -> None:
    """The COMPONENTS, before anything is summed over them.

    Both checks are on the INPUTS only, and that boundary is the point. A
    DERIVED line may legitimately be negative — line 9 with a large Schedule 1
    loss, line 11 for a taxpayer whose business lost money — so checking the
    sign inside the reader every rule calls would refuse a correct return at
    the moment its own arithmetic produced the figure. Line 15 is where a
    negative stops mattering, and it has the statutory floor.
    """
    missing = sorted(f for f in COMPONENT_FIELDS if lines.get(f) is None)
    if missing:
        raise Blocked(
            f"form_1040 is missing {len(missing)} line(s) this slice sums over: "
            f"{', '.join(missing)}. An ABSENT component is not a zero — it is a "
            "line nobody has decided yet, and reading it as zero drops that "
            "income or that tax out of every total below it while the totals "
            "still look computed. `result_template.json` ships every one of "
            "them at 0, so a missing one means the section was never "
            "initialised; run /tax-setup.")
    unknown = sorted(f for f, value in lines.items() if f.startswith("line_") and f not in SLICE_FIELDS and value not in (None, 0))
    if unknown:
        raise Blocked("form_1040 has an amount on a line that nothing reads, so it would be left out of the tax and the refund. "
                      + " ".join(map(_the_name_meant, unknown)))
    for field in sorted(COMPONENT_FIELDS - MAY_BE_NEGATIVE):
        value = _num(lines[field], f"form_1040.{field}")
        if value < 0:
            raise Blocked(
                f"form_1040.{field} is {value:,.2f}. Only a capital loss "
                "(line 7) and a Schedule 1 net loss (line 8) may be negative "
                "among the components of Form 1040 lines 1-38; a negative "
                "anywhere else reaches total tax as a refund nobody is owed.")


def _check_taxable_benefits(result: dict, profile: dict) -> None:
    """Line 6b is typed. 0 and 50,000 both reached the package beside a worksheet that gave 17,000."""
    from agents.lib.material_evidence import BENEFITS_ITEM, regular_worksheet_confirmed, worksheet_adjustments
    from agents.lib.tax_computations import benefits_worksheet_problem

    form = _section(result, "form_1040")
    benefits, taxable = (_num(form.get(f) or 0, f"form_1040.{f}") for f in ("line_6a_social_security", "line_6b_taxable_ss"))
    if not benefits and not taxable:
        return
    if taxable > .85 * max(0.0, benefits) + 1:  # IRC 86(a)(2), for every method
        raise Blocked(f"Form 1040 line 6b is {taxable:,.2f}, and at most 85% of line 6a ({benefits:,.2f}) can be taxable.")
    if not regular_worksheet_confirmed(result):
        print(f"NOTE: line 6b ({taxable:,.2f}) has no confirmed worksheet. Work it with compute_taxable_ss and record it in social_security_worksheet. For a "
              f"lump-sum election or the IRA worksheet of Pub. 590-A, the final package asks for the review {BENEFITS_ITEM}.", file=sys.stderr)
        return
    status = _filing_status(profile, result)
    try:
        problem = benefits_worksheet_problem(result, worksheet_adjustments(result), status, _tax_year(result, profile), 1.0)
    except (ValueError, TypeError) as exc:
        problem = f"social_security_worksheet.inputs: {redact(exc)}"
    if problem:
        raise Blocked(f"Taxable Social Security: {problem}")
    sheet, flags = result["social_security_worksheet"]["inputs"], _section(profile, "flags")
    apart = flags.get("lived_apart_from_spouse_all_year")
    if _canonical_status(status, "line 6b") == "MFS" and (not isinstance(apart, bool) or sheet["lived_apart_from_spouse_all_year"] is not apart):
        raise Blocked("Taxable Social Security: the worksheet and flags.lived_apart_from_spouse_all_year of the profile do not say the same. Ask the person if "
                      "they lived apart from their spouse for all of the year, write the answer in the profile, and correct the one that is wrong.")
    if not sheet["excluded_income_addbacks"] and any(flags.get(flag) is True for flag in (
            "has_adoption_expenses", "lives_abroad", "claims_foreign_earned_income_exclusion", "bona_fide_territory_resident")):
        print("NOTE: excluded_income_addbacks is 0 in the Social Security worksheet. Adoption benefits from an employer (Form 8839), the foreign income and "
              "housing amounts of Form 2555 and the excluded income of a U.S. territory are not taxed, and they still make more of the benefits taxable. If this return has any, add them there.", file=sys.stderr)


_SCHEDULE_D_NETS = (("part_i_short_term", "line_7_net_short_term"), ("part_ii_long_term", "line_15_net_long_term"))


def _missing_schedule_d_nets(result: dict) -> "list[str]":
    """The nets `_schedule_d_nets` reads as zero because none is recorded."""
    schedule = _section(result, "schedule_d")
    return [f"schedule_d.{part}.{line}" for part, line in _SCHEDULE_D_NETS
            if _section(schedule, part).get(line) is None]


def _schedule_d_nets(result: dict) -> "tuple[float, float]":
    """Schedule D's short- and long-term nets — the ONE read of them.

    Both the line-7 cross-check and the line-16 worksheet need these, and
    reading them twice is how the check and the computation come to disagree
    about what Schedule D says.
    """
    short, long = (f"schedule_d.{part}.{line}" for part, line in _SCHEDULE_D_NETS)
    return (_path_num(result, short, "schedule_d short-term net"),
            _path_num(result, long, "schedule_d long-term net"))


def _check_line_13c(result: dict, filing_status: str, tax_law: dict, year: int) -> None:
    """The gifts beside the standard deduction (IRC 170(p)): the line was added to the deductions in any year, with any amount, and gifts
    that were worked out and never copied to it were lost without a word."""
    from agents.lib.tax_computations import compute_charitable_non_itemizer
    claimed = _section(result, "form_1040").get("line_13c_charitable_non_itemizer") or 0
    gifts = _section(result, "charitable_non_itemizer")
    if not claimed and not gifts.get("raw"):
        if gifts.get("allowed"):  # the function returns it, and `raw` is written by hand
            raise Blocked("charitable_non_itemizer has an `allowed` amount, and neither its `raw` nor form_1040.line_13c_charitable_non_itemizer has one. "
                          "Write the cash gifts in `raw` and copy `allowed` to the line.")
        return
    limits = (tax_law.get("federal") or {}).get("charitable_non_itemizer") or {}
    try:
        allowed = compute_charitable_non_itemizer(
            gifts.get("raw") or 0, filing_status, year, _section(result, "schedule_a").get("use_itemized") is True,
            amount=limits.get("amount"), joint_amount=limits.get("joint_amount"))
    except ValueError as exc:
        raise Blocked(f"form_1040.line_13c_charitable_non_itemizer: {redact(exc)}") from None
    if abs(claimed - allowed["allowed"]) > 1:
        raise Blocked(f"form_1040.line_13c_charitable_non_itemizer holds {claimed:,.2f}, and compute_charitable_non_itemizer allows {allowed['allowed']:,.2f} for the "
                      f"cash gifts in `charitable_non_itemizer.raw`. Copy that amount to the line. A gift that the person does not claim comes out of `raw`. {' '.join(allowed['notes'])}")


def check(result: dict, profile: "dict | None" = None, *, filing_status: str | None = None,
          tax_law: "dict | None" = None) -> "PremiumTaxCredit | None":
    """Everything wrong with the return AS RECORDED, in one place and before
    any arithmetic. Returns the checked Form 8962 figures the build carries.

    The profile supplies opening workpapers for the applicable tax sections,
    and the law whether the covered year limits a Form 8962 repayment.

    Split across the value-assemblers it was easier to write in, a reader
    looking for "what does this refuse" had to open a function whose name says
    it only gathers numbers.

    What is NOT here is `_check_in_scope`, and its absence is deliberate.
    Everything above is a defect in the return; scope is this module declining
    to govern a correct one, `--check` records that as a PASS, and a pass must
    never be granted ahead of a refusal it would waive. So `build` asks it LAST
    — after these checks and after the return has been priced.
    """
    _check_components(result.get("form_1040") or {})
    ptc = premium_tax_credit(result, tax_law, filing_status, profile)
    _check_the_amt(result, ptc)
    _check_the_payments(result, (filing_status, (result.get("meta") or {}).get("filing_status"),
                                 (profile or {}).get("filing_status")), ptc)
    _check_the_parts(result)
    _check_charitable_vintages(result, profile)
    if tax_law is not None and filing_status:
        _check_line_13c(result, filing_status, tax_law, _tax_year(result, profile or {}))
    if profile is not None:
        from agents.lib.tax_computations.federal.ira_basis import validate_individual_8606
        try:
            validate_individual_8606(result, profile)
        except (ValueError, TypeError, KeyError) as exc:
            raise Blocked(f"Individual IRA basis unresolved: {exc}") from exc
    elif (result.get("form_8606") or {}).get("schema"):
        raise Blocked("Individual IRA validation needs the taxpayer profile")
    _check_opening_capital_loss(result, profile)
    net_st, net_lt = _schedule_d_nets(result)
    _check_line_7_against_schedule_d(result, round(net_st + net_lt, 2), filing_status or
                                     (result.get("meta") or {}).get("filing_status") or
                                     (profile or {}).get("filing_status"))
    return ptc


def _check_opening_capital_loss(result: dict, profile: "dict | None") -> None:
    """The profile's capital-loss carryforward must sit on Schedule D lines 6
    and 14. Left off, this year's deduction is lost, and the 0/0 carryover the
    builder then writes tells next year that nothing was left. A line the
    profile does not support deducts a loss nobody carried, or carried twice."""
    if profile is None:
        return
    prior = _section(profile, "prior_year")
    combined = prior.get("capital_loss_carryforward")
    if _num(0 if combined is None else combined, "prior_year.capital_loss_carryforward") and not any(
            _maybe_num(prior.get(f"capital_loss_carryforward_{term}")) for term in ("short_term", "long_term")):
        raise Blocked(
            "The profile holds only the combined prior_year.capital_loss_carryforward. Take the split from the prior "
            "return's Capital Loss Carryover Worksheet (lines 8 and 13) and record both split fields.")
    for (part, _), term, line in zip(_SCHEDULE_D_NETS, ("short_term", "long_term"),
                                     ("line_6_prior_year_carryover", "line_14_prior_year_carryover")):
        field = f"capital_loss_carryforward_{term}"
        opening = abs(_num(0 if prior.get(field) is None else prior[field], f"prior_year.{field}"))
        entered = _maybe_num(_section(_section(result, "schedule_d"), part).get(line)) or 0.0
        if abs(entered + opening) >= 1:  # a whole-dollar line may drop cents
            raise Blocked(
                f"The profile's prior_year.capital_loss_carryforward_{term} is {opening:,.2f}, and "
                f"schedule_d.{part}.{line} is {entered:,.2f}. Enter the carryforward there as a negative number, "
                "inside that part's net, or correct the profile.")


def _check_charitable_vintages(result, profile):
    """Bind each worksheet settlement to the opening profile and actual return."""
    from agents.lib.tax_computations.charitable import settle_charitable_ledger
    opening = ((profile or {}).get("prior_year") or {}).get("charitable_carryforward_ledger")
    if opening is None:
        opening = {}
    if not isinstance(opening, dict):
        raise Blocked("Opening charitable ledgers must be an object")
    for jurisdiction, name in (("federal", "schedule_a"), ("CA", "schedule_ca_itemized")):
        section = result.get(name) or {}
        if not isinstance(section, dict):
            raise Blocked("Charitable result section must be an object")
        prior = opening.get(jurisdiction)
        ledger = section.get("charitable_ledger")
        if prior is None and ledger is None and not section.get("charitable_carryforward"):
            continue
        if profile is None:
            raise Blocked("Charitable vintage validation needs the taxpayer profile")
        inputs = (section.get("inputs") if jurisdiction == "federal"
                  else section.get("charitable_inputs")) or {}
        if not isinstance(inputs, dict):
            raise Blocked("Charitable worksheet inputs must be an object")
        try:
            if inputs.get("charitable_prior_ledger") != prior:
                raise ValueError("Charitable worksheet opening differs from the profile")
            agi = (result.get("form_1040") or {}).get("line_11_agi")
            settled = settle_charitable_ledger(
                prior, inputs.get("charitable_worksheet"),
                tax_year=(result.get("meta") or {}).get("tax_year"),
                jurisdiction=jurisdiction, agi=agi,
                charitable_cash=inputs.get("charitable_cash"),
                charitable_noncash=inputs.get("charitable_noncash"))
            for key, expected in settled.items():
                if section.get(key) != expected:
                    raise ValueError("Charitable result differs from its reviewed vintage settlement")
            if inputs["charitable_worksheet"]["itemizes"] != section.get("use_itemized"):
                raise ValueError("Charitable worksheet differs from the return's deduction election")
        except (ValueError, TypeError, KeyError) as exc:
            raise Blocked(f"{jurisdiction} charitable carryover unresolved: {exc}") from exc


def _check_the_payments(result: dict, statuses: tuple[object, ...],
                        ptc: "PremiumTaxCredit | None" = None) -> None:
    """Excess social security withholding is inside line 31, not beside it.

    `schedule_3_line_11_excess_ss` is persisted at the 1040 level so
    `/tax-generate` and `/tax-verify` can audit the refundable payment instead
    of watching it fold into a total — but it FLOWS INTO line 31, which is what
    line 33 adds. The pair is the second independent source this section has,
    the way Schedule D is line 7's: a figure recorded on its own line and larger
    than the total it is part of is either double-counted downstream or missing
    from line 31, and both directions move a refund.

    The Form 8962 net credit is Schedule 3 line 9, inside the same total. Line
    31 stays a component, since Schedule 3 lines 12-14 have no fields, so it is
    held to contain lines 9, 10 and 11 rather than rebuilt from them.
    """
    excess = _path_num(result, "form_1040.schedule_3_line_11_excess_ss",
                       "schedule_3_line_11_excess_ss")
    if excess < 0:
        raise Blocked(
            f"form_1040.schedule_3_line_11_excess_ss is {excess:,.2f}. It is a "
            "credit, and a negative one reaches line 33 as a payment nobody "
            "made.")
    part_2 = _path_num(result, "form_1040.line_31_schedule3_part2",
                       "line_31_schedule3_part2")
    if excess - part_2 > CENT:
        raise Blocked(
            f"Schedule 3 line 11 (excess social security withholding) is "
            f"{excess:,.2f} against a Schedule 3 Part II total of "
            f"{part_2:,.2f} on Form 1040 line 31. Line 11 is INSIDE Part II — "
            "line 33 adds line 31 and not the two — so an excess larger than "
            "the total it belongs to means either that line 31 never picked it "
            "up, which loses the credit, or that it is being counted twice.")
    net_credit = ptc.net_credit if ptc else 0.0
    if net_credit + excess - part_2 > CENT:
        raise Blocked(
            f"Schedule 3 line 9 (net premium tax credit, Form 8962 line 26) is "
            f"{net_credit:,.2f} beside excess social security of {excess:,.2f}, "
            f"and the Schedule 3 Part II total on Form 1040 line 31 is "
            f"{part_2:,.2f}. Both lines are inside Part II: include the net "
            "credit in line 31.")
    # Schedule 3 line 10 is inside Part II as well. Null means not yet
    # reviewed; a recorded amount must be a real payment that line 31 holds.
    form = result.get("form_1040") or {}
    if form.get(federal_payments.EXTENSION_PAYMENT) is not None:
        extension = _path_num(result, "form_1040.schedule_3_line_10_extension_payment",
                              "schedule_3_line_10_extension_payment")
        if extension < 0 or extension + excess + net_credit - part_2 > CENT:
            raise Blocked(
                f"Schedule 3 line 10 (extension payment) is {extension:,.2f} beside "
                f"excess social security of {excess:,.2f}, a net premium tax credit of "
                f"{net_credit:,.2f} and a Schedule 3 Part II total of {part_2:,.2f} on "
                "Form 1040 line 31. All three lines are inside Part II, so line 31 must "
                "hold them: correct line 10 or line 31.")
        try:
            federal_payments.check_extension_allocation(form, None, statuses)
        except ValueError as exc:
            raise Blocked(str(exc)) from None



def _check_the_parts(result: dict) -> None:
    """Lines 20 and 31 are totals of Schedule 3, and each dollar in them must have a line of its own there.

    A total alone kept a child care credit after the care costs fell, and paid out an amount that no worksheet held."""
    form, education, premium = result.get("form_1040") or {}, _section(result, "form_8863"), _section(result, "form_8962")
    totals = (
        ("line_20_schedule3_line8", "Schedule 3 line 8 (Form 1040 line 20)", {
            "line 1 `schedule_3_line_1_foreign_tax_credit`": form.get("schedule_3_line_1_foreign_tax_credit"),
            "line 2 `schedule_3_line_2_child_care_credit`": form.get("schedule_3_line_2_child_care_credit"),
            "line 3 `form_8863.nonrefundable_credit_schedule3_line3`": education.get("nonrefundable_credit_schedule3_line3"),
            "lines 4 to 7 `schedule_3_lines_4_to_7_other_credits`": form.get("schedule_3_lines_4_to_7_other_credits")}),
        ("line_31_schedule3_part2", "Schedule 3 line 15 (Form 1040 line 31)", {
            "line 9 `form_8962.line_26_net_ptc`": premium.get("line_26_net_ptc"),
            "line 10 `schedule_3_line_10_extension_payment`": form.get("schedule_3_line_10_extension_payment"),
            "line 11 `schedule_3_line_11_excess_ss`": form.get("schedule_3_line_11_excess_ss"),
            "lines 12 to 14 `schedule_3_lines_12_to_14_other_payments`": form.get("schedule_3_lines_12_to_14_other_payments")}))
    for field, title, parts in totals:
        amounts = {name: _num(value if value is not None else 0, name) for name, value in parts.items()}
        if negative := [name for name, amount in amounts.items() if amount < 0]:
            raise Blocked(f"{title}: {negative[0]} is negative.")
        total, known = _path_num(result, f"form_1040.{field}", field), round(sum(amounts.values()), 2)
        if abs(total - known) > 1:  # a total in whole dollars beside parts in cents
            shown = ", ".join(f"{name} {amount:,.2f}" for name, amount in amounts.items())
            raise Blocked(f"{title} is {total:,.2f}, and its parts add up to {known:,.2f}: {shown}. Take each part from its own form or "
                          "worksheet, then correct the part or the total. Never fill a part only to reach the total.")


def _check_the_refund(available: float, applied: float) -> None:
    """Line 36 cannot exceed what is left after the penalty — checked AFTER
    the build, alone.

    Every other refusal is a pre-condition over components. This one is a
    component bounded by DERIVED figures: what can be carried forward is
    payments minus tax minus the line 38 penalty, and none of the three is
    known until the arithmetic has run.

    The bound is `available`, not line 34, and the difference is the whole
    reason this is a refusal rather than a floor. Line 35a floors at zero, so
    applying forward money the penalty has already consumed would silently
    ZERO the refund and leave the penalty unpaid on a return that shows
    nothing owed — the taxpayer's remaining liability erased by a `max()`.
    """
    # `max(0, available)`, because a balance-due return has a NEGATIVE
    # available and applies nothing forward — comparing against the raw figure
    # blocked every ordinary return that owed tax, on a line reading 0.
    if applied - max(0.0, available) > CENT:
        raise Blocked(
            f"Form 1040 line 36 applies {applied:,.2f} to next year's "
            f"estimated tax, against {max(0.0, available):,.2f} actually available "
            "(line 33 minus line 24 minus the line 38 penalty). Line 35a "
            "floors at zero, so the excess would not show up as a negative "
            "refund — it would vanish, leaving the penalty unpaid on a return "
            "that shows nothing owed. Reduce what is carried forward.")


def _check_line_7_against_schedule_d(result: dict, combined: float, status: str | None) -> None:
    """Schedule D line 16 for a gain, signed line 21 for a net loss."""
    from agents.lib.projection import ProjectionError, _capital_loss_limit

    try:
        expected = max(combined, -_capital_loss_limit(status)) if combined < 0 else combined
    except ProjectionError as exc:
        raise Blocked("Schedule D line 21 requires a valid filing status") from exc
    value = _section(result, "form_1040").get("line_7_capital_gain")
    line_7 = _num(0 if value is None else value, "Form 1040 line 7")
    if abs(line_7 - expected) >= CENT:
        raise Blocked(
            f"Form 1040 line 7 reads {line_7:,.2f}, and Schedule D lines 7 and 15 "
            f"(part_i_short_term.line_7_net_short_term, part_ii_long_term."
            f"line_15_net_long_term) net {combined:,.2f}, so line 7 must be "
            f"{expected:,.2f}: a net gain whole, a net loss capped by §1211(b) at "
            "the filing-status-limited loss (3,000; 1,500 MFS). Correct whichever "
            "side is wrong; capital gain distributions reported without Schedule D "
            "still need their Schedule D nets here.")


def _section_151_add_back(result: dict) -> float:
    """The §151 deduction inside line 14, which §1212(b)(2)(B) adds back.

    Adjusted taxable income is taxable income plus the §1211(b) amount plus
    "the deduction allowed for such year under section 151". Since TY2025 the
    one §151 deduction on Form 1040 is the senior deduction, §151(d)(5)(C),
    reaching line 14 through Schedule 1-A and line 13b. Reading it as 0 when
    it is there leaves the worksheet using too little of the loss and
    OVER-states the carryover into next year, so a line 13b this cannot
    split refuses instead.
    """
    line_13b = _maybe_num(result["form_1040"].get("line_13b_schedule_1a_deductions")) or 0.0
    if line_13b <= 0:
        return 0.0
    worksheet = _section(result, "schedule_1a")
    senior = _maybe_num(_section(worksheet, "senior").get("allowed"))
    recorded = [senior, *(_maybe_num(_section(worksheet, part).get("allowed", 0))
                          for part in ("tips", "overtime", "car_loan"))]
    parts = [amount for amount in recorded if amount is not None and amount >= 0]
    # The four parts must add up to line 13b: the template's untouched senior
    # zero beside a positive line 13b is a figure nobody recorded.
    if senior is None or len(parts) < len(recorded) or abs(round(sum(parts) - line_13b, 2)) >= CENT:
        raise Blocked(
            f"Form 1040 line 13b is {line_13b:,.2f}, and the Capital Loss Carryover "
            "Worksheet must add back the senior deduction inside it (a section 151 "
            "deduction, IRC 1212(b)(2)(B)). Record the allowed amount of all four "
            "schedule_1a parts (tips, overtime, car_loan, senior) as compute_schedule_1a "
            "returns them, adding up to line 13b to the cent: correct line 13b if it was rounded.")
    return senior


def _records_a_result(schedule: dict) -> bool:
    """Whether line 16, line 21 or the carryover records a gain or a loss.

    Any amount but zero counts, one that cannot be read included: the caller
    is about to overwrite it, and nothing else holds it.
    """
    carry = schedule.get("loss_carryforward_to_next_year")
    # The template keeps a `_comment` in the block, which is no amount.
    amounts = [schedule.get("line_16_combined"), schedule.get("line_21_loss"),
               *([carry[key] for key in carry if not key.startswith("_")] if isinstance(carry, dict) else (carry,))]
    return any(amount is not None and _maybe_num(amount) != 0 for amount in amounts)


def _holds_an_amount(value: object) -> bool:
    """Whether a Schedule D part or row holds any amount but zero."""
    if isinstance(value, (dict, list)):
        return any(map(_holds_an_amount, value.values() if isinstance(value, dict) else value))
    return bool(_maybe_num(value))


def _part_total(part: dict, *, whole: bool = False) -> float:
    """What a Schedule D part's own rows, distributions and carryover come to,
    each figure in whole dollars first if asked. A row's `gain` may still be the
    template's 0 beside its proceeds and cost."""
    def read(value: float) -> float:
        return math.copysign(_whole_dollars(abs(value)), value) if whole else value

    total = 0.0
    for key, value in part.items():
        rows = [row for row in (value if isinstance(value, list) else [value]) if isinstance(row, dict)]
        for row in rows:
            sale = [read(_maybe_num(row.get(k)) or 0.0) for k in ("proceeds", "cost", "adjustment")]
            total += sale[0] - sale[1] + sale[2] if any(sale) else read(_maybe_num(row.get("gain")) or 0.0)
        if key.endswith("prior_year_carryover"):
            total -= read(abs(_maybe_num(value) or 0.0))
        elif key.startswith("line_") and key not in dict(_SCHEDULE_D_NETS).values():
            total += read(_maybe_num(value) or 0.0)
    return total


def _other_lines(part: str) -> str:
    """Where a part holds what no 1099-B row does."""
    other, k1 = (("line_4_other_forms", "line_5_k1") if part == "part_i_short_term"
                 else ("line_11_1099b", "line_12_not_reported"))
    return f"(another form's amount on {other}, a K-1's on {k1})"


def _check_schedule_d_parts(result: dict) -> None:
    """Refuse nets that lose what their own part, or line 16, 21 or the carryover, records.

    A PFIC return waives the derived lines, not these."""
    schedule = _section(result, "schedule_d")
    for part, _ in _SCHEDULE_D_NETS:
        for key, value in _section(schedule, part).items():
            for row in value if isinstance(value, list) else [value]:
                amounts = ({name: row.get(name) for name in ("proceeds", "cost", "adjustment", "gain")}
                           if isinstance(row, dict) else {"": row} if key.startswith("line_") else {})
                for name, amount in amounts.items():
                    if amount is not None:
                        _num(amount, ".".join(filter(None, ("schedule_d", part, key, name))))
    short, long = _schedule_d_nets(result)
    combined = round(short + long, 2)
    missing = _missing_schedule_d_nets(result)
    if (missing or not (short or long)) and _records_a_result(schedule):
        # A net nobody filled reads as zero, and deriving from it would erase
        # the only record of the gain or loss and what it carries forward.
        raise Blocked(
            "Schedule D records a gain or loss (line 16, line_21_loss or loss_carryforward_to_next_year), but a net "
            "it comes from is missing, or both are zero: schedule_d.part_i_short_term.line_7_net_short_term and "
            "part_ii_long_term.line_15_net_long_term. Record both nets, or clear those three fields if there is neither.")
    if missing and any(_holds_an_amount(schedule.get(part)) for part, _ in _SCHEDULE_D_NETS):
        raise Blocked(
            f"Schedule D holds a sale, a distribution or a prior-year carryover, but {' and '.join(missing)} "
            "is not recorded, so none of it reaches Form 1040 line 7. Record both nets, 0 for a term with nothing in it.")
    if len(missing) == 2:
        return
    if missing:
        # The blank net may be the loss that turns the total: line 7 agrees
        # with the other one, 0 included, and a 0/0 carryover would be written
        # as computed.
        raise Blocked(
            f"Schedule D records {combined:,.2f} in one net, and {missing[0]} is not recorded, so line 16 and the "
            "carryover cannot be derived. Record that net, 0 when the return has no such sales or carryover.")
    for part, line in _SCHEDULE_D_NETS:
        # A whole-dollar net may leave cents.
        total, net = _part_total(schedule[part]), _maybe_num(schedule[part][line]) or 0.0
        carryover = sum(abs(_maybe_num(value) or 0.0) for key, value in schedule[part].items()
                        if key.endswith("prior_year_carryover"))
        # Off by the carryover itself, or by twice it: left out, or its sign turned.
        # A net worked in whole dollars, each row rounded, is right too. Any other
        # difference in a net but 0 may be another form's or a K-1's amount that
        # intake did not record on its own line.
        rounded = any(abs(net - figure) <= 1 for figure in (total, _part_total(schedule[part], whole=True)))
        if net and carryover >= 1 and not rounded and min(
                abs(net - total - times * carryover) for times in (1, 2)) < 1:
            raise Blocked(
                f"schedule_d.{part}.{line} is {net:,.2f}, and that part's own lines come to {total:,.2f} with the "
                f"prior-year carryover of {carryover:,.2f} subtracted. Take the carryover off that net, or record what else is in it {_other_lines(part)}.")
        if not _maybe_num(schedule[part][line]) and abs(total) >= 1:
            raise Blocked(
                f"schedule_d.{part}.{line} is 0, but that part's own sales, distributions and prior-year carryover "
                f"come to {total:,.2f}, and the difference would be lost. Record the net they produce, or what else is in it "
                f"{_other_lines(part)}." + (" A gain that section 1291 taxes stays off the net: enter it as that row's "
                                            "negative adjustment." if _pfic_is_in_play(result) else ""))


def _loss_update(result: dict, derived: dict) -> dict:
    """Settle the carryover from taxable income before the line 15 floor,
    plus the senior deduction §1212(b)(2)(B) adds back."""
    from agents.lib.tax_computations import capital_loss_carryover

    schedule = _section(result, "schedule_d")
    short, long = _schedule_d_nets(result)
    combined = round(short + long, 2)
    carry = schedule.get("loss_carryforward_to_next_year")
    # Line 16 is derived here in every year: the template seeds it at 0 and no
    # step asks for it, and rollover and the planners read it, so a stale or
    # unfilled figure is rewritten, and --check refuses it.
    line_16_holds = (_maybe_num(schedule.get("line_16_combined")) == combined
                     if "line_16_combined" in schedule else not (short or long))
    _check_schedule_d_parts(result)
    if len(_missing_schedule_d_nets(result)) == 2:
        # Nothing is recorded: a zero written here would read next year as an
        # answered "no loss carries forward".
        return {}
    if combined >= 0 and carry is None and schedule.get("line_21_loss") is None and line_16_holds:
        return {}
    # Line 7 was validated against the statutory limit before building line 11.
    loss = result["form_1040"]["line_7_capital_gain"] if combined < 0 else None
    # A gain year deducts nothing, so only a loss year needs the add-back.
    add_back = _section_151_add_back(result) if combined < 0 else 0.0
    st, lt = capital_loss_carryover(
        short, long, -(loss or 0),
        derived["line_11_agi"] - derived["line_14_total_deductions"] + add_back)
    expected = {"short_term": st, "long_term": lt}
    if (schedule.get("line_21_loss") == loss and isinstance(carry, dict)
            and all(_maybe_num(carry.get(k)) == v and carry[k] == v for k, v in expected.items())
            and line_16_holds):
        return {}
    return {"line_16_combined": combined, "line_21_loss": loss,
            "loss_carryforward_to_next_year": expected}


# The `form_8621_pfic` fields whose non-zero value MEANS §1291 moved a line this
# module derives: the two reclassifications out of lines 3a and 3b, and the
# add-on to line 24 under both the names the section records it under. Named
# EXPLICITLY, and this is the one predicate in the module where a false positive
# is the dangerous direction — it grants the waiver `--check` records as a pass,
# so "count anything non-zero" reads the section's own counterfactuals
# (`line_16_regular_tax` is what the return WOULD have been WITHOUT §1291) as
# evidence that §1291 ran. A test pins every other key in the shipped section as
# deliberately not evidence, so a field added there lands on one side or the
# other rather than in the gap between.
_PFIC_EVIDENCE = ("reclassified_from_line_3a", "reclassified_from_line_3b",
                  "total_1291_addon", "line_24_addon")


def _pfic_is_in_play(result: dict) -> bool:
    """Whether §1291 has moved a line this module derives — ONE predicate.

    `funds` is the per-fund detail and the reclassification totals are its
    SIBLINGS, not entries inside it, so a section carrying
    `reclassified_from_line_3b` with an empty `funds` list is a return §1291 has
    reworked and a funds-only test calls in scope. The builder would then rebuild
    line 3b from the ledger and restore the ordinary/qualified treatment §1291
    removed — the exact outcome this refusal exists to prevent, reached through
    the gap between two spellings of one question. The tie-out keys the same
    question on those totals (`tie_out._result_total`), so this reads BOTH
    rather than picking whichever one a partly-filled section happens to have.
    """
    section = result.get("form_8621_pfic")
    if not isinstance(section, dict):
        return False
    if section.get("funds"):
        return True
    return any(
        isinstance(section.get(key), (int, float))
        and not isinstance(section.get(key), bool) and section.get(key) != 0
        for key in _PFIC_EVIDENCE)


def _check_in_scope(result: dict) -> None:
    """Refuse the situations this module does not GOVERN.

    Called LAST from `check`, after every refusal that applies to any return —
    see the note there. What this raises is an `OutOfScope`, which `--check`
    records as a pass, so it must never be the reason a checkable defect went
    unlooked-at.
    """
    if _pfic_is_in_play(result):
        _check_schedule_d_parts(result)  # `_loss_update` asks it of every other return.
        raise OutOfScope(
            "the return carries a computed §1291 PFIC result. It moves amounts OUT "
            "of lines 3a and 3b after the broker reported them "
            "(reclassified_from_line_3a / _3b) and adds a deferred-tax charge "
            "to line 24 that is not line 22 plus line 23. This slice models "
            "neither, and building lines 3a/3b from the ledger would restore "
            "the qualified treatment §1291 forbids. Keep Form 1040 lines 1-38 "
            "by hand for this return.")


def ledger_income(ledger, where: str = "parse_ledger.json") -> "dict[str, float]":
    """The 1040 income lines that ARE a sum of the parse records."""
    sums = category_sums(ledger)
    lines = ledger_lines()
    out = {}
    for category, field in lines.items():
        total = round(sums.get(category, 0.0), 2)
        if total < 0 and category in SIGNED_CATEGORIES:
            # `ss_benefits` is the one category that can legitimately go
            # negative (repayments exceeding gross benefits), and the tie-out
            # already records that line 6a has no stable convention for it. A
            # negative gross benefit on the form is not a figure this module
            # gets to invent.
            #
            # BLOCKED, not OUT OF SCOPE, and the difference is the whole reason
            # the two exist. This refusal is about ONE LINE, and it fires in the
            # middle of the build — so granting the pass here would waive the
            # comparison of every OTHER line on the return: a hand-typed line
            # 35a refund of $5,000 on a return with no payments and no tax rode
            # straight through all three gates into a filing package. The pass
            # belongs only to a WHOLE-RETURN condition decided before anything
            # is derived. This is also what this case did before Step 12.6 was
            # receipted, so nothing regresses; deriving the rest of the return
            # and declining line 6a alone is the fix that would let an
            # SSA-repayment return complete, and it is written down in
            # docs/contributing/tax-gotchas.md rather than guessed at here.
            raise Blocked(
                f"{redact(where)} sums {category} to {total:,.2f}, a NEGATIVE total for "
                f"Form 1040 {field.split('_')[1]}. Repayments exceeding gross "
                "benefits have no line-6a convention to derive — taxable "
                "benefits are $0 and the repayment may be deductible (Pub 915). "
                "Keep Form 1040 lines 1-38 by hand for this return; this gate "
                "cannot stand aside for one line without standing aside for "
                "all of them.")
        if total < 0:
            # Any OTHER category summing negative is corrupt data, not a return
            # this module declines to govern, and the two must not share a
            # verdict now that one of them passes: `load_ledger` refuses a
            # negative value in an unsigned category record by record, so a
            # negative SUM here means these records did not come through it.
            # Unreachable on the CLI path, where `load` always does — and worth
            # a line rather than a shared message that tells every category the
            # social-security story.
            raise Blocked(
                f"{redact(where)} sums {category} to {total:,.2f}, and only "
                f"{'/'.join(sorted(SIGNED_CATEGORIES))} may be negative. The "
                "ledger's own validator refuses a negative in any other "
                "category, so these records did not come through it.")
        out[field] = total
    return out


# Schedule D lines 18 and 19, DERIVED like the Form 1040 lines and never typed.
LINE_18 = "line_18_28_rate_gain"
LINE_19 = "line_19_unrecaptured_1250_gain"
SCHEDULE_D_LINES = (LINE_18, LINE_19)
_FORM_4952_LINES = ("form_4952_line_4g", "form_4952_line_4e")


def _claims_form_2555(profile: dict) -> bool:
    """A filer who moved home during the year can claim it without living abroad."""
    return (profile.get("flags") or {}).get("claims_foreign_earned_income_exclusion") is True


def special_rate_review(result: dict, profile: dict) -> "str | None":
    """Why the Schedule D Tax Worksheet stays a reviewed figure, or None when
    the engine sources every line the worksheets read.

    The engine reads boxes 2b and 2d, the collectibles gain on marked 1099-B
    sales, Schedule D line 14 and a line 7 loss. The other lines come from
    forms it does not model, so each is ruled out by an answer or a field and
    never assumed absent: an unanswered flag keeps the reviewed path.
    """
    flags = profile.get("flags") or {}
    if flags.get("sold_depreciated_real_property") is not False:
        return "a depreciated real property sale (Form 4797 or 6252), or a K-1 or Form 2439 gain"
    if flags.get("has_k1_income") is not False:
        return "Schedule K-1 income, whose section 1250 or collectibles gain the engine does not read"
    if flags.get("lives_abroad") is not False or _claims_form_2555(profile):
        return "Form 2555, whose Foreign Earned Income Tax Worksheet supplies the worksheet's line 1"
    if _pfic_is_in_play(result):
        return "a section 1291 PFIC result, whose Form 1040 lines are kept by hand"
    long_term = _get_path(result, "schedule_d.part_ii_long_term")
    long_term = long_term if isinstance(long_term, dict) else {}
    if any(long_term.get(field) not in (None, 0) for field in ("line_11_1099b", "line_12_not_reported")):
        return "an amount on Schedule D line 11 or 12 (Forms 2439, 4684, 4797, 6252, 6781 or 8824, or a K-1)"
    form_8949 = _section(result, "form_8949")
    rows = [*long_term.values(), *(form_8949.get("part_ii_long_term") or [])]
    if any(isinstance(row, dict) and isinstance(row.get("adjustment_code"), str)
           and "Q" in row["adjustment_code"].upper() for row in rows):
        return "a section 1202 exclusion (Form 8949 code Q)"
    return None


def schedule_d_rate_lines(result: dict, ledger, profile: dict) -> "dict[str, float | None] | None":
    """Schedule D lines 18 and 19 as the engine derives them, or None.

    None when intake records no special-rate gain, and when
    `special_rate_review` keeps the reviewed worksheet. Inside the dict a None
    is Schedule D line 17's "No": lines 15 and 16 are not both gains.
    """
    if not has_special_rate_gains(ledger, profile) or special_rate_review(result, profile) is not None:
        return None
    net_st, net_lt = _schedule_d_nets(result)
    sums = category_sums(ledger)
    carryover = _path_num(result, "schedule_d.part_ii_long_term.line_14_prior_year_carryover",
                          "schedule_d line 14")
    try:
        lines = compute_rate_gain_lines(
            collectibles_8949=round(sums.get(COLLECTIBLES_GAIN, 0.0), 2),
            collectibles_distributions=round(sums.get("collectibles_gain_distributions", 0.0), 2),
            unrecaptured_1250_distributions=round(sums.get("unrecaptured_section_1250_gain", 0.0), 2),
            schedule_d_line_7=net_st, schedule_d_line_14=carryover, schedule_d_line_15=net_lt)
    except ValueError as exc:
        raise Blocked(f"Schedule D lines 18 and 19: {redact(exc)}") from None
    return {LINE_18: lines["line_18"], LINE_19: lines["line_19"]}


def schedule_d_printed_lines(result: dict, ledger, profile: dict) -> "dict[str, float | None] | None":
    """Schedule D lines 18 and 19 as the return prints them.

    Derived where the engine works the rate worksheets; on the reviewed path
    the reviewed worksheet's own figures, which the reviewed outcome binds
    through result.json, so the printed Schedule D agrees with the line 16 it
    supports; none without a special-rate gain. Line 16 never reads these.
    """
    lines = schedule_d_rate_lines(result, ledger, profile)
    if lines is not None or not has_special_rate_gains(ledger, profile):
        return lines
    section = _section(result, "schedule_d")
    return {field: None if section.get(field) is None else _cents(section.get(field), f"schedule_d.{field}")
            for field in SCHEDULE_D_LINES}


def schedule_d_differences(result: dict, lines: "dict | None") -> "list[str]":
    """Schedule D lines 18 and 19 as recorded against what the engine derives.

    `lines` is `schedule_d_printed_lines`' answer: a value where it has none,
    on a return without a special-rate gain, is a difference too.
    """
    expected = lines or dict.fromkeys(SCHEDULE_D_LINES)
    section = _section(result, "schedule_d")
    out = []
    for field in SCHEDULE_D_LINES:
        was, now = section.get(field), expected[field]
        recorded = _maybe_num(was)
        if (was is None and now is None) or (recorded is not None and now is not None
                                             and abs(recorded - now) < CENT):
            continue
        shown = "absent" if was is None else f"{recorded:,.2f}" if recorded is not None else redact(repr(was))
        out.append(f"schedule_d.{field} {shown} -> {'null' if now is None else f'{now:,.2f}'}")
    return out


def _section(doc: dict, name: str) -> dict:
    """A nested object, or an empty one for anything else."""
    value = doc.get(name)
    return value if isinstance(value, dict) else {}


def _claims_an_amount(value) -> bool:
    """A recorded positive amount, or a recorded value that is not a number."""
    amount = _maybe_num(value)
    return value is not None and (amount is None or amount > 0)


def _cents(value, where: str) -> float:
    amount = _maybe_num(value)
    if amount is None or amount < 0 or amount != value:
        raise Blocked(f"{where} must be a finite nonnegative amount to the cent.")
    return amount


def _form_4952(result: dict, *, required: bool, qualified: float) -> "tuple[float, float]":
    """Form 4952 lines 4g and 4e: the Schedule D Tax Worksheet's lines 3 and 4.

    The 4g election moves qualified dividends and net capital gain out of the
    preferential stack, so one read as zero under-states the tax. Zero is
    assumed only where Schedule A records no investment interest, so no Form
    4952 is filed, or where `required` is false because the return has no
    qualified dividends or net capital gain to elect; any other return records
    line 4g (0 when nothing is elected), and line 4e beside a positive one. The
    standard deduction is no exemption: Form 4952 line 8 also reaches Schedule E
    and a business schedule.

    Line 4g may not exceed line 4b plus line 4e, and line 4b is at most the
    qualified dividends: past that the worksheet would drop the excess, below
    the tax the election requires.
    """
    schedule_a = _section(result, "schedule_a")
    raw_4g, raw_4e = (schedule_a.get(field) for field in _FORM_4952_LINES)
    if raw_4g is None:
        interest = (schedule_a.get("investment_interest"),
                    _section(schedule_a, "inputs").get("investment_interest"))
        if required and any(_claims_an_amount(value) for value in interest):
            raise Blocked(
                "Schedule A records investment interest, so Form 4952 line 4g may elect qualified "
                "dividends or net capital gain out of the Schedule D Tax Worksheet's preferential "
                "rates. Record schedule_a.form_4952_line_4g (0 when nothing is elected) and, beside "
                "a positive one, form_4952_line_4e.")
        return 0.0, 0.0
    line_4g = _cents(raw_4g, "schedule_a.form_4952_line_4g")
    if line_4g == 0:
        return 0.0, 0.0
    if raw_4e is None:
        raise Blocked("Record schedule_a.form_4952_line_4e beside the Form 4952 line 4g election: "
                      "the Schedule D Tax Worksheet's line 4 reads it.")
    line_4e = _cents(raw_4e, "schedule_a.form_4952_line_4e")
    if line_4g - line_4e > qualified + CENT:
        raise Blocked(
            f"schedule_a.form_4952_line_4g {line_4g:,.2f} exceeds form_4952_line_4e {line_4e:,.2f} plus "
            f"the qualified dividends on Form 1040 line 3a, {qualified:,.2f}: Form 4952 line 4g may not "
            "exceed line 4b plus line 4e, and line 4b is at most those dividends.")
    return line_4g, line_4e


def _worksheet_inputs(result: dict, rate_lines: "dict | None", nets: "tuple[float, float]",
                      qualified: float, brackets: list, limits: tuple) -> "dict | None":
    """The Schedule D Tax Worksheet's inputs when Schedule D line 20 sends line
    16 to it: line 18 or 19 positive, or a Form 4952 line 4g election.

    Without `rate_lines` both lines read zero: a return with no special-rate
    gain, or the draft of one whose reviewed figure is still open.
    """
    net_st, net_lt = nets
    electable = qualified > 0 or min(net_lt, net_st + net_lt) > 0
    line_4g, line_4e = _form_4952(result, required=rate_lines is not None or electable, qualified=qualified)
    line_18 = (rate_lines or {}).get(LINE_18) or 0.0
    line_19 = (rate_lines or {}).get(LINE_19) or 0.0
    if line_18 <= 0 and line_19 <= 0 and line_4g <= 0:
        return None
    cg_zero, cg_fifteen = limits
    if cg_zero is None or cg_fifteen is None:
        raise Unpriceable("Capital gains rate thresholds not loaded from tax_law JSON, and the "
                          "Schedule D Tax Worksheet prices line 16. Run /tax-setup.")
    return {"qualified_dividends": qualified, "schedule_d_line_15": net_lt,
            "schedule_d_line_16": net_st + net_lt, "schedule_d_line_18": line_18,
            "schedule_d_line_19": line_19, "brackets": brackets, "cg_zero_limit": cg_zero,
            "cg_fifteen_limit": cg_fifteen, "form_4952_line_4g": line_4g, "form_4952_line_4e": line_4e}


def _tax_table(tax_law: dict, column: str, brackets: list) -> dict:
    """`federal.tax_table`, checked, for every return.

    The ceiling is what decides whether line 16 is the Tax Table or the Tax
    Computation Worksheet, so a cache without it prices no return: at any
    income, line 16 by exact brackets would be a guess that the return sits at
    or above a ceiling nobody fetched. Rows that are there are checked against
    the printed rows the cache pins, in this filer's column (`check_tax_table`).
    Whether rows are NEEDED depends on line 15, which `_tax` asks.
    """
    table = _get_path(tax_law, "federal.tax_table")
    try:
        if not isinstance(table, dict) or table.get("max_taxable_income") is None:
            raise ValueError("federal.tax_table.max_taxable_income is not fetched")
        if table.get("worksheet_min_income") is None:
            raise ValueError("federal.tax_table.worksheet_min_income is not fetched")
        check_tax_table(table, {column: brackets},
                        complete=bool(table.get("row_segments") or table.get("pinned_rows")))
    except ValueError as exc:
        raise Unpriceable(
            f"tax_law {redact(exc)}. Form 1040 line 16 uses the Tax Table below its ceiling and the "
            "Tax Computation Worksheet from it up. Run /tax-setup.") from None
    return table


def _context(result: dict, tax_law: dict, filing_status: str, *, special_rate_gains: bool = False,
             foreign_earned_income: bool = False, rate_lines: "dict | None" = None) -> _Context:
    """The law and the Schedule D figures line 16 prices.

    `net_ltcg` is Schedule D line 15 run through the shared `net_capital_gains`
    character rule, not line 7 and not the long-term row alone: a short-term
    loss absorbed by a long-term gain leaves a gain that is still preferential,
    and a net loss is not preferential at all. Every other consumer of the
    worksheet nets the same way through the same function.

    `rate_lines` is `schedule_d_rate_lines`' answer. With it the engine prices
    a special-rate return itself and a recorded worksheet tax is only checked
    against it; without it a special-rate return keeps the reviewed figure.
    """
    key = _full_status_key(filing_status, "return builder")
    federal = tax_law.get("federal") or {}
    statuses = federal.get("filing_statuses") or {}
    brackets = (statuses.get(key) or {}).get("brackets")
    if not isinstance(brackets, list) or not brackets:
        raise Unpriceable(
            f"tax_law federal.filing_statuses.{key}.brackets is missing or "
            "empty, so Form 1040 line 16 cannot be computed. Run /tax-setup.")
    table = _tax_table(tax_law, key, brackets)
    recorded: "float | None" = None
    reviewed: "float | None" = None
    worksheet_tax = _get_path(result, "schedule_d.tax_worksheet_tax")
    if worksheet_tax is not None:
        if not special_rate_gains and not _claims_an_amount(_section(result, "schedule_a").get(_FORM_4952_LINES[0])):
            raise Blocked("Schedule D Tax Worksheet tax needs a special-rate gain recorded in intake, "
                          "or a Form 4952 line 4g election.")
        recorded = _maybe_num(worksheet_tax)
        if recorded is None or recorded < 0 or recorded != worksheet_tax:
            raise Blocked("Schedule D Tax Worksheet tax must be a finite nonnegative amount to the cent.")
        # Only a special-rate return the engine does not compute keeps the
        # reviewed figure; anywhere else the engine prices the worksheet and the
        # recorded figure is checked against it.
        if rate_lines is None and special_rate_gains:
            reviewed = recorded
    net_st, net_lt = _schedule_d_nets(result)
    cap_input, _ordinary_short = net_capital_gains(net_st, net_lt)
    if reviewed is not None:
        qualified = _num((result.get("form_1040") or {}).get("line_3a_qualified_dividends", 0),
                         "form_1040.line_3a_qualified_dividends")
        return _Context(brackets, None, qualified, max(0.0, cap_input), schedule_d_tax=reviewed,
                        foreign_earned_income=foreign_earned_income, tax_table=table)
    # The floor below is what decides whether the WORKSHEET RUNS, not what the
    # worksheet is handed: `compute_qdcg_tax` clamps a negative `net_ltcg`
    # itself, so a small loss reaches the same tax either way. A loss LARGER
    # than the qualified dividends is the case that bites — unfloored, the
    # preferential total goes negative, `qdcg_worksheet_applies` reports False,
    # and the dividends are priced at ordinary rates. `projection` floors it at
    # the same point for the same reason.
    form_1040 = result.get("form_1040") or {}
    qualified = _num(form_1040.get("line_3a_qualified_dividends", 0),
                     "form_1040.line_3a_qualified_dividends")
    net_ltcg = max(0.0, cap_input)
    cg_zero, cg_fifteen = capital_gains_limits(tax_law, filing_status, "return builder")
    worksheet = _worksheet_inputs(result, rate_lines, (net_st, net_lt), qualified, brackets,
                                  (cg_zero, cg_fifteen))
    if worksheet is not None:
        return _Context(brackets, None, qualified, net_ltcg, worksheet=worksheet, recorded_tax=recorded,
                        tax_table=table)
    # The pair, and then whether it MATTERS — in that order and not the other
    # way round. `pair` only restates "the cache carries both breakpoints";
    # `qdcg_worksheet_applies` is what decides whether a missing one is a
    # refusal (there is preferential income to price) or simply irrelevant (a
    # wages-only return), and it raises rather than returning True on half a
    # pair. So `pair` is never a second guard: when it is None and the answer
    # matters, the line below has already raised.
    pair = None if cg_zero is None or cg_fifteen is None else (cg_zero, cg_fifteen)
    try:
        applies = qdcg_worksheet_applies(qualified + net_ltcg, cg_zero, cg_fifteen)
    except ValueError as e:
        # An Unpriceable so the CLI reports it as a BLOCK naming /tax-setup
        # rather than as a crash.
        raise Unpriceable(str(e)) from None
    return _Context(
        brackets=brackets,
        limits=pair if applies else None,
        qualified_dividends=qualified,
        net_ltcg=net_ltcg,
        recorded_tax=recorded,
        tax_table=table,
    )


def government_workpaper(result: dict, ledger, profile: dict) -> "dict | None":
    try:
        return derive_government_workpaper(ledger, result, profile)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Blocked(f"Government benefits: {redact(exc)}") from None


def rental_workpaper(result: dict, ledger, profile: dict, tax_law: dict) -> "dict | None":
    try:
        return derive_rental_workpaper(ledger, result, profile, tax_law)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, TieOutError) as exc:
        raise Blocked(f"Residential rentals: {redact(exc)}") from None


def schedule1_other_workpaper(result: dict, ledger, profile: dict) -> "dict | None":
    try:
        return derive_schedule1_other_workpaper(ledger, result, profile)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Blocked(f"Schedule1 other income: {redact(exc)}") from None


def schedule1_other_changes(result: dict, built: "dict | None", government: "dict | None") -> list[str]:
    try:
        return schedule1_other_differences(result, built, government)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Blocked(f"Schedule1 other income: {redact(exc)}") from None


def other_forms_workpaper(result: dict, ledger, profile: dict) -> "dict | None":
    try:
        return derive_other_forms_withholding(ledger, result, profile)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Blocked(f"Other-form withholding: {redact(exc)}") from None


def other_forms_changes(result: dict, built: "dict | None") -> list[str]:
    try:
        return other_forms_withholding_differences(result, built)
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
        raise Blocked(f"Other-form withholding: {redact(exc)}") from None


def government_differences(result: dict, built: "dict | None") -> list[str]:
    try:
        return government_workpaper_differences(result, built)
    except ValueError as exc:
        raise Blocked(f"Government benefits: {redact(exc)}") from None


def build(result: dict, tax_law: dict, ledger, filing_status: str,
          profile: "dict | None" = None) -> "dict[str, float]":
    return _build_with_payment_workpaper(result, tax_law, ledger, filing_status, profile)[0]


def _business_tax_workpaper(result, profile, ledger, tax_law, *, checking):
    try:
        return schedule_c.business_tax_workpapers(result, profile, ledger, tax_law,
                                                  require_other_taxes=checking)
    except (ValueError, TypeError, OverflowError) as exc:
        raise Blocked(f"Schedule C, Schedule SE or Form 8959: {redact(exc)}") from None


def _business_1040_lines(workpaper: dict | None) -> dict[str, float]:
    if workpaper is None:
        return {}
    return {key: workpaper[key] for key in ("line_10_adjustments", "line_23_other_taxes")
            if workpaper[key] is not None}


def _build_with_payment_workpaper(result: dict, tax_law: dict, ledger, filing_status: str,
                                  profile: "dict | None", *, business_tax=None, qbi_output=None) -> tuple[dict[str, float], dict | None]:
    """Every derived line of Form 1040 lines 1-38, from the components.

    Returns the field -> value map; it does not mutate `result`. The INJECTED
    lines — the ledger's eight and the AMT — land on the working copy FIRST,
    because line 9 sums lines the ledger produces: deriving a total from the
    figures already on the return while replacing those figures underneath it
    is how a total ends up describing an earlier version of the same return.
    """
    if not isinstance(result, dict) or not isinstance(result.get("form_1040"), dict):
        raise ReturnBuilderError(f"{RESULT_NAME} has no form_1040 section")
    # Validate before branching into optional income workpapers too.
    _full_status_key(filing_status, "return builder")
    if business_tax is None:
        business_tax, _ = _business_tax_workpaper(result, profile or {}, ledger, tax_law, checking=False)
    business_lines = _business_1040_lines(business_tax)
    if business_lines:
        result = {**result, "form_1040": {**result["form_1040"], **business_lines}}
    rental = rental_workpaper(result, ledger, profile or {}, tax_law)
    if rental is not None:
        result = {**result, "schedule_e_rentals": rental}
    other_income = schedule1_other_workpaper(result, ledger, profile or {})
    government = government_workpaper(result, ledger, profile or {})
    other_withholding = other_forms_workpaper(result, ledger, profile or {})
    settled_income = (government["total"] if government is not None else
                      other_income["total"] if other_income is not None else None)
    result = {**result, "form_1040": {**result["form_1040"],
        **({"line_8_schedule1_other": settled_income} if settled_income is not None else {}),
        **({"line_25c_other_withholding": other_withholding["total"]} if other_withholding is not None else {})}}
    ptc = check(result, profile, filing_status=filing_status, tax_law=tax_law)

    try:
        payments = federal_payments.reviewed_payments(result, profile or {}, filing_status)
    except ValueError as exc:
        raise Blocked(str(exc)) from None
    config = ((profile or {}).get("estimated_payments") or {}).get("federal_2210")
    working = {**result["form_1040"], **ledger_income(ledger),
               AMT_FIELD: _schedule_2_part_1(result, ptc),
               federal_payments.LINE_26: payments.line_26 if payments else 0.0}

    def g(field: str) -> float:
        return _num(working.get(field, 0), f"form_1040.{field}")

    qualified, ordinary = g("line_3a_qualified_dividends"), g("line_3b_ordinary_dividends")
    if qualified > ordinary + 1:  # whole dollars beside cents
        raise Blocked(f"Form 1040 line 3a is {qualified:,.2f}, and line 3b is {ordinary:,.2f}. Qualified dividends are a part of the ordinary ones, so they are "
                      "never more. Read box 1a and box 1b of each Form 1099-DIV again (/tax-parse).")
    ctx = _context({**result, "form_1040": working}, tax_law, filing_status,
                   special_rate_gains=has_special_rate_gains(ledger, profile or {}),
                   foreign_earned_income=(((profile or {}).get("flags") or {}).get("lives_abroad") is True
                                          or _claims_form_2555(profile or {})),
                   rate_lines=schedule_d_rate_lines(result, ledger, profile or {}))
    if _pfic_is_in_play(result):
        # The PFIC return keeps its line 15 by hand, so its reviewed worksheet
        # and the Tax Table rows line 16 needs are asked of that figure here,
        # before the out-of-scope waiver below.
        if ctx.schedule_d_tax is not None:
            _tax(g, ctx)
        else:
            _require_table_rows(max(0.0, g("line_15_taxable_income") - ctx.qualified_dividends
                                    - ctx.net_ltcg), ctx)
    # LAST OF ALL, and after `_context`: the waiver `--check` records as a pass
    # is granted only to a return that is otherwise sound AND that this year's
    # cache can actually price. Asked earlier, it waived every refusal behind it
    # — a return with no brackets in the cache came back NOT CHECKED and was
    # certified, which is the one thing AGENTS.md §2 says nothing downstream
    # catches.
    _check_in_scope(result)
    workpaper = None
    qbi = None
    for d in DERIVATIONS:
        if d.field == "line_14_total_deductions":
            from agents.lib.tax_computations.federal.business_deductions import qbi as derive_qbi, qbi_deduction_line
            short, long = _schedule_d_nets(result)
            gain = round(max(0, min(long, short + long)) + g("line_3a_qualified_dividends"), 2)
            try:
                qbi = derive_qbi(result, profile or {}, tax_law, ledger, business_tax,
                                 working, filing_status, gain)
            except ValueError as exc:
                raise Blocked(f"Form 8995 unresolved: {exc}") from exc
            if qbi is not None:
                year = _section(result, "meta").get("tax_year") or (profile or {}).get("tax_year")
                working["line_13a_qbi_deduction"] = round(qbi[qbi_deduction_line(qbi, year)], 2) if qbi else 0.0
                if qbi_output is not None:
                    qbi_output["workpaper"] = qbi
        working[d.field] = round(d.compute(g, ctx), 2)
        if d.field == "line_25d_total_withholding" and payments is not None and config is not None:
            try:
                workpaper = federal_payments.form_2210_workpaper(working, payments, config, tax_law)
            except ValueError as exc:
                raise Blocked(str(exc)) from None
            working[federal_payments.LINE_38] = workpaper["line_38"]
    if ptc is not None and ptc.modified_agi is not None:
        _check_modified_agi(ptc.modified_agi, g, ptc.part_i_in_whole_dollars)
    _check_the_refund(
        g("line_33_total_payments") - g("line_24_total_tax")
        - g("line_38_estimated_tax_penalty"),
        g("line_36_applied_to_next_year"))
    derived = {field: working[field] for field in DERIVED_ORDER} | business_lines
    if qbi is not None:
        derived["line_13a_qbi_deduction"] = working["line_13a_qbi_deduction"]
    if business_tax is not None:
        derived["line_8_schedule1_other"] = working["line_8_schedule1_other"]
    if workpaper is not None:
        derived[federal_payments.LINE_38] = working[federal_payments.LINE_38]
    return derived, workpaper


@dataclass(frozen=True)
class Change:
    field: str
    was: "float | None"   # None = the line is absent, or is not a usable number
    now: float


def differences(result: dict, derived: "dict[str, float]") -> "list[Change]":
    """Every derived line whose recorded value is not what the rules produce.

    Walked in form order, including line 38 when the reviewed workpaper
    supplies it.
    """
    form_1040 = result.get("form_1040") or {}
    out = []
    for field in sorted(derived, key=_line_order):
        value = derived[field]
        was = _maybe_num(form_1040.get(field))
        if was is not None and abs(was - value) < CENT:
            continue
        out.append(Change(field=field, was=was, now=value))
    return out


def _read_json(path: Path, what: str) -> dict:
    """The parsed document alone, for a caller with no receipt to bind."""
    return _read_json_bytes(path, what)[0]


def _read_json_bytes(path: Path, what: str) -> "tuple[dict, bytes]":
    """`what` and `_num`'s `where` are both PUBLIC labels, so both are
    redacted where they are interpolated even though every caller today passes
    a bare filename. The structural sweep in `tests/test_secure_fs.py` reads
    `{path}`-shaped names, not `{what}`, so it is blind to the day a caller
    passes an absolute workspace path to make a message more precise — and on a
    taxpayer's machine that path is their name. `redact` is a no-op on a bare
    filename, which is the point: the safety is visible rather than argued.
    """
    if not path.exists():
        raise ReturnBuilderError(f"{redact(what)} not found in the workspace")
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError) as e:
        raise ReturnBuilderError(
            f"{redact(what)} could not be read: {redact(e)}") from None
    if not isinstance(data, dict):
        raise ReturnBuilderError(f"{redact(what)} must be a JSON object")
    return data, raw


def _filing_status(profile: dict, result: dict) -> str:
    """The status, from the return's own meta and then the profile.

    Same precedence as every other consumer: `result.json` meta records what
    this return was computed as, and a profile edited after the fact must not
    silently re-price a return that was built under the old status. It must
    not be ignored either, so two different statuses stop the build.
    """
    from agents.lib.tax_computations._shared import filing_status_conflict
    if conflict := filing_status_conflict(result, profile):
        raise Blocked(conflict)
    status = (result.get("meta") or {}).get("filing_status")
    if not status:
        status = profile.get("filing_status")
    if not isinstance(status, str) or not status.strip():
        raise ReturnBuilderError(
            "no filing status in result.json meta or taxpayer_profile.json — "
            "the brackets and the capital-gains breakpoints are per status")
    return status


def _tax_year(result: dict, profile: dict) -> int:
    year = (result.get("meta") or {}).get("tax_year") or profile.get("tax_year")
    if isinstance(year, bool) or not isinstance(year, int):
        raise ReturnBuilderError(
            f"no usable tax year in {RESULT_NAME} meta or {PROFILE_NAME}; "
            f"got {redact(repr(year))}")
    # The 2000-2099 RANGE is `get_tax_law_path`'s, reached through
    # `load_tax_law` below, and is not re-checked here: that bound already has
    # five copies in this package and a sixth would be one more thing to keep
    # true.
    return year


def load(workspace: Path) -> tuple:
    """The four inputs, each validated by whoever owns its rules, AND the exact
    bytes each was parsed from.

    The bytes are the fifth return value because the receipt is bound to them.
    Hashing the paths separately — before the read, as the other gates do —
    leaves a window: a `result.json` replaced between the hash and the parse
    produced a PASS bound to bytes the builder never evaluated, and the same
    check re-run a second later exited 2. Digesting what was actually parsed
    closes it by construction rather than by narrowing the window.

    The cache goes through `tax_law_fetcher.load_tax_law`, not a plain JSON
    read: that is the ONE read site every consumer shares, and it refuses two
    things nothing here would have caught. A cache reached through a symlink or
    an NTFS junction is refused rather than followed, and a non-finite number
    ANYWHERE in it is refused rather than carried — a NaN bracket rate passes
    the "is this a non-empty list" check below and then defeats every
    comparison inside the worksheet, which is how a corrupt cache prices a
    whole preferential stack at 0%. That loader owns its own read, so the cache
    is the one input opened twice and the only one where the window survives —
    named here rather than left for a reader to find, and inside the receipt's
    stated threat model: it detects staleness, not a hostile process.
    """
    workspace = Path(workspace)
    contents: "dict[str, bytes]" = {}
    result, contents[RESULT_NAME] = _read_json_bytes(
        workspace / RESULT_NAME, RESULT_NAME)
    if refusal := projection_refusal(result):
        raise ReturnBuilderError(refusal)
    profile, contents[PROFILE_NAME] = _read_json_bytes(
        workspace / PROFILE_NAME, PROFILE_NAME)
    raw_ledger, contents[LEDGER_NAME] = _read_json_bytes(
        workspace / LEDGER_NAME, LEDGER_NAME)
    try:
        ledger = load_ledger(raw_ledger)
    except TieOutError as e:
        raise ReturnBuilderError(f"{LEDGER_NAME} is not valid: {redact(e)}") from None
    from agents.lib.parse_records import ledger_drift
    if drift := ledger_drift(workspace, ledger):
        raise Blocked(drift)
    year = _tax_year(result, profile)
    cache = workspace / f"tax_law_{year}.json"
    if cache.is_file():
        try:
            contents[cache.name] = cache.read_bytes()
        except OSError:
            # The loader below reports whatever is wrong with it; an unreadable
            # cache simply goes unhashed, which `gate_inputs` treats as absent.
            contents.pop(cache.name, None)
    try:
        tax_law = load_tax_law(year, str(workspace))
    except ValueError as e:
        raise ReturnBuilderError(f"the tax-law cache: {redact(e)}") from None
    if tax_law is None:
        raise ReturnBuilderError(
            f"tax_law_{year}.json is missing or corrupt. Run /tax-setup to "
            "fetch it; Form 1040 line 16 cannot be computed without it.")
    return result, profile, ledger, tax_law, contents


def _ca_payments(profile: dict, year: int, status: str) -> tuple[dict, str | None]:
    """Reviewed Form540 line72 sources, never a second manually typed total."""
    totals, note, _ = _ca_payment_sources(profile, year, status)
    if totals["total"] > 0 and profile.get("estimated_payments", {}).get("ca_verified") is not True:
        raise ValueError("reconcile claimable CA payment amounts, ownership/allocation and credited year; set estimated_payments.ca_verified")
    return totals, note


def _ca_payment_sources(profile: dict, year: int, status: str) -> tuple[dict, str | None, list]:
    """Validate and summarize sources before asking for account reconciliation.

    Matching rows are a question, not proof of duplication. Use list positions
    in the review, never print opaque payment ids or account/source identity.
    """
    import datetime
    from agents.lib.capabilities import _USPS_STATES
    from agents.lib.tax_computations._shared import _normalize_filing_status
    status = _normalize_filing_status(status).lower()  # a surviving spouse files alone, so "qss" is not joint here
    if type(year) is not int or not 2000 <= year <= 2099:
        raise ValueError("CA payment destination must be a valid tax year")
    flags = profile.get("flags") or {}
    if not isinstance(flags, dict):
        raise ValueError("profile.flags must be an object")
    answered = flags.get("ca_has_nonw2_payments")
    if not isinstance(answered, bool):
        raise ValueError("answer ca_has_nonw2_payments, including an explicit no")
    payments = profile.get("estimated_payments", {})
    if not isinstance(payments, dict) or not isinstance(payments.get("state", []), list):
        raise ValueError("estimated_payments.state must be the reviewed payment list")
    if payments.get("ca_verified") is not None and not isinstance(payments["ca_verified"], bool):
        raise ValueError("estimated_payments.ca_verified must be a boolean or unanswered null")
    prior = profile.get("prior_year", {})
    if not isinstance(prior, dict):
        raise ValueError("prior_year must be an object")

    def money(value, where):
        # Refusals identify fields, not account identifiers or raw source data.
        try:
            checked = _maybe_num(value)
        except OverflowError:
            checked = None
        if checked is None or checked < 0:
            raise ValueError(f"{where} must be a finite nonnegative amount")
        return round(checked, 2)

    opening = money(prior.get("ca_estimated_payments_applied", 0), "prior_year.ca_estimated_payments_applied")
    totals = dict(estimates=0.0, extension=0.0, k1_allocations=0.0,
                  prior_applied=opening, total=0.0, payment_count=0, unknown_date_count=0,
                  external_record_count=0)
    kinds = {"estimate": "estimates", "extension": "extension", "k1_estimate": "k1_allocations"}
    keys = {"payment_id", "state", "tax_year", "date", "kind", "amount", "person"}
    ids = set()
    matching: dict[tuple, list[int]] = {}
    joint_separate = individual_joint = False
    for index, record in enumerate(payments.get("state", [])):
        where = f"estimated_payments.state[{index}]"
        if not isinstance(record, dict) or set(record) != keys:
            raise ValueError(f"{where}: re-read/migrate the source; require payment_id, state, tax_year, date, kind, amount and person")
        identifier = record["payment_id"]
        if (not isinstance(identifier, str) or not identifier.strip()
                or identifier != identifier.strip() or identifier in ids):
            raise ValueError(f"{where}: payment_id must be nonempty and unique")
        ids.add(identifier)
        state = record["state"]
        if not isinstance(state, str) or state not in _USPS_STATES:
            raise ValueError(f"{where}: require a valid uppercase state code")
        destination = record["tax_year"]
        if type(destination) is not int or not 2000 <= destination <= 2099:
            raise ValueError(f"{where}: require the credited tax year")
        kind, person = record["kind"], record["person"]
        if not isinstance(kind, str) or kind not in kinds:
            raise ValueError(f"{where}: kind must be estimate, extension or k1_estimate; opening credit is separate")
        if not isinstance(person, str) or person not in ("primary", "spouse", "joint"):
            raise ValueError(f"{where}: person must identify primary, spouse or joint account ownership")
        date = record["date"]
        if date is not None:
            try:
                if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
                    raise ValueError
                if datetime.date.fromisoformat(date) > datetime.date.today():
                    raise ValueError
            except ValueError:
                raise ValueError(f"{where}: date must be an actual ISO payment date, not in the future, or explicit null") from None
        amount = money(record["amount"], where + ".amount")
        if not amount:
            continue
        # A zero row claims nothing, so asking whether it repeats another one
        # is a question with no answer that could change line72.
        matching.setdefault((state, destination, kind, person, date, amount), []).append(index)
        if state != "CA" or destination != year:
            totals["external_record_count"] += 1
            continue
        if person == "spouse" and status != "mfj":
            raise ValueError(f"{where}: a spouse's separate-account payment cannot pay a nonjoint return")
        totals[kinds[kind]] += amount
        totals["payment_count"] += 1
        totals["unknown_date_count"] += int(date is None)
        joint_separate |= person == "joint" and status != "mfj"
        # Booklet line 72: a statement is due when payments were made under
        # both SSNs, which the spouse's own account means on a joint return.
        individual_joint |= person == "spouse" and status == "mfj"
    totals["total"] = money(sum(totals[k] for k in ("estimates", "extension", "k1_allocations", "prior_applied")), "CA line72 total")
    for key in ("estimates", "extension", "k1_allocations"):
        totals[key] = round(totals[key], 2)
    if answered != (totals["total"] > 0):
        raise ValueError("ca_has_nonw2_payments disagrees with the current-year CA payments/opening credit; reconcile the sources")
    notes = []
    if totals["unknown_date_count"]:
        notes.append("Some credited payments have unknown dates; FTB5805 timing is not computed.")
    if totals["external_record_count"]:
        notes.append("Payments for other states/tax years are excluded; confirm the appropriate returns claim them.")
    if joint_separate:
        notes.append("Confirm the joint-estimate allocation was arranged with FTB before separate filing.")
    if individual_joint:
        notes.append("Attach the required Form540 explanation for individual-account payments combined onto a joint return.")
    return (totals, ("CA payments: " + " ".join(notes)) if notes else None,
            [indices for indices in matching.values() if len(indices) > 1])


def ca_payment_review(profile: dict) -> dict:
    """The proposed credited-year claim, with questions to record in answers.md.

    This does not set ca_verified, build a return or certify a validation gate.
    """
    year = _tax_year({}, profile)
    totals, note, matches = _ca_payment_sources(profile, year, _filing_status(profile, {}))
    return {"tax_year": year, **totals, "note": note,
            "matching_record_groups": matches,
            "questions": [
                "Do estimated_payments.state rows " + ", ".join(str(i) for i in group)
                + " represent distinct payments? Reconcile source confirmations and record "
                  "the question and resolution under [ca_state_payments] in answers.md."
                for group in matches]}


def derive_ca_5805(form: dict, profile: dict, state: dict, year: int, status: str,
                   *, return_form: str = "540") -> tuple[dict, str]:
    """Rebuild line113 from reviewed inputs; never read its stored total."""
    import datetime
    from agents.lib.tax_computations.state.ca import (
        compute_ca_5805, _ca_input, _ca_5805_events,
    )
    if return_form == "540NR":
        net_line, amt_line, surcharge_line, other_line = 63, 71, 72, 73
        distribution_line, agi_line, withholding_lines, penalty_line = 41, 32, (81, 83), 123
    elif return_form == "540":
        net_line, amt_line, surcharge_line, other_line = 48, 61, 62, 63
        distribution_line, agi_line, withholding_lines, penalty_line = 34, 17, (71, 73), 113
    else:
        raise ValueError("unknown California form for FTB5805")
    title = f"Form {return_form} line {penalty_line}"
    inputs = profile.get("ca_5805")
    if not isinstance(inputs, dict):
        raise ValueError("record ca_5805 inputs and an explicit penalty method")
    from agents.lib.secure_fs import first_non_finite
    if first_non_finite(inputs) is not None:
        raise ValueError("ca_5805 inputs must not contain nonfinite amounts")
    method = inputs.get("method")
    if method in ("manual", "ftb_bill"):
        if method == "ftb_bill":
            if inputs.get("ftb_bill_eligible_confirmed") is not True:
                raise ValueError("confirm no FTB5805 PartI attachment requirement before choosing FTB billing")
            amount = 0.0
            note = f"{title}: FTB billing explicitly elected; penalty NOT COMPUTED and excluded from this balance."
        else:
            if (inputs.get("manual_worksheet_confirmed") is not True
                    or inputs.get("manual_form") not in ("FTB5805", "FTB5805F")):
                raise ValueError("confirm the worked FTB5805/5805F for the selected special method")
            amount = _ca_input(inputs.get("manual_penalty"), "CA manual penalty")
            note = f"{title}: confirmed external FTB5805/5805F worksheet; special method is not engine-computed."
        return {"computed_tax_year": year, "method": method, "total": amount,
            "source_review": inputs.copy()}, note
    if method != "regular":
        raise ValueError("choose ca_5805.method: regular, manual or ftb_bill; never assume a zero penalty")
    if inputs.get("current_tax_components_confirmed") is not True:
        raise ValueError("confirm FTB5805 current PartII tax components, including excluded distribution taxes and IRC453A interest")
    interest = _ca_input(inputs.get("section_453a_interest"), "CA IRC453A interest")
    accumulation = _ca_input(inputs.get("accumulation_distribution_tax"), "CA accumulation-distribution tax")
    lump = _ca_input(form.get("ca_lump_sum_tax", 0), "CA ScheduleG1 tax")
    if round(lump + accumulation, 2) != form[f"line_{distribution_line}"] or interest > form[f"line_{other_line}"]:
        raise ValueError(f"reconcile excluded distribution taxes to line{distribution_line} and IRC453A interest to line{other_line}")
    current = round(max(0, form[f"line_{net_line}"] - lump - accumulation)
        + form[f"line_{amt_line}"] + form[f"line_{surcharge_line}"] + interest, 2)
    # _ca_payments has already validated every AA70 source's destination,
    # ownership and claimable share. Unknown dates cannot price a penalty;
    # they may be ignored only when known credits independently prove zero.
    records = (profile.get("estimated_payments") or {}).get("state", [])
    selected = [r for r in records if r["state"] == "CA" and r["tax_year"] == year and r["amount"] > 0]
    known = [{"payment_id": r["payment_id"], "date": r["date"], "amount": r["amount"]}
             for r in selected if r["date"] is not None]
    balances = inputs.get("balance_payments")
    if not isinstance(balances, list):
        raise ValueError("record CA return-balance payments, including an explicit empty list")
    balance_events = _ca_5805_events(balances, "CA return-balance payments")
    if any(p["date"].year < year or p["date"] > datetime.date.today() for p in balance_events):
        raise ValueError("CA return-balance payments require actual dates for this return")
    if balances and inputs.get("balance_payments_confirmed") is not True:
        raise ValueError("confirm CA return-balance payments' credited year, ownership and claimable shares")
    actual = inputs.get("actual_withholding")
    if not isinstance(actual, list):
        raise ValueError("record CA actual withholding, or an empty list for deemed withholding")
    actual_events = _ca_5805_events(actual, "CA actual withholding")
    if any(p["date"].year != year or p["date"] > datetime.date.today() for p in actual_events):
        raise ValueError("CA actual withholding must have actual covered-year dates")
    all_credits = selected + balances + actual
    if len({r["payment_id"] for r in all_credits}) != len(all_credits):
        raise ValueError("CA estimated, return-balance and withholding IDs must be unique; never claim one payment twice")
    if inputs.get("withholding_method") == "actual" and inputs.get("actual_withholding_confirmed") is not True:
        raise ValueError("confirm source evidence for actual CA withholding dates before electing that method")
    previous = inputs.get("prior_return")
    if not isinstance(previous, dict):
        raise ValueError("record the prior CA return facts, or leave its facts unanswered until independently unnecessary")
    reviewed = previous.get("confirmed") is True
    if reviewed and previous.get("tax_year") != year - 1:
        raise ValueError("prior FTB5805 facts must name the preceding tax year")
    # `status` only names the tax table, which a surviving spouse shares with a couple.
    couple = _canonical_status(profile.get("filing_status") or status, "FTB5805") == "MFJ"
    if reviewed and couple and _status_code(previous.get("filing_status")) != "MFJ":
        raise ValueError("ca_5805.prior_return.filing_status must be MFJ on a joint return. A couple that filed two returns last year "
                         "adds the tax, CA AGI and withholding of both, then records MFJ: the figures of one person make the penalty too low")
    withholding_method = inputs.get("withholding_method")
    if not isinstance(withholding_method, str) or inputs.get("regular_method_confirmed") is not True:
        raise ValueError("confirm regular-method eligibility and the CA withholding method")
    paper = compute_ca_5805(tax_year=year, filing_status=status, state_law=state,
        current_tax=current, current_agi=form[f"line_{agi_line}"],
        withholding=round(sum(form[f"line_{n}"] for n in withholding_lines), 2),
        prior_tax=previous.get("tax") if reviewed else None,
        prior_agi=previous.get("agi") if reviewed else None,
        prior_withholding=previous.get("withholding") if reviewed else None,
        prior_full_year=previous.get("full_year") if reviewed else None,
        prior_return_filed=previous.get("filed") if reviewed else None,
        payments=known + balances,
        opening_credit=(profile.get("prior_year") or {}).get("ca_estimated_payments_applied", 0),
        withholding_method=withholding_method, actual_withholding=actual,
        regular_method_confirmed=True,
        early_return=inputs.get("early_return"))
    if paper["total"] > 0 and any(r["date"] is None for r in selected):
        raise ValueError("resolve unknown CA payment dates before pricing FTB5805")
    paper["source_review"] = inputs.copy()
    paper["payment_sources"] = selected
    basis = "from reviewed PartII tax, withholding and dated payments."
    note = (f"{title}: FTB5805 regular-method penalty computed {basis}" if paper["total"] > 0
            else f"{title}: no FTB5805 penalty under the regular method, worked {basis}")
    return paper, note


def ca_credit_inputs(profile: dict, ledger, state: dict, tax_year: int | None) -> dict | None:
    """Bind owner-credit facts to their prior-return and current K-1 sources."""
    from agents.lib.tax_computations.state.ca_credits import validate_ca_ptet_carryovers
    from agents.lib.tax_computations.state.ca import _ca_input
    flags = profile.get("flags") or {}
    prior = profile.get("prior_year") or {}
    opening = _ca_input(prior.get("ca_amt_credit_carryforward", 0), "qualified opening CA AMT credit")
    raw_carry = prior.get("ca_ptet_credit_carryovers", [])
    if not isinstance(raw_carry, list):
        raise ValueError("CA PTET carryovers must be a vintage list")
    facts = profile.get("ca_credits", {})
    if not isinstance(facts, dict):
        raise ValueError("ca_credits must be an object")
    current = facts.get("ptet_current", [])
    reported = category_sums(ledger).get("ca_ptet_credit", 0)
    active = (opening > 0 or bool(raw_carry) or bool(current) or reported > 0
              or isinstance(facts.get("other_credits"), list)
              or flags.get("ca_has_amt_credit") is True or flags.get("ca_has_ptet_credit") is True)
    if not active:
        return None
    if type(tax_year) is not int:
        raise ValueError("record the return tax year before computing CA owner credits")
    carry = validate_ca_ptet_carryovers(raw_carry, tax_year)
    for flag in ("ca_has_amt_credit", "ca_has_ptet_credit"):
        if type(flags.get(flag)) is not bool:
            raise ValueError(f"answer {flag} before computing CA credits")
    if (opening > 0 or flags.get("ca_has_amt_credit")) and facts.get("amt_opening_confirmed") is not True:
        raise ValueError("reconcile and confirm the qualified FTB3510 opening balance, including a worked zero")
    # Absent is not zero: the template's 0 would otherwise drop a credit the
    # flag says exists, and roll it forward as 0 for good.
    if flags.get("ca_has_amt_credit") is True and not opening:
        raise ValueError("ca_has_amt_credit says a prior CA AMT credit exists; record "
                         "prior_year.ca_amt_credit_carryforward from the prior FTB3510")
    if "other_credits" not in facts:
        raise ValueError("list ca_credits.other_credits, including an explicit empty list")
    if current or carry or reported or flags.get("ca_has_ptet_credit"):
        if facts.get("ptet_eligibility_confirmed") is not True:
            raise ValueError("confirm CA PTET election/payment eligibility and owner/spouse allocation")
        if facts.get("ptet_owner_type") != "direct_individual":
            raise ValueError("FTB3804-CR: disregarded SMLLC owners need a separate reviewed tax-difference limit; direct individual ownership must be confirmed")
    if not isinstance(current, list):
        raise ValueError("ca_credits.ptet_current must be a list")
    sources: dict[str, float] = {}
    for row in current:
        if not isinstance(row, dict) or not isinstance(row.get("source_id"), str):
            raise ValueError("CA PTET current credits require a ledger source_id")
        amount = _ca_input(row.get("amount"), "reported owner PTET credit")
        sources[row["source_id"]] = round(sources.get(row["source_id"], 0) + amount, 2)
    expected = {r.doc_id: round(dict(r.key_boxes)["ca_ptet_credit"], 2)
                for r in ledger if "ca_ptet_credit" in dict(r.key_boxes)}
    if sources != expected:
        raise ValueError("CA PTET reported owner credits must reconcile by source_id to every K-1 ledger credit")
    block = state.get("ptet_credit")
    years = block.get("carryforward_years") if isinstance(block, dict) else None
    first = block.get("first_tax_year") if isinstance(block, dict) else None
    # The period is only needed for PTET, not an AMT-credit-only return.
    if current or carry or reported or flags.get("ca_has_ptet_credit"):
        if type(years) is not int or not 0 < years <= 100:
            raise ValueError("fetch state.ptet_credit.carryforward_years before computing owner credits")
        if type(first) is not int or not 2000 <= first <= tax_year:
            raise ValueError("fetch state.ptet_credit.first_tax_year before computing owner credits")
    else:
        years = first = None
    return {"opening_amt_credit": opening, "other_credits": facts["other_credits"],
            "ptet_current": current, "ptet_carryovers": carry, "ptet_carryforward_years": years,
            "ptet_first_tax_year": first}


def ca_exemption_counts(profile: dict, status: "str | None") -> tuple[dict, bool]:
    """Form 540 and 540NR lines 7 to 10's head counts, and whether anyone can be
    claimed. For the returns and the projection; never inferred from mailing data."""
    # Not `_full_status_key`, which reads a surviving spouse as a couple.
    status = _canonical_status(status, "California exemption credits").lower()
    flags, eligibility = profile.get("flags"), profile.get("ca_exemptions")
    if not isinstance(flags, dict) or not isinstance(eligibility, dict):
        raise ValueError("record California exemption eligibility and age answers")

    def fact(key, source):
        value = source.get(key)
        if type(value) is not bool:
            raise ValueError(f"answer California exemption eligibility: {key}")
        return value

    own_claimed = fact("primary_can_be_claimed", eligibility)
    if status == "qss" and own_claimed:
        raise ValueError("resolve QSS eligibility before counting personal exemptions")
    own_blind = fact("primary_blind", eligibility)
    own_senior = fact("age_65_plus_primary", flags)
    spouse_claimed = fact("spouse_can_be_claimed", eligibility) if status == "mfj" else True
    spouse_blind = fact("spouse_blind", eligibility) if status == "mfj" else False
    spouse_senior = fact("age_65_plus_spouse", flags) if status == "mfj" else False
    personal = (2 if status == "qss" else int(not own_claimed)) + (int(not spouse_claimed) if status == "mfj" else 0)
    dependents = confirmed_dependents(profile.get("dependents"))
    counts = {"personal": personal,
              "blind": int(own_blind and not own_claimed) + int(spouse_blind and not spouse_claimed),
              "senior": int(own_senior and not own_claimed) + int(spouse_senior and not spouse_claimed),
              "dependent": dependents}
    return counts, own_claimed or (status == "mfj" and spouse_claimed)


def _ca_nr_federal_components(result: dict, ledger, profile: dict) -> dict:
    """Re-read source-derived federal components even under a federal waiver."""
    federal = result.get("form_1040")
    if not isinstance(federal, dict):
        raise ValueError("Form540NR needs the checked federal return")
    components = {**federal, **ledger_income(ledger)}
    components["line_1z_total_wages"] = round(sum(_num(components.get(k, 0), "federal wage component") for k in _LINE_1Z_TERMS), 2)
    other = derive_schedule1_other_workpaper(ledger, result, profile)
    government = derive_government_workpaper(ledger, result, profile)
    if government is not None:
        components["line_8_schedule1_other"] = government["total"]
    elif other is not None:
        components["line_8_schedule1_other"] = other["total"]
    fields = ("line_1z_total_wages", "line_2b_taxable_interest", "line_3b_ordinary_dividends",
              "line_4b_taxable_ira", "line_5b_taxable_pensions", "line_6b_taxable_ss",
              "line_7_capital_gain", "line_8_schedule1_other")
    components["line_11_agi"] = round(sum(_num(components.get(k), "federal income component") for k in fields)
        - _num(components.get("line_10_adjustments"), "federal adjustments"), 2)
    if any(not ca_values_agree(federal.get(k), components[k]) for k in (*fields, "line_11_agi")):
        raise ValueError("refresh the checked federal income/AGI from its source components before Form540NR")
    return components


def refuse_schedule_p_child(profile: dict, fs: str) -> None:
    """Schedule P line 22 limits the exemption of a child someone else can claim
    (under 19, or a full-time student under 24, not filing jointly) to earned
    income plus a yearly base. Only the full exemption is computed here."""
    answers = profile.get("ca_exemptions")
    answers = answers if isinstance(answers, dict) else {}
    if fs == "mfj" or answers.get("primary_can_be_claimed") is False:
        return
    for name in ("primary_can_be_claimed", "primary_schedule_p_child"):
        if not isinstance(answers.get(name), bool):
            raise ValueError(f"answer California exemption eligibility: {name}")
    if answers["primary_schedule_p_child"]:
        raise ValueError("Schedule P line 22's child exemption limit is not computed; prepare Form 540 "
                         "line 61 and Schedule P outside this toolkit")


def ca_resident_exemption_counts(profile: dict, status: "str | None") -> dict:
    """Form 540's head counts, for the return and the projection."""
    counts, _ = ca_exemption_counts(profile, status)
    # The screening flag and the per-person answers describe one fact;
    # disagreeing, the line 8 credit would follow whichever was wrong.
    if profile["flags"].get("ca_has_blind_exemption") is not (counts["blind"] > 0):
        raise ValueError("flags.ca_has_blind_exemption must agree with the eligible blind filers in ca_exemptions")
    return counts


def _build_ca_540nr(result: dict, tax_law: dict, ledger, profile: dict) -> dict:
    from dataclasses import asdict
    from agents.lib.tie_out import _ca_input
    from agents.lib.tax_computations import compute_ca_540nr
    from agents.lib.tax_computations.state.ca_nonresident import CA_NR_COMPONENT_LINES, _whole
    from agents.lib.tax_computations.state.registry import ca_section_key
    from agents.lib.tax_computations._shared import _normalize_filing_status
    section = ca_section_key("540NR")
    ca = result.get(section)
    if not isinstance(ca, dict):
        raise ValueError("selected Form540NR has no registered result section")
    year, status = _tax_year(result, profile), _filing_status(profile, result)
    fs = _full_status_key(status)
    if _normalize_filing_status(ca.get("ca_filing_status")).lower() != fs:
        raise ValueError("different CA/federal filing status requires a separate pro-forma return")
    if type(tax_law.get("tax_year")) is not int or tax_law["tax_year"] != year:
        raise ValueError("Form540NR requires covered-year CA law matching the return")
    state = tax_law.get("state")
    if not isinstance(state, dict):
        raise ValueError("fetch the covered California law block")
    counts, dependent = ca_exemption_counts(profile, fs)
    deductions, amt = ca.get("deduction_inputs"), ca.get("amt_inputs")
    if not isinstance(deductions, dict) or deductions.get("dependent_filer") is not dependent:
        raise ValueError("Form540NR dependent-deduction answer disagrees with eligibility facts")
    if not isinstance(amt, dict):
        raise ValueError("record the separate worldwide/source AMT input worksheets")
    raw = ca.get("form_inputs")
    manual = {f"line_{n}" for n in CA_NR_COMPONENT_LINES if n not in (12, 81, 82, 83, 123)} | {"claim_of_right_credit"}
    if not isinstance(raw, dict) or set(raw) != manual:
        raise ValueError("record the explicit manual Form540NR form_inputs, including worked zeros")
    components = {**raw, "line_123": 0.0}
    wage_facts = ca.get("w2_ca_wages")
    if (not isinstance(wage_facts, dict) or set(wage_facts) != {"confirmed", "sources"}
            or wage_facts["confirmed"] is not True or not isinstance(wage_facts["sources"], list)):
        raise ValueError("confirm CA W-2 Box16 wages by source, including zero for each W-2 without CA wages")
    wage_sources = {}
    for row in wage_facts["sources"]:
        if (not isinstance(row, dict) or set(row) != {"source_id", "amount"}
                or not isinstance(row["source_id"], str) or row["source_id"] in wage_sources):
            raise ValueError("CA W-2 Box16 rows require distinct source_id and nonnegative amount")
        wage_sources[row["source_id"]] = _ca_input(row["amount"], "CA W-2 Box16 wages")
    if set(wage_sources) != {r.doc_id for r in ledger if r.skipped is None and r.form_type.upper() == "W-2"}:
        raise ValueError("CA W-2 Box16 reconciliation must cover every active W-2 ledger source exactly once")
    components["line_12"] = round(sum(wage_sources.values()), 2)
    sums = category_sums(ledger)
    iso = ca.get("iso_basis_reconciliation")
    if (not isinstance(iso, dict) or set(iso) != {"adjustment", "confirmed", "source_ids"}
            or iso.get("confirmed") is not True or not isinstance(iso.get("source_ids"), list)
            or any(not isinstance(s, str) for s in iso["source_ids"])
            or len(set(iso["source_ids"])) != len(iso["source_ids"])):
        raise ValueError("confirm the CA ISO basis reconciliation and source_ids, including a worked zero")
    basis_delta = _num(iso["adjustment"], "CA ISO basis adjustment")
    if not set(iso["source_ids"]) <= {r.doc_id for r in ledger} or (basis_delta and not iso["source_ids"]):
        raise ValueError("CA ISO basis differences require supporting ledger source_ids")
    if not ca_values_agree(amt.get("iso_world"), round(sums.get("iso_bargain", 0) + basis_delta, 2)):
        raise ValueError("CA worldwide ISO spread must reconcile to every ledger ISO amount plus the reviewed CA basis adjustment")
    components["line_81"] = round(sums.get("state_withholding_ca", 0) + sums.get("ca_1099_withholding", 0), 2)
    components["line_83"] = sums.get("ca_592b_593_withholding", 0)
    payments, payment_note = _ca_payments(profile, year, fs)
    components["line_82"] = payments["total"]
    flags = profile.get("flags") or {}
    election = _whole(_num(raw["line_102"], "Form540NR forward election"))
    if type(flags.get("ca_applies_overpayment_forward")) is not bool or flags["ca_applies_overpayment_forward"] != (election > 0):
        raise ValueError("reconcile ca_applies_overpayment_forward with explicit NR line102")
    credits = ca_credit_inputs(profile, ledger, state, year)
    if credits is None:
        raise ValueError("list reviewed ca_credits.other_credits explicitly, including an empty list")
    federal = _ca_nr_federal_components(result, ledger, profile)
    adjustments = derive_ca_schedule_ca(ledger, result, profile, tax_law, section_key=section)
    manual_conformity = ca.get("conformity_manual_rows")
    if not isinstance(manual_conformity, list):
        raise ValueError("list separately reviewed NR conformity_manual_rows, including an empty list")
    built = compute_ca_540nr(tax_year=year, filing_status=status, state_law=state, profile=profile,
        federal_components=federal, exemption_counts=counts, deductions=deductions,
        amt_inputs=amt, credit_inputs=credits, components=components,
        source_witness={"ledger": [asdict(r) for r in ledger],
                        "payments": profile.get("estimated_payments"), "ca_5805": profile.get("ca_5805"),
                        "conformity": adjustments, "conformity_manual_rows": manual_conformity,
                        "iso_basis_reconciliation": iso, "w2_ca_wages": wage_facts})
    columns = {**built["schedule_ca"]["income_lines"], **built["schedule_ca"]["adjustment_lines"]}
    expected_columns = {line: {"subtractions": 0.0, "additions": 0.0} for line in columns}
    known = (("A1z", "additions", "hsa_employer_addback"),
             ("A2b", "additions", "hsa_interest_addback"),
             ("A3b", "additions", "hsa_dividend_addback"),
             ("A2b", "subtractions", "line_2_column_b"),
             ("A2b", "additions", "line_2_column_c"),
             ("A6b", "subtractions", "taxable_social_security_subtraction"),
             ("B1", "subtractions", "taxable_state_refund_subtraction"),
             ("B7", "subtractions", "section_b_line_7_column_b"),
             ("B8z", "subtractions", "section_b_other_income_subtraction"))
    for line, col, field in known:
        expected_columns[line][col] += adjustments[field]
    for row in manual_conformity:
        if (not isinstance(row, dict) or set(row) != {"line", "subtractions", "additions"}
                or not isinstance(row["line"], str) or row["line"] not in columns):
            raise ValueError("NR manual conformity rows require a printed line and both law-difference columns")
        for col in ("subtractions", "additions"):
            expected_columns[row["line"]][col] += _num(row[col], "reviewed manual CA law difference")
    if any(not ca_values_agree(columns[line][col], round(value, 2))
           for line, values in expected_columns.items() for col, value in values.items()):
        raise ValueError("NR per-line conformity columns disagree with known source components plus explicit manual rows")
    raw_agi = built["schedule_ca"]["agi"]
    if not ca_values_agree(round(raw_agi["additions"] - raw_agi["subtractions"], 2),
            round(adjustments["total_additions"] - adjustments["total_subtractions"], 2)):
        raise ValueError("NR columnB/C net disagrees with the source-derived CA conformity workpaper")
    refund = federal.get("taxable_state_refund") or 0
    if not ca_values_agree(built["schedule_ca"]["income_lines"]["B1"]["federal"], refund):
        raise ValueError("NR state-refund row must equal the confirmed federal tax-benefit worksheet")
    government = derive_government_workpaper(ledger, result, profile)
    benefit_line = government["schedule1_line_7"] if government else 0
    taxable_family = (benefit_line - government["unemployment_taxable"] - government["ca_family_leave_line_7"]
                      if government else 0)
    benefit_row = built["schedule_ca"]["income_lines"]["B7"]
    if (not ca_values_agree(benefit_row["federal"], benefit_line)
            or not ca_values_agree(benefit_row["all_source"], round(taxable_family, 2))):
        raise ValueError("NR ScheduleCA B7 must reconcile federal UI/family benefits and the source-reviewed CA exclusions")
    paper, penalty_note = derive_ca_5805(built, profile, state, year, fs, return_form="540NR")
    penalty = _whole(paper["total"])
    paper["form_penalty"] = penalty
    settlement = _whole(sum(built[f"line_{n}"] for n in (104, 93, 120, 122)) + penalty - built["line_103"])
    built.update(line_123=penalty, line_124=max(0.0, settlement), line_125=max(0.0, -settlement),
        ca_amount_owed=max(0.0, settlement), ca_refund=max(0.0, -settlement),
        ftb_5805=paper, line_123_note=penalty_note, ca_filing_status=ca["ca_filing_status"],
        form_inputs=raw.copy(), deduction_inputs=deductions.copy(), amt_inputs=amt.copy(),
        iso_basis_reconciliation=iso.copy(),
        conformity_manual_rows=manual_conformity.copy(),
        w2_ca_wages=wage_facts.copy(),
        schedule_ca_adjustments=adjustments, ca_payment_summary=payments,
        ca_payment_note=payment_note.replace("Form540", "Form540NR") if payment_note else None,
        ca_withholding_box17=sums.get("state_withholding_ca", 0),
        ca_withholding_1099=sums.get("ca_1099_withholding", 0),
        ca_withholding_592b_593=sums.get("ca_592b_593_withholding", 0),
        ca_credit_note="CA owner credits: NR claims use prorated exemptions, CA TMT and input-bound source/rounding proof. Prior exclusion refigures and non-ISO deferrals require reviewed worksheets; PTET owner eligibility and vintages remain separate from payments.")
    return built


def _ca_iso_spread(result: dict, sums: dict, final: bool) -> float:
    """Schedule P's stock-option spread, held to the federal one and Form 3921.

    California conforms, so a difference is either a California qualified
    option, whose reviewed amount is recorded, or a zero that nobody filled
    in. The first build runs before Form 6251 is worked: it only warns.
    """
    from agents.lib.tie_out import DEFAULT_TOLERANCE
    spread = _num((result["california_540"].get("schedule_p") or {}).get("iso_bargain_element"), "CA ISO spread")
    reviewed = _path_num(result, "california_540.schedule_p.iso_california_difference", "reviewed CA ISO difference")
    federal = _path_num(result, "form_6251.iso_bargain_element", "Form 6251 ISO spread")
    recorded = sums.get("iso_bargain", 0)
    if any(abs(spread - reviewed - amount) > DEFAULT_TOLERANCE for amount in (federal, recorded or federal)):
        problem = ("the CA ISO spread in california_540.schedule_p.iso_bargain_element differs from "
                   "form_6251.iso_bargain_element or the Form 3921 records. California taxes the same spread: write it "
                   "there. For a California qualified stock option, record California's amount less the federal one in "
                   "schedule_p.iso_california_difference")
        if final:
            raise ValueError(problem)
        print(f"WARNING: {problem}. The final check stops on this.", file=sys.stderr)
    return spread


def _ca_status_differs(ca: dict, status: str) -> bool:
    """California's recorded status is not the federal one. A surviving spouse may be recorded as joint too: the figures are the same."""
    from agents.lib.tax_computations._shared import _normalize_filing_status
    return _normalize_filing_status(ca.get("ca_filing_status")).lower() not in (_full_status_key(status), _normalize_filing_status(status).lower())


def _ca_not_started(result: dict, ca: dict, profile: dict) -> bool:
    """No Step 10 input is there yet. Setup may already have recorded the filing status, which must then be the federal one."""
    from agents.lib.projection import _ca_section_computed
    if ca.get("ca_filing_status") is not None and _ca_status_differs(ca, _filing_status(profile, result)):
        return False
    adjustments = ca.get("schedule_ca_adjustments")
    return not (_ca_section_computed(result) or ca.get("ca_preference_adjustments_confirmed") is True
                or any(ca.get(name) is not None for name in ("ca_deduction_method", "ca_deduction", "ca_preference_adjustments"))
                or any((adjustments if isinstance(adjustments, dict) else {}).values()))


def build_california(result: dict, tax_law: dict, ledger, profile: dict, *, final: bool = True) -> dict:
    """The CA half of the receipted check, independently of federal scope."""
    from agents.lib.capabilities import _profile_state
    from agents.lib.projection import _ca_section_computed
    from agents.lib.tax_computations import compute_ca_540, ny_it203_plan
    from agents.lib.tax_computations.state.ca import CA_540_COMPONENT_LINES
    from agents.lib.tax_computations import ca_540nr_plan
    from agents.lib.tax_computations.state.registry import selected_ca_return
    try:
        nr_plan, selected_form = ca_540nr_plan(profile), selected_ca_return(result)
        if nr_plan or selected_form == "540NR":
            if nr_plan is None or selected_form not in (None, "540NR"):
                raise ValueError("select one CA form with a complete matching Form540NR plan")
            return _build_ca_540nr(result, tax_law, ledger, profile)
    except (ValueError, TypeError, KeyError, AttributeError, ReturnBuilderError) as exc:
        raise Blocked(f"Form540NR: {redact(exc)}") from None
    try:
        address = profile.get("address") or {}
        selected = (bool(address.get("state")) and _profile_state(profile) == "CA"
                    and not ny_it203_plan(profile))
        if not selected and not _ca_section_computed(result):
            return {}
        ca = result.get("california_540")
        if not isinstance(ca, dict):
            raise ValueError("selected CA return is missing california_540")
        if not final and _ca_not_started(result, ca, profile):
            print("Form 540 is not built yet: only the federal lines are written. Fill the California inputs "
                  "(Step 10 of tax-compute) and run the builder again. The final check stops until then.", file=sys.stderr)
            return {}
        status = _filing_status(profile, result)
        fs = _full_status_key(status)
        if _ca_status_differs(ca, status):
            raise ValueError("Form 540 with a different CA filing status needs a separate pro-forma federal return; "
                             "this builder cannot reuse the federal AGI/status for it")
        flags = profile.get("flags", {})
        counts = ca_resident_exemption_counts(profile, status)
        refuse_schedule_p_child(profile, fs)
        if ca.get("ca_preference_adjustments_confirmed") is not True:
            raise ValueError("work and confirm all Schedule P Part I adjustments, including signed reductions")
        adjustments = ca.get("schedule_ca_adjustments")
        if not isinstance(adjustments, dict):
            raise ValueError("record Schedule CA totals before building Form 540")
        state = tax_law.get("state")
        method = ca.get("ca_deduction_method")
        if not isinstance(state, dict) or not isinstance(method, str):
            raise ValueError("record the CA law block and elected deduction method")
        adjustments = derive_ca_schedule_ca(ledger, result, profile, tax_law)
        components = {f"line_{n}": ca.get(f"line_{n}") for n in CA_540_COMPONENT_LINES}
        sums = category_sums(ledger)
        components["line_71"] = round(sums.get("state_withholding_ca", 0) + sums.get("ca_1099_withholding", 0), 2)
        components["line_73"] = sums.get("ca_592b_593_withholding", 0)
        payments, payment_note = _ca_payments(profile, _tax_year(result, profile), status)
        components["line_72"] = payments["total"]
        components["line_113"] = 0  # derived after the provisional tax build
        credit_inputs = ca_credit_inputs(profile, ledger, state, _tax_year(result, profile))
        # FTB: a PTE elective tax the entity deducted federally is added back for
        # California, so the owner's CA K-1 income exceeds the federal one by it
        # (the NY owner credit refuses the same way without its addition).
        current_ptet = round(sum(_num(r.get("amount"), "reported owner PTET credit")
                                 for r in (credit_inputs or {}).get("ptet_current", [])), 2)
        if current_ptet > 0 and (flags.get("ca_has_other_schedule_ca_adjustments") is not True
                                 or adjustments.get("other_additions", 0) + .005 < current_ptet):
            raise ValueError("add back the PTE elective tax the entity deducted federally in Schedule CA "
                             "other_additions (the CA K-1 difference), at least the current-year PTET credit")
        if credit_inputs is None:
            if isinstance(ca.get("credit_workpaper"), dict):
                raise ValueError("reconcile the previous owner-credit workpaper; supply an explicit other_credits list before clearing derived claims")
            old = ca.get("schedule_p") or {}
            if any(old.get(k) not in (None, 0) for k in ("ftb3510_credit_available", "ftb3510_credit_allowable")):
                if (profile.get("ca_credits") or {}).get("amt_opening_confirmed") is not True:
                    raise ValueError("reconcile the old entered FTB3510 amount to the qualified opening balance before removing it")
        forward = flags.get("ca_applies_overpayment_forward")
        amount = _num(components["line_98"], "CA line98 forward election")
        # Form 540 stores this component to cents; rebuilding must ask the
        # same election question as the rounded return and rollover.
        if not isinstance(forward, bool) or forward != (round(amount, 2) > 0):
            raise ValueError("answer ca_applies_overpayment_forward and reconcile it with the explicit line98 election")
        built = compute_ca_540(tax_year=_tax_year(result, profile), filing_status=status,
            state_law=state, federal_agi=_num((result.get("form_1040") or {}).get("line_11_agi"), "federal AGI"),
            schedule_ca_additions=_num(adjustments.get("total_additions"), "Schedule CA additions"),
            schedule_ca_subtractions=_num(adjustments.get("total_subtractions"), "Schedule CA subtractions"),
            deduction=_num(ca.get("ca_deduction"), "CA deduction"), deduction_method=method,
            **{f"{name}_count": count for name, count in counts.items()},
            ca_preference_adjustments=_num(ca.get("ca_preference_adjustments"), "CA Schedule P adjustments"),
            lump_sum_tax=_num(ca.get("ca_lump_sum_tax"), "CA Schedule G-1 tax in line 34"),
            iso_bargain_element=_ca_iso_spread(result, sums, final),
            components=components, credits=credit_inputs)
        built["ca_lump_sum_tax"] = ca.get("ca_lump_sum_tax")
        paper, penalty_note = derive_ca_5805(built, profile, state, _tax_year(result, profile), fs)
        from agents.lib.tax_computations.state.ca import settle_ca_5805
        built.update(settle_ca_5805(built, paper), ftb_5805=paper, line_113_note=penalty_note)
        p = {**(ca.get("schedule_p") or {}), **built["schedule_p"]}
        generated = p["schedule_p_carryforward"]
        prior = round(_num((profile.get("prior_year") or {}).get("ca_amt_credit_carryforward", 0), "prior CA AMT credit"), 2)
        if prior < 0:
            raise ValueError("prior CA AMT credit cannot be negative")
        # These aliases replace the old entered worksheet fields. A stale
        # result never supplies the opening or allowable amount to the math.
        available = prior
        allowable = built["schedule_p"].get("ftb3510_credit_allowable", 0)
        p.update(iso_credit_generated=generated,
                 ftb3510_credit_available=available, ftb3510_credit_allowable=allowable,
                 ftb3510_worksheet_confirmed=True,
                 carryforward_to_next_year=round(available - allowable + generated, 2))
        credit_note = None
        if credit_inputs is not None or generated > 0:
            credit_note = ("CA owner credits: FTB3510 PartII uses the reconciled qualified opening balance; "
                "prior-return exclusion refigures and non-ISO deferrals require reviewed worksheets. "
                "Current deferral-credit attribution is ISO-only. FTB3804-CR covers reviewed reported "
                "credits of direct individual owners; disregarded SMLLC tax-difference limits need separate support.")
            ptet = built.get("ftb_3804_cr") or {}
            if ptet.get("expired_before_this_year") or any(r["expires_after_this_year"] and r["unused"]
                                                          for r in ptet.get("vintages", [])):
                credit_note += " PTET vintages expire before or after this return year; review the explicit expiry workpaper."
        built.update(schedule_p=p, schedule_ca_adjustments=adjustments,
            ca_credit_note=credit_note,
            ca_withholding_box17=sums.get("state_withholding_ca", 0),
            ca_payment_summary=payments, ca_payment_note=payment_note,
            ca_withholding_1099=sums.get("ca_1099_withholding", 0),
            ca_withholding_592b_593=sums.get("ca_592b_593_withholding", 0))
        return built
    except (ValueError, TypeError, KeyError, AttributeError, ReturnBuilderError) as e:
        raise Blocked(f"Form 540: {redact(e)}") from None


def california_summary(result: dict, derived: dict) -> dict:
    """Keep the existing signed summary consistent with checked settlement."""
    if not derived or "balance_due_summary" not in result:
        return {}
    if not isinstance(result["balance_due_summary"], dict):
        raise Blocked("balance_due_summary must be an object")
    f = result.get("form_1040") or {}
    federal = round(_num(f.get("line_35a_refund"), "federal refund")
                    - _num(f.get("line_37_amount_owed"), "federal amount owed"), 2)
    california = round(derived["ca_refund"] - derived["ca_amount_owed"], 2)
    return {"federal_refund": federal, "california_refund": california,
            "net_refund": round(federal + california, 2)}


# Each allocated line of Form IT-203 is rounded to whole dollars by itself, so the sum can stand some dollars from the federal one.
_IT203_ROUNDING = 10.0
# The arithmetic that each form prints: a line, what adds to it, what comes off it, and if it stops at 0. An agent puts these
# sections together part by part, and a part from before a change looks as finished as the rest.
_NY_BACK = "refundable_credits_and_payments."
_STATE_ARITHMETIC: dict[str, tuple[tuple[str, tuple[str, ...], tuple[str, ...], bool], ...]] = {
    "IT201": (
        ("additions.line_24_total_additions", ("line_19_federal_agi", "additions.line_20_state_local_bond_interest", "additions.line_21_public_employee_414h",
                                               "additions.line_22_college_savings_withdrawals", "additions.line_23_other_additions"), (), False),
        ("subtractions.line_32_total_subtractions", tuple(f"subtractions.line_{name}" for name in (
            "25_taxable_refunds", "26_government_pensions", "27_taxable_social_security", "28_us_government_bond_interest", "29_pension_annuity_exclusion",
            "30_college_savings", "31_other_subtractions")), (), False),
        ("line_33_nyagi", ("additions.line_24_total_additions",), ("subtractions.line_32_total_subtractions",), False),
        ("line_37_taxable_income", ("line_33_nyagi",), ("line_34_deduction", "line_36_dependent_exemptions"), True),
        ("line_38_taxable_income", ("line_37_taxable_income",), (), False),
        ("line_60_total_taxes", ("line_46_total_state_tax", "line_58_total_city_and_yonkers", "line_59_sales_or_use_tax"), (), False),
        ("line_76_total_payments", tuple(_NY_BACK + name for name in (
            "line_63_empire_state_child", "line_64_child_and_dependent_care", "line_65_earned_income", "line_66_noncustodial_parent_eic", "line_67_real_property_tax",
            "line_68_college_tuition", "line_69_nyc_school_tax_fixed", "line_69a_nyc_school_tax_rate_reduction", "line_70_nyc_earned_income",
            "line_70a_nyc_income_tax_elimination", "line_71_other_refundable", "line_72_state_withholding", "line_73_city_withholding", "line_74_yonkers_withholding",
            "line_75_estimated_payments")), (), False),
        ("line_80_amount_owed", ("line_60_total_taxes", "line_81_estimated_tax_penalty", "line_82_other_penalties"), ("line_76_total_payments",), True),
    ),
    "IT203": (
        ("line_32_nyagi", tuple(f"federal_amount.line_{n}" for n in (19, 20, 21, 22)), tuple(f"federal_amount.line_{n}" for n in range(24, 30)), False),
        ("line_37_taxable_income", ("line_32_nyagi",), ("line_33_deduction", "line_35_dependent_exemptions"), True),
        ("line_40_after_household", ("line_38_tax",), ("line_39_household_credit",), True),
        ("line_44_base_tax", ("line_40_after_household",), ("line_41_child_care", "line_43_earned_income"), True),
        ("line_48_after_nonrefundable", ("line_46_allocated_tax",), ("line_47_nonrefundable",), True),
        ("line_50_state_tax", ("line_48_after_nonrefundable", "line_49_other_ny_taxes"), (), False),
        ("line_59_total_taxes", ("line_50_state_tax", "line_55_city_and_mctmt", "line_56_use_tax", "line_57_voluntary"), (), False),
        ("line_66_payments", ("line_60_nyc_school_fixed", "line_60a_nyc_school_rate", "line_60b_nyc_elimination", "line_61_other_refundable", "line_62_state_withholding",
                              "line_63_city_withholding", "line_64_yonkers_withholding", "line_65_estimates_and_extension"), (), False),
        ("line_67_overpayment", ("line_66_payments",), ("line_59_total_taxes", "line_71_penalty"), True),
        ("line_68_refund", ("line_67_overpayment",), ("line_69_next_year",), False),
        ("line_70_amount_owed", ("line_59_total_taxes", "line_71_penalty"), ("line_66_payments",), True),
    ),
    "NC": (
        ("line_8", ("line_6_federal_agi", "line_7_additions"), (), False),
        ("line_14_nc_taxable_income", ("line_8",), ("line_9_deductions", "line_10b_child_deduction", "line_11_deduction"), False),
        ("line_17", ("line_15_nc_tax",), ("line_16_credits",), False),
        ("line_19", ("line_17", "line_18_use_tax"), (), False),
        ("line_23", ("line_20a_withholding", "line_20b_spouse_withholding", "line_21a_estimated", "line_21b_extension_paid"), (), False),
        ("line_25", ("line_23",), (), False),
        ("line_26a_tax_due", ("line_19",), ("line_25",), True),
        ("line_28_overpayment", ("line_25",), ("line_19", "line_26e"), True),
        ("line_33", ("line_29", "line_30", "line_31", "line_32"), (), False),
        ("line_34_refund", ("line_28_overpayment",), ("line_33",), False),
    ),
}
_STATE_STEP_AGAIN = "Work the whole state part of /tax-compute (Step 10) again: other lines can be from before the same change."


def _same_line(section: dict, name: str, dotted: str, right: float, how: str, allowed: float) -> None:
    recorded = _path_num(section, dotted, f"{name}.{dotted}")
    if abs(recorded - right) > allowed:
        raise Blocked(f"{name}.{dotted} holds {recorded:,.2f}, and {how} {right:,.2f}. {_STATE_STEP_AGAIN}")


def _check_state_arithmetic(section: dict, name: str, form: str) -> None:
    for dotted, plus, minus, floored in _STATE_ARITHMETIC[form]:
        right = sum(_path_num(section, part, f"{name}.{part}") for part in plus) - sum(_path_num(section, part, f"{name}.{part}") for part in minus)
        # An interest charge of Form IT-203 stands on no line above, and it only adds to what is owed.
        if form == "IT203" and dotted == "line_70_amount_owed":
            right = max(0.0, right) + _path_num(section, "line_72_interest", f"{name}.line_72_interest")
        parts = ", ".join(part.rsplit(".", 1)[-1] for part in plus + minus)
        _same_line(section, name, dotted, max(0.0, right) if floored else right, f"its parts ({parts}) give", max(2.0, .5 * (1 + len(plus) + len(minus))))


def _check_new_york_deduction(section: dict, name: str, line: str, profile: dict, state: dict, status: str) -> None:
    """The standard deduction of another status agrees with every sum below it."""
    figures, key = state.get("standard_deduction") or {}, _full_status_key(status)
    claimed = (profile.get("ca_exemptions") or {}).get("primary_can_be_claimed") if key == "single" else False  # setup asks it in every state
    right = [figures.get(name) for name, is_it in ((key, claimed is not True), ("single_dependent", claimed is not False)) if is_it]
    recorded = _path_num(section, line, f"{name}.{line}")
    if section.get("deduction_regime") != "itemized" and recorded not in right:
        raise Blocked(f"{name}.{line} holds {recorded:,.2f}, and that is not the New York standard deduction of this filing status. For an itemized one, "
                      f"`deduction_regime` says so. {_STATE_STEP_AGAIN}")


def _check_new_york(section: dict, profile: dict, state: dict, status: str, agi: float) -> None:
    """What the sums of Form IT-201 do not show: the deduction and the State and City tax of the year."""
    from agents.lib.tax_computations import _ROUNDING, compute_ny_household_credit, compute_ny_tax, compute_nyc_resident_tax

    def line(dotted: str) -> float:
        return _path_num(section, dotted, f"new_york_it201.{dotted}")

    def same(dotted: str, right: float, how: str) -> None:
        _same_line(section, "new_york_it201", dotted, right, how, _ROUNDING)
    flags, key = profile.get("flags") or {}, _full_status_key(status)
    _check_new_york_deduction(section, "new_york_it201", "line_34_deduction", profile, state, status)
    by_status = state.get("bracket_schedule_by_status") or {}
    same("line_39_ny_tax", compute_ny_tax(line("line_38_taxable_income"), line("line_33_nyagi"), status, state.get("brackets") or {}, by_status,
                                          state.get("tax_table_benefit_recapture") or {}, state.get("tax_table"))["tax"], "the rates of the year give")
    credits = sum(line(name) for name in ("line_40_household_credit", "line_41_resident_credit", "line_42_other_nonrefundable_credits"))
    same("line_46_total_state_tax", max(0.0, line("line_39_ny_tax") - credits) + line("line_45_net_other_taxes"), "lines 39 to 45 give")
    city, yonkers = _section(section, "nyc"), _section(section, "yonkers")
    resident, recorded = flags.get("nyc_resident") is True, city.get("line_47a_nyc_resident_tax")
    if recorded and not resident:
        raise Blocked(f"new_york_it201.nyc holds a New York City tax, and the profile says that nobody lived in the City (`nyc_resident`). {_STATE_STEP_AGAIN}")
    if resident and recorded is not None:  # the tie-out asks for the figure, and cannot see that it is from before a change
        figures = state.get("nyc_tax") or {}
        same("nyc.nyc_taxable_income", line("line_38_taxable_income") + line("nyc.charitable_gifts_trust_addback"), "line 38 with the gifts trust gives")
        right = compute_nyc_resident_tax(line("nyc.nyc_taxable_income"), status, figures.get("brackets"), by_status, figures.get("tax_table"))["tax"]
        same("nyc.line_47a_nyc_resident_tax", right, "the City rates of the year give")
        after, before_credits = line("nyc.line_49_after_household_credit"), line("nyc.line_52_city_tax_before_credits")
        credit = right - after
        if credit > _ROUNDING:
            table = (figures.get("household_credit") or {}).get("table") or {}
            if not any(table.values()):
                raise Blocked("new_york_it201.nyc takes a City household credit, and state.nyc_tax.household_credit.table is not in the tax law file. Run /tax-setup for it.")
            people = 1 + (key == "mfj") + len(profile.get("dependents") or [])
            credit -= compute_ny_household_credit(agi, status, people, table)["credit"]
        if credit > _ROUNDING or credit < -_ROUNDING and after > right or before_credits < after - _ROUNDING or line("nyc.line_54_after_city_credits") > before_credits + _ROUNDING:
            raise Blocked(f"new_york_it201.nyc: lines 49, 52 and 54 do not follow from the New York City tax of {right:,.2f} on line 47a. Run compute_city_and_yonkers_total "
                          f"again and copy its lines. {_STATE_STEP_AGAIN}")
        if before_credits > after + _ROUNDING:
            print(f"NOTE: new_york_it201 has other New York City taxes of {before_credits - after:,.2f} (Form IT-201 line 51). Check that a form supports them: "
                  "after a change, line 52 can be an old one.", file=sys.stderr)
        if (taken := before_credits - line("nyc.line_54_after_city_credits")) > _ROUNDING:
            print(f"NOTE: New York City credits (Form IT-201 line 53) take {taken:,.2f} off the City tax. Check that a form supports them.", file=sys.stderr)
    by_hand = (resident and recorded is None or any(flags.get(flag) is True and yonkers.get(name) is None for flag, name in (
        ("yonkers_resident", "line_55_yonkers_resident_surcharge"), ("yonkers_nonresident_earnings", "line_56_yonkers_nonresident_earnings_tax"))))
    if not by_hand:
        same("line_58_total_city_and_yonkers", line("nyc.line_54_after_city_credits") + max(line("nyc.line_54e_total_mctmt"), line("mctmt.line_54e_total_mctmt"))
             + line("yonkers.line_55_yonkers_resident_surcharge") + line("yonkers.line_56_yonkers_nonresident_earnings_tax"), "lines 54 to 56 give")
    left = line("line_76_total_payments") - line("line_60_total_taxes") - line("line_81_estimated_tax_penalty") - line("line_82_other_penalties")
    same("line_78_refund", max(0.0, left) - line("line_79_applied_forward"), "lines 60, 76, 79, 81 and 82 give")


def _check_washington(section: dict, profile: dict, state: dict, year: int, gain: float, carried: float) -> None:
    """Washington taxes long-term gains alone, above a deduction that is far over most households. No form is due below it."""
    answers = _section(profile, "washington_inputs")
    if not section.get("computed_tax_year"):
        deduction = _maybe_num((state.get("wa_capital_gains") or {}).get("standard_deduction"))
        # Losses from before 2022 that the federal return took off do not count in Washington.
        if max(0.0, gain + carried) > (deduction or 0) or answers.get("extension_requested") is True or answers.get("payment_made") is True:
            raise Blocked("Washington taxes long-term capital gains, and this return needs its computation: the gain is over the deduction of the year (or that "
                          "deduction is not in `tax_law_<year>.json`), or an extension or a payment was made. Work the Washington step (Step 10 of /tax-compute).")
        return
    if section["computed_tax_year"] != year:
        raise Blocked(f"washington_ltcg_excise is computed for {section['computed_tax_year']}, and this return is for {year}. Work Step 10 of /tax-compute again.")
    recorded = _num(section.get("federal_net_long_term"), "washington_ltcg_excise.federal_net_long_term")
    if abs(recorded - gain) > 1:
        raise Blocked(f"washington_ltcg_excise starts from a long-term gain of {recorded:,.2f}, and Schedule D line 15 is {gain:,.2f}. Work Step 10 of /tax-compute again.")


def check_other_state(result: dict, profile: dict, tax_law: dict) -> None:
    """A New York, North Carolina or Washington household whose state return is missing, or from before the federal return changed.

    Both PDFs came out without a word about the state. California has its own builder (`build_california`), and a state
    without an income tax, such as Florida, has nothing to hold."""
    from agents.lib.capabilities import _filing_state
    from agents.lib.projection import _section_computed
    from agents.lib.tax_computations import _ROUNDING, compute_nc_tax, compute_ny_tax, ny_it203_plan
    from agents.lib.tax_computations.state.registry import BY_CODE, BY_SECTION, selected_ny_return
    try:
        code, year, status = _filing_state(profile), _tax_year(result, profile), _filing_status(profile, result)
        if code not in ("NY", "NC", "WA"):
            return
        row = BY_SECTION["new_york_it203"] if code == "NY" and ny_it203_plan(profile) else BY_CODE[code]
        section, state = _section(result, row.section), tax_law.get("state") or {}
        if state.get("code") != code:
            raise Blocked(f"tax_law_{year}.json has no figures for {code}, the state of this return. Run /tax-setup for that state.")
        if code == "WA":
            _, gain = _schedule_d_nets(result)
            carried = abs(_path_num(result, "schedule_d.part_ii_long_term.line_14_prior_year_carryover", "schedule_d line 14"))
            return _check_washington(section, profile, state, year, gain, carried)
        form = row.package_forms[0][1]
        if code == "NY" and (chosen := selected_ny_return(result)) not in (None, row.variant or "IT201"):
            raise Blocked(f"the profile asks for {form}, and the return holds Form {chosen}")
        # Somebody who moved in the year makes the state return outside the toolkit, once the gate has their word for it.
        flags, acknowledged = profile.get("flags") or {}, profile.get("acknowledged_limitations") or []
        computed = _section_computed(result, row.section, row.evidence_fields)
        if not row.variant and any(flags.get(flag) is True and rule in acknowledged for flag, rule in (
                ("moved_states_this_year", "part_year_residency"), ("moved_abroad_this_year", "move_abroad"))):
            if computed:
                raise Blocked(f"the profile says that somebody moved in the year, and {row.section} holds {form} for a full year, which taxes all of it. "
                              "Take that section out of result.json: the part-year return is made outside the toolkit.")
            print(f"NOTE: nobody checked the part-year return of {code}: it is made outside the toolkit.", file=sys.stderr)
            return
        if not computed:
            known = year in (row.reviewed_years or ())
            raise Blocked(f"the {form} of this household is not computed, so the package would leave the state out. " + (
                "Work Step 10 of /tax-compute. Where that step refuses this household, make the return in tax software and check it with /tax-verify." if known else
                f"The toolkit does not compute that form for {year} yet: make the return in tax software and check it with /tax-verify."))
        agi = _num(_section(result, "form_1040").get("line_11_agi"), "form_1040.line_11_agi")
        kind = "NC" if code == "NC" else row.variant or "IT201"
        dotted, allowed = {"IT201": ("line_19_federal_agi", _ROUNDING), "IT203": ("federal_amount.line_19", _IT203_ROUNDING),
                           "NC": ("line_6_federal_agi", _ROUNDING)}[kind]
        recorded = _path_num(section, dotted, f"{row.section}.{dotted}")
        if abs(recorded - agi) > allowed:
            raise Blocked(f"{row.section}.{dotted} holds {recorded:,.2f}, and the federal adjusted gross income (Form 1040 line 11) is {agi:,.2f}. "
                          "The state return is from before a change. " + _STATE_STEP_AGAIN)
        if "computed_tax_year" in section and section["computed_tax_year"] != year:
            raise Blocked(f"{form} is computed for {section['computed_tax_year']}, and this return is for {year}. Work Step 10 of /tax-compute again.")
        _check_state_arithmetic(section, row.section, kind)
        if kind == "IT201":
            if section.get("ny_filing_status") and _full_status_key(section["ny_filing_status"]) != _full_status_key(status):
                raise Blocked("a New York return with another filing status than the federal one needs federal amounts of its own, which this toolkit does not work out")
            _check_new_york(section, profile, state, status, agi)
        elif kind == "IT203":
            _check_new_york_deduction(section, row.section, "line_33_deduction", profile, state, status)
            income, taxable = (_path_num(section, name, f"{row.section}.{name}") for name in ("line_32_nyagi", "line_37_taxable_income"))
            tax = 0.0 if min(income, _path_num(section, "line_31_ny_source_agi", "line_31_ny_source_agi")) <= 0 else compute_ny_tax(taxable, income, status, state.get("brackets") or {}, state.get("bracket_schedule_by_status") or {},
                                                         state.get("tax_table_benefit_recapture") or {}, state.get("tax_table"))["tax"]
            _same_line(section, row.section, "line_38_tax", tax, "the rates of the year give", _ROUNDING)
            share = _path_num(section, "line_44_base_tax", "line_44_base_tax") * _path_num(section, "line_45_income_percentage", "line_45_income_percentage")
            _same_line(section, row.section, "line_46_allocated_tax", share, "lines 44 and 45 give", _ROUNDING)
        elif kind == "NC":
            owed = max(0.0, sum(_path_num(section, name, name) for name in ("line_19", "line_26e")) - _path_num(section, "line_25", "line_25"))
            _same_line(section, row.section, "line_27_amount_due", owed + _path_num(section, "line_26d", "line_26d"), "lines 19, 25, 26d and 26e give", _ROUNDING)
            # 0 is right for somebody who cannot take the federal one, and for a spouse whose husband or wife itemizes.
            standard = (state.get("standard_deduction") or {}).get(_full_status_key(status))
            if section.get("line_11_method") == "standard" and section.get("line_11_deduction") not in (0, standard):
                raise Blocked(f"north_carolina_d400.line_11_deduction holds {section.get('line_11_deduction'):,.2f}, and that is not the standard deduction of this "
                              f"filing status. {_STATE_STEP_AGAIN}")
            tax = compute_nc_tax(_num(section.get("line_14_nc_taxable_income"), "line_14_nc_taxable_income"), year, state)["line_15_nc_tax"]
            if abs(tax - _num(section.get("line_15_nc_tax"), "line_15_nc_tax")) > _ROUNDING:
                raise Blocked(f"north_carolina_d400.line_15_nc_tax holds {section.get('line_15_nc_tax'):,.2f}, and the rate of {year} gives {tax:,.2f}. "
                              "Work Step 10 of /tax-compute again.")
    except Blocked:
        raise
    except (ValueError, TypeError, KeyError, AttributeError, ReturnBuilderError) as exc:
        raise Blocked(f"the state return: {redact(exc)}") from None


def california_differences(result: dict, derived: dict) -> list[str]:
    if not derived:
        return []
    from agents.lib.tax_computations.state.registry import ca_section_key
    form = derived.get("return_form", "540")
    ca = result.get(ca_section_key(form)) or {}
    # Nested workpapers and the screened note are load-bearing too.
    agrees = (lambda was, value: ca_values_agree(was, value, exact=True)) if form == "540NR" else ca_values_agree
    fields = [field for field, value in derived.items() if field not in ca or not agrees(ca.get(field), value)]
    if derived and type(ca.get("computed_tax_year")) is not int and "computed_tax_year" not in fields:
        fields.append("computed_tax_year")
    notes = (result.get("meta") or {}).get("limitations", [])
    if derived and (not isinstance(notes, list) or any(not isinstance(n, str) for n in notes)):
        raise Blocked("Form 540 requires meta.limitations to be a list of disclosure strings")
    penalty_line = 123 if form == "540NR" else 113
    if derived[f"line_{penalty_line}_note"] not in notes:
        fields.append(f"meta.limitations (Form {form} line {penalty_line})")
    if form == "540NR":
        if (result.get("meta") or {}).get("ca_return_type") != form:
            fields.append("meta.ca_return_type")
        if derived.get("allocation_review_current") is not True:
            fields.append("state_filings.CA.worksheet_review (refresh input-bound NR worksheets)")
        if derived.get("source_note") not in notes:
            fields.append("meta.limitations (Form540NR scope)")
        if any(n.startswith("Form540NR:") and n != derived.get("source_note") for n in notes):
            fields.append("meta.limitations (stale Form540NR scope)")
    # The writer strips both spellings of the 540NR prefix; match them here too.
    prefixes = (("Form 540NR line 123:", "Form540NR line123:") if form == "540NR"
                else ("Form 540 line 113:",))
    if any(n.startswith(prefixes) and n != derived[f"line_{penalty_line}_note"] for n in notes):
        fields.append(f"meta.limitations (stale Form {form} line {penalty_line} disclosure)")
    if derived.get("ca_payment_note") and derived["ca_payment_note"] not in notes:
        fields.append("meta.limitations (CA payments)")
    if derived.get("ca_credit_note") and derived["ca_credit_note"] not in notes:
        fields.append("meta.limitations (CA owner credits)")
    if derived and any(n.startswith("CA owner credits:") and n != derived.get("ca_credit_note") for n in notes):
        fields.append("meta.limitations (stale CA credit disclosure)")
    if derived and any(n.startswith("CA payments:") and n != derived.get("ca_payment_note") for n in notes):
        fields.append("meta.limitations (stale CA payment disclosure)")
    source_note = (derived.get("schedule_ca_adjustments") or {}).get("source_note")
    if source_note and source_note not in notes:
        fields.append("meta.limitations (CA investment worksheets)")
    if derived and any(n.startswith("CA investment worksheets:") and n != source_note for n in notes):
        fields.append("meta.limitations (stale CA investment disclosure)")
    summary = california_summary(result, derived)
    for key, value in summary.items():
        if not agrees(result["balance_due_summary"].get(key), value):
            fields.append(f"balance_due_summary.{key}")
    return fields


def write(workspace: Path, result: dict, derived: "dict[str, float]", *, california=None,
          government=None, other_income=None, other_withholding=None, rental=None, federal_2210=None,
          business_tax=None, medicare=None, schedule_d_lines=None, qbi=None, trades=None, people=None) -> bool:
    """Publish the derived lines. Returns whether anything was written.

    NOT WRITING AN UNCHANGED FILE IS THE CONTRACT, not an optimization: V8's
    validation receipt binds each gate's verdict to the digest of the files it
    read, so republishing an identical `result.json` moves that digest and
    invalidates a pass that is still true. `/tax-generate --filing-package`
    then refuses a package whose gates did run.
    """
    existing_rental = result.get("schedule_e_rentals")
    if rental is None and isinstance(existing_rental, dict) and existing_rental.get("computed_tax_year") is not None:
        raise Blocked("publish the active residential-rental workpaper with its derived line8")
    rental_changes = rental_workpaper_differences(result, rental, require_review=False)
    existing = result.get("schedule_1_government_benefits")
    if government is None and isinstance(existing, dict) and not government_workpaper_is_scaffold(existing):
        raise Blocked("publish the active government-benefits workpaper with its checked line8")
    gov_changes = government_differences(result, government)
    existing_other = result.get("schedule_1_other_income")
    if other_income is None and isinstance(existing_other, dict) and (any(
            existing_other.get(k) is not None for k in ("remaining_income", "computed_tax_year"))
            or any(existing_other.get(k) for k in ("miscellaneous_other_income", "gambling_winnings", "gambling_income", "gambling_business_gross", "total"))):
        raise Blocked("publish the Schedule1 other-income workpaper with its checked line8")
    other_changes = schedule1_other_changes(result, other_income, government)
    existing_withholding = result.get("other_forms_withholding")
    if other_withholding is None and isinstance(existing_withholding, dict) and (any(
            existing_withholding.get(k) is not None for k in ("remaining_withholding", "computed_tax_year"))
            or any(existing_withholding.get(k) for k in ("w2g_withholding", "total"))):
        raise Blocked("publish the other-form withholding workpaper with its checked line25c")
    withholding_changes = other_forms_changes(result, other_withholding)
    payment_changes = federal_2210 is not None and federal_2210 != result.get("form_2210")
    business_changes = business_tax is not None and (business_tax != result.get("schedule_se") or
        business_tax["schedule_2_line_4_se_tax"] != (result.get("schedule_c") or {}).get("se_tax"))
    medicare_changes = schedule_c.medicare_differences(result, medicare)
    loss_update = _loss_update(result, derived)
    rate_changes = schedule_d_differences(result, schedule_d_lines)
    qbi_changed = qbi is not None and (result.get("form_8995_qbi") or {}) != qbi
    if ((trades is None or trades == result.get("schedule_c")) and not qbi_changed and people is None
            and not differences(result, derived) and not california_differences(result, california or {})
            and not gov_changes and not other_changes and not withholding_changes
            and not rental_changes and not payment_changes and not business_changes
            and not medicare_changes and not rate_changes and not loss_update):
        return False
    updated = {**result, "form_1040": {**result["form_1040"], **derived}}
    if people is not None:
        updated["taxpayers"] = people
    if qbi_changed:
        updated["form_8995_qbi"] = qbi
    if rate_changes:
        updated["schedule_d"] = {**(result.get("schedule_d") or {}),
                                 **(schedule_d_lines or dict.fromkeys(SCHEDULE_D_LINES))}
    if loss_update:
        updated["schedule_d"] = {**updated["schedule_d"], **loss_update}
    if federal_2210 is not None:
        updated["form_2210"] = federal_2210
    if business_tax is not None:
        updated["schedule_se"] = business_tax
        updated["schedule_c"] = {**(trades or result["schedule_c"]), "se_tax": business_tax["schedule_2_line_4_se_tax"]}
    if medicare is not None:
        updated[schedule_c.FORM_8959] = medicare
    if rental is not None:
        updated["schedule_e_rentals"] = rental
        updated["form_1040"]["line_8_schedule1_other"] = rental["total_schedule1"]
    if other_withholding is not None:
        updated["other_forms_withholding"] = other_withholding
        updated["form_1040"]["line_25c_other_withholding"] = other_withholding["total"]
    if other_income is not None:
        updated["schedule_1_other_income"] = other_income
        updated["form_1040"]["line_8_schedule1_other"] = other_income["total"]
    if government is not None:
        updated["schedule_1_government_benefits"] = government
        updated["form_1040"]["line_8_schedule1_other"] = government["total"]
    if california:
        from agents.lib.tax_computations.state.registry import ca_section_key, selected_ca_return
        form = california.get("return_form", "540")
        try:
            selected = selected_ca_return(result)
            if selected is not None and selected != form:
                raise ValueError("do not publish competing California return variants")
            section = ca_section_key(form)
        except ValueError as exc:
            raise Blocked(str(exc)) from None
        updated[section] = {**(result.get(section) or {}), **california}
        summary = california_summary(updated, california)
        if summary:
            updated["balance_due_summary"] = {**result["balance_due_summary"], **summary}
        meta = dict(result.get("meta") or {})
        notes = [n for n in meta.get("limitations", []) if not n.startswith(("Form 540 line 113:", "Form 540NR line 123:", "Form540NR line123:", "Form540NR:", "CA payments:", "CA investment worksheets:", "CA owner credits:"))]
        penalty_line = 123 if form == "540NR" else 113
        notes.append(california[f"line_{penalty_line}_note"])
        if form == "540NR":
            meta["ca_return_type"] = form
            notes.append(california["source_note"])
        if california.get("ca_payment_note"):
            notes.append(california["ca_payment_note"])
        if california.get("ca_credit_note"):
            notes.append(california["ca_credit_note"])
        if california["schedule_ca_adjustments"].get("source_note"):
            notes.append(california["schedule_ca_adjustments"]["source_note"])
        updated["meta"] = {**meta, "limitations": notes}
    meta = dict(updated.get("meta") or {})
    notes = meta.get("limitations", [])
    if rental is not None:
        notes = [n for n in notes if not (isinstance(n, str) and n.startswith("Residential rentals:"))]
        notes.append(rental["source_note"])
        updated["meta"] = {**meta, "limitations": notes}
    if other_income is not None or (isinstance(notes, list) and any(
            isinstance(n, str) and n.startswith("W-2G income:") for n in notes)):
        notes = [n for n in notes if not (isinstance(n, str) and n.startswith("W-2G income:"))]
        if other_income is not None and other_income.get("source_note"):
            notes.append(other_income["source_note"])
        updated["meta"] = {**meta, "limitations": notes}
    if government is not None or (isinstance(notes, list) and any(
            isinstance(n, str) and n.startswith("Government benefits:") for n in notes)):
        notes = [n for n in notes if not n.startswith("Government benefits:")]
        if government is not None and government.get("source_note"):
            notes.append(government["source_note"])
        updated["meta"] = {**meta, "limitations": notes}
    # `write_secure` is temp-then-replace with the descriptor secured before
    # the first byte, so there is nothing to chmod afterwards; the trailing
    # `secure_path` this used to carry was a no-op that would have run AFTER
    # `os.replace` and reported exit 1 over a write that had already landed.
    #
    # No trailing newline, matching `rollover.apply_changes` — the other writer
    # of this file. Two writers with two byte-formats churn the digest V8's
    # receipt binds each gate's verdict to, which is the thing this function
    # goes out of its way not to do.
    write_secure(Path(workspace) / RESULT_NAME, json.dumps(updated, indent=2))
    return True


def _report(changes: "list[Change]") -> str:
    """One row per line, and the RULE beside it.

    The agent is told to fix the component rather than the line, so the message
    has to say which components the line was built from — a bare
    `line 24: 99.00 -> 4,000.00` leaves it guessing at what to look at.
    """
    rows = []
    for c in changes:
        was = "absent" if c.was is None else f"{c.was:,.2f}"
        rows.append(f"  line {form_line(c.field):<3} {was:>14} -> {c.now:>14,.2f}"
                    f"   {c.field}  ({RULES[c.field]})")
    return "\n".join(rows)


def _record_the_check(workspace: Path, inputs: "dict | None", outcome: str,
                      exit_code: int) -> int:
    """Record Step 12.6's verdict — AFTER it is printed and its code decided.

    The order, and the rule that a receipt which cannot be written never lowers
    a verdict, live once in `receipt.record_after_verdict`; all three gates end
    through it. What is THIS gate's own is the mode test below. A verdict that
    is not a PASS is still RECORDED, because `/tax-generate --filing-package`
    has to tell "this gate disagreed" from "this gate never ran" — both refuse a
    package, and only one of them is answered by running the gate.

    `inputs is None` is the WRITE mode, which asserts nothing and so certifies
    nothing: it rewrites the very file the receipt would be bound to.
    """
    if inputs is None:
        return exit_code
    return receipt.record_after_verdict(workspace, GATE, outcome, exit_code,
                                        inputs=inputs)


BLANK_TEMPLATE = Path(__file__).resolve().parents[1] / "templates" / "result_template.json"


def _state_sections(code: str | None = None) -> list[str]:
    from agents.lib.tax_computations.state.registry import STATE_SECTIONS

    return [row.section for row in STATE_SECTIONS if code in (None, row.code)]


def _california_sections() -> set[str]:
    return set(_state_sections("CA"))


def _other_state_sections(profile: dict) -> tuple[set[str], str | None]:
    """The state sections that are not this person's, and the variant of the form that a declared filing plan names."""
    from agents.lib import capabilities
    from agents.lib.tax_computations.state.registry import STATE_SECTIONS

    plans = profile.get("state_filings") or {}
    state = next((code for code in ("CA", "NY") if plans.get(code) is not None), None)
    planned = state is not None
    state = state or capabilities._profile_state(profile)
    if state is None:
        raise ReturnBuilderError("Set address.state in taxpayer_profile.json, a 2-letter code")
    kept = next((row for row in STATE_SECTIONS if row.code == state and (row.variant is not None) == planned), None)
    out = set(_state_sections()) - ({kept.section} if kept else set())
    return out | (set() if state == "CA" else {"schedule_ca_itemized"}), kept.variant if kept else None


def _blank_person(person: dict) -> dict:
    name = " ".join(part for part in (person.get("first_name"), person.get("middle_name"), person.get("last_name")) if part)
    return {"name": name or None} | {key: person.get(key) for key in ("ssn_last4", "dob", "occupation")}


def _people_of(profile: dict, status: str) -> dict:
    """The filers as the return prints them, from the profile."""
    couple = _canonical_status(status, "filing_status") in ("MFJ", "MFS")
    people = {who: profile[who] for who in (("primary", "spouse") if couple else ("primary",)) if (profile.get(who) or {}).get("first_name")}
    address = profile.get("address") or {}
    place = " ".join(part for part in (address.get("state"), address.get("zip")) if part)
    return {who: _blank_person(person) for who, person in people.items()} | {
        "address": ", ".join(part for part in (address.get("street"), address.get("city"), place) if part)}


def _old_people(result: dict, profile: dict) -> "tuple[dict | None, list[str]]":
    """The filers as the profile has them now, with the names of the fields that the return still has from before. Never a value of them."""
    printed = result.get("taxpayers")
    if not isinstance(printed, dict) or not (profile.get("primary") or {}).get("first_name"):
        return None, []
    try:
        now = _people_of(profile, _filing_status(profile, result))
    except (ReturnBuilderError, ProjectionError):
        return None, []  # the build itself says what is wrong with the status
    _check_four_digits(profile)
    old = [f"{who}.{key}" for who in ("primary", "spouse") for key in ("name", "ssn_last4", "dob", "occupation")
           if ((printed.get(who) or {}).get(key) or None) != ((now.get(who) or {}).get(key) or None)]
    old += ["address"] if (printed.get("address") or "") != now["address"] else []
    return ({**{key: value for key, value in printed.items() if key not in ("primary", "spouse")}, **now} if old else None), old


def _check_the_people(profile: dict) -> None:
    joint = _canonical_status(profile["filing_status"], "filing_status") == "MFJ"
    for who in ("primary", "spouse") if joint else ("primary",):
        if not (profile.get(who) or {}).get("first_name"):
            raise ReturnBuilderError(f"Set {who}.first_name in taxpayer_profile.json")
    _check_four_digits(profile)


def _check_four_digits(profile: dict) -> None:
    for person in (profile["primary"], profile.get("spouse") or {}, *(profile.get("dependents") or [])):
        if person.get("ssn_last4") is not None and not re.fullmatch(r"(XXX-XX-)?[0-9]{4}", str(person["ssn_last4"])):
            raise ReturnBuilderError("An ssn_last4 in taxpayer_profile.json holds more than the last four digits. Correct it there first")


def _entered(old: object, blank: object) -> bool:
    """Something in `old` is neither empty nor the template's own text."""
    if isinstance(old, dict):
        shape = blank if isinstance(blank, dict) else {}
        return any(_entered(value, shape.get(key)) for key, value in old.items() if not key.startswith("_"))
    return bool(old) and old != blank


def _entered_work(old: dict, template: dict) -> bool:
    """Work that a new blank form would lose. The header, the people and the California status come from the profile and the command."""
    shape = {**template, "income_summary_by_person": dict.fromkeys(
        old.get("income_summary_by_person") or {}, template["income_summary_by_person"]["primary"])}
    ours = {"tax_year", "filing_status", "ny_return_type", "ca_filing_status"}
    return any(_entered({key: value for key, value in section.items() if key not in ours} if isinstance(section, dict) else section, shape.get(name))
               for name, section in old.items() if name not in ("taxpayers", "dependents") and not name.startswith("_"))


def _refuse_to_replace(old: dict, template: dict, year: object, replace: bool) -> None:
    """A blank form of the year is written again as often as the interview changes. Entered work needs the person's yes."""
    if (old.get("meta") or {}).get("tax_year") != year:
        raise ReturnBuilderError("result.json belongs to another tax year: run /tax-archive for that year first")
    if _entered_work(old, template) and not replace:
        raise ReturnBuilderError("result.json already holds entered work. Ask the person, and only after a yes add --replace")


def blank_result(template: dict, profile: dict, ca_status: str | None = None) -> dict:
    """The template for this person: the header and the people from the profile, and only their own state's form.

    No tax figure is read or written. The blank federal sections stay: the checks and the PDF pass over them, and no answer of the
    interview can then remove a form by mistake. The text of a refusal never holds a value of the profile."""
    if type(profile.get("tax_year")) is not int:
        raise ReturnBuilderError("Set tax_year in taxpayer_profile.json, four digits")
    try:
        _canonical_status(profile.get("filing_status"), "filing_status")
    except (ValueError, ProjectionError):
        raise ReturnBuilderError("Set filing_status in taxpayer_profile.json: Single, MFJ, MFS, HoH or QSS") from None
    _check_the_people(profile)
    other_states, variant = _other_state_sections(profile)
    # A null `state_planning_inputs` would read as a finished worksheet, and the tie-out reads a blank Form 1116 as an unfinished one.
    gone = other_states | {"state_planning_inputs"}
    if (profile.get("flags") or {}).get("has_foreign_tax_paid") is not True and not (profile.get("prior_year") or {}).get("imported_ftc_baskets"):
        gone.add("form_1116_ftc")
    result = {key: value for key, value in copy.deepcopy(template).items() if key not in gone}
    result["meta"].update(tax_year=profile["tax_year"], filing_status=profile["filing_status"])
    if variant == "IT203":
        result["meta"]["ny_return_type"] = variant
    result["taxpayers"] = _people_of(profile, profile["filing_status"])
    people = {who: profile[who] for who in ("primary", "spouse") if who in result["taxpayers"]}
    result["dependents"] = _real_dependents(profile.get("dependents") or [])
    income = result["income_summary_by_person"]
    for who in ("primary", "spouse"):
        fields = income.pop(who, None)
        if who in people and fields is not None:
            name = people[who]["first_name"].lower()
            income[name if name not in income else f"{name} ({who})"] = fields
    if california := next((result[name] for name in _california_sections() if name in result), None):
        california["ca_filing_status"] = ca_status
    else:
        for name in ("california_refund", "ca_savings"):
            for section in (result["balance_due_summary"], result.get("ira_contribution", {})):
                section.pop(name, None)
                section.pop(f"_note_{name}", None)
    return result


def _write_blank(workspace: Path, *, replace: bool, ca_status: str | None) -> str:
    from agents.lib.capabilities import CapabilityError

    target = workspace / "result.json"
    if target.is_symlink():
        raise ReturnBuilderError("result.json is a link to another place")
    old = _read_json(target, "result.json") if target.exists() else None
    if old is not None and ca_status is None:
        ca_status = next((old[name].get("ca_filing_status") for name in _california_sections() if isinstance(old.get(name), dict)), None)
    try:
        template = json.loads(BLANK_TEMPLATE.read_text(encoding="utf-8"))
        result = blank_result(template, json.loads((workspace / PROFILE_NAME).read_text(encoding="utf-8")), ca_status)
        if old is not None:
            _refuse_to_replace(old, template, result["meta"]["tax_year"], replace)
    except (ValueError, TypeError, AttributeError, KeyError, OSError, CapabilityError):
        # Their words can hold a value of the profile.
        raise ReturnBuilderError("Could not make result.json. Check that taxpayer_profile.json is there, is valid JSON and has a "
                                 "2-letter address.state") from None
    write_secure(target, json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    states = [name for name in _state_sections() if name in result]
    said = f"Wrote result.json, a blank form with {', '.join(states) or 'no state form'}"
    if ca_status is None and _california_sections() & set(result):
        said += "\nCalifornia's own filing status is not recorded: confirm it with the person and run this again with --ca-status"
    return said


def _main(argv: list) -> int:
    import argparse
    parser = argparse.ArgumentParser(
        prog="agents.lib.return_builder",
        description="Derive Form 1040 lines 1-38 from the parsed records, the "
                    "profile and the tax-law cache.")
    add_workspace_argument(parser)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--review-ca-payments", action="store_true",
                      help="show the proposed CA payment count/total and matching-row "
                           "questions before ca_verified; read only the profile, write nothing")
    modes.add_argument("--blank", action="store_true",
                       help="write the blank result.json of a new return from the template and the profile; refuses when something was entered")
    modes.add_argument("--check", action="store_true",
                        help="report the lines that disagree and write nothing; "
                             "exit 2 if any do. This mode, and only this mode, "
                             "records Step 12.6's verdict in the validation "
                             "receipt")
    parser.add_argument("--replace", action="store_true", help="with --blank: write over entered work, after the person said yes")
    parser.add_argument("--ca-status", choices=("Single", "MFJ", "MFS", "HoH", "QSS"), help="with --blank: the confirmed California filing status")
    try:
        args = parser.parse_args(argv)
        if (args.replace or args.ca_status) and not args.blank:
            parser.error("--replace and --ca-status go with --blank")
    except SystemExit as exc:
        return 0 if not exc.code else 1

    try:
        # `resolve_workspace` owns the "is this a usable directory" refusal now,
        # and the local copy that stood here went with it — the message it
        # printed named neither $TAX_WORKSPACE nor where the path came from.
        workspace = resolve_workspace(args.workspace)
        hold_workspace(workspace, "return_builder")
    except WorkspaceError as e:
        print(f"Error: {redact(e)}", file=sys.stderr)
        return 1
    inputs = None
    try:
        if args.blank:
            print(_write_blank(workspace, replace=args.replace, ca_status=args.ca_status))
            return 0
        if args.review_ca_payments:
            profile = _read_json(workspace / PROFILE_NAME, PROFILE_NAME)
            try:
                review = ca_payment_review(profile)
            except (ValueError, TypeError) as e:
                raise ReturnBuilderError(redact(e)) from None
            print(json.dumps(review, indent=2))
            return 0
        result, profile, ledger, tax_law, contents = load(workspace)
        original_result = result
        people, old_people = _old_people(result, profile)
        if args.check:
            # The digests this verdict will be bound to, taken from THE BYTES
            # `load` parsed rather than from a second read of the same paths.
            # A `result.json` replaced between a hash and the parse produced a
            # PASS bound to bytes the builder never evaluated — a gate
            # certifying a return it never saw, which is what the receipt
            # exists to catch (V8).
            inputs = receipt.gate_inputs(workspace, GATE, contents=contents)
            if old_people:
                print(f"BLOCKED: taxpayer_profile.json changed after the return was built ({', '.join(old_people)}). Run the builder without "
                      "--check, so that the PDF prints the corrected person.", file=sys.stderr)
                return _record_the_check(workspace, inputs, "FAILED", 2)
            payment_changes = federal_payments.filing_differences(result, profile, tax_law)
            if payment_changes:
                print("BLOCKED: " + ", ".join(payment_changes), file=sys.stderr)
                return _record_the_check(workspace, inputs, "FAILED", 2)
        trades = None
        section = result.get("schedule_c")
        activities = section.get("activities") if isinstance(section, dict) else None
        has_costs = any(r.business_costs for r in ledger if r.skipped is None)
        if has_costs and not isinstance(activities, list):
            raise Blocked("Schedule C costs require reviewed activities")
        if has_costs or (isinstance(activities, list) and any(
                isinstance(row, dict) and "expense_review" in row for row in activities)):
            try:
                trades = schedule_c.activity_workpaper(section, ledger, _tax_year(result, profile))
            except (ValueError, TypeError, OverflowError) as exc:
                raise Blocked(redact(exc)) from None
            if args.check and trades != section:
                raise Blocked("Schedule C disagrees with reviewed activity workpapers")
            result = {**result, "schedule_c": trades}
        business_tax, medicare = _business_tax_workpaper(result, profile, ledger, tax_law, checking=args.check)
        business_changes = schedule_c.flow_differences(result, business_tax) if args.check else []
        if args.check:
            business_changes.extend(schedule_c.medicare_differences(result, medicare))
        if business_changes:
            print("BLOCKED: Schedule C, Schedule SE or Form 8959 disagree: " + ", ".join(business_changes), file=sys.stderr)
            return _record_the_check(workspace, inputs, "FAILED", 2)
        if business_tax is not None and not args.check:
            result = {**result, "form_1040": {**result["form_1040"], **_business_1040_lines(business_tax)}}
        rental = rental_workpaper(result, ledger, profile, tax_law)
        rental_changes = rental_workpaper_differences(result, rental, require_review=args.check)
        if args.check and rental_changes:
            print("BLOCKED: residential rentals disagree: " + ", ".join(rental_changes), file=sys.stderr)
            return _record_the_check(workspace, inputs, "FAILED", 2)
        if rental is not None:
            result = {**result, "schedule_e_rentals": rental}
        other_withholding = other_forms_workpaper(result, ledger, profile)
        withholding_changes = other_forms_changes(result, other_withholding)
        if args.check and withholding_changes:
            print("BLOCKED: other-form withholding disagrees: " + ", ".join(withholding_changes), file=sys.stderr)
            return _record_the_check(workspace, inputs, "FAILED", 2)
        other_income = schedule1_other_workpaper(result, ledger, profile)
        government = government_workpaper(result, ledger, profile)
        other_changes = schedule1_other_changes(result, other_income, government)
        if args.check and other_changes:
            print("BLOCKED: Schedule1 other income disagrees: " + ", ".join(other_changes), file=sys.stderr)
            return _record_the_check(workspace, inputs, "FAILED", 2)
        gov_changes = government_differences(result, government)
        if args.check and gov_changes:
            print("BLOCKED: government benefits disagree: " + ", ".join(gov_changes), file=sys.stderr)
            return _record_the_check(workspace, inputs, "FAILED", 2)
        california = build_california(result, tax_law, ledger, profile) if args.check else {}
        ca_changes = california_differences(result, california)
        if args.check and ca_changes:
            print(f"BLOCKED: Form {california.get('return_form', '540')} derived fields disagree: " + ", ".join(ca_changes), file=sys.stderr)
            return _record_the_check(workspace, inputs, "FAILED", 2)
        # This CA check precedes the federal scope decision: a PFIC waiver
        # of Form 1040 arithmetic must never waive the separate state return.
        if args.check and california:
            form = california.get("return_form", "540")
            print(f"Form {form} derived lines, Schedule P, FTB5805 and final settlement agree.")
            print(california[f"line_{123 if form == '540NR' else 113}_note"])
        if args.check:  # before the arithmetic: a return worked by hand leaves there with a pass
            check_other_state(result, profile, tax_law)
            _check_taxable_benefits(result, profile)
        qbi_output: dict = {}
        derived, federal_2210 = _build_with_payment_workpaper(
            result, tax_law, ledger, _filing_status(profile, result), profile, business_tax=business_tax, qbi_output=qbi_output)
        qbi = qbi_output.get("workpaper")
        if args.check and qbi is not None and (original_result.get("form_8995_qbi") or {}) != qbi:
            raise Blocked("Form 8995 workpaper is missing or disagrees with verified inputs")
        changes = differences(original_result, derived)
        rate_lines = schedule_d_printed_lines(result, ledger, profile)
        rate_changes = schedule_d_differences(original_result, rate_lines)
        if args.check:
            loss_update = _loss_update(original_result, derived)
            if loss_update:
                recorded = _section(original_result, "schedule_d")
                stale = "; ".join(f"schedule_d.{key} reads {recorded.get(key)!r}, the worksheet gives {value!r}"
                                  for key, value in loss_update.items() if recorded.get(key) != value)
                raise Blocked(
                    "Schedule D loss or carryover disagrees with the Capital Loss Carryover "
                    f"Worksheet: {stale}. Run the builder without --check to write them.")
            if rate_changes:
                print("BLOCKED: Schedule D lines 18 and 19 are derived from the 28% Rate Gain and "
                      "Unrecaptured Section 1250 Gain Worksheets and disagree: " + ", ".join(rate_changes),
                      file=sys.stderr)
                return _record_the_check(workspace, inputs, "FAILED", 2)
            if changes:
                print(f"BLOCKED: {len(changes)} derived line(s) on Form 1040 "
                      f"disagree with the components they are computed from:\n"
                      f"{_report(changes)}", file=sys.stderr)
                return _record_the_check(workspace, inputs, "FAILED", 2)
            from agents.lib.material_evidence import _special_rates_apply
            lines = {**result["form_1040"], **derived}
            status, year = _filing_status(profile, result), _tax_year(result, profile)
            _check_schedule_1a(result, lines, profile, tax_law, status, year)
            _check_the_amt_was_worked(result, lines, tax_law, status, year,
                                      worked_elsewhere=_claims_form_2555(profile) or _special_rates_apply(result, profile, ledger))
            _check_the_typed_lines(result, lines, ledger, profile, tax_law, business_tax, medicare)
            print(f"All {len(derived)} derived lines of Form 1040 lines 1-38 "
                  "agree with their components.")
            return _record_the_check(workspace, inputs, receipt.PASS, 0)
        federal_for_state = {**result["form_1040"], **derived}
        if government is not None:
            federal_for_state["line_8_schedule1_other"] = government["total"]
        elif other_income is not None:
            federal_for_state["line_8_schedule1_other"] = other_income["total"]
        california = build_california({**result, "form_1040": federal_for_state},
                                      tax_law, ledger, profile, final=False)
        loss_update = _loss_update(original_result, derived)
        if write(workspace, original_result, derived, california=california, government=government,
                 other_income=other_income, other_withholding=other_withholding, rental=rental,
                 federal_2210=federal_2210, business_tax=business_tax, medicare=medicare,
                 schedule_d_lines=rate_lines, qbi=qbi, trades=trades, people=people):
            if old_people:
                print(f"Took the corrected person from taxpayer_profile.json: {', '.join(old_people)}.")
            if changes:
                print(f"Rewrote {len(changes)} derived line(s) of Form 1040 "
                      f"lines 1-38:\n{_report(changes)}\n"
                      "Re-read result.json before using any figure below the "
                      "highest line listed.")
            if loss_update:
                recorded = _section(original_result, "schedule_d")
                print("Rewrote Schedule D: " + ", ".join(
                    key for key, value in loss_update.items() if recorded.get(key) != value) + ".")
            if rate_changes:
                print("Rewrote Schedule D lines 18 and 19: " + ", ".join(rate_changes))
            if government is not None:
                print("Rebuilt the government-benefits workpaper and Form1040 line8; re-run --check.")
            if other_income is not None:
                print("Rebuilt the Schedule1 other-income workpaper and Form1040 line8; re-run --check.")
            if other_withholding is not None:
                print("Rebuilt other-form withholding and Form1040 line25c; re-run --check.")
            if rental is not None:
                print("Rebuilt residential ScheduleE, depreciation and passive-loss workpapers. Refresh QBI, NIIT and income-dependent forms; bind rental_return.related_forms_review to related_forms_input_digest, then re-run --check.")
            if california:
                form = california.get("return_form", "540")
                print(f"Rebuilt Form {form} and Schedule P; re-run --check before generating a package.")
                print(california[f"line_{123 if form == '540NR' else 113}_note"])
        else:
            print(f"All {len(derived)} derived lines of Form 1040 lines 1-38 "
                  "already agree with their components; nothing written.")
    except OutOfScope as e:
        # NOT a failure in CHECK mode: these lines were never this module's to
        # assert on this return, so there is no verdict to fail. Refusing would
        # stand between a correct, complete return and its filing package for
        # ever, with `--draft` — which stamps NOT VALIDATED across a return that
        # is fine — as the only way past. BUILDING is still refused: the whole
        # point is that this module must not write these lines here.
        if not args.check:
            if people:
                write_secure(workspace / RESULT_NAME, json.dumps({**original_result, "taxpayers": people}, indent=2) + "\n")
                print(f"Took the corrected person from taxpayer_profile.json: {', '.join(old_people)}.")
            print(f"BLOCKED: {redact(e)}", file=sys.stderr)
            return 2
        # On STDOUT, and that is deliberate: the run SUCCEEDED, so a reader
        # who only prints stderr on a non-zero exit would see an empty stdout
        # and read it as "checked, fine" — the loudest possible way to lose a
        # warning. The tie-out surfaces its unverifiable categories the same
        # way, inside the report it prints on a pass.
        print(f"NOT CHECKED — Form 1040 lines 1-38 are kept by hand on this "
              f"return, and nothing here verified them: {redact(e)}")
        return _record_the_check(workspace, inputs, receipt.NOT_APPLICABLE, 0)
    except Blocked as e:
        # A return whose own components contradict each other, and a cache that
        # cannot price it, are the same verdict — read, and refused. The receipt
        # records WHICH refusal it was, because the remedies differ: a blocked
        # return needs the situation resolved, a failed one needs a component
        # fixed.
        print(f"BLOCKED: {redact(e)}", file=sys.stderr)
        return _record_the_check(workspace, inputs, "BLOCKED", 2)
    except (ReturnBuilderError, receipt.ReceiptError, ProjectionError) as e:
        # Could not RUN — no verdict, so nothing is recorded. A receipt written
        # here would say the gate ran and disagreed, sending the agent to look
        # for a wrong line when the input is what is missing.
        print(f"Error: {redact(e)}", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"Error: {redact(e)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(_main(sys.argv[1:]))
