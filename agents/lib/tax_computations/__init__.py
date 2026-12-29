#!/usr/bin/env python3
"""Tax computation functions — parameterized by rates from tax_law JSON.

All functions take rates/brackets as parameters. The only hardcoded values
are structural IRS constants that rarely change:
  - SE threshold: $400 minimum, SE factor: 92.35%, SE deduction: 50%
  - Additional Medicare Tax: 0.9% (on wages > threshold)
  - Regular Medicare: 1.45% employee / 2.9% SE total
  - Social Security: 6.2% employee + 6.2% employer = 12.4% SE total
  - Capital gains rates: 0% / 15% / 20%, and the Schedule D Tax Worksheet's
    25% / 28% (§1(h)(1)(E)-(F))
  - QBI deduction: 20% (Sec 199A)
All bracket/threshold/credit values come from tax_law JSON.
"""

import datetime
import inspect
import math
from dataclasses import dataclass

# No `sys.path` bootstrap. The line that stood here counted TWO directories up
# to reach the repository root, which was right while this was
# `agents/lib/tax_computations.py` and resolves to `agents/` from inside the
# package — putting the wrong directory on the path, where a bare `lib` could
# shadow. Nothing needed it: `run.sh -m` and the package's own `__main__.py`
# both start at the root, `state/ny.py` imports the same way with no shim, and
# importing `agents.lib.irs_dates` is what fires the host-interpreter guard.
from agents.lib.irs_dates import anniversary, holding_period
from agents.lib.secure_fs import redact

# SE tax filing threshold per IRS rules
SE_TAX_THRESHOLD = 400

# Max net capital loss deductible against ordinary income per year (IRC §1211(b));
# excess carries forward. Structural statutory constants.
CAPITAL_LOSS_LIMIT = 3000
CAPITAL_LOSS_LIMIT_MFS = 1500

# Schedule 8812 structural statutory constants (IRC §24(d)): the refundable ACTC
# is 15% of earned income over $2,500. Neither is indexed. The per-child
# refundable CAP ($1,700 for TY2024/2025) IS indexed and lives in tax_law
# (federal.child_tax_credit.refundable_limit), not here.
ACTC_EARNED_INCOME_FLOOR = 2500
ACTC_EARNED_INCOME_RATE = 0.15

# Credit for Other Dependents (IRC §24(h)(4)): flat $500 per non-CTC dependent,
# statutorily fixed (not indexed), never refundable.
ODC_PER_DEPENDENT = 500


# FTB Form 540 tax rate schedules, filing status headings.
CA_SCHEDULE_BY_STATUS = {"single": "x", "mfs": "x", "mfj": "y", "qss": "y", "hoh": "z"}


def state_brackets_for_status(state_cfg: dict,
                              filing_status: "str | None") -> "list[dict]":
    """The flat list of bands that `state.brackets` means for one filing status.

    TWO CACHE SHAPES, and a consumer that knows only the first computes
    nonsense for the second. North Carolina uses a single flat list.
    California and New York each use a DICT keyed by RATE SCHEDULE, because three statuses share
    one schedule and no status can be read off the bands themselves;
    `state.bracket_schedule_by_status` carries the mapping and is fetched
    beside it.

    A non-empty dict is TRUTHY, so every `state.get("brackets") or []` gate in
    this repository waved a New York cache through to code that iterates a
    list of dicts. What arrives there is the schedule KEYS, as strings:
    `AttributeError: 'str' object has no attribute 'keys'`, raised from inside
    bracket math, naming neither the cache nor a remedy. Reproduced against
    `create_state_template("NY")` before this was written.

    This is the ONE reader of `state.brackets` outside the state engine — a
    test sweeps the source for others, the way `capital_gains_limits` is
    swept, because a second reader is a second chance to know only one shape.

    Returns `[]` for a cache that carries no bands for this status, which is
    the existing "state not modeled" signal every caller already handles. A
    cache whose SHAPE cannot be read raises instead: that is corruption, and
    degrading it to "no state tax" would publish a zero liability.
    """
    if ((state_cfg or {}).get("code") == "WA"
            or (state_cfg or {}).get("type") == "capital_gains_excise"):
        return []  # Excise bands must never tax ordinary wages.
    brackets = (state_cfg or {}).get("brackets")
    if not brackets:
        # No bands at all — a `type: "none"` state, or a cache not fetched yet.
        # The status is not consulted because there is nothing to select with
        # it, and this arm is why the parameter is typed `str | None`: refusing
        # here would be a STOP on a question nobody asked.
        return []
    # From here there ARE bands, so which ones apply is a real question and the
    # status is the argument to it. Validated for BOTH shapes: the first draft
    # put this beside the schedule lookup, one branch further down, so a FLAT
    # bracket list returned its bands for a status that does not exist — the
    # module that had just been converted still had an arm taking anything (X8
    # review). Refusing a bad status must not depend on how one state happens
    # to key its table.
    filing_status = _normalize_filing_status(filing_status).lower()
    code, name = (str(state_cfg.get(key) or "").strip().upper() for key in ("code", "name"))
    if code == "CA" or (not code and name == "CALIFORNIA"):
        if not isinstance(brackets, dict) or set(brackets) != {"x", "y", "z"}:
            raise ValueError("Refresh California rate schedules X, Y and Z with /tax-setup")
        if not any(brackets.values()):
            return []  # The template before its fetch: not modeled, not corrupt.
        if state_cfg.get("bracket_schedule_by_status") != CA_SCHEDULE_BY_STATUS:
            raise ValueError("Refresh California's filing status map with /tax-setup")
        if not all(brackets.values()):
            # Half fetched: "not modeled" here would read as no state tax due,
            # and one letter alone was never compared with the others.
            raise ValueError("Refresh California rate schedules X, Y and Z with /tax-setup")
    if isinstance(brackets, list):
        return brackets
    if not isinstance(brackets, dict):
        raise ValueError(
            "state.brackets must be a list of bands or a dict keyed by rate "
            f"schedule, got {type(brackets).__name__} — the cache is corrupted "
            "or was hand-edited; re-run /tax-setup.")
    by_status = (state_cfg or {}).get("bracket_schedule_by_status") or {}
    if not by_status:
        raise ValueError(
            "state.brackets is keyed by rate SCHEDULE but "
            "state.bracket_schedule_by_status is not fetched, so nothing here "
            "knows which schedule this filing status reads. Picking one would "
            "put a married couple on a single filer's rates; re-run "
            "/tax-setup.")
    # The lookup used the RAW argument against a lowercase-keyed cache, so the
    # canonical "MFJ" this engine's own normaliser returns missed every key and
    # was reported as a missing SCHEDULE — which reads as "re-run /tax-setup"
    # for a cache that is complete. `filing_status` is already canonical and
    # lower-cased above, so a status the cache genuinely lacks still reaches
    # the message below and a status that does not exist never gets here.
    schedule = by_status.get(filing_status)
    if schedule is None:
        raise ValueError(
            f"no state rate schedule for filing status {filing_status!r} — "
            f"known: {sorted(by_status)}")
    bands = brackets.get(schedule)
    if not bands:
        return []
    if not isinstance(bands, list):
        raise ValueError(
            f"state.brackets[{schedule!r}] must be a list of bands, got "
            f"{type(bands).__name__}")
    return bands


def compute_bracket_tax(taxable_income: float, brackets: list[dict]) -> tuple[float, list[dict]]:
    """Compute tax using progressive brackets.

    Args:
        taxable_income: Amount to tax.
        brackets: List of {"rate": float, "min": int, "max": int|None}.
                  max=None means no upper limit.

    Returns:
        (total_tax, breakdown) where breakdown is list of
        {"rate", "range", "taxable_in_bracket", "tax"}.

    Raises:
        ValueError: If brackets list is empty, None, or contains malformed entries.
    """
    if taxable_income is None:
        raise ValueError("taxable_income cannot be None. Check Form 1040 line 15 computation.")
    if taxable_income < 0:
        raise ValueError(
            f"taxable_income cannot be negative (got {taxable_income}). "
            "Check Form 1040 line 15 computation."
        )
    if not brackets:
        raise ValueError("Brackets list is empty or None. Load brackets from tax_law JSON first.")

    remaining = taxable_income
    total_tax = 0.0
    breakdown = []

    for i, bracket in enumerate(brackets):
        if "rate" not in bracket or "min" not in bracket:
            raise ValueError(
                f"Bracket at index {i} missing required keys 'rate' and/or 'min'. "
                f"Got keys: {list(bracket.keys())}. "
                "Check tax_law JSON for malformed bracket entries."
            )
        rate = bracket["rate"]
        b_min = bracket["min"]
        b_max = bracket.get("max")

        if remaining <= 0:
            break

        if b_max is not None:
            bracket_size = b_max - b_min
            taxable_in_bracket = min(remaining, bracket_size)
        else:
            taxable_in_bracket = remaining

        tax = taxable_in_bracket * rate
        total_tax += tax
        remaining -= taxable_in_bracket

        b_upper = b_max if b_max is not None else b_min + taxable_in_bracket
        range_str = f"{b_min:,.0f} - {b_upper:,.0f}"
        breakdown.append({
            "rate": rate,
            "range": range_str,
            "taxable_in_bracket": round(taxable_in_bracket, 2),
            "tax": round(tax, 2),
        })

    if remaining > 0:
        # A table whose last bracket is closed — a transcription that dropped
        # the "and over" row — used to return the tax on the part below it
        # and nothing on the rest: an unbounded silent under-statement.
        raise ValueError(
            f"taxable_income exceeds the top of a closed bracket table by "
            f"{remaining:,.2f}; the last bracket's max must be null. Re-run "
            "/tax-setup to re-fetch the brackets.")
    return round(total_tax, 2), breakdown


# The federal Tax Table (Form 1040 instructions, line 16): below its fetched
# ceiling Form 1040 prices an amount with the TABLE's row, and from the ceiling
# up with the Tax Computation Worksheet. Each row prints the bracket tax at the
# row's MIDPOINT rounded half up to the dollar ($30,000-$30,050 single is
# $3,364.50 at $30,025, printed $3,365), so exact brackets sit up to a few
# dollars either side of the filed figure. The worksheet is the brackets
# restated as a rate less a subtraction, so above the ceiling exact brackets
# ARE the form. The four printed columns; a qualifying surviving spouse reads
# married filing jointly, as the table's footnote says.
TAX_TABLE_COLUMNS = ("single", "mfj", "mfs", "hoh")
_TAX_TABLE = "federal.tax_table"


def _whole_dollars(value, where: str, *, positive: bool) -> int:
    lowest = 1 if positive else 0
    if (isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value)
            or value != int(value) or value < lowest):
        kind = "positive" if positive else "nonnegative"
        raise ValueError(f"{where} must be a {kind} whole-dollar amount, got {value!r}")
    return int(value)


def tax_table_segments(segments, where: str = f"{_TAX_TABLE}.row_segments") -> "list[tuple[int, int, int]]":
    """The SHAPE of the Tax Table's row segments, as (over, not_over, width).

    Each segment is a run of rows of one width, each row at least its floor
    but less than its ceiling (`over` is the first row's floor, `not_over` the
    last row's ceiling), the shape New York's tables use. They start at 0 and
    follow each other with no gap or overlap, and each holds whole rows: the
    bottom rows are narrower than the $50 the table settles into, and a width
    that does not divide its segment is a misread one."""
    if not isinstance(segments, list) or not segments:
        raise ValueError(f"{where} must be a non-empty list of {{over, not_over, row_width}} segments")
    out: "list[tuple[int, int, int]]" = []
    for i, segment in enumerate(segments):
        at = f"{where}[{i}]"
        if not isinstance(segment, dict) or set(segment) != {"over", "not_over", "row_width"}:
            raise ValueError(f"{at} must be exactly {{over, not_over, row_width}}")
        over = _whole_dollars(segment["over"], f"{at}.over", positive=False)
        not_over = _whole_dollars(segment["not_over"], f"{at}.not_over", positive=True)
        width = _whole_dollars(segment["row_width"], f"{at}.row_width", positive=True)
        expected = out[-1][1] if out else 0
        if over != expected:
            raise ValueError(f"{at}.over is {over:,} and must be {expected:,}: the segments run from 0 "
                             "with no gap or overlap")
        if not_over <= over or (not_over - over) % width:
            raise ValueError(f"{at} must hold whole rows of {width:,}, and {over:,} to {not_over:,} does not")
        out.append((over, not_over, width))
    return out


def tax_table_pins(pins, where: str = f"{_TAX_TABLE}.pinned_rows") -> "list[dict]":
    """The SHAPE of the printed rows a cache pins: each row's `at_least` and
    `less_than` and the tax in every column, whole dollars as printed, in
    ascending order."""
    if not isinstance(pins, list) or not pins:
        raise ValueError(f"{where} must be a non-empty list of printed rows")
    keys = {"at_least", "less_than", *TAX_TABLE_COLUMNS}
    rows: "list[dict]" = []
    for i, row in enumerate(pins):
        at = f"{where}[{i}]"
        if not isinstance(row, dict) or set(row) != keys:
            raise ValueError(f"{at} must be exactly {sorted(keys)}: a printed row's floor and ceiling "
                             "and the tax in each column")
        low = _whole_dollars(row["at_least"], f"{at}.at_least", positive=False)
        high = _whole_dollars(row["less_than"], f"{at}.less_than", positive=True)
        if high <= low or (rows and low < rows[-1]["less_than"]):
            raise ValueError(f"{at} must be a row above the one before it, at least {low:,} but less than "
                             f"{high:,}")
        rows.append({"at_least": low, "less_than": high,
                     **{column: _whole_dollars(row[column], f"{at}.{column}", positive=False)
                        for column in TAX_TABLE_COLUMNS}})
    return rows


def check_tax_table(tax_table, brackets_by_column: "dict | None" = None, *,
                    complete: bool = True) -> None:
    """Every rule `federal.tax_table` must meet: the one copy, which
    `tax_law_fetcher` runs at fetch and `return_builder` at use.

    The ceiling is a positive whole dollar and the segments run from 0 up to
    it. Every pinned row is a row of the segments, the first and the last row
    of every segment are pinned (the narrow bottom rows included), and every
    column `brackets_by_column` has brackets for prices each pinned row as
    printed. The price check catches another year's brackets and a misread
    width inside a pinned run: each alone still yields plausible whole
    dollars. The end-row rule is what reaches a segment boundary: moved, it
    asks for a row at the moved floor or ceiling that the printed table does
    not print. A truncated table can end on a genuine printed row. Compare
    its ceiling independently with the first Tax Computation Worksheet row.

    `complete` is False at fetch, which writes the block a key at a time, so a
    key not yet written is checked when it arrives. At use, rows that are there
    must all be there.
    """
    if not isinstance(tax_table, dict):
        raise ValueError(f"{_TAX_TABLE} must be an object")
    raw_ceiling = tax_table.get("max_taxable_income")
    ceiling = None if raw_ceiling is None else _whole_dollars(
        raw_ceiling, f"{_TAX_TABLE}.max_taxable_income", positive=True)
    floor = tax_table.get("worksheet_min_income")
    if floor is not None:
        floor = _whole_dollars(floor, f"{_TAX_TABLE}.worksheet_min_income", positive=True)
        if ceiling is not None and floor != ceiling:
            raise ValueError(
                f"{_TAX_TABLE}.max_taxable_income is {ceiling:,} and worksheet_min_income is {floor:,}: the Tax Table "
                "ceiling disagrees with the first Tax Computation Worksheet row. Re-read both pages; to correct a "
                f"figure already written, set the whole {_TAX_TABLE} block at once")
    elif complete:
        raise ValueError(f"{_TAX_TABLE}.worksheet_min_income is not fetched")
    raw_segments, raw_pins = tax_table.get("row_segments"), tax_table.get("pinned_rows")
    segments = tax_table_segments(raw_segments) if raw_segments else []
    pins = tax_table_pins(raw_pins) if raw_pins else []
    if complete and (ceiling is None or not segments or not pins):
        raise ValueError(f"{_TAX_TABLE} needs max_taxable_income, row_segments and pinned_rows together")
    if segments and ceiling is not None and segments[-1][1] != ceiling:
        raise ValueError(f"{_TAX_TABLE}.row_segments end at {segments[-1][1]:,} and the table at its "
                         f"ceiling, {ceiling:,}")
    if not (segments and pins):
        return
    pinned = set()
    for row in pins:
        at = next((i for i, (over, top, _width) in enumerate(segments) if over <= row["at_least"] < top), None)
        if at is None or (row["at_least"] - segments[at][0]) % segments[at][2] \
                or row["less_than"] - row["at_least"] != segments[at][2]:
            raise ValueError(f"{_TAX_TABLE}.pinned_rows: {row['at_least']:,}-{row['less_than']:,} is not a row "
                             "of the cached row segments")
        pinned.add((row["at_least"], row["less_than"]))
    for over, top, width in segments:
        for low, high in ((over, over + width), (top - width, top)):
            if (low, high) not in pinned:
                raise ValueError(f"{_TAX_TABLE}.pinned_rows does not pin the {low:,}-{high:,} row, which "
                                 f"{'opens' if low == over else 'closes'} the {width:,}-wide segment from "
                                 f"{over:,} to {top:,}; pin the first and the last printed row of every "
                                 "segment")
    for column, brackets in (brackets_by_column or {}).items():
        if not brackets:
            continue
        for row in pins:
            computed, _ = _table_row_tax(row["at_least"], raw_segments,
                                         lambda midpoint: compute_bracket_tax(midpoint, brackets)[0], _TAX_TABLE)
            if computed != row[column]:
                raise ValueError(
                    f"{_TAX_TABLE}.pinned_rows: the printed {row['at_least']:,}-{row['less_than']:,} row reads "
                    f"{row[column]:,} for {column}, and the cached brackets and row segments give "
                    f"{computed:,.0f}. One of them was read wrong or is another year's: re-fetch it.")


def compute_regular_tax(taxable_income: float, brackets: list[dict],
                        tax_table: "dict | None" = None) -> float:
    """The tax on an amount as Form 1040 figures it: the Tax Table below
    `federal.tax_table.max_taxable_income`, the Tax Computation Worksheet
    (exact brackets) from it up.

    `tax_table` None is exact brackets throughout, which is what planning
    wants: a marginal answer with no $50 steps. Only `return_builder` passes
    the fetched table, for the return as filed. Federal rates carry two
    decimals and every midpoint is a whole or half dollar, so the bracket tax
    at a midpoint is exact to the cent before it is rounded half up to the
    dollar (New York's five-decimal City rates are why its table is not).

    A table that does not cover the amount refuses: below the ceiling exact
    brackets sit a dollar or more either side of the filed figure, the
    over-stating side included, so they are never the fallback.
    """
    if tax_table is None:
        return compute_bracket_tax(taxable_income, brackets)[0]
    if (taxable_income is None or isinstance(taxable_income, bool)
            or not math.isfinite(taxable_income) or taxable_income < 0):
        raise ValueError(f"taxable_income must be a finite nonnegative amount, got {taxable_income!r}")
    # The worksheets reach their amounts by subtraction (QDCG line 5, Schedule
    # D line 21), and a float difference of amounts in cents can land a hair
    # under a row floor or the ceiling (31,000 as 30,999.999999999996). Read
    # at the cent, the amount the form carries, it finds its own row.
    taxable_income = round(taxable_income, 2)
    check_tax_table(tax_table, complete=False)
    ceiling = tax_table.get("max_taxable_income")
    if ceiling is None:
        raise ValueError(f"{_TAX_TABLE}.max_taxable_income is not fetched, so the Tax Table and the Tax "
                         "Computation Worksheet cannot be told apart. Run /tax-setup.")
    if tax_table.get("worksheet_min_income") is None:
        raise ValueError(f"{_TAX_TABLE}.worksheet_min_income is not fetched. Run /tax-setup.")
    if taxable_income >= ceiling:
        return compute_bracket_tax(taxable_income, brackets)[0]
    if not tax_table.get("row_segments"):
        raise ValueError(f"{taxable_income:,.2f} is below the Tax Table ceiling of {ceiling:,}, and "
                         f"{_TAX_TABLE}.row_segments is not fetched. Run /tax-setup.")
    tax, _ = _table_row_tax(taxable_income, tax_table["row_segments"],
                            lambda midpoint: compute_bracket_tax(midpoint, brackets)[0], _TAX_TABLE)
    return tax


def compute_qdcg_tax(
    taxable_income: float,
    qualified_dividends: float,
    net_ltcg: float,
    brackets: list[dict],
    cg_zero_limit: float,
    cg_fifteen_limit: float,
    *,
    tax_table: "dict | None" = None,
) -> dict:
    """Qualified Dividends and Capital Gain Tax Worksheet.

    IMPORTANT: net_ltcg must be NET long-term capital gain from Schedule D line 15,
    AFTER subtracting any long-term losses. Do NOT use gross capital gain distributions.

    Args:
        taxable_income: Form 1040 line 15.
        qualified_dividends: Form 1040 line 3a.
        net_ltcg: Schedule D line 15 (net, after losses).
        brackets: Ordinary income brackets.
        cg_zero_limit: 0% capital gains threshold for filing status.
        cg_fifteen_limit: 15% capital gains threshold for filing status.
        tax_table: the fetched `federal.tax_table`, for the return as filed:
            lines 22 and 24 each use the Tax Table when their own amount is
            below its ceiling (`compute_regular_tax`). None, for planning, is
            exact brackets on both. `ordinary_breakdown` stays the exact
            bracket split either way.

    Returns:
        Dict with keys including:
          final_tax: The tax amount to use (lower of QDCG worksheet vs regular).
          used_qdcg_worksheet: bool — True if QDCG method was beneficial.
          ordinary_tax, qdcg_tax, regular_tax: Component details.

    Raises:
        ValueError: If rate thresholds are None (not yet fetched from tax_law JSON).
    """
    if taxable_income is None:
        raise ValueError("taxable_income cannot be None. Check Form 1040 line 15.")
    if qualified_dividends is None:
        raise ValueError("qualified_dividends cannot be None. Check Form 1040 line 3a.")
    if net_ltcg is None:
        raise ValueError("net_ltcg cannot be None. Check Schedule D line 15.")
    if cg_zero_limit is None or cg_fifteen_limit is None:
        raise ValueError(
            "Capital gains rate thresholds not loaded from tax_law JSON. "
            "Run /tax-setup to fetch current rates."
        )

    qdcg = qualified_dividends + max(0, net_ltcg)
    ordinary_income = max(0, taxable_income - qdcg)

    # Preferential income is capped at taxable income (QDCG worksheet line 1): the
    # standard deduction can shield part of the gain, and dollars eliminated by
    # deductions must not be taxed. When qdcg <= taxable_income this is a no-op.
    qdcg_taxed = min(qdcg, max(0.0, taxable_income))

    # Tax on ordinary income (worksheet line 22)
    ordinary_tax, ordinary_breakdown = compute_bracket_tax(ordinary_income, brackets)
    if tax_table is not None:
        ordinary_tax = compute_regular_tax(ordinary_income, brackets, tax_table)

    # Tax on QDCG at preferential rates (on the capped amount)
    qdcg_in_zero = max(0, min(qdcg_taxed, cg_zero_limit - ordinary_income))
    remaining_qdcg = qdcg_taxed - qdcg_in_zero
    qdcg_in_fifteen = max(0, min(remaining_qdcg, cg_fifteen_limit - ordinary_income - qdcg_in_zero))
    qdcg_in_twenty = max(0, remaining_qdcg - qdcg_in_fifteen)

    qdcg_tax = (qdcg_in_fifteen * 0.15) + (qdcg_in_twenty * 0.20)

    total_tax = ordinary_tax + qdcg_tax

    # Compare with regular tax (line 24; use lower)
    regular_tax = compute_regular_tax(taxable_income, brackets, tax_table)
    final_tax = min(total_tax, regular_tax)

    return {
        "taxable_income": taxable_income,
        "qualified_dividends": qualified_dividends,
        "net_ltcg": net_ltcg,
        "qdcg_total": round(qdcg, 2),
        "ordinary_income": round(ordinary_income, 2),
        "ordinary_tax": round(ordinary_tax, 2),
        "ordinary_breakdown": ordinary_breakdown,
        "qdcg_at_0_pct": round(qdcg_in_zero, 2),
        "qdcg_at_15_pct": round(qdcg_in_fifteen, 2),
        "qdcg_at_20_pct": round(qdcg_in_twenty, 2),
        "qdcg_tax": round(qdcg_tax, 2),
        "worksheet_total": round(total_tax, 2),
        "regular_tax": round(regular_tax, 2),
        "final_tax": round(final_tax, 2),
        "used_qdcg_worksheet": final_tax < regular_tax,
    }


# §1(h)(1)(C)-(F): 15%, 20%, 25% (unrecaptured §1250 gain) and 28%
# (collectibles and §1202 gain) are statutory maximum rates, unindexed, like
# the 15% and 20% `compute_qdcg_tax` applies. The breakpoints are indexed and
# come from the cache: the Schedule D Tax Worksheet's lines 15 and 26 are the
# 0%/15% limits and its line 19 is read off the status's brackets.
_CG_FIFTEEN_RATE = 0.15
_CG_TWENTY_RATE = 0.20
_UNRECAPTURED_1250_RATE = 0.25
_RATE_28_GAIN_RATE = 0.28
# §1(h)(1)(A)(ii)(I): "the amount of taxable income taxed at a rate below 25
# percent", which the worksheet prints on line 19 ($197,300 single, TY2025).
_SPECIAL_RATE_FLOOR = 0.25


def income_taxed_below_25_percent(brackets: list[dict]) -> float:
    """Schedule D Tax Worksheet line 19's figure: the top of the brackets
    taxed below 25%, read off the status's own cached brackets."""
    top = 0.0
    for bracket in brackets:
        if not isinstance(bracket, dict):
            raise ValueError("each bracket must be an object with rate, min and max")
        rate = bracket.get("rate")
        if isinstance(rate, bool) or not isinstance(rate, (int, float)) or not math.isfinite(rate):
            raise ValueError(f"bracket rate must be a finite number, got {rate!r}")
        if rate >= _SPECIAL_RATE_FLOOR:
            break
        if bracket.get("max") is None:
            return math.inf
        top = _amount(bracket["max"], "bracket max")
    return top


def compute_rate_gain_lines(
    *,
    collectibles_8949: float,
    collectibles_distributions: float,
    unrecaptured_1250_distributions: float,
    schedule_d_line_7: float,
    schedule_d_line_14: float,
    schedule_d_line_15: float,
) -> dict:
    """Schedule D lines 18 and 19: the 28% Rate Gain Worksheet and the
    Unrecaptured Section 1250 Gain Worksheet, netted as their printed lines say.

    Only the inputs the engine sources are parameters, each a printed line:
      collectibles_8949: 28% worksheet line 1, the collectibles gain or (loss)
          reported on Form 8949 Part II (signed).
      collectibles_distributions: its line 4, Form 1099-DIV box 2d.
      unrecaptured_1250_distributions: the §1250 worksheet's line 11, box 2b.
      schedule_d_line_7: a loss here is line 6 of the first worksheet and
          line 15 of the second.
      schedule_d_line_14: the long-term carryover, NEGATIVE as Schedule D
          prints it (line 5 of the first worksheet, 16 of the second).
      schedule_d_line_15: with line 7, decides Schedule D line 17.
    A §1202 exclusion, Forms 2439, 4684, 4797, 6252, 6781 and 8824 and a K-1
    have no parameter: a return with any of them works these by hand. Losses
    reach the 28% gain first and the 25% gain only past it (§1250 lines 14-17).

    Schedule D line 17 completes lines 18 and 19 only when lines 15 and 16 are
    both gains, so otherwise both are None.
    """
    collectibles = _amount(collectibles_8949, "collectibles gain or loss", allow_negative=True)
    distributed = _amount(collectibles_distributions, "collectibles gain distributions")
    unrecaptured = _amount(unrecaptured_1250_distributions, "unrecaptured section 1250 gain")
    short_term = _amount(schedule_d_line_7, "Schedule D line 7", allow_negative=True)
    carryover = _amount(schedule_d_line_14, "Schedule D line 14", allow_negative=True)
    long_term = _amount(schedule_d_line_15, "Schedule D line 15", allow_negative=True)
    if carryover > 0:
        raise ValueError("Schedule D line 14 is a carryover loss and is entered as a negative number")
    short_loss = min(0.0, short_term)
    rate_28 = {"line_1": collectibles, "line_2": 0.0, "line_3": 0.0, "line_4": distributed,
               "line_5": carryover, "line_6": short_loss}
    rate_28["line_7"] = max(0.0, sum(rate_28.values()))
    gain_28 = collectibles + distributed  # lines 1 through 4
    combined = gain_28 + short_loss + carryover  # §1250 lines 14 through 16
    unrecaptured_lines = {"line_11": unrecaptured, "line_13": unrecaptured, "line_14": gain_28,
                          "line_15": short_loss, "line_16": carryover, "line_17": max(0.0, -combined)}
    unrecaptured_lines["line_18"] = max(0.0, unrecaptured - unrecaptured_lines["line_17"])
    both_gains = long_term > 0 and long_term + short_term > 0

    def cents(lines):
        return {key: round(value, 2) for key, value in lines.items()}

    return {
        "rate_28_gain_worksheet": cents(rate_28),
        "unrecaptured_1250_gain_worksheet": cents(unrecaptured_lines),
        "line_18": round(rate_28["line_7"], 2) if both_gains else None,
        "line_19": round(unrecaptured_lines["line_18"], 2) if both_gains else None,
    }


def _same_amount(a: float, b: float) -> bool:
    return abs(a - b) < 0.005


def _worksheet_lines_1_to_22(w: dict, cg_zero_limit: float, below_25: float) -> None:
    """Schedule D Tax Worksheet lines 5-22, in place, from lines 1-4."""
    w[5] = max(0.0, w[3] - w[4])
    w[6] = max(0.0, w[2] - w[5])
    w[8] = min(w[3], w[4])
    w[9] = max(0.0, w[7] - w[8])
    w[10] = w[6] + w[9]
    w[12] = min(w[9], w[11])
    w[13] = w[10] - w[12]
    w[14] = max(0.0, w[1] - w[13])
    w[15] = cg_zero_limit
    w[16] = min(w[1], w[15])
    w[17] = min(w[14], w[16])
    w[18] = max(0.0, w[1] - w[10])
    w[19] = min(w[1], below_25)
    w[20] = min(w[14], w[19])
    w[21] = max(w[18], w[20])
    w[22] = w[16] - w[17]


def _worksheet_lines_23_to_43(w: dict, cg_fifteen_limit: float, line_18: float, line_19: float) -> None:
    """Lines 23-43, in place, honouring the worksheet's four skips: past line
    16 or line 32 when it equals line 1, and past lines 35-40 or 41-43 when
    Schedule D line 19 or line 18 is zero."""
    if _same_amount(w[1], w[16]):
        return
    w[23] = min(w[1], w[13])
    w[24] = w[22]
    w[25] = max(0.0, w[23] - w[24])
    w[26] = cg_fifteen_limit
    w[27] = min(w[1], w[26])
    w[28] = w[21] + w[22]
    w[29] = max(0.0, w[27] - w[28])
    w[30] = min(w[25], w[29])
    w[31] = w[30] * _CG_FIFTEEN_RATE
    w[32] = w[24] + w[30]
    if _same_amount(w[1], w[32]):
        return
    w[33] = w[23] - w[32]
    w[34] = w[33] * _CG_TWENTY_RATE
    if line_19 > 0:
        w[35] = min(w[9], line_19)
        w[36] = w[10] + w[21]
        w[37] = w[1]
        w[38] = max(0.0, w[36] - w[37])
        w[39] = max(0.0, w[35] - w[38])
        w[40] = w[39] * _UNRECAPTURED_1250_RATE
    if line_18 > 0:
        w[41] = w[21] + w[22] + w[30] + w[33] + (w[39] or 0.0)
        w[42] = w[1] - w[41]
        w[43] = w[42] * _RATE_28_GAIN_RATE


def compute_schedule_d_tax_worksheet(
    taxable_income: float,
    qualified_dividends: float,
    schedule_d_line_15: float,
    schedule_d_line_16: float,
    schedule_d_line_18: float,
    schedule_d_line_19: float,
    brackets: list[dict],
    cg_zero_limit: float,
    cg_fifteen_limit: float,
    *,
    form_4952_line_4g: float,
    form_4952_line_4e: float,
    tax_table: "dict | None" = None,
) -> dict:
    """The Schedule D Tax Worksheet, line by line (Schedule D instructions).

    It replaces the QDCG worksheet when Schedule D line 18 or 19 is positive or
    Form 4952 line 4g elects qualified dividends or net capital gain into
    investment income. The Form 4952 lines are required: an election read as
    zero taxes the elected income at preferential rates and under-states the
    tax, so a caller passes 0 only for a return with no Form 4952. Line 4 is
    line 4e, or the smaller dotted-line amount beside it.

    Lines 15 and 26 are the cached 0%/15% limits and line 19 the top of the
    brackets taxed below 25%. Lines 44 and 46 use the Tax Table when their own
    amount (line 21, line 1) is below its ceiling and the Tax Computation
    Worksheet from it up: `tax_table` is the fetched `federal.tax_table`, and
    None prices both with exact brackets (`compute_regular_tax`). Returns
    `line_1`..`line_47` (None for a line the worksheet skips) and `final_tax`,
    line 47, rounded to the cent.
    """
    if cg_zero_limit is None or cg_fifteen_limit is None:
        raise ValueError("Capital gains rate thresholds not loaded from tax_law JSON. "
                         "Run /tax-setup to fetch current rates.")
    w: "dict[int, float | None]" = dict.fromkeys(range(1, 48))
    w[1] = _amount(taxable_income, "taxable_income")
    w[2] = _amount(qualified_dividends, "qualified_dividends")
    w[3] = _amount(form_4952_line_4g, "Form 4952 line 4g")
    w[4] = _amount(form_4952_line_4e, "Form 4952 line 4e")
    w[7] = min(_amount(schedule_d_line_15, "Schedule D line 15", allow_negative=True),
               _amount(schedule_d_line_16, "Schedule D line 16", allow_negative=True))
    line_18 = _amount(schedule_d_line_18, "Schedule D line 18")
    line_19 = _amount(schedule_d_line_19, "Schedule D line 19")
    w[11] = line_18 + line_19
    zero, fifteen = (_amount(cg_zero_limit, "zero_pct_limit"), _amount(cg_fifteen_limit, "fifteen_pct_limit"))
    _worksheet_lines_1_to_22(w, zero, income_taxed_below_25_percent(brackets))
    _worksheet_lines_23_to_43(w, fifteen, line_18, line_19)
    w[44] = compute_regular_tax(w[21], brackets, tax_table)
    w[45] = sum(w[n] or 0.0 for n in (31, 34, 40, 43)) + w[44]
    w[46] = compute_regular_tax(w[1], brackets, tax_table)
    w[47] = min(w[45], w[46])
    out: dict = {f"line_{n}": (None if value is None else round(value, 2)) for n, value in w.items()}
    out["final_tax"] = out["line_47"]
    return out


def compute_se_tax(
    net_profit: float,
    ss_wage_base: float = None,
    w2_ss_wages: float = 0,
    ss_rate: float = 0.124,
    medicare_rate: float = 0.029,
    deductible_factor: float = 0.9235,
) -> dict:
    """Compute self-employment tax with SS wage base cap.

    SE tax has two components: Social Security (12.4%, capped at SS wage base
    minus W-2 SS wages) and Medicare (2.9%, uncapped).

    When net_profit is zero or negative, returns $0 SE tax (net loss).
    When Schedule SE line 4c net earnings are below the filing threshold, also
    returns $0 SE tax. The returned 'note' field
    distinguishes these two cases. Input validation runs unconditionally
    before either early return to catch data errors regardless of profit.

    Args:
        net_profit: Schedule C line 31 (can be negative for net loss).
        ss_wage_base: SS wage base from tax_law JSON. If None, uses legacy flat
                      (ss_rate + medicare_rate) combined rate. Must be positive
                      if provided — 0 or non-numeric values are rejected.
        w2_ss_wages: W-2 Social Security wages (Box 3) to subtract from SS cap.
                     Must be non-negative.
        ss_rate: Social Security rate (default 12.4%).
        medicare_rate: Medicare rate (default 2.9%).
        deductible_factor: Net earnings factor applied to net profit (default 92.35%).

    Returns:
        Dict with SE tax details including computation method and component
        breakdown (when ss_wage_base is provided).

    Raises:
        ValueError: If ss_wage_base is 0, negative, or non-numeric (including bool),
                    or if w2_ss_wages is negative.
    """
    # Validate inputs unconditionally — catches data errors even on $0 profit
    if net_profit is None:
        raise ValueError("net_profit cannot be None. Check Schedule C line 31.")
    if ss_wage_base is not None:
        try:
            ss_wage_base = _coerce_numeric(ss_wage_base, default=None)
        except TypeError as e:
            raise ValueError(
                f"ss_wage_base must be a numeric value, got {type(ss_wage_base).__name__}. "
                "Check tax_law JSON federal.social_security.wage_base."
            ) from e
        if ss_wage_base is None or not math.isfinite(ss_wage_base) or ss_wage_base <= 0:
            raise ValueError(
                f"ss_wage_base must be positive and finite (got {ss_wage_base!r}). "
                "Check tax_law JSON federal.social_security.wage_base."
            )
    if w2_ss_wages is None:
        raise ValueError("w2_ss_wages cannot be None. Pass 0 if no W-2. Check W-2 Box 3.")
    if w2_ss_wages < 0:
        raise ValueError(
            f"w2_ss_wages cannot be negative (got {w2_ss_wages}). "
            "Check W-2 Box 3 value."
        )

    if net_profit <= 0:
        return {
            "net_profit": round(net_profit, 2),
            "se_earnings": 0,
            "se_tax": 0,
            "deductible_half": 0,
            "note": "No SE tax — net loss",
        }

    # Schedule SE line 4c tests net earnings after the line 4a factor.
    se_earnings = net_profit * deductible_factor
    if round(se_earnings, 2) < SE_TAX_THRESHOLD:
        return {
            "net_profit": round(net_profit, 2),
            "se_earnings": 0,
            "se_tax": 0,
            "deductible_half": 0,
            "note": f"No SE tax — net earnings below ${SE_TAX_THRESHOLD} threshold",
        }

    if ss_wage_base is not None:
        # Split into SS (capped) and Medicare (uncapped) components
        ss_room = max(0, ss_wage_base - w2_ss_wages)
        ss_taxable = min(se_earnings, ss_room)
        ss_tax = ss_taxable * ss_rate
        medicare_tax = se_earnings * medicare_rate
        se_tax = ss_tax + medicare_tax
    else:
        # Legacy flat rate (backward compatible)
        se_tax = se_earnings * (ss_rate + medicare_rate)

    deductible_half = se_tax / 2

    result = {
        "net_profit": round(net_profit, 2),
        "se_earnings": round(se_earnings, 2),
        "se_tax": round(se_tax, 2),
        "deductible_half": round(deductible_half, 2),
    }
    if ss_wage_base is not None:
        result["ss_wage_base"] = ss_wage_base
        result["w2_ss_wages"] = w2_ss_wages
        result["ss_room"] = round(ss_room, 2)
        result["ss_tax"] = round(ss_tax, 2)
        result["medicare_tax"] = round(medicare_tax, 2)
    else:
        result["note"] = "Legacy flat rate used (ss_wage_base not provided)"
    return result


_REGULAR_MEDICARE = 0.0145  # IRC 3101(b)(1): the part of Medicare tax that is no payment on Form 1040


def additional_medicare_withheld(boxes: "list[dict]", rate: float) -> "tuple[float, float]":
    """Form 8959 Part V: what box 6 of all W-2s holds above 1.45% of box 5, and the part of it that box 5 explains.

    Box 5 alone says what payroll should do, not what it did. Box 6 alone can be a wrong box: an employer withholds `rate` of the pay
    above 200,000 and no more, so the rest proves nothing."""
    read = [row for row in boxes if "medicare_wages" in row and "medicare_tax_withheld" in row]
    shown = round(max(0.0, sum(row["medicare_tax_withheld"] for row in read) - _REGULAR_MEDICARE * sum(row["medicare_wages"] for row in read)), 2)
    # One W-2 at a time: the extra of a wrong box must not fill what another employer did not withhold.
    explained = sum(min(max(0.0, row["medicare_tax_withheld"] - _REGULAR_MEDICARE * row["medicare_wages"]),
                        rate * max(0.0, row["medicare_wages"] - _WITHHOLD_ABOVE)) for row in read)
    return shown, round(min(shown, explained), 2)


def compute_additional_medicare(
    medicare_wages: float,
    se_income: float,
    threshold: float,
    withheld: float,
    rate: float = 0.009,
) -> dict:
    """Compute Additional Medicare Tax (Form 8959).

    Args:
        medicare_wages: W-2 Box 5.
        se_income: 92.35%-adjusted SE earnings (Schedule SE line 4), not raw
                   Schedule C profit. Pass 0 if no self-employment.
        threshold: Filing status threshold (MFJ=250K, Single=200K).
        withheld: Medicare tax withheld from W-2 Box 6.
        rate: Additional Medicare rate (0.9%).

    Returns:
        Dict with Form 8959 computation.

    Raises:
        ValueError: If threshold or rate is None, or wages/withheld are negative.
    """
    if se_income is None:
        raise ValueError("se_income cannot be None. Pass 0 if no self-employment.")
    if threshold is None:
        raise ValueError(
            "Additional Medicare threshold cannot be None. "
            "Load from tax_law JSON federal.additional_medicare_tax.threshold."
        )
    if rate is None:
        raise ValueError(
            "Additional Medicare rate cannot be None. "
            "Load from tax_law JSON federal.additional_medicare_tax.rate."
        )
    if medicare_wages is None:
        raise ValueError("medicare_wages cannot be None. Pass 0 if no W-2. Check W-2 Box 5.")
    if withheld is None:
        raise ValueError("withheld cannot be None. Pass 0 if no W-2. Check W-2 Box 6.")
    if medicare_wages < 0:
        raise ValueError(f"medicare_wages cannot be negative (got {medicare_wages}). Check W-2 Box 5.")
    if withheld < 0:
        raise ValueError(f"withheld cannot be negative (got {withheld}). Check W-2 Box 6.")

    combined = medicare_wages + se_income
    excess = max(0, combined - threshold)
    additional_tax = excess * rate

    # Form 8959 Part IV reconciliation (lines 19-22):
    #   line 19 = Medicare tax withheld (W-2 Box 6)
    #   line 20 = Medicare WAGES (Box 5) × 1.45% — wages only. SE income never
    #   enters Part IV: there is no withholding on SE earnings to reconcile
    #   (SE Additional Medicare is paid with the return, not withheld).
    #   line 21 = line 19 − line 20 = Additional Medicare withheld by employer
    #   Over-withholding credit = Addl Medicare withheld − Addl Medicare owed, if positive
    regular_medicare = medicare_wages * _REGULAR_MEDICARE
    withheld_addl = max(0, withheld - regular_medicare)  # employer's Addl Medicare portion
    over_withholding = max(0, withheld_addl - additional_tax)  # credit if over-withheld

    return {
        "medicare_wages": round(medicare_wages, 2),
        "se_income": round(se_income, 2),
        "combined": round(combined, 2),
        "threshold": threshold,
        "excess_over_threshold": round(excess, 2),
        "additional_tax": round(additional_tax, 2),
        "regular_medicare": round(regular_medicare, 2),
        "withheld": round(withheld, 2),
        "withheld_addl": round(withheld_addl, 2),
        "over_withholding_credit": round(over_withholding, 2),
    }


def compute_niit(
    magi: float,
    net_investment_income: float,
    threshold: float | None,
    *,
    rate: float = 0.038,
) -> float:
    """Net Investment Income Tax (Form 8960) — the 3.8% surtax.

    NIIT is 3.8% of the LESSER of net investment income and the amount by which MAGI
    exceeds the filing-status threshold, so a Roth conversion raises MAGI and can newly
    subject existing investment income to the surtax.

    Args:
        magi: Modified AGI (the toolkit approximates this as AGI for planning).
        net_investment_income: Interest + dividends + net capital gains, etc. A Roth
                  conversion / IRA distribution is NOT investment income — exclude it.
        threshold: Filing-status MAGI threshold (single 200K / MFJ 250K / MFS 125K).
                  When None (not fetched into tax_law), NIIT is treated as not modeled
                  and 0.0 is returned rather than raising — callers degrade gracefully.
        rate: NIIT rate (0.038).

    Returns:
        NIIT owed, rounded to 2 dp. 0.0 when threshold is None, NII <= 0, or MAGI is
        below the threshold.

    Raises:
        ValueError: If magi, net_investment_income, threshold (when not None), or rate
            is non-numeric/bool.
    """
    if threshold is None:
        return 0.0
    try:
        magi_n = _coerce_numeric(magi, default=None)
        nii_n = _coerce_numeric(net_investment_income, default=None)
        thr_n = _coerce_numeric(threshold, default=None)
        rate_n = _coerce_numeric(rate, default=None)
    except TypeError:
        raise ValueError("compute_niit arguments must be numeric, got bool")
    if None in (magi_n, nii_n, thr_n, rate_n) or not all(
            math.isfinite(value) for value in (magi_n, nii_n, thr_n, rate_n)):
        raise ValueError("compute_niit arguments must be numeric and finite")
    if nii_n <= 0:
        return 0.0
    excess = max(0.0, magi_n - thr_n)
    base = min(nii_n, excess)
    return round(base * rate_n, 2)


def compute_form_8606(
    nondeductible_contrib_current: float,
    prior_basis: float,
    year_end_value: float,
    distributions_not_converted: float,
    amount_converted: float,
    contrib_made_by_deadline: float = 0.0,
    disaster_repayable_amount: float = 0.0,
) -> dict:
    """Form 8606 Part I — nondeductible IRA basis and the pro-rata rule.

    When a traditional IRA holds after-tax basis (nondeductible contributions)
    alongside pre-tax money, the IRS does not let you withdraw or convert the
    after-tax dollars selectively. Every distribution and Roth conversion is a
    blended withdrawal, with the nontaxable fraction set by the basis ratio
    (line 10 = basis / total IRA value). This closes the backdoor-Roth pro-rata
    trap and the "full conversion is taxable" simplification deferred by the
    Roth ladder (#6).

    Pure and structural — Form 8606 carries no tax rates, only arithmetic.

    Args:
        nondeductible_contrib_current: Line 1 — nondeductible contributions for
            the current year.
        prior_basis: Line 2 — total basis in traditional IRAs from prior years
            (last year's line 14 carryforward).
        year_end_value: Line 6 — Dec 31 FMV of ALL traditional/SEP/SIMPLE IRAs.
            On a conversion of C out of a beginning balance B, this is B - C, so
            line 9 (= line 6 + line 7 + line 8) recovers the beginning balance B.
        distributions_not_converted: Line 7 — distributions taken (not converted).
        amount_converted: Line 8 — amount converted to a Roth IRA.
        contrib_made_by_deadline: Line 4 — contributions made Jan 1-Apr 15 of the
            following year that are **included on line 1** (usually 0). Per the IRS
            instruction this is a SUBSET of line 1, so the function rejects
            contrib_made_by_deadline > nondeductible_contrib_current.
        disaster_repayable_amount: Line 15b — per the IRS instruction, "the amount on
            line 15a allocable to qualified disaster distributions reported on Form
            8915-F." Note this is the **post-pro-rata TAXABLE portion** of the disaster
            distribution, NOT the gross disaster amount from line 7 (pro-rata strips out
            the basis-recovery share before any of it reaches line 15b). If line 7 is
            entirely disaster, line 15b equals `line_15a_taxable_pre_disaster`. Disaster
            amounts are amortized separately on Form 8915-F over 3 years rather than
            taxed immediately on 1040 4b; the toolkit does NOT model that amortization.

    Returns:
        Dict of Form 8606 Part I lines plus:
          basis_remaining: line 14 (next-year carryforward).
          taxable_conversion: line 18 (taxable part of the conversion).
          taxable_distributions: line 15c (taxable distributions flowing to 1040 4b,
              after disaster-allocable carve-out). Equals line 15a when disaster_repayable_amount=0.
          taxable_to_1040: line 15c + line 18 (flows to 1040 line 4b).
          ratio: line 10, rounded to 5 dp for display.
          pro_rata_triggered: True when basis, pre-tax money, and a conversion
            all coexist — the conversion is only partly tax-free (the trap).

    Raises:
        ValueError: If any input is non-numeric/bool or negative. amount_converted
            exceeding the available balance is NOT rejected here (this function is
            pure arithmetic); the caller caps and flags that.
    """
    fields = {
        "nondeductible_contrib_current": nondeductible_contrib_current,
        "prior_basis": prior_basis,
        "year_end_value": year_end_value,
        "distributions_not_converted": distributions_not_converted,
        "amount_converted": amount_converted,
        "contrib_made_by_deadline": contrib_made_by_deadline,
        "disaster_repayable_amount": disaster_repayable_amount,
    }
    coerced = {}
    for name, value in fields.items():
        try:
            num = _coerce_numeric(value, default=None)
        except TypeError as e:
            raise ValueError(f"Form 8606 input {name!r} must be numeric, got bool.") from e
        if num is None:
            raise ValueError(f"Form 8606 input {name!r} is not numeric: {value!r}")
        if not math.isfinite(num):
            raise ValueError(f"Form 8606 input {name!r} must be finite.")
        if num < 0:
            raise ValueError(f"Form 8606 input {name!r} cannot be negative (got {num}).")
        coerced[name] = num

    line_1 = coerced["nondeductible_contrib_current"]
    line_2 = coerced["prior_basis"]
    line_4 = coerced["contrib_made_by_deadline"]
    line_6 = coerced["year_end_value"]
    line_7 = coerced["distributions_not_converted"]
    line_8 = coerced["amount_converted"]
    line_15b = coerced["disaster_repayable_amount"]

    # Line 4 is, per Form 8606, the portion of line 1 made Jan 1-Apr 15 of the next year
    # — definitionally a subset of line 1. Allowing line_4 > line_1 silently shrinks the
    # numerator (line 5 = line 3 - line 4) and over-taxes the conversion. Surface the
    # data error like the other strict input checks rather than auto-clamping.
    if line_4 > line_1:
        raise ValueError(
            f"Form 8606 contrib_made_by_deadline ({line_4}) cannot exceed "
            f"nondeductible_contrib_current ({line_1}) — line 4 is a subset of line 1."
        )

    line_3 = line_1 + line_2
    line_5 = line_3 - line_4
    line_9 = line_6 + line_7 + line_8

    # Line 10: basis ratio, capped at 1.0; 0.0 when nothing was distributed and no
    # balance remains (line 9 == 0). Kept at FULL float precision for the dollar
    # lines below — the IRS "round to >=3 places" rule injects error, and tax
    # software (which /tax-verify cross-references) carries full precision. Only
    # the reported `ratio` is rounded, for display.
    ratio = 0.0 if line_9 == 0 else min(line_5 / line_9, 1.0)

    line_11 = line_8 * ratio   # nontaxable portion of conversion
    line_12 = line_7 * ratio   # nontaxable portion of distributions
    line_13 = line_11 + line_12
    line_14 = line_3 - line_13          # basis remaining (carryforward)
    line_15a = line_7 - line_12         # taxable distributions, before disaster carve-out
    # Line 15c = 15a − 15b: only the non-disaster taxable portion flows to 1040 4b. The
    # disaster-allocable amount is reported separately on Form 8915-F and amortized over
    # 3 years (not modeled by this toolkit; 15b ≥ 15a is clamped to 15c = 0 defensively).
    line_15c = max(0.0, line_15a - line_15b)
    line_18 = line_8 - line_11          # taxable conversion

    # The trap = a conversion split into BOTH a tax-free (basis) and a taxable (pre-tax)
    # portion. Detect it from the two portions directly, NOT from year-end FMV: a
    # FULL-balance conversion leaves FMV $0 yet is still pro-rated (e.g. $7k basis in a
    # $57k IRA, all converted → $50k taxable). Use the rounded line values so float dust
    # near ratio==1.0 (a clean backdoor) cannot spuriously trip the flag.
    pro_rata_triggered = round(line_11, 2) > 0 and round(line_18, 2) > 0
    # Form 15b carve-out doesn't affect the trap flag — basis still pro-rates across the
    # full line 7, including the disaster portion (which consumes basis on line 12).

    return {
        "line_1_nondeductible_current": round(line_1, 2),
        "line_2_prior_basis": round(line_2, 2),
        "line_3_total_basis": round(line_3, 2),
        "line_5_basis_net_of_deadline": round(line_5, 2),
        "line_6_year_end_value": round(line_6, 2),
        "line_7_distributions": round(line_7, 2),
        "line_8_converted": round(line_8, 2),
        "line_9_total_value": round(line_9, 2),
        "line_10_ratio": round(ratio, 5),
        "line_11_nontaxable_conversion": round(line_11, 2),
        "line_12_nontaxable_distributions": round(line_12, 2),
        "line_13_nontaxable_total": round(line_13, 2),
        "line_14_basis_remaining": round(line_14, 2),
        # 15a = pre-disaster-carve-out (line 7 - line 12); 15b = disaster-allocable
        # (input, reported on Form 8915-F); 15c = 15a - 15b, the amount flowing to 1040 4b.
        "line_15a_taxable_pre_disaster": round(line_15a, 2),
        "line_15b_disaster_repayable": round(line_15b, 2),
        "line_15c_taxable_to_1040": round(line_15c, 2),
        # Backward-compat alias: line_15_taxable_distributions now means line 15c (the
        # 1040-bound amount), so callers without disaster distributions see no change.
        "line_15_taxable_distributions": round(line_15c, 2),
        "line_18_taxable_conversion": round(line_18, 2),
        "ratio": round(ratio, 5),
        "basis_remaining": round(line_14, 2),
        "taxable_conversion": round(line_18, 2),
        "taxable_distributions": round(line_15c, 2),
        "taxable_to_1040": round(line_15c + line_18, 2),
        "pro_rata_triggered": pro_rata_triggered,
    }




def compute_child_tax_credit(
    num_qualifying_children: int,
    credit_per_child: float,
    agi: float,
    phase_out_start: float,
    phase_out_rate: float = 50,
    num_other_dependents: int = 0,
    odc_per_dependent: float = ODC_PER_DEPENDENT,
    tax_liability: float = None,
    earned_income: float = None,
    actc_limit_per_child: float = None,
) -> dict:
    """Compute Child Tax Credit + Credit for Other Dependents + refundable ACTC
    (Schedule 8812).

    The phase-out reduces the COMBINED CTC+ODC (Schedule 8812 lines 8-12). When
    `tax_liability` is provided, the credit is split into the nonrefundable
    portion (line 14: lesser of the credit and tax) and the refundable Additional
    Child Tax Credit (Part II-A): the unused credit, capped at
    `actc_limit_per_child` per qualifying child (line 16b — this cap also
    excludes the never-refundable ODC) and at 15% of earned income over $2,500
    (line 19). The 3+-children Social-Security-tax alternative (line 27
    worksheet), which can only INCREASE the ACTC, is not modeled — flagged when
    it could apply, so the refundable figure may be understated (safe direction).

    Args:
        num_qualifying_children: Number of qualifying children under 17.
        credit_per_child: CTC amount per child (tax_law child_tax_credit.amount_per_child).
        agi: Adjusted Gross Income.
        phase_out_start: Phase-out threshold for filing status.
        phase_out_rate: Reduction per $1,000 over threshold (default $50).
        num_other_dependents: Dependents not qualifying for CTC (17+, qualifying
            relatives) — each earns the $500 nonrefundable ODC.
        odc_per_dependent: ODC amount per dependent (statutory $500).
        tax_liability: The Credit Limit Worksheet A amount — Form 1040 line 18
            tax MINUS the nonrefundable credits claimed before the CTC
            (Schedule 3 part I: FTC, dependent care, education, energy, etc.).
            NOT raw line 18: passing that lets the CTC consume tax already used
            by earlier credits, overstating line 19 and suppressing the ACTC.
            None (default) skips the refundable/nonrefundable split — legacy
            potential-credit behavior.
        earned_income: Wages + SE earnings for the ACTC 15% formula. Required
            when tax_liability is provided (pass 0 if none).
        actc_limit_per_child: Refundable cap per qualifying child (tax_law
            child_tax_credit.refundable_limit, indexed — $1,700 TY2024/2025).
            Required when tax_liability is provided and there are qualifying
            children.

    Returns:
        Dict with the combined computation. `credit_allowed` stays the
        post-phase-out potential credit (pre-tax-liability), matching the legacy
        contract used by compute_scenario/projection; the split keys
        (`nonrefundable_used`, `refundable_actc`) are None unless tax_liability
        is given.

    Raises:
        ValueError: If any parameter is None where required, non-finite, or invalid.
    """
    if num_qualifying_children is None:
        raise ValueError("num_qualifying_children cannot be None. Check dependent data.")
    if agi is None:
        raise ValueError("agi cannot be None. Check Form 1040 line 11.")
    if credit_per_child is None:
        raise ValueError(
            "credit_per_child cannot be None. "
            "Load from tax_law JSON federal.child_tax_credit.amount_per_child."
        )
    if phase_out_start is None:
        raise ValueError(
            "phase_out_start cannot be None. "
            "Load from tax_law JSON federal.child_tax_credit.phase_out_start."
        )
    if num_qualifying_children < 0:
        raise ValueError(
            f"num_qualifying_children cannot be negative (got {num_qualifying_children}). "
            "Check source data for number of qualifying children."
        )
    if num_other_dependents is None or num_other_dependents < 0:
        raise ValueError(
            f"num_other_dependents must be a non-negative count (got {num_other_dependents})."
        )
    if odc_per_dependent is None or odc_per_dependent < 0:
        raise ValueError(f"odc_per_dependent must be non-negative (got {odc_per_dependent}).")

    full_credit = num_qualifying_children * credit_per_child
    odc_full = num_other_dependents * odc_per_dependent
    combined_full = full_credit + odc_full

    if agi > phase_out_start:
        excess = agi - phase_out_start
        # IRS: "$50 for each $1,000 (or fraction thereof)" — use ceiling, not floor
        reduction = math.ceil(excess / 1000) * phase_out_rate
        credit = max(0, combined_full - reduction)
    else:
        reduction = 0
        credit = combined_full

    nonrefundable_used = None
    refundable_actc = None
    ss_alternative_flag = False
    if tax_liability is not None:
        try:
            tl = _coerce_numeric(tax_liability, default=None)
            ei = _coerce_numeric(earned_income, default=None) if earned_income is not None else None
        except TypeError:
            raise ValueError("tax_liability/earned_income must be numeric, got bool")
        if tl is None or not math.isfinite(tl) or tl < 0:
            raise ValueError(f"tax_liability must be a finite non-negative number (got {tax_liability!r}).")
        if ei is None or not math.isfinite(ei) or ei < 0:
            raise ValueError(
                "earned_income is required for the ACTC split (pass 0 if none) "
                f"and must be finite non-negative (got {earned_income!r})."
            )
        nonrefundable_used = min(credit, tl)
        unused = credit - nonrefundable_used
        if num_qualifying_children > 0 and unused > 0:
            if actc_limit_per_child is None:
                raise ValueError(
                    "actc_limit_per_child cannot be None when computing the refundable "
                    "ACTC. Load from tax_law JSON federal.child_tax_credit.refundable_limit."
                )
            # The cap comes from the fetched cache — validate like every other
            # split input: json.loads accepts NaN (bypasses the per-child cap)
            # and a negative value would produce a negative refund.
            try:
                cap_per_child = _coerce_numeric(actc_limit_per_child, default=None)
            except TypeError:
                raise ValueError("actc_limit_per_child must be numeric, got bool")
            if cap_per_child is None or not math.isfinite(cap_per_child) or cap_per_child < 0:
                raise ValueError(
                    "actc_limit_per_child must be a finite non-negative number "
                    f"(got {actc_limit_per_child!r}). Check tax_law JSON "
                    "federal.child_tax_credit.refundable_limit."
                )
            refundable_cap = num_qualifying_children * cap_per_child
            ei_limit = ACTC_EARNED_INCOME_RATE * max(0.0, ei - ACTC_EARNED_INCOME_FLOOR)
            potential = min(unused, refundable_cap)
            refundable_actc = min(potential, ei_limit)
            # With 3+ children the SS-tax alternative can lift the ACTC above the
            # 15% earned-income formula — not modeled, may understate.
            ss_alternative_flag = num_qualifying_children >= 3 and ei_limit < potential
        else:
            refundable_actc = 0.0

    return {
        "num_children": num_qualifying_children,
        "credit_per_child": credit_per_child,
        "full_credit": round(full_credit, 2),
        "num_other_dependents": num_other_dependents,
        "odc_full": round(odc_full, 2),
        "combined_full": round(combined_full, 2),
        "agi": round(agi, 2),
        "phase_out_start": phase_out_start,
        "phase_out_reduction": round(reduction, 2),
        "credit_allowed": round(credit, 2),
        "nonrefundable_used": round(nonrefundable_used, 2) if nonrefundable_used is not None else None,
        "refundable_actc": round(refundable_actc, 2) if refundable_actc is not None else None,
        "actc_3plus_ss_alternative_not_modeled": ss_alternative_flag,
    }


def net_capital_gains(net_st: float, net_lt: float) -> "tuple[float, float]":
    """Net Schedule D short- and long-term results, preserving rate character.

    Returns (capital_gains_input, ordinary_short_term_gain):
    - net loss overall → (combined_loss, 0): routed through capital_gains so the
      annual loss cap applies (a loss is never ordinary uncapped income).
    - both gains → (net_lt, net_st): LT preferential, ST ordinary.
    - mixed signs, net gain → the surviving gain keeps the character of the larger
      side: ST-gain-survives → (0, combined); LT-gain-survives → (combined, 0).

    Shared by scenario.py (baseline extraction), loss_harvest.py (post-harvest
    netting), and projection (ST/LT forecast split) so every consumer applies
    identical character preservation.
    """
    combined = net_st + net_lt
    if combined <= 0:
        return combined, 0.0
    if net_st >= 0 and net_lt >= 0:
        return net_lt, net_st
    if net_lt < 0:  # long-term loss absorbed by short-term gain → surviving gain is ST
        return 0.0, combined
    return combined, 0.0  # short-term loss absorbed by long-term gain → surviving gain is LT


def capital_loss_carryover(
    net_short_term: float, net_long_term: float, loss_limit: float, taxable_income: float,
) -> tuple[float, float]:
    """Return positive (short-term, long-term) Schedule D loss carryovers.

    Follows the IRS Capital Loss Carryover Worksheet, lines 1–13. Its line 1
    accepts taxable income before the Form 1040 line 15 floor, plus any
    section 151 deduction (the senior deduction, §151(d)(5)(C)), which
    IRC §1212(b)(2)(B) adds back; the caller adds it.
    https://www.irs.gov/instructions/i1040sd
    """
    if not all(math.isfinite(value) for value in (
        net_short_term, net_long_term, loss_limit, taxable_income,
    )) or loss_limit < 0:
        raise ValueError("Capital loss carryover requires finite inputs and a nonnegative loss limit")

    schedule_d_loss = max(0.0, -(net_short_term + net_long_term))
    deduction = min(loss_limit, schedule_d_loss)  # Worksheet line 2.
    used = min(deduction, max(0.0, taxable_income + deduction))  # Line 4.
    short_loss = max(0.0, -net_short_term)  # Line 5.
    long_loss = max(0.0, -net_long_term)  # Line 9.
    short_carryover = max(0.0, short_loss - (used + max(0.0, net_long_term)))
    long_carryover = max(0.0, long_loss - (max(0.0, net_short_term) + max(0.0, used - short_loss)))
    return round(short_carryover, 2), round(long_carryover, 2)


_QBI_MINIMUM_FROM = 2026  # §70105 minimum QBI deduction, OBBBA — TY2026+

# §199A(b)(3)(B) / (e)(2) phase-in range — the band above the threshold over
# which the W-2/UBIA limit phases in and an SSTB phases out. YEAR-DEPENDENT:
# OBBBA §70105 expanded it for TY2026+. Statutory schedule with an optional
# cache override (federal.qbi_phase_in_range), the _resolve_amt_phaseout_rate
# precedent. Only MFJ vs non-MFJ matters (QSS→non-MFJ, like the threshold key).
_QBI_PHASE_IN_RANGE_OBBBA_FROM = 2026
_QBI_PHASE_IN_RANGE_PRE_2026 = {"mfj": 100000.0, "other": 50000.0}
_QBI_PHASE_IN_RANGE_2026 = {"mfj": 150000.0, "other": 75000.0}


def _qbi_phase_in_range(tax_year, is_mfj: bool, override=None) -> float:
    """Resolve the §199A phase-in range: a cache override wins, else the
    statutory schedule by year ($50k/$100k-MFJ ≤2025, $75k/$150k-MFJ TY2026+)."""
    if override is not None:
        if isinstance(override, bool) or not isinstance(override, (int, float)) \
                or not math.isfinite(float(override)) or float(override) <= 0:
            raise ValueError(
                f"qbi_phase_in_range override must be a positive number, got {override!r}")
        return float(override)
    key = "mfj" if is_mfj else "other"
    if isinstance(tax_year, int) and not isinstance(tax_year, bool) \
            and tax_year >= _QBI_PHASE_IN_RANGE_OBBBA_FROM:
        return _QBI_PHASE_IN_RANGE_2026[key]
    return _QBI_PHASE_IN_RANGE_PRE_2026[key]


def compute_form_8995a(
    qbi: float,
    w2_wages: float,
    ubia: float,
    is_sstb: bool,
    taxable_income_before_qbi: float,
    threshold: float,
    phase_in_range: float,
    net_capital_gain: float = 0.0,
    reit_dividends: float = 0.0,
    rate: float = 0.20,
) -> dict:
    """Form 8995-A QBI deduction with the §199A(b)(2) W-2-wage/UBIA limitation
    and the §199A(d)(3) SSTB phase-out, for ONE qualified trade or business (N2).

    Inputs are keyed at the TRADE-OR-BUSINESS level — §199A limits apply per
    trade; a single K-1 can report multiple trades whose combination requires a
    Reg. §1.199A-4 aggregation election (its own tests). v1 models one trade (or
    a caller-aggregated combined figure); pass one trade at a time otherwise.

    Regimes (`excess = TI − threshold`, `ratio = min(1, excess/range)`):
      - excess ≤ 0 → 20% of QBI (no limit; caller usually uses the simplified path).
      - excess ≥ range (ratio 1): SSTB → $0; non-SSTB → min(20%QBI, wage/UBIA limit).
      - within range: non-SSTB → 20%QBI reduced by (20%QBI − limit) × ratio; SSTB →
        reduce QBI/wages/UBIA by (1 − ratio) FIRST (Schedule A), then the same
        within-range formula (the double haircut).
    Wage/UBIA limit = max(50% W-2 wages, 25% W-2 wages + 2.5% UBIA).
    The §199A(a) overall cap (20% × (TI − net capital gain)) applies to the sum.

    Verified vs IRS Form 8995-A instructions + §199A(b)(2)/(3), §199A(d)(3).
    """
    if not isinstance(is_sstb, bool):
        raise ValueError(f"is_sstb must be a bool, got {is_sstb!r}")
    # QBI may be NEGATIVE (a qualified business loss): accept it and FLOOR the
    # component at 0 — the loss is carried forward (handled by the caller's
    # loss_carryforward), never a hard error. _sched_a_amount would wrongly
    # reject a loss, crashing an over-threshold filer whose trade ran a loss.
    q = max(0.0, _f2210_amount(qbi, "qbi", allow_negative=True))
    w = _sched_a_amount(w2_wages, "w2_wages")
    u = _sched_a_amount(ubia, "ubia")
    ti = _sched_a_amount(taxable_income_before_qbi, "taxable_income_before_qbi")
    thr = _sched_a_amount(threshold, "threshold")
    rng = _sched_a_amount(phase_in_range, "phase_in_range")
    ncg = _sched_a_amount(net_capital_gain, "net_capital_gain")
    reit = _sched_a_amount(reit_dividends, "reit_dividends")
    if isinstance(rate, bool) or not isinstance(rate, (int, float)) \
            or not math.isfinite(float(rate)) or not (0 < float(rate) <= 1):
        raise ValueError(f"rate must be a finite fraction in (0, 1], got {rate!r}")
    rate = float(rate)
    if rng <= 0:
        raise ValueError("phase_in_range must be positive")

    excess = max(0.0, ti - thr)
    ratio = min(1.0, excess / rng) if excess > 0 else 0.0
    applicable_pct = None

    def _wage_limit(wages, ubia_):
        return max(0.5 * wages, 0.25 * wages + 0.025 * ubia_)

    if excess <= 0:
        qbi_component = rate * q
        wage_ubia_limit = None
        regime = "below_threshold"
    elif is_sstb and ratio >= 1.0:
        qbi_component = 0.0
        wage_ubia_limit = 0.0
        regime = "sstb_fully_excluded"
    else:
        eff_q, eff_w, eff_u = q, w, u
        if is_sstb:  # 0 < ratio < 1 — Schedule A applicable-% haircut first
            applicable_pct = 1.0 - ratio
            eff_q, eff_w, eff_u = q * applicable_pct, w * applicable_pct, u * applicable_pct
        tentative = rate * eff_q
        wage_ubia_limit = _wage_limit(eff_w, eff_u)
        if ratio >= 1.0:  # non-SSTB above the range: full wage/UBIA limit
            qbi_component = min(tentative, wage_ubia_limit)
            regime = "wage_ubia_limited"
        else:  # within the range: the limit phases in proportionally
            reduction = max(0.0, tentative - wage_ubia_limit) * ratio
            qbi_component = tentative - reduction
            regime = "sstb_phase_in" if is_sstb else "phase_in"

    reit_component = round(rate * reit, 2)
    total = round(qbi_component + reit_component, 2)
    overall_cap = round(rate * max(0.0, ti - ncg), 2)
    deduction = min(total, overall_cap)
    income_limited = total > overall_cap

    notes = [
        "Form 8995-A: models ONE qualified trade or business (§199A limits are "
        "per-trade). Multiple un-aggregated trades are NOT combined here — run "
        "per trade or make the Reg. §1.199A-4 aggregation election and pass the "
        "combined QBI / W-2 wages / UBIA. Patron reduction (§199A(b)(7)) and "
        "§199A(g) DPAD not modeled.",
    ]
    if is_sstb and excess > 0:
        notes.append(
            "SSTB: fully qualified below the threshold, phased out across the "
            "range, and $0 above threshold + range. is_sstb is an attested fact "
            "— a wrong False on an actual SSTB overstates the deduction.")

    return {
        "qbi_component": round(qbi_component, 2),
        "wage_ubia_limit": round(wage_ubia_limit, 2) if wage_ubia_limit is not None else None,
        "reit_component": reit_component,
        "overall_cap": overall_cap,
        "income_limited": income_limited,
        "deduction": round(deduction, 2),
        "regime": regime,
        "ratio": round(ratio, 6),
        "applicable_percentage": round(applicable_pct, 6) if applicable_pct is not None else None,
        "is_sstb": is_sstb,
        "notes": notes,
    }


def compute_qbi_deduction(
    qbi_income: float,
    reit_dividends: float,
    rate: float = 0.20,
    taxable_income_before_qbi: float = None,
    net_capital_gain: float = None,
    threshold: "float | None" = None,
    tax_year: int = None,
    qbi_minimum: dict = None,
    active_qualified_trade: bool = False,
    half_se_tax: float = 0.0,
    se_health_insurance: float = 0.0,
    se_retirement: float = 0.0,
    w2_wages: float = None,
    ubia: float = None,
    is_sstb: bool = None,
    filing_status: str = None,
    phase_in_range: float = None,
) -> dict:
    """Compute QBI deduction (Form 8995 simplified, or Form 8995-A when over the
    §199A threshold and the trade's W-2 wages / UBIA / SSTB status are supplied).

    Applies the Form 8995 OVERALL cap (lines 11-14): the deduction cannot exceed
    rate x (taxable income before QBI - net capital gain). This cap is on the
    simplified 8995 itself, not just 8995-A — omitting it overstates the deduction
    (understates tax) whenever business income is large relative to taxable income
    (retiree with a side business, loss-heavy year, large itemized/standard
    deduction).

    QBI base netting (§199A(c)(4) / Reg. §1.199A-3(b)(1)(vi) / Form 8995 line 1):
    qualified business income is REDUCED by the deductions attributable to the
    trade or business — the deductible half of SE tax, the SE health-insurance
    deduction, and SE retirement-plan (SEP/SIMPLE/qualified) contributions. These
    are the `half_se_tax` / `se_health_insurance` / `se_retirement` args (each the
    portion attributable to the qualifying trade); their sum is subtracted from
    `qbi_income` BEFORE the 20% is taken. Omitting them overstates QBI and the
    deduction (understates tax). They default to 0 for backward compatibility, so
    a caller that already nets QBI, or has no SE activity, is unaffected.

    Args:
        qbi_income: Qualified business income (can be negative = loss), BEFORE the
            §1.199A-3(b)(1)(vi) SE-deduction netting (pass the SE deductions
            separately via the three args below; do not pre-net them here).
        reit_dividends: Section 199A REIT dividends.
        rate: QBI deduction rate (default 20%).
        half_se_tax: Deductible half of SE tax attributable to the trade
            (Schedule 1 line 15 portion). Reduces QBI. Non-negative.
        se_health_insurance: SE health-insurance deduction attributable to the
            trade (Schedule 1 line 17 portion). Reduces QBI. Non-negative.
        se_retirement: SE retirement-plan (SEP/SIMPLE/qualified) contribution
            deduction attributable to the trade (Schedule 1 line 16 portion).
            Reduces QBI. Non-negative.
        taxable_income_before_qbi: Taxable income computed WITHOUT the QBI
            deduction (AGI - deductions, floored at 0). When None the overall cap
            is SKIPPED (legacy behavior) and `income_cap_applied` is False — the
            result may overstate the deduction, so callers should pass it.
        net_capital_gain: Form 8995 line 12 — qualified dividends + net LTCG
            (never negative). Defaults to 0 when omitted while the cap is active.
        threshold: Section 199A taxable-income threshold for the filing status
            (tax_law federal.qbi_threshold, keyed single/mfj). Above it the
            W-2-wage/UBIA and SSTB limits of Form 8995-A apply, which this
            simplified function does NOT model — the result is flagged
            `over_threshold` and may OVERSTATE the deduction (an SSTB should
            phase to zero). None skips the check (`over_threshold` = None).

    Returns:
        Dict with QBI deduction, the cap, and the over-threshold flag.

    Raises:
        ValueError: If any parameter is None where required, non-finite, or invalid.
    """
    if qbi_income is None:
        raise ValueError("qbi_income cannot be None. Check Schedule C / Form 8995.")
    if reit_dividends is None:
        raise ValueError("reit_dividends cannot be None. Pass 0 if no REIT dividends. Check 1099-DIV.")
    if rate is None:
        raise ValueError("QBI deduction rate not loaded from tax_law JSON.")
    if reit_dividends < 0:
        raise ValueError(
            f"reit_dividends cannot be negative (got {reit_dividends}). "
            "REIT dividends from 1099-DIV are always non-negative."
        )

    # §199A(c)(4) / Reg. §1.199A-3(b)(1)(vi): net QBI down by the deductions
    # attributable to the trade (½ SE tax, SE health insurance, SE retirement).
    # Each must be a finite, non-negative number (they are deductions — they can
    # only REDUCE QBI). In practice these stay below QBI (SEHI/retirement are
    # limited to net SE earnings), but the netting is left natural: if they were
    # to exceed QBI the excess becomes a qualified-business-loss carryforward.
    se_reductions = 0.0
    for _name, _val in (("half_se_tax", half_se_tax),
                        ("se_health_insurance", se_health_insurance),
                        ("se_retirement", se_retirement)):
        if isinstance(_val, bool):
            raise ValueError(
                f"{_name} must be a finite number, got {_val!r}")
        _v = _coerce_numeric(_val, default=None)
        if _v is None or not math.isfinite(_v):
            raise ValueError(
                f"{_name} must be a finite number, got {_val!r}")
        if _v < 0:
            raise ValueError(
                f"{_name} cannot be negative (got {_v}) — it is a deduction that "
                "reduces QBI per Reg. §1.199A-3(b)(1)(vi).")
        se_reductions += _v
    se_reductions = round(se_reductions, 2)
    qbi_income_net = qbi_income - se_reductions

    qbi_component = max(0, qbi_income_net * rate)
    loss_carryforward = min(0, qbi_income_net)

    # Form 8995-A (N2): when the filer is OVER the §199A threshold AND the
    # trade's W-2 wages / UBIA / SSTB status are supplied, replace the simplified
    # 20%-of-QBI component with the wage/UBIA-limited (and SSTB-phased) component.
    # Needs taxable income + threshold; absent the wage inputs, the simplified
    # path + the `over_threshold` warning below is kept (backward compatible).
    form_8995a = None
    if (threshold is not None and taxable_income_before_qbi is not None
            and w2_wages is not None and ubia is not None and is_sstb is not None
            and qbi_income_net > 0):  # a QBI loss → 0 component (simplified path)
        _thr8995 = _coerce_numeric(threshold, default=None)
        _ti8995 = _coerce_numeric(taxable_income_before_qbi, default=None)
        if _thr8995 is not None and _ti8995 is not None \
                and math.isfinite(_thr8995) and math.isfinite(_ti8995) \
                and _ti8995 > _thr8995:
            # ABOVE the threshold the status changes the answer: §199A's
            # phase-in range for MFJ is double every other status's, so a
            # missing one silently took the narrower band and HALVED the
            # deduction — $6,666.67 where an MFJ filer is owed $13,333.33,
            # with `form_8995a_applied` reporting True and no warning. That
            # under-states a deduction on a FILED return, so it STOPS
            # (AGENTS.md §2 as amended by Q8: a fallback may degrade only when
            # the output is advisory AND it under-states). Below the threshold
            # the deduction is 20% for every status and this branch is not
            # reached, so nothing is refused where nothing can differ.
            if filing_status is None and phase_in_range is None:
                raise ValueError(
                    "filing_status is required once taxable income exceeds the "
                    f"§199A threshold (${_thr8995:,.2f}): the phase-in range "
                    "for MFJ is double every other status's, so assuming one "
                    "halves or doubles the deduction. Pass it from "
                    "result.json meta.filing_status.")
            rng = phase_in_range if phase_in_range is not None \
                else _qbi_phase_in_range(tax_year, _normalize_filing_status(filing_status) == "MFJ")
            form_8995a = compute_form_8995a(
                qbi=qbi_income_net, w2_wages=w2_wages, ubia=ubia, is_sstb=is_sstb,
                taxable_income_before_qbi=_ti8995, threshold=_thr8995,
                phase_in_range=rng,
                net_capital_gain=net_capital_gain if net_capital_gain is not None else 0.0,
                reit_dividends=0.0, rate=rate)
            qbi_component = form_8995a["qbi_component"]

    reit_component = round(reit_dividends * rate, 2)
    total_deduction = qbi_component + reit_component

    income_cap = None
    income_limited = False
    if taxable_income_before_qbi is not None:
        ti = _coerce_numeric(taxable_income_before_qbi, default=None)
        ncg = _coerce_numeric(net_capital_gain if net_capital_gain is not None else 0, default=None)
        if ti is None or ncg is None or not math.isfinite(ti) or not math.isfinite(ncg):
            raise ValueError(
                "taxable_income_before_qbi and net_capital_gain must be finite numbers"
            )
        if ti < 0 or ncg < 0:
            raise ValueError(
                "taxable_income_before_qbi and net_capital_gain cannot be negative "
                f"(got {ti}, {ncg}) — both are floored at 0 upstream."
            )
        # Form 8995 line 13 = taxable income - net capital gain; line 14 = 20% of that
        income_cap = max(0.0, (ti - ncg) * rate)
        if total_deduction > income_cap:
            total_deduction = income_cap
            income_limited = True

    # §70105 minimum QBI deduction (OBBBA, TY2026+): a taxpayer whose ACTIVE
    # qualified-trade QBI is at/above the income threshold gets AT LEAST the
    # indexed minimum, even if 20% of QBI (post-cap) is smaller. Taxpayer-
    # favorable, so it DEGRADES (no floor + note) when the cache is unfetched —
    # an indexed figure is never guessed. Requires the active-trade attestation
    # (a passive/portfolio activity does not qualify).
    if not isinstance(active_qualified_trade, bool):
        raise ValueError(
            f"active_qualified_trade must be a bool, got {active_qualified_trade!r}")
    # An SSTB above the §199A phase-out is NOT a qualified trade at all, so the
    # §70105 "active qualified trade" minimum cannot resurrect its $0 deduction.
    _sstb_excluded = form_8995a is not None and form_8995a["regime"] == "sstb_fully_excluded"
    qbi_minimum_applied = False
    qbi_minimum_amount = 0.0
    qbi_minimum_note = None
    if (isinstance(tax_year, int) and not isinstance(tax_year, bool)
            and tax_year >= _QBI_MINIMUM_FROM
            and active_qualified_trade and qbi_income_net > 0
            and not _sstb_excluded):
        if isinstance(qbi_minimum, dict) \
                and qbi_minimum.get("income_threshold") is not None \
                and qbi_minimum.get("amount") is not None:
            inc_thr = _sched_a_amount(
                qbi_minimum["income_threshold"], "qbi_minimum.income_threshold")
            floor = _sched_a_amount(qbi_minimum["amount"], "qbi_minimum.amount")
            # §199A(d)(3)(A)(ii): inside the phase-in range only the applicable
            # percentage of a specified service trade's income is QBI at all.
            share = (form_8995a or {}).get("applicable_percentage")
            if qbi_income_net * (1 if share is None else share) >= inc_thr:
                qbi_minimum_amount = floor
            if total_deduction < qbi_minimum_amount:
                # §199A(i)(1): the GREATER of the deduction under subsection (a),
                # its (a)(2) income limitation included, and the minimum. The
                # TY2026 drafts read the same: Form 8995 line 17 is the greater
                # of line 15 and line 16, and line 16 has no limitation.
                total_deduction = floor
                qbi_minimum_applied = True
        else:
            qbi_minimum_note = (
                "§70105 minimum QBI deduction (TY2026+) NOT applied — "
                "federal.qbi_minimum is unfetched; the deduction may be "
                "understated for a small active qualified trade. Fetch the cache "
                "to enable the minimum.")

    over_threshold = None
    if threshold is not None:
        thr = _coerce_numeric(threshold, default=None)
        if thr is None or not math.isfinite(thr):
            raise ValueError("threshold must be a finite number when provided")
        if taxable_income_before_qbi is None:
            raise ValueError(
                "threshold check requires taxable_income_before_qbi — pass both."
            )
        over_threshold = ti > thr

    result = {
        "qbi_income": round(qbi_income_net, 2),
        "qbi_income_before_se_deductions": round(qbi_income, 2),
        "se_deductions_attributable": se_reductions,
        "qbi_component": round(qbi_component, 2),
        "reit_dividends": round(reit_dividends, 2),
        "reit_component": round(reit_component, 2),
        "total_deduction": round(total_deduction, 2),
        "loss_carryforward": round(loss_carryforward, 2),
        "income_cap_applied": taxable_income_before_qbi is not None,
        "income_cap": round(income_cap, 2) if income_cap is not None else None,
        "income_limited": income_limited,
        "over_threshold": over_threshold,
        "qbi_minimum_applied": qbi_minimum_applied,
        "qbi_minimum_amount": round(qbi_minimum_amount, 2),
    }
    if qbi_minimum_note:
        result["qbi_minimum_note"] = qbi_minimum_note
    if form_8995a is not None:
        # 8995-A was computed — expose its detail and DO NOT emit the
        # unmodeled-limit warning (the limit is now modeled).
        result["form_8995a"] = form_8995a
        result["form_8995a_applied"] = True
    elif over_threshold:
        result["warning"] = (
            "Taxable income exceeds the Section 199A threshold: Form 8995-A "
            "W-2-wage/UBIA limits and the SSTB phase-out apply but are NOT modeled "
            "here — the deduction may be overstated (an SSTB phases to $0). Supply "
            "the trade's W-2 wages, UBIA, and SSTB status to compute the limit, "
            "or verify against Form 8995-A."
        )
    return result


# Social Security Benefits Worksheet base amounts (IRC §86) — statutory-fixed
# and UNINDEXED since 1984/1993, so they are structural constants, not tax_law
# cache fields. Keyed by treatment: MFS-lived-with-spouse has a $0 base and its
# own 85% shortcut path.
_SS_BASE_AMOUNT = {"single": 25000.0, "mfj": 32000.0}
_SS_SECOND_THRESHOLD = {"single": 34000.0, "mfj": 44000.0}


def compute_taxable_ss(
    ss_benefits: float,
    other_income: float,
    tax_exempt_interest: float = None,
    adjustments: float = 0.0,
    filing_status: str = None,
    lived_apart_from_spouse_all_year: bool = None,
    lump_sum_prior_year_benefits: float = 0.0,
    excluded_income_addbacks: float = 0.0,
) -> dict:
    """Taxable Social Security benefits — the 1040 line 6b worksheet (Pub 915).

    Args:
        ss_benefits: Total benefits, SSA-1099 box 5 (both spouses combined on
            a joint return). Negative net benefits → $0 taxable.
        other_income: All other income that lands on the 1040 EXCEPT the SS
            benefits themselves (lines 1z, 2b, 3b, 4b, 5b, 7, 8).
        tax_exempt_interest: Line 2a — counts toward provisional income even
            though it is not taxed (the classic muni-bond surprise). REQUIRED:
            pass an explicit 0 when there is no line 2a amount — a silent 0
            default would let an accidental omission understate line 6b for
            exactly the taxpayers the input exists for.
        adjustments: Schedule 1 lines 11 through 20, 23 and 25 (worksheet
            line 6). Student loan interest (line 21) is not one of them.
        filing_status: Single/MFJ/MFS/HoH/QSS (case-insensitive; value-
            validated). REQUIRED — no default: silently assuming MFJ would
            report $0 taxable for a Single/HoH/QSS filer with provisional
            income between the $25K and $32K bases (fail closed, like every
            other load-bearing tax fact).
        excluded_income_addbacks: Pub 915 Worksheet 1 line-5-region add-backs
            that re-enter provisional income even though excluded from the
            1040: Form 2555 foreign earned income/housing exclusions, excluded
            adoption benefits (Form 8839), Form 8815 excluded Series EE/I
            savings-bond interest (the worksheet uses Schedule B line 2, not
            the post-exclusion 1040 line 2b), and excluded U.S.-territory
            income. Omitting these for an affected taxpayer UNDERSTATES
            line 6b.
        lived_apart_from_spouse_all_year: REQUIRED for MFS (hard error when
            None) — it selects between the Single-style worksheet (lived apart
            all year) and the $0-base 85% path (lived together at any point).
            Same load-bearing-flag rule as the retirement dashboard.
        lump_sum_prior_year_benefits: The portion of box 5 paid FOR AN EARLIER
            year (SSA-1099 "paid in {year} for {prior year}" boxes). The Pub
            915 lump-sum election (Worksheets 2-4, the line 6c checkbox) can
            only LOWER taxable benefits and is NOT modeled — when this is > 0
            the result carries `lump_sum_election_available` + a warning that
            the regular-worksheet figure is an UPPER BOUND to verify in tax
            software. The amount is already inside ss_benefits; it changes
            nothing numerically here.

    Returns:
        Dict with the worksheet lines: provisional_income, base_amount,
        taxable_ss (→ 1040 line 6b), taxable_fraction, and the path taken.

    Raises:
        ValueError: On non-finite/negative-where-invalid inputs, a
            non-canonical filing status, or MFS without the lived-apart flag.
    """
    if tax_exempt_interest is None:
        raise ValueError(
            "tax_exempt_interest is required — pass 1040 line 2a, or an "
            "explicit 0 when there is none. Munis raise provisional income "
            "even though untaxed; a silent default would understate line 6b."
        )
    try:
        benefits = _coerce_numeric(ss_benefits, default=None)
        other = _coerce_numeric(other_income, default=None)
        tei = _coerce_numeric(tax_exempt_interest, default=None)
        adj = _coerce_numeric(adjustments, default=None)
        lump = _coerce_numeric(lump_sum_prior_year_benefits, default=None)
        addbacks = _coerce_numeric(excluded_income_addbacks, default=None)
    except TypeError:
        raise ValueError("compute_taxable_ss inputs must be numeric, got bool")
    if None in (benefits, other, tei, adj, lump, addbacks) or not all(
        math.isfinite(x) for x in (benefits, other, tei, adj, lump, addbacks)
    ):
        raise ValueError("compute_taxable_ss inputs must be finite numbers")
    if tei < 0 or adj < 0 or lump < 0 or addbacks < 0:
        raise ValueError(
            "tax_exempt_interest, adjustments, lump_sum_prior_year_benefits, "
            "and excluded_income_addbacks cannot be negative"
        )
    if filing_status is None:
        raise ValueError(
            "filing_status is required (Single/MFJ/MFS/HoH/QSS) — silently "
            "defaulting would apply the wrong base amount and can report $0 "
            "taxable for a Single filer between the $25K and $32K bases."
        )

    def _with_lump_sum_flag(result: dict) -> dict:
        result["lump_sum_election_available"] = lump > 0
        if lump > 0:
            result["warning"] = (
                "Box 5 includes benefits paid for an earlier year: the Pub 915 "
                "lump-sum election (Worksheets 2-4, line 6c) can only LOWER "
                "taxable benefits and is NOT modeled — this regular-worksheet "
                "figure is an UPPER BOUND. Verify the election in tax software "
                "before filing."
            )
        return result

    fs = _normalize_filing_status(filing_status)
    if fs == "MFS":
        if lived_apart_from_spouse_all_year is None:
            raise ValueError(
                "MFS requires lived_apart_from_spouse_all_year (true/false) — "
                "it decides between the Single-style worksheet and the "
                "$0-base 85% path. Set flags.lived_apart_from_spouse_all_year."
            )
        if not isinstance(lived_apart_from_spouse_all_year, bool):
            raise ValueError("lived_apart_from_spouse_all_year must be a bool")

    if benefits <= 0:
        return _with_lump_sum_flag({
            "ss_benefits": round(max(benefits, 0.0), 2), "provisional_income": 0.0,
            "base_amount": None, "taxable_ss": 0.0, "taxable_fraction": 0.0,
            "path": "no_benefits",
        })

    half_benefits = benefits / 2.0
    provisional = half_benefits + other + tei + addbacks - adj

    if fs == "MFS" and lived_apart_from_spouse_all_year is False:
        # Lived with spouse at any point: base is $0 — taxable is the lesser
        # of 85% of provisional income and 85% of benefits.
        taxable = max(0.0, min(0.85 * provisional, 0.85 * benefits))
        return _with_lump_sum_flag({
            "ss_benefits": round(benefits, 2),
            "provisional_income": round(provisional, 2),
            "base_amount": 0.0,
            "taxable_ss": round(taxable, 2),
            "taxable_fraction": round(taxable / benefits, 4),
            "path": "mfs_lived_together_85pct",
        })

    # Pub 915 groups QSS with Single/HoH at the $25,000 base and $9,000 tier
    # span — ONLY MFJ gets $32,000/$12,000 (and MFS-lived-apart also uses the
    # single base). QSS-as-joint here would wrongly report $0 taxable for
    # provisional income between $25K and $32K.
    key = "mfj" if fs == "MFJ" else "single"
    base = _SS_BASE_AMOUNT[key]
    second = _SS_SECOND_THRESHOLD[key]

    if provisional <= base:
        taxable = 0.0
    else:
        excess = provisional - base  # worksheet line 8
        tier1_span = second - base  # line 9 ($9,000 / $12,000)
        over_second = max(0.0, excess - tier1_span)  # line 10
        tier1 = min(excess, tier1_span)  # line 11
        taxable = min(
            min(half_benefits, tier1 / 2.0) + 0.85 * over_second,  # line 15
            0.85 * benefits,  # line 16 cap
        )
    return _with_lump_sum_flag({
        "ss_benefits": round(benefits, 2),
        "provisional_income": round(provisional, 2),
        "base_amount": base,
        "taxable_ss": round(taxable, 2),
        "taxable_fraction": round(taxable / benefits, 4),
        "path": "worksheet",
    })


_SS_WORKSHEET_INPUTS = frozenset({
    "ss_benefits", "other_income", "tax_exempt_interest", "adjustments", "filing_status", "lived_apart_from_spouse_all_year",
    "lump_sum_prior_year_benefits", "excluded_income_addbacks"})
_LINES_IN_PROVISIONAL_INCOME = ("line_1z_total_wages", "line_2b_taxable_interest", "line_3b_ordinary_dividends", "line_4b_taxable_ira",
                                "line_5b_taxable_pensions", "line_7_capital_gain", "line_8_schedule1_other")


def benefits_worksheet_problem(result: dict, adjustments: float, filing_status: "str | None", tax_year: object, tolerance: float) -> str:
    """Why `social_security_worksheet` does not give line 6b of this return, "" when it does.

    `adjustments`: what the worksheet takes off, `material_evidence.worksheet_adjustments`."""
    status = _normalize_filing_status(filing_status)
    evidence, form = result.get("social_security_worksheet") or {}, result.get("form_1040") or {}
    sheet = evidence.get("inputs")
    if not isinstance(sheet, dict) or set(sheet) != _SS_WORKSHEET_INPUTS:
        return (f"social_security_worksheet.inputs needs every original worksheet input, and no other: {', '.join(sorted(_SS_WORKSHEET_INPUTS))}. "
                "Write 0 for an amount that is zero.")
    if type(evidence.get("tax_year")) is not int or evidence["tax_year"] != tax_year:
        return "social_security_worksheet.tax_year is not the year of this return. Work the worksheet of its own year."
    try:
        same_status = _normalize_filing_status(sheet["filing_status"]) == status
    except (ValueError, TypeError, AttributeError):
        same_status = False
    if not same_status:
        return "social_security_worksheet.inputs.filing_status is not the filing status of this return."
    computed = compute_taxable_ss(**sheet)["taxable_ss"]

    def line(name: str) -> float:
        return _coerce_numeric(form.get(name), default=0.0)
    for name, on_the_return, where in (
            ("ss_benefits", line("line_6a_social_security"), "line 6a"),
            ("other_income", sum(map(line, _LINES_IN_PROVISIONAL_INCOME)), "lines 1z, 2b, 3b, 4b, 5b, 7 and 8"),
            ("tax_exempt_interest", line("line_2a_tax_exempt_interest"), "line 2a"),
            ("adjustments", adjustments, "line 10 without the student loan interest, which is line 21 in schedule_1_support.rows")):
        if abs(_coerce_numeric(sheet[name], default=0.0) - on_the_return) > tolerance:
            return (f"social_security_worksheet.inputs.{name} is {sheet[name]:,.2f}, and this return has {on_the_return:,.2f} ({where}). "
                    "Work the worksheet again with compute_taxable_ss.")
    if abs(computed - line("line_6b_taxable_ss")) > tolerance:
        return (f"form_1040.line_6b_taxable_ss is {line('line_6b_taxable_ss'):,.2f}, and the recorded worksheet gives {computed:,.2f}. "
                "Correct the one that is wrong.")
    return ""


def compute_excess_ss_withholding(
    withheld_by_employer: list,
    ss_wages_by_employer: list,
    ss_wage_base: float,
    employee_rate: float = 0.062,
) -> dict:
    """Excess Social Security withholding credit (Schedule 3 line 11).

    PER PERSON: each spouse's employers are evaluated separately — never pool
    a couple's Box 4 amounts. The credit exists only for the MULTI-employer
    case, and per IRS Topic 608 the amount any INDIVIDUAL employer withheld
    beyond what that employer's SS wages support (min(Box 3, base) × 6.2%) is
    an employer error recovered from that employer (or Form 843) — reported as
    employer_error_amount, never credited. Wages are REQUIRED: withholding
    alone can exceed the annual max on below-base wages (employer rate error)
    with no creditable excess at all.

    NOT MODELED — Tier 1 RRTA: Topic 608 also credits excess tier 1 railroad
    retirement tax (and combined SS + tier 1 RRTA over the wage base) on
    Schedule 3 line 11. This function accepts only SS Box 4/Box 3+7 figures —
    a taxpayer with a railroad employer must compute the line 11 amount per
    Topic 608 by hand; feeding only the SS amounts here UNDERSTATES the credit
    for that (rare, out-of-persona) case.

    Args:
        withheld_by_employer: One SS-tax figure (W-2 Box 4) per employer for
            ONE person.
        ss_wages_by_employer: The matching SS wages per employer — W-2 **Box 3
            PLUS Box 7 (Social Security tips)**, since Box 4 withholding covers
            both — parallel to withheld_by_employer (lengths must match).
            Passing Box 3 alone misclassifies a tipped employee's correct
            withholding as employer error and understates the credit.
        ss_wage_base: The year's SS wage base (tax_law federal.social_security
            .wage_base) — hard error when None (unfetched cache must not
            silently compute a $0 maximum).
        employee_rate: Employee SS rate (0.062).

    Returns:
        Dict with max_ss_tax, total_withheld, excess_credit (Schedule 3 line
        11), employer_error_amount + employer_over_withheld (recover from the
        employer, not the return).
    """
    if ss_wage_base is None:
        raise ValueError(
            "ss_wage_base cannot be None. Load from tax_law JSON "
            "federal.social_security.wage_base."
        )
    try:
        base = _coerce_numeric(ss_wage_base, default=None)
        rate = _coerce_numeric(employee_rate, default=None)
    except TypeError:
        raise ValueError("ss_wage_base/employee_rate must be numeric, got bool")
    if None in (base, rate) or not all(math.isfinite(x) for x in (base, rate)) \
            or base <= 0 or rate <= 0:
        raise ValueError("ss_wage_base and employee_rate must be finite positive numbers")

    amounts = _validated_withholding_list(withheld_by_employer, "withheld_by_employer")
    wages = _validated_withholding_list(ss_wages_by_employer, "ss_wages_by_employer")
    if len(wages) != len(amounts):
        raise ValueError(
            f"ss_wages_by_employer must parallel withheld_by_employer "
            f"({len(amounts)} employers, got {len(wages)} wage figures)."
        )
    max_ss = round(base * rate, 2)
    total = round(sum(amounts), 2)
    credit, employer_error = _multi_employer_excess(amounts, wages, rate, base)
    return {
        "max_ss_tax": max_ss,
        "total_withheld": total,
        "num_employers": len(amounts),
        "excess_credit": credit,
        "employer_error_amount": employer_error,
        "employer_over_withheld": employer_error > 0,
    }


# Schedule A structural statutory constants (none indexed):
# charitable AGI caps — cash 60% (§170(b)(1)(G), made permanent by OBBBA),
# appreciated property 30%, overall 50% ordering per Pub 526; OBBBA §70425
# 0.5%-of-AGI charitable floor for itemizers from TY2026; acquisition-debt
# limits $750K post-TCJA / $1M for pre-Dec-16-2017 originations (§163(h)(3));
# the SALT cap's amount steps by statute, not by an index (federal/salt.py),
# and is read from federal.salt_cap.
# The medical floor and the appreciated-property cap are in `_shared.py`, not
# because they are less federal but because California conforms to both and
# `compute_ca_itemized` reads them — see that file's note on what belongs there.
_CHARITY_CASH_AGI_CAP = 0.60
_CHARITY_OBBBA_FLOOR_RATE = 0.005
_CHARITY_OBBBA_FLOOR_FROM = 2026
_MORTGAGE_LIMIT_TCJA = 750000.0
_MORTGAGE_LIMIT_GRANDFATHERED = 1000000.0
# OBBBA §70111 (TY2026+): itemized deductions are reduced by 2/37 of the
# lesser of the itemized total or §68(a)(2)'s base, taxable income plus the
# itemized deductions over the start of the 37% bracket (AA34).
_OBBBA_ITEMIZED_HAIRCUT = 2.0 / 37.0
_OBBBA_ITEMIZED_HAIRCUT_FROM = 2026


# §4973 excise tax on excess HSA contributions — statutory 6%, not indexed.
_HSA_EXCISE_RATE = 0.06


def compute_form_8889(
    coverage_type: str,
    eligible_months: int,
    employee_contributions: float,
    employer_contributions: float,
    self_only_limit: float,
    family_limit: float,
    age_55_plus: bool = False,
    catch_up_amount: float = 1000.0,
    last_month_rule: bool = False,
    family_limit_share: float = None,
) -> dict:
    """Form 8889 return-side HSA limit test (N3): the §223(b) contribution limit
    vs actual contributions, the HSA deduction (line 13), and any EXCESS
    contribution + its §4973 6% excise.

    The load-bearing point (bias inversion): on the RETURN side, assuming
    full-year HDHP eligibility when the taxpayer was covered only part of the
    year OVERSTATES the limit and MISSES a real excess + its excise (an
    understatement). So the limit here is computed from the ACTUAL eligible
    MONTHS (§223(b)(1)–(3) monthly limitation), NOT the full annual limit —
    unless the §223(b)(8) last-month rule is attested (eligible on Dec 1 → full
    annual limit, with the testing-period trap flagged). The caller must supply
    `eligible_months` or `last_month_rule`; a full-year filer passes
    `eligible_months=12`.

    Args:
        coverage_type: "self_only" | "family" | "none" (none → $0 limit).
        eligible_months: months (0–12) the taxpayer was an eligible individual
            (HDHP coverage on the FIRST of the month, no disqualifying coverage).
        employee_contributions: contributions the taxpayer made directly (Form
            8889 line 2 — the deductible ones).
        employer_contributions: employer + cafeteria-plan contributions (W-2 box
            12 code W, line 9) — already excluded from income, not deductible.
        self_only_limit / family_limit: the annual §223(b)(2) limits for the year
            (fetched federal.hsa_limits — REQUIRED, indexed, never guessed).
        age_55_plus: the §223(b)(3) $1,000 catch-up (also monthly-prorated).
        last_month_rule: §223(b)(8) — eligible on Dec 1 → treated eligible all
            year (full annual limit). Flags the testing-period trap.
        family_limit_share: for married-both-HDHP with family coverage, the
            portion of the family limit allocated to THIS spouse (a fraction
            0–1). Default None → full family limit (single-HSA-holder case);
            a couple must split it and this is caveated.

    Returns dict: allowed_limit, total_contributions, hsa_deduction (line 13),
    excess_contribution, excise_tax (§4973 6%), excess_employer_taxable, notes.
    """
    ct = (coverage_type or "").strip().lower()
    if ct not in ("self_only", "family", "none"):
        raise ValueError(
            f"coverage_type must be self_only / family / none, got {coverage_type!r}")
    if isinstance(eligible_months, bool) or not isinstance(eligible_months, int) \
            or not (0 <= eligible_months <= 12):
        raise ValueError(
            f"eligible_months must be an int 0–12, got {eligible_months!r}")
    for name, flag in (("age_55_plus", age_55_plus),
                       ("last_month_rule", last_month_rule)):
        if not isinstance(flag, bool):
            raise ValueError(f"{name} must be a bool, got {flag!r}")
    emp = _sched_a_amount(employee_contributions, "employee_contributions")
    er = _sched_a_amount(employer_contributions, "employer_contributions")
    so_limit = _sched_a_amount(self_only_limit, "self_only_limit")
    fam_limit = _sched_a_amount(family_limit, "family_limit")
    catch = _sched_a_amount(catch_up_amount, "catch_up_amount")

    base_annual = {"self_only": so_limit, "family": fam_limit, "none": 0.0}[ct]
    if ct == "family" and family_limit_share is not None:
        share = _sched_a_amount(family_limit_share, "family_limit_share")
        if share > 1:
            raise ValueError(f"family_limit_share must be a fraction ≤ 1, got {share}")
        base_annual = round(base_annual * share, 2)

    notes = []
    if last_month_rule and ct != "none":
        # §223(b)(8): full annual limit regardless of partial-year eligibility.
        allowed_limit = round(base_annual + (catch if age_55_plus else 0.0), 2)
        notes.append(
            "§223(b)(8) last-month rule applied: full annual limit despite "
            "partial-year eligibility. TESTING PERIOD — you must remain an "
            "eligible individual through the last day of the 12th month after "
            "this December, or the excess is included in income + a 10% "
            "additional tax (a separate exposure not computed here).")
    else:
        # Monthly limitation: 1/12 of the annual limit (and catch-up) per
        # eligible month (§223(b)(1)–(3)). A constant coverage type is assumed;
        # a mid-year self↔family change is caveated.
        allowed_limit = round(base_annual * eligible_months / 12.0, 2)
        if age_55_plus:
            allowed_limit = round(allowed_limit + catch * eligible_months / 12.0, 2)
        if 0 < eligible_months < 12:
            notes.append(
                "Partial-year HDHP eligibility: the limit is prorated to "
                f"{eligible_months}/12 (§223(b) monthly limitation). Assumes a "
                "CONSTANT coverage type across the eligible months — a mid-year "
                "self-only↔family change needs the month-by-month worksheet. If "
                "you were eligible on Dec 1, the last-month rule may allow the "
                "FULL annual limit (pass last_month_rule=True).")

    total_contributions = round(emp + er, 2)
    excess_contribution = round(max(0.0, total_contributions - allowed_limit), 2)
    excise_tax = round(_HSA_EXCISE_RATE * excess_contribution, 2)
    # Line 12/13: the deduction is the taxpayer's own contributions, capped at
    # the limit remaining after employer contributions (which are already
    # income-excluded, never deducted).
    limit_after_employer = max(0.0, allowed_limit - er)
    hsa_deduction = round(min(emp, limit_after_employer), 2)
    # Employer contributions ABOVE the limit are taxable income (line 9 excess).
    excess_employer_taxable = round(max(0.0, er - allowed_limit), 2)

    if excess_contribution > 0:
        notes.append(
            f"EXCESS HSA contribution of ${excess_contribution:,.2f}: a §4973 6% "
            f"excise (${excise_tax:,.2f}) applies for EACH year it stays in the "
            "account. Withdraw the excess (plus its earnings) by the return due "
            "date to avoid the excise; otherwise report it on Form 5329.")
    if ct == "family" and family_limit_share is None:
        notes.append(
            "Family coverage: if BOTH spouses have HSAs the family limit must be "
            "SPLIT between them (§223(b)(5)) — pass family_limit_share. This "
            "assumes the full family limit belongs to this person (single HSA "
            "holder).")

    return {
        "allowed_limit": allowed_limit,
        "total_contributions": total_contributions,
        "hsa_deduction": hsa_deduction,
        "excess_contribution": excess_contribution,
        "excise_tax": excise_tax,
        "excess_employer_taxable": excess_employer_taxable,
        "eligible_months": eligible_months,
        "last_month_rule_applied": bool(last_month_rule and ct != "none"),
        "notes": notes,
    }


# §21 child- and dependent-care credit. The statute NAMES every figure and indexes
# none, but it is AMENDED: 2021 had its own rates, and Pub. L. 119-21 changed them
# from 2026. So a year is priced only once somebody has read its Form 2441 instructions.
_DCC_EXPENSE_CAP_ONE = 3000.0        # §21(c)(1) — one qualifying person
_DCC_EXPENSE_CAP_MULTI = 6000.0      # §21(c)(2) — two or more
# §21(a)(2): the percentage falls one point for each step of AGI (or fraction) over
# the start, to the floor. Each phase is (start, step, floor); from 2026 a second one
# follows the first, and a joint return's is longer.
_DCC_TO_2025 = (0.35, ((15000.0, 2000.0, 0.20),))
_DCC_2026_JOINT = (0.50, ((15000.0, 2000.0, 0.35), (150000.0, 4000.0, 0.20)))
_DCC_2026_OTHER = (0.50, ((15000.0, 2000.0, 0.35), (75000.0, 2000.0, 0.20)))
_DCC_REVIEWED_YEARS = range(2022, 2027)
_DCC_DEEMED_MONTHLY_ONE = 250.0      # §21(d)(2) — student/disabled spouse, 1 person
_DCC_DEEMED_MONTHLY_MULTI = 500.0    # two or more


def care_money_limit(tax_year: int) -> float:
    """§129(a)(2)(A), Form 2441 line 21: the care money from a job that stays tax-free. Half on a separate return."""
    return 5000.0 if _dcc_reviewed_year(tax_year) < 2026 else 7500.0


def _dcc_reviewed_year(tax_year) -> int:
    if type(tax_year) is not int or tax_year not in _DCC_REVIEWED_YEARS:
        raise ValueError(
            f"tax_year {tax_year!r}: the §21 rates are reviewed for "
            f"{_DCC_REVIEWED_YEARS[0]}-{_DCC_REVIEWED_YEARS[-1]} only. Read line 8 of that "
            "year's Form 2441 instructions; never reuse another year's rates.")
    return tax_year


def _dcc_applicable_percentage(agi: float, filing_status: str, tax_year: int) -> float:
    """§21(a)(2), Form 2441 line 8. "Joint" is a joint return only: a qualifying
    surviving spouse reads the other column."""
    if _dcc_reviewed_year(tax_year) < 2026:
        rate, phases = _DCC_TO_2025
    else:
        rate, phases = _DCC_2026_JOINT if filing_status == "MFJ" else _DCC_2026_OTHER
    for start, step, floor in phases:
        points = max(0, math.ceil((agi - start) / step))
        rate = max(floor, round(rate - 0.01 * points, 2))
    return rate


def _dcc_income_with_deemed(earned: float, monthly: float, months: int, enough: float, who: str, both: bool = False) -> float:
    """Form 2441 line 4 or 5 of a person who was a student or disabled for some months.

    Each such month counts as `monthly`, or as the pay of that month where it is higher. Two totals of a year bound the sum;
    it is refused only where the difference can change the credit.
    """
    least, highest = max(earned, monthly * months), earned + monthly * months
    if least < min(enough, highest):
        raise ValueError(
            f"The {who} was a student or disabled for {months} months and also earned {earned:,.2f}, and the credit depends on the months of "
            f"that pay. Add it up month by month (Form 2441 instructions, lines 4 and 5): the higher of {monthly:,.0f} and the pay for a "
            f"month as a student or disabled, and the pay for every other month. Pass the sum as {who}_earned_income with "
            f"{who}_student_disabled_months=0" + (
                ". For a month when both spouses were students or disabled only one of them may use that amount: pass as "
                "taxpayer_student_disabled_months only the months that the spouse's sum does not use it for" if both else ""))
    return least


def compute_form_2441(
    qualifying_persons: int,
    qualified_expenses: float,
    taxpayer_earned_income: float,
    agi: float,
    filing_status: str,
    spouse_earned_income: float = None,
    dependent_care_benefits: float = 0.0,
    taxpayer_student_disabled_months: int = 0,
    spouse_student_disabled_months: int = 0,
    lived_apart_exception: bool = False,
    tax_liability: float = None,
    *,
    tax_year: int,
) -> dict:
    """Form 2441 child- and dependent-care credit (§21, N3b). NONREFUNDABLE.

    Credit = applicable_percentage × the SMALLEST of: the qualified care expenses
    that no excluded employer benefit paid (line 30), the §21(c) expense cap
    ($3,000 one qualifying person / $6,000 two+) reduced by those benefits
    (line 29), and the earned income of the taxpayer AND (joint return) the spouse.

    The eligibility GATES are the caller's step-0 (collected by /tax-setup, per
    the capability-registry invariant): a qualifying person (§21(b)(1) — under
    13, or incapable of self-care, meeting the relationship/residency tests),
    the §21(d) work-related-expense rule (both spouses working / looking for
    work / full-time students), and provider name/TIN due diligence. This
    function computes the credit GIVEN those facts; it does not re-test them.

    Args:
        qualifying_persons: count of qualifying persons (drives the expense cap
            and the deemed-income amount). 0 → no credit.
        qualified_expenses: ALL work-related care expenses paid for qualifying
            persons, with those that the employer's benefits paid or paid back.
        taxpayer_earned_income / spouse_earned_income: §21(d) earned income.
            spouse_earned_income None for an unmarried filer (no spouse limit);
            on a separate return it limits nothing (line 5 repeats line 4).
        agi: AGI for the §21(a)(2) applicable percentage.
        dependent_care_benefits: the EXCLUDED employer DCB (Form 2441 Part III
            result) — reduces the expense cap and the expenses. The year's
            exclusion limit and any taxable excess are the caller's Part III
            (caveated).
        taxpayer_student_disabled_months / spouse_student_disabled_months:
            §21(d)(2) — a spouse who is a full-time student or incapable of
            self-care is deemed to have $250/mo (1 person) or $500/mo (2+) of
            earned income. Only ONE spouse may use deemed income for a month
            both qualify, so when BOTH are flagged the deemed amount is applied
            to the SPOUSE only (never overstates). The rule works month by month:
            pay beside such months is refused where the year's total cannot give
            the credit.
        lived_apart_exception: §21(e)(2)/(e)(4) — an MFS filer is denied the
            credit UNLESS legally separated or living apart from the spouse the
            last 6 months while maintaining the household. Default False → an
            MFS filer gets $0.
        tax_liability: when supplied, the nonrefundable credit is capped at it.
        tax_year: the covered year. The rates changed in 2026; a year outside the
            reviewed ones is refused.

    Returns dict: credit, applicable_percentage, expense_cap_after_dcb,
    expenses_after_dcb, earned_income_limit, qualified_expenses_used, disallowed_mfs, notes,
    and the inputs, with which the tie-out works the form again.
    """
    inputs = dict(locals())
    fs = _normalize_filing_status(filing_status)
    _dcc_reviewed_year(tax_year)
    if isinstance(qualifying_persons, bool) or not isinstance(qualifying_persons, int) \
            or qualifying_persons < 0:
        raise ValueError(
            f"qualifying_persons must be a non-negative int, got {qualifying_persons!r}")
    for name, m in (("taxpayer_student_disabled_months", taxpayer_student_disabled_months),
                    ("spouse_student_disabled_months", spouse_student_disabled_months)):
        if isinstance(m, bool) or not isinstance(m, int) or not (0 <= m <= 12):
            raise ValueError(f"{name} must be an int 0–12, got {m!r}")
    if not isinstance(lived_apart_exception, bool):
        raise ValueError("lived_apart_exception must be a bool")
    exp = _sched_a_amount(qualified_expenses, "qualified_expenses")
    tp_ei = _sched_a_amount(taxpayer_earned_income, "taxpayer_earned_income")
    agi_v = _sched_a_amount(agi, "agi")
    dcb = _sched_a_amount(dependent_care_benefits, "dependent_care_benefits")
    sp_ei = None
    if spouse_earned_income is not None:
        sp_ei = _sched_a_amount(spouse_earned_income, "spouse_earned_income")

    notes = []
    if qualifying_persons == 0:
        return {"credit": 0.0, "applicable_percentage": 0.0,
                "expense_cap_after_dcb": 0.0, "expenses_after_dcb": 0.0, "earned_income_limit": 0.0,
                "qualified_expenses_used": 0.0, "disallowed_mfs": False,
                "notes": ["No qualifying person — no §21 credit."], "inputs": inputs}

    # §21(e)(2): an MFS filer is generally denied the credit.
    if fs == "MFS" and not lived_apart_exception:
        return {"credit": 0.0, "applicable_percentage": 0.0,
                "expense_cap_after_dcb": 0.0, "expenses_after_dcb": 0.0, "earned_income_limit": 0.0,
                "qualified_expenses_used": 0.0, "disallowed_mfs": True,
                "notes": ["MFS filers are DENIED the §21 credit (§21(e)(2)) "
                          "unless legally separated or living apart from the "
                          "spouse the last 6 months while maintaining the "
                          "household — pass lived_apart_exception=True if so."], "inputs": inputs}

    cap = _DCC_EXPENSE_CAP_ONE if qualifying_persons == 1 else _DCC_EXPENSE_CAP_MULTI
    expense_cap_after_dcb = round(max(0.0, cap - dcb), 2)  # line 29
    expenses_after_dcb = round(max(0.0, exp - dcb), 2)  # line 30
    most = min(expense_cap_after_dcb, expenses_after_dcb)  # line 31

    deemed_monthly = (_DCC_DEEMED_MONTHLY_ONE if qualifying_persons == 1
                      else _DCC_DEEMED_MONTHLY_MULTI)
    # §21(d)(2) deemed earned income for a student/disabled spouse. Only ONE
    # spouse may use it for a shared month, so when BOTH are flagged apply it to
    # the SPOUSE only (the common non-working-student case; never overstates).
    # Line 5: only a joint return has a spouse's income; all others repeat line 4.
    # A person treated as unmarried must actually work or look for work.
    earned_income_limit = tp_ei
    if fs == "MFJ":
        eff_tp, eff_sp = tp_ei, sp_ei or 0.0
        if spouse_student_disabled_months > 0:
            eff_sp = _dcc_income_with_deemed(eff_sp, deemed_monthly, spouse_student_disabled_months, min(most, eff_tp), "spouse",
                                             taxpayer_student_disabled_months > 0)
            if taxpayer_student_disabled_months > 0:
                notes.append(
                    "Both spouses flagged as student/disabled: §21(d)(2) allows "
                    "only ONE to use deemed income for a shared month — applied "
                    "to the spouse only (may understate if the student months do "
                    "not overlap; verify Form 2441 line 5).")
        elif taxpayer_student_disabled_months > 0:
            eff_tp = _dcc_income_with_deemed(tp_ei, deemed_monthly, taxpayer_student_disabled_months, min(most, eff_sp), "taxpayer")
        earned_income_limit = min(eff_tp, eff_sp)
    earned_income_limit = round(earned_income_limit, 2)

    if dcb > 0:
        exclusion = f"${care_money_limit(tax_year):,.0f}/${care_money_limit(tax_year) / 2:,.0f}-MFS"
        notes.append(
            "Employer dependent-care benefits (W-2 box 10) reduce the expense "
            f"cap and leave no credit for what they paid (Form 2441 lines 27-31). The {exclusion} "
            "exclusion limit and any taxable excess DCB are the caller's Part III.")

    qualified_used = round(min(most, earned_income_limit), 2)
    pct = _dcc_applicable_percentage(agi_v, fs, tax_year)
    credit = round(pct * qualified_used, 2)

    tax_limited = False
    if tax_liability is not None:
        tl = _sched_a_amount(tax_liability, "tax_liability")
        if credit > tl:
            credit = round(tl, 2)
            tax_limited = True
    notes.append(
        "NONREFUNDABLE (§21) — limited to tax; no carryforward of the unused "
        "portion. Eligibility gates (qualifying person, work-related rule, "
        "provider TIN) are the caller's step 0.")
    if tax_limited:
        notes.append("Credit capped at the tax liability (nonrefundable).")

    return {
        "credit": credit,
        "applicable_percentage": pct,
        "expense_cap_after_dcb": expense_cap_after_dcb,
        "expenses_after_dcb": expenses_after_dcb,
        "earned_income_limit": earned_income_limit,
        "qualified_expenses_used": qualified_used,
        "disallowed_mfs": False,
        "notes": notes,
        "inputs": inputs,
    }


def compute_sales_tax_deduction(
    table_amount: float,
    state_rate: float,
    local_rate: float = 0.0,
    big_ticket_tax: float = 0.0,
) -> dict:
    """Schedule A line 5a sales-tax INPUT — IRS Optional State Sales Tax
    Tables method (Schedule A instructions).

    For no-income-tax states (FL/TX/...) the SALT line-5a election is
    effectively always general sales tax — there is no state income tax to
    elect and W-2 Box 17 is empty. This computes the elective figure:

        total = table_amount                                (IRS table lookup)
              + table_amount * local_rate / state_rate      (local addition)
              + big_ticket_tax    (actual tax on specified items — motor
                                   vehicles, boats, etc., general rate only)

    The result feeds compute_schedule_a(state_local_sales_taxes=total) —
    the income-vs-sales election, the SALT cap (federal.salt_cap), and all
    Schedule A interactions live THERE, deliberately not here.

    Codex round-15 P1 pushback (web-verified, not implemented — the ratio
    method below IS the IRS-prescribed FL treatment): Codex claimed the
    local addition must be capped at "the smaller of table_amount *
    local_rate/state_rate and the applicable Optional Local Sales Tax
    Tables amount." Verified against the CURRENT IRS "State and Local
    General Sales Tax Deduction Worksheet—Line 5a" (2025 Instructions for
    Schedule A (Form 1040), irs.gov/pub/irs-pdf/i1040sca.pdf, revision
    dated 2025-12-08) — worksheet line 2 lists the states with a published
    Optional Local Sales Tax Table: Alabama, Alaska, Arizona, Arkansas,
    Colorado, Georgia, Illinois, Kansas, Louisiana, Mississippi, Missouri,
    New York, North Carolina, South Carolina, Tennessee, Utah, and
    Virginia (confirmed independently by the instructions' own "Which
    Optional Local Sales Tax Table Should I Use?" reference table).
    FLORIDA IS NOT ON EITHER LIST. For a state not on that list (line 2 =
    "No, enter -0-"), the worksheet's ONLY local-addition method is line 6
    "Multiply line 1 by line 5" — i.e. exactly `table_amount *
    local_rate/state_rate`, with no local-table figure to compare against
    at all. (Separately: even for a state that DOES have a published local
    table, the worksheet is a mutually-exclusive EITHER/OR by state, never
    a lesser-of comparison per taxpayer — Codex's "smaller of" framing
    doesn't describe the worksheet's actual mechanics for any state.) v1
    models FL only (see the FL-vs-other-no-tax-state note in
    tax-compute.md step 2), so this function's ratio-only method is
    correct as written; no local-table parameter is needed unless/until a
    state ON that list is modeled.

    Args:
        table_amount: IRS optional-tables amount for the taxpayer's income
            band / exemptions / state (looked up by /tax-compute from the
            current-year Schedule A instructions).
        state_rate: state general sales-tax rate as a decimal (FL 0.06,
            F.S. 212.05). Must be > 0.
        local_rate: county/local general surtax rate as a decimal. Time-
            weighted across localities when the taxpayer moved counties or
            the rate changed mid-year — see /tax-setup.
        big_ticket_tax: actual sales tax paid, at the GENERAL sales tax
            rate, on IRS-QUALIFYING big-ticket purchase classes ONLY (per
            the Schedule A Optional Sales Tax Tables instructions):
            motor vehicles (bought OR leased — the instructions include
            leased vehicles), boats, aircraft, a mobile/prefabricated
            home purchase that carried general sales tax, and building
            materials for a home/substantial addition/major home
            renovation. A conventional existing-home purchase is NOT in
            the class — documentary stamps and closing taxes never
            qualify. Ordinary
            purchases (furniture, jewelry, electronics, appliances,
            clothing, etc.) are already priced into table_amount — do not
            fold their sales tax in here, or the deduction double-counts.

    Returns:
        {"table_amount", "local_addition", "big_ticket_tax", "total"} — 2 dp.

    Raises:
        ValueError: bool/NaN/Infinity/negative input, state_rate not in
            (0, 1), or local_rate not in [0, 1) — rates must be decimal
            fractions (e.g. 0.06 for 6%), not percentages.
    """
    vals = {}
    for name, v in (("table_amount", table_amount), ("state_rate", state_rate),
                    ("local_rate", local_rate), ("big_ticket_tax", big_ticket_tax)):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError(
                f"compute_sales_tax_deduction: {name} must be numeric, got {v!r}")
        if not math.isfinite(float(v)):
            raise ValueError(
                f"compute_sales_tax_deduction: {name} must be finite, got {v!r}")
        if v < 0:
            raise ValueError(
                f"compute_sales_tax_deduction: {name} must be >= 0, got {v!r}")
        vals[name] = float(v)
    if not (0 < vals["state_rate"] < 1):
        raise ValueError(
            "compute_sales_tax_deduction: state_rate must be > 0 and < 1 — "
            f"rates must be decimal fractions (e.g. 0.06 for 6%), not "
            f"percentages, got {vals['state_rate']!r}")
    if not (vals["local_rate"] < 1):
        raise ValueError(
            "compute_sales_tax_deduction: local_rate must be < 1 — rates "
            f"must be decimal fractions (e.g. 0.06 for 6%), not "
            f"percentages, got {vals['local_rate']!r}")
    local_addition = round(
        vals["table_amount"] * vals["local_rate"] / vals["state_rate"], 2)
    total = round(round(vals["table_amount"], 2) + local_addition
                  + round(vals["big_ticket_tax"], 2), 2)
    return {
        "table_amount": round(vals["table_amount"], 2),
        "local_addition": local_addition,
        "big_ticket_tax": round(vals["big_ticket_tax"], 2),
        "total": total,
    }


def _schedule_a_salt_cap(agi: float, fs: str, tax_year: int, salt_cap,
                         salt_before_cap: float, modified_agi,
                         ) -> "tuple[float, float, float | None, bool]":
    """§164(b)(7) for the return: (the amount, the cap applied, MAGI, and
    whether that cap is known). One block, out of `compute_schedule_a`, so the
    name `cap` there means one thing.

    `salt_before_cap` is the tax the cap limits, at cents.
    """
    mfs = fs == "MFS"
    # At cents before the rule sees it, so `applied < base` means the
    # phasedown cut the cap, not that the rule's rounding trimmed a fraction
    # of a cent off the input.
    base = round(_amount(salt_cap, "salt_cap"), 2)
    # A corrupt base must not make MAGI seem optional by sitting below the
    # phasedown floor, so validate it before deciding whether MAGI is needed.
    _salt_rule.validate_base_cap(tax_year, mfs, base)
    # Validated whenever it is given. What it adds to AGI is never negative,
    # so a figure below AGI is some other number — taxable income, another
    # section's MAGI — and would leave the cap too high, AA16 again by input.
    # At cents, the precision AGI is written at and the figure goes back into
    # result.json at: a MAGI summed along another path from the same items
    # can land a float's width under AGI, and that is the same number.
    magi = None
    if modified_agi is not None:
        magi = round(_amount(modified_agi, "modified_agi", allow_negative=True), 2)
        if magi < round(float(agi), 2):
            raise ValueError(
                "modified_agi is below agi: it is AGI plus Form 2555 lines 45 "
                "and 50, Form 4563 line 15 and excluded Puerto Rico income, "
                "which only add, so a smaller figure is a different number and "
                "would leave the SALT cap unreduced")
    # Required only where it can change the answer. The deduction is the
    # lesser of the tax and the cap, and MAGI moves the cap between the amount
    # and the floor, so it matters only when the tax AND the amount are both
    # above the floor. Anywhere else a refusal is the noise `phasedown_applies`
    # exists to prevent — the kind that teaches an agent to pass AGI by reflex,
    # which is the wrong figure for the exclusion filers this check is for.
    if (magi is None and _salt_rule.phasedown_applies(tax_year)
            and min(salt_before_cap, base) > _salt_rule.phasedown_floor(mfs)):
        raise ValueError(
            f"modified_agi is required for TY{tax_year}: §164(b)(7)(B) "
            "reduces the SALT cap as modified AGI rises past the year's "
            "threshold, and without it the full cap would over-state the "
            "deduction. Pass AGI plus Form 2555 lines 45 and 50, Form 4563 "
            "line 15 and any excluded Puerto Rico income — AGI itself when "
            "there are none.")
    applied = _salt_rule.salt_cap(tax_year, mfs, base=base, modified_agi=magi)
    # Unknown where no MAGI was given and one could have moved the cap — which
    # the check above allows only when the tax is at or under the floor, so
    # the deduction is right at any MAGI but the cap is not known. Recording
    # the unreduced amount printed "Salt Cap Applied $40,400.00" for a filer
    # whose statutory cap was $10,000.
    known = (magi is not None or not _salt_rule.phasedown_applies(tax_year)
             or _salt_rule.cap_floor(base, mfs) == base)
    return base, applied, magi, known


def choose_schedule_a_deduction(itemized: float, standard: float,
                               non_itemizer: float = 0.0,
                               forced: bool = False) -> tuple[float, bool, float]:
    """One election for returns and projections, including the standard-side gift."""
    itemized = _sched_a_amount(itemized, "itemized_total")
    standard = _sched_a_amount(standard, "standard_deduction")
    non_itemizer = _sched_a_amount(non_itemizer, "non_itemizer_charitable")
    if not isinstance(forced, bool):
        raise ValueError("forced must be a boolean")
    use_itemized = forced or itemized > standard + non_itemizer
    return (itemized if use_itemized else standard, use_itemized,
            0.0 if use_itemized else non_itemizer)


def compute_schedule_a(
    agi: float,
    filing_status: str,
    tax_year: int,
    standard_deduction: float,
    salt_cap: float,
    medical_expenses: float = 0.0,
    state_local_income_taxes: float = 0.0,
    state_local_sales_taxes: float = 0.0,
    real_estate_taxes: float = 0.0,
    personal_property_taxes: float = 0.0,
    mortgage_interest: float = 0.0,
    mortgage_points: float = 0.0,
    average_mortgage_balance: float = None,
    mortgage_pre_dec_16_2017: bool = False,
    investment_interest: float = 0.0,
    charitable_cash: float = 0.0,
    charitable_noncash: float = 0.0,
    charitable_over_250_substantiated: bool = None,
    mfs_spouse_itemizes: bool = False,
    top_bracket_income: float = None,
    modified_agi: "float | None" = None,
    non_itemizer_charitable: "float | None" = None,
    *,
    charitable_prior_ledger: "dict | None" = None,
    charitable_worksheet: "dict | None" = None,
) -> dict:
    """Federal Schedule A + the itemize-vs-standard election, computed.

    Args:
        salt_cap: the year's cap for this status from federal.salt_cap
            (amount, or mfs_amount for MFS) — never hardcoded here. It is the
            amount BEFORE §164(b)(7)(B)'s phasedown, which is applied here
            from `modified_agi` by the one rule, `federal/salt.py`.
        modified_agi: AGI plus Form 2555 lines 45 and 50, Form 4563 line 15
            and any excluded Puerto Rico income — the line 5e worksheet's
            add-backs, which are Schedule 1-A Part I's too — and AGI itself
            when there are none. Line 50 is the foreign housing DEDUCTION, not
            an exclusion: "AGI plus the §911/§931/§933 exclusions" stood here
            and left it out, which lowers MAGI and raises the cap. It can
            be negative but never below `agi`, which refuses. REQUIRED in
            TY2025-2029, the years §164(b)(7)(B) reduces the cap per return,
            whenever state and local tax before the cap and the cap itself
            are both above the phasedown's floor; otherwise no MAGI can move
            the deduction. Validated whenever given. Until AA16
            this function capped at the amount it was handed, with a note on
            every Schedule A that the phasedown was not modeled: at $700,000
            of AGI it deducted $40,000 where the statute allows $10,000. A cap
            left unreduced over-states the deduction and under-states the tax,
            and a return is not advisory output, so a missing MAGI refuses
            rather than degrading (AGENTS.md §2).
        medical_expenses: total unreimbursed — the 7.5% AGI floor is applied
            HERE, pass the gross figure.
        state_local_income_taxes: line 5a's state AND local income taxes,
            assembled by /tax-compute's recipe in references/taxable-income.md,
            which owns the list.
        state_local_sales_taxes: the ELECTIVE alternative — the greater of
            income vs sales taxes is used (both can't be deducted).
        mortgage_interest/points: 1098 box 1 / deductible points.
        average_mortgage_balance: for the §163(h)(3) limit proration
            (Pub 936 simplified method). None → interest taken in full with
            a loud overstatement caveat.
        mortgage_pre_dec_16_2017: origination before Dec 16 2017 → $1M
            grandfathered limit instead of $750K.
        investment_interest: the ALLOWED amount after the Form 4952 net-
            investment-income limit — the limit itself is not modeled
            (caveated); pass the post-limit figure.
        charitable_cash/noncash: noncash is treated as appreciated property
            (30% AGI cap — conservative; basis-only gifts allow 50%).
        charitable_over_250_substantiated: None → unknown → warning; False →
            substantiation gate warning (deduction still computed — the gate
            is a preparer stop, not a disallowance).
        mfs_spouse_itemizes: MFS must itemize when the spouse itemizes,
            even if the standard deduction is larger (§63(c)(6)(A)).
        top_bracket_income: TY2026+ only — §68(a)(2)'s base for the OBBBA
            §70111 haircut, which reduces itemized deductions by 2/37 of the
            lesser of the itemized total or THIS: "so much of the taxable
            income ... (determined without regard to this section and
            increased by such amount of itemized deductions) as exceeds" the
            start of the 37% bracket. Taxable income PLUS the itemized total,
            not the taxable income in the 37% bracket alone: that reading,
            this docstring's until AA34, under-applied the haircut by up to
            the whole itemized total and over-stated line 12. The deductions
            cancel, so the base is AGI less the QBI deduction, line 13b and
            the 37% threshold. Pass 0 when it is negative — with the
            QBI deduction PROVISIONAL, computed against the un-reduced line
            12, since §68(a)(2) measures taxable income "without regard to
            this section". None for a 2026+ year emits a
            loud not-applied note instead of silently overstating.
        non_itemizer_charitable: TY2026+ — the §170(p) deduction this filer
            would take on line 13c with the STANDARD deduction, i.e.
            `compute_charitable_non_itemizer(..., itemizes=False)["allowed"]`
            (0 with no cash gifts). The election weighs it on the standard
            side: a donor near the margin can come out ahead NOT itemizing.
            This function owns that comparison (AA23); /tax-compute did it
            by hand. It must be the CAPPED provisional figure, never the raw
            gifts: an uncapped one at or below `charitable_cash` passes every
            check here and tilts the election to standard. REQUIRED wherever
            it can decide the election (2026+, an itemized total above the
            standard deduction by no more than the cash gifts), as
            `modified_agi` is; a nonzero
            figure before 2026 refuses, §170(p) not being modeled there.

    Returns dict with per-line amounts, itemized_total, use_itemized,
    election margin (against the standard side, §170(p) included),
    charitable carryforward, and notes.
    """
    # Every input but the three that move with AGI, recorded so a planning
    # tool can re-run this at its own priced AGI (AA23): result.json held the
    # OUTPUTS, and a re-run needs what produced them.
    inputs = {
        "filing_status": filing_status, "tax_year": tax_year,
        "standard_deduction": standard_deduction, "salt_cap": salt_cap,
        "medical_expenses": medical_expenses,
        "state_local_income_taxes": state_local_income_taxes,
        "state_local_sales_taxes": state_local_sales_taxes,
        "real_estate_taxes": real_estate_taxes,
        "personal_property_taxes": personal_property_taxes,
        "mortgage_interest": mortgage_interest,
        "mortgage_points": mortgage_points,
        "average_mortgage_balance": average_mortgage_balance,
        "mortgage_pre_dec_16_2017": mortgage_pre_dec_16_2017,
        "investment_interest": investment_interest,
        "charitable_cash": charitable_cash,
        "charitable_noncash": charitable_noncash,
        "charitable_over_250_substantiated": charitable_over_250_substantiated,
        "mfs_spouse_itemizes": mfs_spouse_itemizes,
        "non_itemizer_charitable": non_itemizer_charitable,
        "charitable_prior_ledger": charitable_prior_ledger,
        "charitable_worksheet": charitable_worksheet,
    }
    fs = _normalize_filing_status(filing_status)
    if isinstance(tax_year, bool) or not isinstance(tax_year, int):
        raise ValueError(f"tax_year must be an int, got {tax_year!r}")
    if isinstance(agi, bool) or not isinstance(agi, (int, float)) \
            or not math.isfinite(float(agi)):
        raise ValueError(f"agi must be a finite number, got {agi!r}")
    # AGI may be negative (NOL-shaped returns). Every AGI-derived floor/cap
    # uses the FLOORED base — an unclamped negative AGI would turn the 7.5%
    # medical floor into a medical BONUS (med − negative = med + x).
    agi_v = max(0.0, float(agi))
    std = _sched_a_amount(standard_deduction, "standard_deduction")
    med = _sched_a_amount(medical_expenses, "medical_expenses")
    inc_tax = _sched_a_amount(state_local_income_taxes, "state_local_income_taxes")
    sales_tax = _sched_a_amount(state_local_sales_taxes, "state_local_sales_taxes")
    re_tax = _sched_a_amount(real_estate_taxes, "real_estate_taxes")
    pp_tax = _sched_a_amount(personal_property_taxes, "personal_property_taxes")
    mort_int = _sched_a_amount(mortgage_interest, "mortgage_interest")
    points = _sched_a_amount(mortgage_points, "mortgage_points")
    inv_int = _sched_a_amount(investment_interest, "investment_interest")
    cash = _sched_a_amount(charitable_cash, "charitable_cash")
    noncash = _sched_a_amount(charitable_noncash, "charitable_noncash")
    for flag_name, flag in (("mortgage_pre_dec_16_2017", mortgage_pre_dec_16_2017),
                            ("mfs_spouse_itemizes", mfs_spouse_itemizes)):
        if not isinstance(flag, bool):
            raise ValueError(f"{flag_name} must be a boolean, got {flag!r} — "
                             "a truthy string would silently change the money")
    if charitable_over_250_substantiated is not None \
            and not isinstance(charitable_over_250_substantiated, bool):
        raise ValueError(
            "charitable_over_250_substantiated must be a boolean or None, "
            f"got {charitable_over_250_substantiated!r}")
    # At cents: $3,932.55 + $5,888.01 + $179.44 is exactly the phasedown's
    # floor and sums a float's width over it, which refused a MAGI-less return.
    salt_before_cap = round(max(inc_tax, sales_tax) + re_tax + pp_tax, 2)
    base_cap, applied_cap, magi, cap_known = _schedule_a_salt_cap(
        agi, fs, tax_year, salt_cap, salt_before_cap, modified_agi)

    notes = [
        "Form 4952 investment-interest limit not modeled — pass the "
        "post-limit allowed amount",
        "casualty/theft losses (federally-declared disasters only) not "
        "modeled",
        "single-loan mortgage model — mixed pre/post-Dec-16-2017 loans need "
        "the Pub 936 combined-limit worksheet",
    ]

    medical_deductible = _medical_deductible(med, agi_v)

    if sales_tax > inc_tax and sales_tax > 0:
        notes.append("sales-tax election used (exceeds state income taxes)")
    if magi is not None and applied_cap < base_cap:
        # To the cent: a dollar over the threshold takes cents off, and a
        # whole-dollar note printed that as "$40,000 to $40,000".
        notes.append(
            f"SALT cap reduced by the §164(b)(7)(B) phasedown: ${base_cap:,.2f} "
            f"to ${applied_cap:,.2f} at modified AGI ${magi:,.2f}")
    elif not cap_known:
        notes.append(
            "SALT cap left unrecorded: no modified AGI was given, and at this "
            "state and local tax no MAGI changes the deduction")
    salt_deductible = round(min(applied_cap, salt_before_cap), 2)

    limit = (_MORTGAGE_LIMIT_GRANDFATHERED if mortgage_pre_dec_16_2017
             else _MORTGAGE_LIMIT_TCJA)
    if fs == "MFS":
        limit /= 2  # Pub 936: $375K post-TCJA / $500K grandfathered for MFS
    mortgage_deductible = round(
        _prorated_mortgage_interest(mort_int + points,
                                    average_mortgage_balance, limit, notes,
                                    "federal") , 2)

    # Charitable: cash first against the 60% cap, then appreciated noncash
    # against the LESSER of 30% AGI or remaining overall headroom (Pub 526
    # ordering). Excess carries forward 5 years.
    cash_cap = _CHARITY_CASH_AGI_CAP * agi_v
    cash_allowed = min(cash, cash_cap)
    noncash_cap = min(_CHARITY_APPRECIATED_AGI_CAP * agi_v,
                      max(0.0, 0.50 * agi_v - cash_allowed))
    noncash_allowed = min(noncash, noncash_cap)
    charity_floor = 0.0
    if tax_year >= _CHARITY_OBBBA_FLOOR_FROM and (cash_allowed + noncash_allowed) > 0:
        charity_floor = _CHARITY_OBBBA_FLOOR_RATE * agi_v
        notes.append(
            f"OBBBA §70425 charitable floor applied for TY{tax_year}: the "
            f"first 0.5% of AGI (${charity_floor:,.2f}) is not deductible")
    charitable_deductible = round(
        max(0.0, cash_allowed + noncash_allowed - charity_floor), 2)
    charitable_carryforward = round(
        (cash - cash_allowed) + (noncash - noncash_allowed), 2)
    if charitable_carryforward > 0:
        # §170(d)(1)(C) (OBBBA): when the percentage cap is exceeded, the
        # floor-disallowed slice ALSO carries forward (it isn't re-floored
        # next year). A floored amount under the cap is permanently lost.
        charitable_carryforward = round(charitable_carryforward + charity_floor, 2)
        notes.append(
            f"charitable contributions over the AGI caps: "
            f"${charitable_carryforward:,.2f} carries forward 5 years — "
            "enter it manually in next year's prior_year block "
            "(/tax-rollover lists it in the manual-carryforward reminder; "
            "it is not auto-tracked)")
    charity_settlement = {}
    if charitable_prior_ledger is not None or charitable_worksheet is not None:
        from agents.lib.tax_computations.charitable import settle_charitable_ledger
        charity_settlement = settle_charitable_ledger(
            charitable_prior_ledger, charitable_worksheet, tax_year=tax_year,
            jurisdiction="federal", agi=agi, charitable_cash=cash,
            charitable_noncash=noncash)
        charitable_deductible = charity_settlement["charitable_deductible"]
        charitable_carryforward = charity_settlement["charitable_carryforward"]
        notes = [n for n in notes if not n.startswith(("OBBBA §70425", "charitable contributions over"))]
        notes.append("Charitable deduction and vintages use the reviewed carryover worksheet")
    if cash > 0:
        notes.append(
            "assumes all donees are 50%-limit public charities — cash to a "
            "private non-operating foundation is capped at 30% of AGI "
            "(§170(b)(1)(B)), not modeled")
    if (cash + noncash) > 0:
        if charitable_over_250_substantiated is None:
            notes.append(
                "SUBSTANTIATION UNKNOWN: any single gift ≥ $250 requires a "
                "contemporaneous written acknowledgment (§170(f)(8)) — "
                "confirm before filing")
        elif charitable_over_250_substantiated is False:
            notes.append(
                "SUBSTANTIATION GATE: gifts ≥ $250 lack the written "
                "acknowledgment — the deduction is disallowed on audit; "
                "obtain the letters before filing")
    if noncash > 500:
        notes.append("noncash gifts over $500 require Form 8283 (not modeled)")

    itemized_total = round(medical_deductible + salt_deductible
                           + mortgage_deductible + inv_int
                           + charitable_deductible, 2)

    obbba_70111_reduction = 0.0
    if tax_year >= _OBBBA_ITEMIZED_HAIRCUT_FROM and itemized_total > 0:
        if top_bracket_income is None:
            notes.append(
                f"OBBBA §70111 (TY{tax_year}): itemized deductions are "
                "reduced by 2/37 of the lesser of the itemized total or "
                "§68(a)(2)'s base — NOT applied (top_bracket_income not "
                "provided); a top-bracket itemizer's line 12 is OVERSTATED. "
                "Pass taxable income plus the itemized total, less the 37% "
                "threshold (0 when below it)")
        else:
            tbi = _sched_a_amount(top_bracket_income, "top_bracket_income")
            if tbi > 0:
                obbba_70111_reduction = round(
                    _OBBBA_ITEMIZED_HAIRCUT * min(itemized_total, tbi), 2)
                itemized_total = round(itemized_total - obbba_70111_reduction, 2)
                notes.append(
                    f"OBBBA §70111 haircut applied: −${obbba_70111_reduction:,.2f}"
                    " (2/37 of the lesser of the itemized total or §68(a)(2)'s "
                    "base, taxable income plus itemized deductions over the "
                    "37% threshold)")

    # The standard side of the election: the standard deduction plus the
    # §170(p) line-13c deduction a standard-deduction donor also takes.
    non_itemizer = 0.0
    if non_itemizer_charitable is not None:
        non_itemizer = _sched_a_amount(non_itemizer_charitable,
                                       "non_itemizer_charitable")
        if non_itemizer and tax_year < _CHARITABLE_NONITEMIZER_FROM:
            # "Not modeled", not "not in effect": CAA 2021 gave TY2021 its own
            # §170(p), a statutory $300/$600 this engine does not carry.
            raise ValueError(
                f"non_itemizer_charitable of {non_itemizer:,.2f} was passed "
                f"for TY{tax_year}; this engine models §170(p) from "
                f"TY{_CHARITABLE_NONITEMIZER_FROM} (OBBBA) only, so nothing "
                "on line 13c can weigh against itemizing here")
        if non_itemizer > cash:
            # §170(p) cash is a SUBSET of Schedule A cash (it excludes DAF and
            # §509(a)(3) gifts), so a larger figure is an uncapped or wrong one,
            # and it would tilt the election to standard.
            raise ValueError(
                f"non_itemizer_charitable of {non_itemizer:,.2f} exceeds "
                f"charitable_cash of {cash:,.2f}: §170(p) counts only cash "
                "gifts, so it cannot. Pass compute_charitable_non_itemizer("
                "..., itemizes=False)['allowed'].")
    forced = fs == "MFS" and bool(mfs_spouse_itemizes)
    # Only where weighing could change the election: an itemized total that
    # beats the standard deduction alone by no more than the cash gifts, the
    # most §170(p) can ever weigh. Anywhere else a refusal or note is noise,
    # and noise teaches an agent to pass 0 by reflex.
    could_tilt = (not forced and tax_year >= _CHARITABLE_NONITEMIZER_FROM
                  and std < itemized_total <= std + cash)
    if forced:
        use_itemized = True
        notes.append(
            "MFS with an itemizing spouse MUST itemize (§63(c)(6)(A)) even "
            "though the standard deduction is larger")
    else:
        if could_tilt and non_itemizer_charitable is None:
            # REFUSES, as a missing MAGI does: left out, the election can only
            # lean to itemizing, which zeroes line 13c — a smaller deduction
            # than the return is owed, on a return that is not advisory.
            raise ValueError(
                "non_itemizer_charitable is required: on this TY"
                f"{tax_year} return the itemized total ({itemized_total:,.2f})"
                f" beats the standard deduction ({std:,.2f}) by no more than "
                f"the cash gifts ({cash:,.2f}), so §170(p)'s line 13c can "
                "decide the election. "
                "Pass compute_charitable_non_itemizer(..., itemizes=False)"
                "['allowed'] (0 only if no gift qualifies).")
        if could_tilt and non_itemizer == 0:
            notes.append(
                "§170(p) WEIGHED AS $0 beside cash gifts of "
                f"{cash:,.2f}: right only if none qualifies (donor-advised "
                "fund or §509(a)(3) gifts). The figure must be the PROVISIONAL "
                "allowed, from itemizes=False — the finalized call returns $0 "
                "for an itemizer and would confirm itemizing on its own.")
        _, use_itemized, _ = choose_schedule_a_deduction(itemized_total, std, non_itemizer)
        if non_itemizer and std < itemized_total <= std + non_itemizer:
            notes.append(
                f"§170(p) decides the election: itemizing ({itemized_total:,.2f}) "
                f"beats the standard deduction ({std:,.2f}) alone, but not the "
                f"standard deduction plus the line 13c deduction of "
                f"{non_itemizer:,.2f} — take the standard deduction.")
    # None, not 0, for "never weighed" in a year it could have been: a margin
    # read back from result.json must not pass for one that weighed $0.
    weighed = (0.0 if forced
               else None if (non_itemizer_charitable is None
                             and tax_year >= _CHARITABLE_NONITEMIZER_FROM)
               else non_itemizer)
    if charity_settlement and charitable_worksheet["itemizes"] != use_itemized:
        raise ValueError("Charitable worksheet election differs; resolve absorption for the actual election")
    return {
        **charity_settlement,
        "medical_deductible": medical_deductible,
        # The gross, not only what cleared the floor: the floor is a share of
        # AGI, and a planning tool asking whether a delta moves the deduction
        # cannot answer from the deducted amount when it is zero.
        "medical_expenses": round(med, 2),
        "salt_before_cap": salt_before_cap,
        # Not `salt_cap`: that name is the INPUT, the amount before the
        # phasedown, and a re-call fed this figure under it would reduce the
        # cap twice. `modified_agi` is recorded so `ptet`, which reads it back,
        # prices the same cap the return applied.
        "salt_cap_applied": applied_cap if cap_known else None,
        "modified_agi": magi,
        "salt_deductible": salt_deductible,
        "mortgage_deductible": mortgage_deductible,
        "investment_interest": round(inv_int, 2),
        "charitable_deductible": charitable_deductible,
        "charitable_carryforward": charitable_carryforward,
        "obbba_70111_reduction": obbba_70111_reduction,
        "itemized_total": itemized_total,
        "standard_deduction": std,
        "use_itemized": use_itemized,
        # What the election weighed on the standard side: None where it could
        # have and was not given the figure, 0 for a forced MFS itemizer.
        "non_itemizer_charitable_weighed": weighed,
        # A forced itemizer weighs no §170(p); the margin keeps the bare
        # itemized-minus-standard figure it always had for them.
        "election_margin": round(
            itemized_total - std - (0.0 if forced else non_itemizer), 2),
        # The AGI the inputs were computed at, and MAGI's add-back over it:
        # the part of MAGI that does NOT move with AGI, so a re-run rebuilds
        # MAGI rather than taking one that dropped it (AA16's failure).
        "inputs": {**inputs, "agi_at_compute": float(agi),
                   "magi_addback": (None if modified_agi is None
                                    else round(float(modified_agi)
                                               - float(agi), 2))},
        "notes": notes,
    }


# What `compute_schedule_a` takes that moves with AGI, and so is NOT one of
# its recorded `inputs`; and what it records beside them for a re-run.
SCHEDULE_A_AGI_ARGUMENTS = ("agi", "modified_agi", "top_bracket_income")
_SCHEDULE_A_RERUN_KEYS = ("agi_at_compute", "magi_addback")


def rerun_schedule_a(inputs: dict, agi: float,
                     top_bracket_income: "float | None" = None,
                     non_itemizer_charitable: "float | None" = None) -> dict:
    """`compute_schedule_a` again, from the `inputs` a return recorded, at a
    different AGI (AA23).

    The phasedown, the medical floor, the charitable caps and floor, the
    §70111 haircut and the election all move with AGI; the planning tools held
    the return's figures and disclosed the drift. This prices them. It REFUSES
    wherever a held input would over-state the deduction at the new AGI:

    - MAGI is rebuilt, `agi` plus the recorded add-back (Form 2555 lines 45
      and 50, Form 4563, Puerto Rico) — never taken from a caller who would
      pass the AGI and drop it, raising the SALT cap.
    - `top_bracket_income` is REQUIRED from TY2026: §68(a)(2)'s base (AGI
      less a provisional QBI deduction, line 13b and the 37% threshold) moves
      with AGI, and omitted the haircut is skipped. 0 when the base is not
      positive.
    - `investment_interest` is the post-Form 4952 figure, a min() whose other
      side (net investment income) a scenario moves; at another AGI it
      refuses, since held it can over-state.
    - The SALES-tax election uses the IRS table, keyed on income, so a lower
      AGI refuses (held, it over-states) and a higher one degrades with a note.
    - Income taxes paid are held at the return's figure, with a note: state
      withholding scales with wages a scenario may move.

    `non_itemizer_charitable` is recorded None where §170(p) could not tip
    the election at the return's AGI; a moved AGI can bring it into range, and
    the function then refuses. Pass the provisional figure here to supply it
    (it has no AGI term); a recorded figure is used otherwise.

    The recorded inputs must be EXACTLY the set `compute_schedule_a` records —
    one missing would default to zero and under-state the deduction, one extra
    would be a figure nothing reads — so anything else refuses.
    """
    if not isinstance(inputs, dict):
        raise ValueError(f"schedule_a.inputs must be an object, got {inputs!r}")
    expected = ((set(inspect.signature(compute_schedule_a).parameters)
                 - set(SCHEDULE_A_AGI_ARGUMENTS))
                | set(_SCHEDULE_A_RERUN_KEYS))
    if not {"charitable_prior_ledger", "charitable_worksheet"} & set(inputs):
        expected -= {"charitable_prior_ledger", "charitable_worksheet"}
    if set(inputs) != expected:
        missing = sorted(expected - set(inputs))
        extra = sorted(set(inputs) - expected)
        raise ValueError(
            "schedule_a.inputs is not what compute_schedule_a records "
            f"(missing {missing}, unexpected {extra}). Run compute_schedule_a and store all of the `inputs` "
            "that it returns (a return: /tax-compute; a projection: /tax-project)")
    args = {k: v for k, v in inputs.items() if k not in _SCHEDULE_A_RERUN_KEYS}
    if non_itemizer_charitable is not None:
        args["non_itemizer_charitable"] = non_itemizer_charitable
    at = inputs["agi_at_compute"]
    addback = inputs["magi_addback"]
    for name, value in (("agi", agi), ("agi_at_compute", at),
                        ("magi_addback", addback)):
        if value is None and name == "magi_addback":
            continue
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value)):
            raise ValueError(f"{name} must be a finite number, got {value!r}")
    moved = round(float(agi), 2) != round(float(at), 2)
    notes = []
    if moved and args.get("investment_interest"):
        raise ValueError(
            "schedule_a.inputs.investment_interest is the amount after Form "
            "4952's net-investment-income limit, a figure that moves with "
            "the scenario; held at another AGI it can over-state the "
            "deduction. Re-pricing it needs the gross interest and the NII.")
    sales = args.get("state_local_sales_taxes") or 0
    income = args.get("state_local_income_taxes") or 0
    if moved and sales and sales > income:
        if agi < at:
            raise ValueError(
                "the return deducts state and local SALES tax, whose IRS "
                "table amount is keyed on income: held at a lower AGI it "
                "over-states the deduction. Re-supply the table figure for "
                "this income.")
        notes.append(
            "Sales tax is held at the return's table amount, keyed on a lower "
            "income than this AGI: the SALT deduction may be under-stated.")
    elif moved and income:
        notes.append(
            "State and local income taxes are held at the return's figure; "
            "withholding that moves with wages is not re-priced.")
    if (top_bracket_income is None
            and args.get("tax_year", 0) >= _OBBBA_ITEMIZED_HAIRCUT_FROM):
        raise ValueError(
            "top_bracket_income is required from "
            f"TY{_OBBBA_ITEMIZED_HAIRCUT_FROM}: the §70111 haircut's §68(a)(2) "
            "base moves with AGI, and omitted it is skipped, over-stating the "
            "deduction. Pass 0 when the base is not positive.")
    out = compute_schedule_a(
        agi=agi, top_bracket_income=top_bracket_income,
        modified_agi=None if addback is None else round(agi + addback, 2),
        **args)
    out["notes"] = notes + out["notes"]
    # What the re-run held rather than priced, apart from the function's own
    # notes, so a caller that reports only the figures can still say so.
    out["rerun_notes"] = notes
    return out


# Schedule 1-A structural statutory constants (OBBBA). Amounts (caps, senior
# per-person figure) and phase-out THRESHOLDS are INDEXED and come from the
# fetched federal.schedule_1a block — never hardcoded. Only the phase-out
# MECHANICS are bill-fixed and coded here. NOTE the rounding differs by
# provision (see _sch1a_per1000_phaseout):
#   §224 tips / §225 overtime: reduced by $100 for each WHOLE $1,000 of MAGI
#     over the threshold — the statute (§224(b)(2)(A)/§225) has NO "or fraction
#     thereof", so the excess/$1,000 is rounded DOWN (floor).
#   §70203 car-loan interest: reduced by $200 for each $1,000 "or fraction
#     thereof" — Schedule 1-A Part IV line 27 rounds UP (ceil).
#   §70103 senior: reduced by 6% of MAGI over the threshold (continuous %).
# Effective TY2025-2028 for all four (verify the sunset per provision at the
# final instructions).
_SCH1A_TIPS_OT_PHASEOUT_PER_1000 = 100.0
_SCH1A_CARLOAN_PHASEOUT_PER_1000 = 200.0
_SCH1A_SENIOR_PHASEOUT_RATE = 0.06
_SCH1A_EFFECTIVE_FROM = 2025
_SCH1A_EFFECTIVE_THROUGH = 2028


def _sch1a_status_group(fs: str) -> str:
    """Schedule 1-A caps/thresholds are keyed single vs mfj. The doubled figures
    apply ONLY to a JOINT RETURN — so QSS maps to `single`, NOT `mfj` (a
    qualifying surviving spouse does not file a joint return; the deceased
    spouse can't be on it). Mapping QSS→mfj would hand a QSS filer the $25K
    overtime cap and doubled MAGI thresholds, overstating line 13b. This is
    deliberately narrower than the usual MFJ/QSS grouping used for brackets and
    the standard deduction. (MFS is gated to $0 for the joint-filing-required
    provisions before this matters, and uses the single figure for car-loan.)"""
    return "mfj" if fs == "MFJ" else "single"


def _sch1a_require(limits, path: str):
    """Pull a required indexed figure from the fetched federal.schedule_1a
    block, hard-erroring (the federal.amt unfetched-table precedent) when it
    is absent — a guessed cap would silently mis-limit the deduction."""
    node = limits
    for key in path.split("."):
        if not isinstance(node, dict) or node.get(key) is None:
            raise ValueError(
                f"federal.schedule_1a.{redact(path)} is unfetched — refusing to "
                "compute a Schedule 1-A deduction without the indexed cap/"
                "threshold (a guess would mis-limit it); fetch via /tax-setup")
        node = node[key]
    return _sched_a_amount(node, f"schedule_1a.{path}")


def _sch1a_per1000_phaseout(magi: float, threshold: float, per_1000: float,
                            capped_amount: float, round_up: bool) -> float:
    """$X per $1,000 of MAGI over the threshold, not below 0, never exceeding
    the (already-capped) deduction it reduces. Rounding differs by provision:
    the car-loan worksheet (§70203) counts each $1,000 "or fraction thereof"
    (round UP), but the tips (§224) and overtime (§225) worksheets count only
    whole $1,000 increments (round DOWN) — a taxpayer $1 over the threshold
    loses nothing there. Using the wrong direction on tips/overtime understates
    the deduction (overstates tax) by up to one $100 increment."""
    if magi <= threshold:
        return 0.0
    ratio = (magi - threshold) / 1000.0
    increments = math.ceil(ratio) if round_up else math.floor(ratio)
    return min(capped_amount, per_1000 * increments)


def age_and_blind_boxes(profile: dict, filing_status: str) -> int:
    """The boxes for age 65 and blindness on Form 1040. The spouse's count only on a joint return here: on a separate return
    they count for a spouse with no income, which the profile does not record."""
    status = _normalize_filing_status(filing_status)
    flags, exemptions = profile.get("flags") or {}, profile.get("ca_exemptions") or {}
    people = ("primary", "spouse") if status == "MFJ" else ("primary",)
    return sum((flags.get(f"age_65_plus_{who}") is True) + (exemptions.get(f"{who}_blind") is True) for who in people)


def additional_standard_deduction(filing_status: str, boxes: int, amounts: "dict | None") -> float:
    """What the boxes add to the standard deduction (IRC §63(f)). `amounts`: the fetched `federal.additional_standard_deduction`.
    The higher amount is for a person who is unmarried and not a surviving spouse."""
    status = _normalize_filing_status(filing_status)
    key = "unmarried" if status in ("SINGLE", "HOH") else "married"
    if not boxes:
        return 0.0
    amount = (amounts or {}).get(key)
    if isinstance(amount, bool) or not isinstance(amount, (int, float)) or not math.isfinite(amount) or amount <= 0:
        raise ValueError(f"federal.additional_standard_deduction.{key} is not fetched. It is the amount that age 65 or blindness adds to "
                         "the standard deduction. Run /tax-setup to fetch it for this year")
    return round(boxes * float(amount), 2)


def compute_schedule_1a(
    filing_status: str,
    tax_year: int,
    magi: float,
    limits: dict,
    qualified_tips: float = 0.0,
    overtime_premium: float = 0.0,
    car_loan_interest: float = 0.0,
    primary_age_65: bool = False,
    spouse_age_65: bool = False,
) -> dict:
    """OBBBA Schedule 1-A deductions — tips (§224), overtime premium (§225),
    car-loan interest (§70203), and the enhanced senior deduction (§70103).

    These are BELOW-the-line deductions (new Form 1040 line 13b), claimed
    AFTER AGI and available to itemizers and non-itemizers alike. They do NOT
    reduce AGI — routing them into AGI adjustments corrupts every MAGI-gated
    computation downstream (IRA phase-outs, taxable SS, NIIT, education
    credits, ACA PTC) and understates tax.

    Args:
        magi: modified AGI = AGI plus Form 2555 lines 45 and 50, Form 4563
            line 15 and excluded Puerto Rico income (Part I, lines 2a-2d; the
            caller computes it). Each provision phases out on MAGI.
        limits: the fetched federal.schedule_1a block. Its indexed figures
            (caps, senior per-person amount, per-provision phase-out
            thresholds) are REQUIRED when the corresponding input is nonzero;
            an unfetched figure hard-errors rather than guessing. When ALL
            inputs are zero the block is not consulted (a return with no
            Schedule 1-A items needs no cache).
        overtime_premium: the FLSA §7 PREMIUM portion only — the "half" of
            time-and-a-half, NOT the whole overtime wage. The note carries the
            warning; the caller/parser must extract the premium, not gross OT.
        primary_age_65 / spouse_age_65: 65-or-older by year end. spouse only
            counts on a JOINT return.

    Returns: per-provision {allowed, disallowed_by_cap, disallowed_by_phaseout}
    dicts, a top-level `total` (sum of alloweds → line 13b), `senior_deduction`
    (= senior allowed, for the Form 6251 AMT addback), and notes.
    """
    fs = _normalize_filing_status(filing_status)
    if isinstance(tax_year, bool) or not isinstance(tax_year, int) \
            or not (2000 <= tax_year <= 2099):
        raise ValueError(f"tax_year must be a 4-digit year integer, got {tax_year!r}")
    for name, flag in (("primary_age_65", primary_age_65),
                       ("spouse_age_65", spouse_age_65)):
        if not isinstance(flag, bool):
            raise ValueError(f"{name} must be a bool, got {flag!r}")
    tips_raw = _sched_a_amount(qualified_tips, "qualified_tips")
    ot_raw = _sched_a_amount(overtime_premium, "overtime_premium")
    car_raw = _sched_a_amount(car_loan_interest, "car_loan_interest")
    senior_eligible = int(primary_age_65) + int(
        spouse_age_65 and fs == "MFJ")

    def _zero(reason=None):
        blank = {"allowed": 0.0, "disallowed_by_cap": 0.0,
                 "disallowed_by_phaseout": 0.0}
        out = {"tips": dict(blank), "overtime": dict(blank),
               "car_loan": dict(blank), "senior": dict(blank),
               "total": 0.0, "senior_deduction": 0.0,
               "notes": [reason] if reason else []}
        return out

    # Effective-year gate: outside TY2025-2028 all four are $0.
    if not (_SCH1A_EFFECTIVE_FROM <= tax_year <= _SCH1A_EFFECTIVE_THROUGH):
        return _zero(
            f"Schedule 1-A deductions (tips/overtime/car-loan/senior) are not "
            f"in effect for TY{tax_year} (OBBBA window "
            f"{_SCH1A_EFFECTIVE_FROM}-{_SCH1A_EFFECTIVE_THROUGH})")

    # No inputs at all → $0 without needing the cache.
    if tips_raw == 0 and ot_raw == 0 and car_raw == 0 and senior_eligible == 0:
        return _zero()

    # MAGI may be NEGATIVE on a loss/NOL year — it's used only to test excess
    # over the phase-out threshold (max(0, magi − threshold)), so a negative
    # MAGI simply yields no phase-out rather than an error. allow_negative.
    magi_v = _f2210_amount(magi, "magi", allow_negative=True)
    notes = []
    group = _sch1a_status_group(fs)
    is_mfs = fs == "MFS"

    def _provision(raw, cap, threshold, per_1000, round_up, jointly_required,
                   label):
        blank = {"allowed": 0.0, "disallowed_by_cap": 0.0,
                 "disallowed_by_phaseout": 0.0}
        if raw == 0:
            return blank
        if jointly_required and is_mfs:
            notes.append(
                f"{label}: $0 — MFS filers cannot claim it (§ requires a "
                "joint return); the ${:,.0f} claimed is disallowed".format(raw))
            return {"allowed": 0.0, "disallowed_by_cap": 0.0,
                    "disallowed_by_phaseout": round(raw, 2)}
        capped = min(raw, cap)
        reduction = _sch1a_per1000_phaseout(magi_v, threshold, per_1000, capped,
                                            round_up)
        allowed = round(max(0.0, capped - reduction), 2)
        return {
            "allowed": allowed,
            "disallowed_by_cap": round(max(0.0, raw - cap), 2),
            "disallowed_by_phaseout": round(capped - allowed, 2),
        }

    # Tips (§224) — joint-filing required; phases out at $100 per WHOLE $1,000
    # (round DOWN — no "or fraction" language). MFS is definitionally $0, so the
    # cache is not consulted for it.
    tips = _provision(
        tips_raw,
        _sch1a_require(limits, "tips_cap") if tips_raw and not is_mfs else 0.0,
        _sch1a_require(limits, f"tips_overtime_phaseout_start.{group}")
        if tips_raw and not is_mfs else 0.0,
        _SCH1A_TIPS_OT_PHASEOUT_PER_1000, False, True, "Qualified tips")
    if tips_raw > 0 and not is_mfs:
        notes.append(
            "For tips from a Schedule C / 1099 trade or business, the deduction "
            "is capped at that trade-or-business's NET PROFIT (Schedule 1-A "
            "line 5) and excludes SSTB (§199A(d)(2)) tip income — v1 does NOT "
            "model those limits, so `qualified_tips` for a self-employed filer "
            "must already be net-profit-capped and SSTB-excluded (a low/"
            "negative-profit or SSTB tipped business would otherwise overstate "
            "the deduction). That net-profit limit is FURTHER REDUCED by the "
            "allocable ½-SE-tax / SE-retirement / SE-health-insurance "
            "deductions per the final Schedule 1-A line-5 instructions, so "
            "`qualified_tips` for a self-employed filer must already reflect "
            "that reduction")

    # Overtime PREMIUM (§225) — joint-filing required; same thresholds/rounding
    # as tips (round DOWN).
    overtime = _provision(
        ot_raw,
        _sch1a_require(limits, f"overtime_cap.{group}")
        if ot_raw and not is_mfs else 0.0,
        _sch1a_require(limits, f"tips_overtime_phaseout_start.{group}")
        if ot_raw and not is_mfs else 0.0,
        _SCH1A_TIPS_OT_PHASEOUT_PER_1000, False, True, "Overtime")
    if ot_raw > 0:
        notes.append(
            "Overtime deduction covers the FLSA premium portion ONLY (the "
            "'half' of time-and-a-half), not the whole overtime wage — "
            "confirm the input is the premium, not gross overtime pay")

    # Car-loan interest (§70203) — JOINT-filing required: the OBBBA car-loan
    # interest deduction is NOT available to a married taxpayer who files
    # separately (MFS), so _provision zeros it with a disallowed note (verified
    # vs IRS / H&R Block / Federal Register guidance — the round-1 "no MFS bar"
    # reading was wrong). Non-MFS filers claim it at the $100K/$200K-MFJ
    # threshold; phases out at $200 per $1,000 "or fraction thereof" (round UP).
    car_loan = _provision(
        car_raw,
        _sch1a_require(limits, "car_loan_cap") if car_raw and not is_mfs else 0.0,
        _sch1a_require(limits, f"car_loan_phaseout_start.{group}")
        if car_raw and not is_mfs else 0.0,
        _SCH1A_CARLOAN_PHASEOUT_PER_1000, True, True, "Car-loan interest")
    if car_raw > 0 and not is_mfs:
        notes.append(
            "car_loan_interest must be the PERSONAL-use portion of the vehicle "
            "loan interest, NET of any interest already deducted on Schedule "
            "C/E/F (business use) — passing gross interest double-deducts the "
            "business share and understates tax")

    # Senior (§70103) — per-person amount × eligible count, joint-required for
    # the spouse's share. The 6% phase-out is applied PER ELIGIBLE PERSON, not
    # once to the combined base: each person's $6,000 is reduced by 6% of the
    # excess MAGI, so a two-senior MFJ couple's deduction reaches $0 at the
    # SAME MAGI a one-senior filer's does (~threshold + amount/6%). Phasing the
    # combined $12,000 once would fully phase ~$100K later (350K vs 250K MFJ)
    # and overstate the deduction for phased-out couples (Codex P1).
    senior = {"allowed": 0.0, "disallowed_by_cap": 0.0,
              "disallowed_by_phaseout": 0.0}
    if senior_eligible > 0:
        if is_mfs:
            notes.append(
                "Senior deduction: $0 — the OBBBA §70103 enhanced senior "
                "deduction requires a joint return for a married filer")
        else:
            per_person = _sch1a_require(limits, "senior_amount_per_person")
            base = per_person * senior_eligible
            thr = _sch1a_require(limits, f"senior_phaseout_start.{group}")
            reduction = (_SCH1A_SENIOR_PHASEOUT_RATE * max(0.0, magi_v - thr))
            per_person_allowed = max(0.0, per_person - reduction)
            allowed = round(senior_eligible * per_person_allowed, 2)
            senior = {
                "allowed": allowed,
                "disallowed_by_cap": 0.0,
                "disallowed_by_phaseout": round(base - allowed, 2),
            }
            notes.append(
                "Senior deduction is IN ADDITION to the §63(f) age-65 "
                "additional standard deduction (they stack) and is available "
                "to itemizers — it is NOT a standard-deduction enhancement")

    if tips["allowed"] or overtime["allowed"] or senior["allowed"]:
        notes.append(
            "Valid-SSN eligibility is the caller's screen: tips (§224), "
            "overtime (§225), and the senior deduction (§70103) require the "
            "recipient/claimant to have a valid SSN — an ITIN filer does NOT "
            "qualify. This function takes amounts + age flags only, so a "
            "non-SSN person's amount must be zeroed / age flag omitted before "
            "the call (otherwise line 13b is overstated)")

    total = round(tips["allowed"] + overtime["allowed"]
                  + car_loan["allowed"] + senior["allowed"], 2)
    return {
        "tips": tips,
        "overtime": overtime,
        "car_loan": car_loan,
        "senior": senior,
        "total": total,
        # Convenience for the Form 6251 AMT addback (§70103 senior is a
        # Schedule 1-A line-37 addback; tips/overtime/car-loan are NOT added
        # back for AMT absent contrary language in the final 6251 instructions).
        "senior_deduction": senior["allowed"],
        "notes": notes,
    }


_CHARITABLE_NONITEMIZER_FROM = 2026  # §170(p), OBBBA §70424 — permanent TY2026+


def compute_charitable_non_itemizer(
    cash_contributions: float,
    filing_status: str,
    tax_year: int,
    itemizes: bool,
    over_250_substantiated: "bool | None" = None,
    amount: "float | None" = None,
    joint_amount: "float | None" = None,
) -> dict:
    """§170(p) (OBBBA §70424) — a permanent BELOW-AGI charitable deduction for
    STANDARD-deduction filers, effective TY2026+.

    CASH gifts only; donor-advised-fund and §509(a)(3) supporting-organization
    gifts do NOT qualify (the caller attests). Mutually exclusive with the
    Schedule A charitable deduction — an itemizer gets $0 here. Does NOT reduce
    AGI (it sits with Schedule 1-A in the line-13 region, below AGI); the §70425
    0.5%-of-AGI itemizer floor does NOT apply; amounts deducted here generate NO
    carryforward. The caps are INDEXED — `amount` (non-joint) and `joint_amount`
    (MFJ) come from federal.charitable_non_itemizer, never hardcoded; an
    unfetched cap hard-errors when the input is nonzero.

    Returns {allowed, disallowed_by_cap, notes}.
    """
    raw = _sched_a_amount(cash_contributions, "cash_contributions")
    fs = _normalize_filing_status(filing_status)
    if isinstance(tax_year, bool) or not isinstance(tax_year, int) \
            or not (2000 <= tax_year <= 2099):
        raise ValueError(f"tax_year must be a 4-digit year integer, got {tax_year!r}")
    if not isinstance(itemizes, bool):
        raise ValueError(f"itemizes must be a bool, got {itemizes!r}")
    if over_250_substantiated is not None \
            and not isinstance(over_250_substantiated, bool):
        raise ValueError(
            "over_250_substantiated must be a boolean or None, "
            f"got {over_250_substantiated!r}")

    notes = []
    if tax_year < _CHARITABLE_NONITEMIZER_FROM:
        notes.append(
            f"§170(p) non-itemizer charitable deduction is not in effect before "
            f"TY{_CHARITABLE_NONITEMIZER_FROM} (OBBBA §70424) — $0")
        return {"allowed": 0.0, "disallowed_by_cap": 0.0, "notes": notes}
    if itemizes:
        notes.append(
            "§170(p) is for STANDARD-deduction filers only — an itemizer claims "
            "cash gifts on Schedule A instead (mutually exclusive); $0 here")
        return {"allowed": 0.0, "disallowed_by_cap": 0.0, "notes": notes}
    if raw == 0:
        return {"allowed": 0.0, "disallowed_by_cap": 0.0, "notes": notes}

    # MFJ uses the joint cap; Single/HoH/MFS/QSS use the non-joint figure (MFS
    # follows the non-joint amount per the statute; QSS does not file jointly).
    cap_value = joint_amount if fs == "MFJ" else amount
    label = "joint_amount" if fs == "MFJ" else "amount"
    if cap_value is None:
        raise ValueError(
            f"federal.charitable_non_itemizer.{label} is unfetched — refusing "
            "to compute the §170(p) deduction without the indexed cap (a guess "
            "would mis-limit it); fetch via /tax-setup")
    cap = _sched_a_amount(cap_value, f"charitable_non_itemizer.{label}")
    allowed = round(min(raw, cap), 2)

    notes.append(
        "CASH gifts only — donor-advised-fund and §509(a)(3) supporting-"
        "organization gifts do NOT qualify for §170(p); confirm the gifts are "
        "direct cash to a qualifying charity")
    notes.append(
        "the §70425 0.5%-of-AGI charitable floor does NOT apply to §170(p) "
        "(that floor is itemizer-only); amounts deducted here carry NO "
        "carryforward")
    if over_250_substantiated is None:
        notes.append(
            "SUBSTANTIATION UNKNOWN: any single gift ≥ $250 requires a "
            "contemporaneous written acknowledgment (§170(f)(8)) — confirm "
            "before filing")
    elif over_250_substantiated is False:
        notes.append(
            "SUBSTANTIATION GATE: gifts ≥ $250 lack the written acknowledgment "
            "— the deduction is disallowed on audit; obtain the letters first")
    return {"allowed": allowed,
            "disallowed_by_cap": round(max(0.0, raw - cap), 2),
            "notes": notes}


# §423 ESPP qualifying-disposition holding periods (IRC §423(a)): a disposition
# is QUALIFYING only when it occurs AFTER both the 2-year period beginning on
# the grant date AND the 1-year period beginning on the purchase (transfer)
# date have expired — strictly more than, per the /tax-harvest
# derive_holding_period precedent (exact-anniversary days still fail).
_ESPP_QUALIFYING_GRANT_YEARS = 2
_ESPP_QUALIFYING_PURCHASE_YEARS = 1


def _espp_date(raw, label: str) -> datetime.date:
    """Parse an ISO date (or accept a date) for the §423 helper — house-style
    strict validation, distinct message per field."""
    if isinstance(raw, datetime.date) and not isinstance(raw, datetime.datetime):
        return raw
    if isinstance(raw, datetime.datetime):
        return raw.date()
    if not isinstance(raw, str):
        raise ValueError(f"{label} must be a YYYY-MM-DD date string, got {raw!r}")
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError as e:
        raise ValueError(f"{label} {raw!r} is not a valid YYYY-MM-DD date: {redact(e)}")


def compute_espp_disposition(
    shares: float,
    grant_fmv_per_share: float,
    purchase_fmv_per_share: float,
    price_paid_per_share: float,
    sale_proceeds: float,
    grant_date,
    purchase_date,
    sale_date,
) -> dict:
    """§423 ESPP disposition split (Form 3922 boxes 3/4/5/8 → ordinary + capital).

    Per sold lot, all per-share box values × `shares` totals:
      - box 3 = grant-date FMV per share (`grant_fmv_per_share`)
      - box 4 = purchase-date FMV per share (`purchase_fmv_per_share`)
      - box 5 = price paid per share (`price_paid_per_share`)
      - box 8 = shares

    QUALIFYING disposition (sold > 2 years after grant AND > 1 year after
    purchase, strictly): ordinary income = LESSER of (grant-date discount) and
    (actual gain), floored at $0 (a loss sale yields $0 ordinary, never
    negative); the remainder is long-term capital gain. The grant-date discount
    is (grant FMV − price paid) per share in v1 — the true §423(c) figure is
    FMV-at-grant × the plan discount %, but the plan's lookback/discount facts
    are not on Form 3922, so `box3 − box5` is the v1 proxy. It can OVERSTATE the
    discount (box 5 is often a lookback-lowered purchase price), which
    overstates ordinary income — the SAFE direction; caveated.

    DISQUALIFYING disposition (fails either holding test): ordinary income =
    (purchase FMV − price paid), floored at $0, REGARDLESS of the sale price;
    the capital basis is (price paid + ordinary income) and the capital
    gain/loss runs from the purchase date (short- or long-term).

    In both branches the corrected capital basis is (price paid + ordinary
    income) — the code-B column (g) adjustment is the caller's
    (broker-reported basis − corrected basis) once the broker figure is known
    (brokers routinely report price-paid-only basis, omitting the ordinary
    component). Returns {classification, ordinary_income, capital_basis,
    capital_gain, term, notes}.
    """
    n = _sched_a_amount(shares, "shares")
    if n == 0:
        raise ValueError("shares must be > 0 for an ESPP disposition")
    g_fmv = _sched_a_amount(grant_fmv_per_share, "grant_fmv_per_share")
    p_fmv = _sched_a_amount(purchase_fmv_per_share, "purchase_fmv_per_share")
    price = _sched_a_amount(price_paid_per_share, "price_paid_per_share")
    proceeds = _sched_a_amount(sale_proceeds, "sale_proceeds")
    gd = _espp_date(grant_date, "grant_date")
    pd = _espp_date(purchase_date, "purchase_date")
    sd = _espp_date(sale_date, "sale_date")
    if pd < gd:
        raise ValueError(
            f"purchase_date {pd} precedes grant_date {gd} — impossible for a "
            "§423 plan (the option is granted before it is exercised)")
    if sd < pd:
        raise ValueError(
            f"sale_date {sd} precedes purchase_date {pd} — a share cannot be "
            "sold before it is purchased")

    price_total = round(price * n, 2)
    notes = []
    qualifying = (sd > anniversary(gd, _ESPP_QUALIFYING_GRANT_YEARS)
                  and sd > anniversary(pd, _ESPP_QUALIFYING_PURCHASE_YEARS))

    if qualifying:
        grant_discount = max(0.0, (g_fmv - price)) * n
        actual_gain = max(0.0, proceeds - price_total)
        ordinary = round(min(grant_discount, actual_gain), 2)
        term = "long"  # a qualifying disposition is always > 1 year from purchase
        notes.append(
            "QUALIFYING §423 disposition (> 2 yr from grant AND > 1 yr from "
            "purchase): ordinary income = lesser of the grant-date discount and "
            "actual gain, floored at $0")
        notes.append(
            "grant-date discount = box3 − box5 (grant FMV − price paid). For a "
            "PLAIN discount plan this is EXACTLY the §423(c)(2) limit (FMV at "
            "grant − option price) — do NOT reduce it. Only for a LOOKBACK plan, "
            "where box5 reflects the lower purchase-date FMV, is the true limit "
            "lower: §423(c)'s flush rule sets the option price 'as if exercised "
            "at grant' (= discount % × grant FMV), so box3 − box5 is then a "
            "conservative UPPER BOUND (may overstate ordinary income → overstates "
            "tax, the safe direction). Reduce it ONLY on documented lookback "
            "plan terms")
        notes.append(
            "the ordinary component generally is NOT reported on W-2 for a "
            "qualifying disposition (the employer usually doesn't know you sold) "
            "→ report it on 1040 line 1h unless documented as already in W-2 box "
            "1; the corrected basis already removes it from the capital gain, so "
            "omitting it from wages would drop it from income entirely")
    else:
        ordinary = round(max(0.0, (p_fmv - price)) * n, 2)
        # Capital-gain term runs from the PURCHASE date: long-term iff sold more
        # than one year after purchase (strictly), same anniversary rule as the
        # qualifying test's 1-year leg.
        term = holding_period(pd, sd)
        notes.append(
            "DISQUALIFYING §423 disposition (sold within 2 yr of grant or 1 yr "
            "of purchase): ordinary income = purchase-date bargain element "
            "(box4 − box5), regardless of sale price")
        notes.append(
            "the ordinary component belongs in W-2 box 1 — if the employer did "
            "NOT include it (common for former employees) it goes to 1040 line "
            "1h; do NOT double-count if the W-2 already includes it")

    capital_basis = round(price_total + ordinary, 2)
    capital_gain = round(proceeds - capital_basis, 2)
    notes.append(
        "corrected capital basis = price paid + ordinary income; the broker "
        "often reports price-paid-only basis, so the Form 8949 code-B column "
        "(g) adjustment = (broker basis − corrected basis) reduces the gain")
    return {
        "classification": "qualifying" if qualifying else "disqualifying",
        "ordinary_income": ordinary,
        "capital_basis": capital_basis,
        "capital_gain": capital_gain,
        "term": term,
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# The one federal tax computation: Form 1040 lines 11 to 24 from their parts
# ---------------------------------------------------------------------------
# Every plan and projection prices with `federal_tax`: a caller turns its own
# inputs into `FederalFacts` and never works out the tax beside it. The return
# builder holds the lines a return records, so it takes line 16 and line 22 from
# here and adds up the rest as the form prints it.


@dataclass(frozen=True)
class FederalLaw:
    """The covered year's figures for one filing status, already fetched."""
    brackets: "list[dict]"
    cg_zero_limit: "float | None" = None
    cg_fifteen_limit: "float | None" = None
    qbi_rate: float = 0.20
    qbi_threshold: "float | None" = None
    qbi_phase_in_range: "float | None" = None
    qbi_minimum: "dict | None" = None
    ctc_per_child: "float | None" = None
    ctc_phase_out_start: "float | None" = None
    addl_medicare_threshold: "float | None" = None
    addl_medicare_rate: float = 0.009
    niit_threshold: "float | None" = None
    niit_rate: float = 0.038
    # The year's printed Tax Table, for a return. A plan leaves it out: a $50
    # row's step would read as a jump in what one more dollar costs.
    tax_table: "dict | None" = None


@dataclass(frozen=True)
class FederalFacts:
    """One household's amounts, each on the line named beside it."""
    total_income: float                 # line 9
    adjustments: float                  # line 10
    deduction: float                    # line 12
    other_deductions: float = 0.0       # lines 13b and 13c
    qualified_dividends: float = 0.0    # line 3a
    net_long_term_gain: float = 0.0     # taxed at the capital-gain rates
    qbi_income: float = 0.0             # Form 8995 line 2, before `half_se_tax`
    half_se_tax: float = 0.0            # left out of `qbi_income` by the caller
    qbi_trade: "dict | None" = None     # its w2_wages, ubia and is_sstb, for Form 8995-A
    qbi_prior_loss: float = 0.0         # an earlier year's loss, already in `qbi_income`
    reit_dividends: float = 0.0         # Form 8995 line 6
    qbi_component: float = 0.0          # a component the return worked, held
    qbi_component_limited: float = 0.0  # its part that shrinks over the income limit: all but the REIT part
    qbi_component_income: float = 0.0   # the taxable income before QBI where the return worked it
    qbi_component_prior_loss: float = 0.0  # an earlier year's loss, already in that part
    ctc_children: int = 0
    other_dependents: int = 0           # each has the smaller credit of Schedule 8812 line 6
    schedule_2_part_1: float = 0.0      # line 17, held
    schedule_3_credits: float = 0.0     # line 20, held
    se_tax: float = 0.0                 # Schedule 2 line 4
    se_earnings: float = 0.0            # Form 8959 line 8
    medicare_wages: float = 0.0         # Form 8959 line 4
    net_investment_income: float = 0.0  # Form 8960 line 8
    magi_addbacks: float = 0.0          # excluded foreign income, for Form 8960 line 13


def line_16_tax(taxable: float, qualified_dividends: float, net_long_term_gain: float, law: FederalLaw,
                *, schedule_d_worksheet: "dict | None" = None) -> "tuple[float, bool]":
    """Line 16, and whether the capital-gain rates lowered it: the Schedule D Tax
    Worksheet where its inputs are given, else the Qualified Dividends and
    Capital Gain Tax Worksheet, else the regular tax."""
    if schedule_d_worksheet is not None:
        priced = compute_schedule_d_tax_worksheet(taxable, **schedule_d_worksheet, tax_table=law.tax_table)
        return priced["final_tax"], True
    zero, fifteen = law.cg_zero_limit, law.cg_fifteen_limit
    # Refuses a gain with a limit missing, so both are there past this line.
    applies = qdcg_worksheet_applies(qualified_dividends + net_long_term_gain, zero, fifteen)
    if applies and zero is not None and fifteen is not None:
        priced = compute_qdcg_tax(taxable, qualified_dividends, net_long_term_gain, law.brackets,
                                         zero, fifteen, tax_table=law.tax_table)
        return priced["final_tax"], priced["used_qdcg_worksheet"]
    return compute_regular_tax(taxable, law.brackets, law.tax_table), False


def line_22_tax(tax: float, schedule_2_part_1: float, credits: float) -> float:
    """Line 16 and Schedule 2 Part I less the nonrefundable credits. They offset
    the AMT too, never the other taxes on line 23."""
    return max(0.0, tax + schedule_2_part_1 - credits)


def _held_qbi_loss(facts: FederalFacts, law: FederalLaw, before_qbi: float) -> float:
    """The most that a held business deduction can lose at a higher income.

    Nothing says what wages stand behind it. Over the limit a service trade
    counts the share of the range that is left, takes an earlier year's loss off
    in full, and with no wages counts that share again. Either no wages or enough
    of them leaves the least; any other trade keeps more."""
    held = facts.qbi_component_limited
    # An income the return can have rounded to whole dollars, or a lower one, loses nothing.
    if law.qbi_threshold is None or not law.qbi_phase_in_range or before_qbi < facts.qbi_component_income + 1:
        return 0.0
    at_return, here = (min(1.0, max(0.0, 1 - (income - law.qbi_threshold) / law.qbi_phase_in_range))
                       for income in (facts.qbi_component_income, before_qbi))
    if not at_return:
        return 0.0  # past the range: what the return has is what the wages allow
    ratio = here / at_return
    earlier = law.qbi_rate * facts.qbi_component_prior_loss * (1 - ratio)
    no_wages, enough_wages = held * ratio ** 2 - earlier * here, held * ratio - earlier
    return held - max(0.0, min(no_wages, enough_wages))


def _qbi(facts: FederalFacts, law: FederalLaw, before_qbi: float, net_capital_gain: float) -> "tuple[float, bool]":
    """Line 13a, and whether it needs Form 8995-A facts that `facts` lacks."""
    allowed, over = 0.0, False
    if facts.qbi_income or facts.reit_dividends:
        qbi_income, limits = facts.qbi_income, {}
        if facts.qbi_trade is not None and law.qbi_phase_in_range:
            limits = {**facts.qbi_trade, "phase_in_range": law.qbi_phase_in_range}
            left = 1 - (before_qbi - (law.qbi_threshold or 0.0)) / law.qbi_phase_in_range
            if facts.qbi_trade["is_sstb"] and 0 < left < 1:
                # A service trade counts this share of the year's income, and then
                # takes the whole earlier loss off it.
                qbi_income -= facts.qbi_prior_loss * (1 / left - 1)
        priced = compute_qbi_deduction(
            qbi_income, facts.reit_dividends, rate=law.qbi_rate, taxable_income_before_qbi=before_qbi,
            net_capital_gain=net_capital_gain, threshold=law.qbi_threshold, half_se_tax=facts.half_se_tax,
            **limits, **(law.qbi_minimum or {}))
        allowed = priced["total_deduction"]
        over = bool(priced.get("over_threshold")) and not priced.get("form_8995a_applied")
    if facts.qbi_component:
        # The component is the return's, W-2 limits included. A plan moves the
        # cap on taxable income, and what the income limit can take away.
        allowed = round(min(allowed + facts.qbi_component - _held_qbi_loss(facts, law, before_qbi),
                            max(0.0, law.qbi_rate * (before_qbi - net_capital_gain))), 2)
    return allowed, over


def child_credit_refund(children: int, others: int, per_child: float, agi: float, phase_out_start: float,
                        limit: "float | None", tax_left: float, earned: float) -> float:
    """Form 1040 line 28: the part of the child credit that comes back (Schedule 8812). `tax_left` is line 18 after the
    credits of Schedule 3, and `limit` the year's most for one child."""
    return compute_child_tax_credit(
        children, per_child, agi, phase_out_start, num_other_dependents=others, tax_liability=tax_left,
        earned_income=max(0.0, earned), actc_limit_per_child=limit)["refundable_actc"]


def federal_tax(facts: FederalFacts, law: FederalLaw) -> dict:
    """Lines 11 to 24 for a household that a plan or a projection describes."""
    agi = max(0.0, facts.total_income - facts.adjustments)
    before_qbi = max(0.0, agi - facts.deduction - facts.other_deductions)
    # Form 8995 line 12 and the capital-gain worksheet price the same quantity.
    net_capital_gain = facts.qualified_dividends + facts.net_long_term_gain
    qbi, over_threshold = _qbi(facts, law, before_qbi, net_capital_gain)
    taxable = max(0.0, before_qbi - qbi)
    tax, used_qdcg = line_16_tax(taxable, facts.qualified_dividends, facts.net_long_term_gain, law)
    ctc = addl = 0.0
    if facts.ctc_children and law.ctc_per_child or facts.other_dependents:
        ctc = compute_child_tax_credit(
            facts.ctc_children if law.ctc_per_child else 0, law.ctc_per_child or 0, agi, law.ctc_phase_out_start or 0,
            num_other_dependents=facts.other_dependents)["credit_allowed"]
    if law.addl_medicare_threshold is not None:
        addl = compute_additional_medicare(facts.medicare_wages, facts.se_earnings, law.addl_medicare_threshold,
                                                  0, rate=law.addl_medicare_rate)["additional_tax"]
    niit = compute_niit(facts.total_income - facts.adjustments + facts.magi_addbacks,
                               facts.net_investment_income, law.niit_threshold, rate=law.niit_rate)
    total = line_22_tax(tax, facts.schedule_2_part_1, ctc + facts.schedule_3_credits) + facts.se_tax + addl + niit
    return {
        "gross_income": round(facts.total_income, 2),
        "adjustments": round(facts.adjustments, 2),
        "agi": round(agi, 2),
        "qbi_deduction": round(qbi, 2),
        "qbi_over_threshold": over_threshold,
        "taxable_income": round(taxable, 2),
        "tax_before_credits": round(tax, 2),
        "used_qdcg": used_qdcg,
        "ctc": round(ctc, 2),
        "se_tax": round(facts.se_tax, 2),
        "additional_medicare": round(addl, 2),
        "niit": round(niit, 2),
        "net_investment_income": round(facts.net_investment_income, 2),
        "total_federal_tax": round(total, 2),
    }


# Form 1040 lines 19, 23 and 28 are typed by the agent. A forgotten credit or tax left a finished-looking return, so the last check compares them
# with the profile and the documents. It stops only where those leave no doubt.
REVIEWED_NII = "form_8960_line_12_net_investment_income"
REVIEWED_EARNED = "schedule_8812_line_18a_earned_income"
_WITHHOLD_ABOVE = 200000  # IRC 3102(f)(1): an employer withholds from what it pays one person above this, whatever the status
_FIRST_SCHEDULE_3A = 2026  # it can lower the refund of the child credit
_ROUNDING = 2.0  # each form can be filled in whole dollars


def _to_the_cent(amount: float) -> str:
    return f"{amount:,.2f}"


def _cached_figure(law: dict, block: str, *keys: str) -> float:
    value = (law.get("federal") or {}).get(block)
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ValueError(f"federal.{block}.{'.'.join(keys)} is not in the tax-law file. Fetch it with /tax-setup")
    return float(value)


CHILD_CREDIT_AGE = 17  # IRC 24(c)(1): a child who has not reached it by the end of the year. Not indexed
NOT_ELIGIBLE = {"no_ssn": "no Social Security number valid for work", "not_qualifying_child": "not a qualifying child, such as a parent or a child who lived elsewhere",
                "taxpayer_no_ssn": "the taxpayer, or both of a joint return, has no such number",
                "not_citizen_or_resident": "not a citizen, national or resident of the United States", "other_parent_claims": "the other parent claims the child"}
_NOT_EVEN_500 = {"not_citizen_or_resident", "other_parent_claims"}  # IRC 24(h)(4)(B), 152(e): no credit for other dependents either


def counts_for_500(person: object) -> bool:
    """A dependent of the credit for other dependents: the answer is no, and its reason does not end this credit too. The template's blank row is nobody."""
    return (isinstance(person, dict) and person.get("ctc_eligible") is False and not person.get("_template_placeholder")
            and person.get("ctc_ineligible_reason") not in _NOT_EVEN_500)


def _age_on_the_last_day(person: dict, year: int) -> "int | None":
    """How old a dependent is on December 31 of the year, None where the profile has no date to say it."""
    try:
        return year - datetime.date.fromisoformat(str(person.get("dob"))).year
    except ValueError:
        return None


def too_old_for_the_child_credit(profile: dict, year: int) -> list[int]:
    """The numbers of the dependents whose answer says yes and whose date of birth says no."""
    return [number for number, person in enumerate(profile.get("dependents") or [], 1)
            if isinstance(person, dict) and person.get("ctc_eligible") and not person.get("_template_placeholder")
            and (age := _age_on_the_last_day(person, year)) is not None and age >= CHILD_CREDIT_AGE]


def _yes_with_a_reason(profile: dict) -> list[int]:
    """The numbers of the dependents whose answer says yes beside a reason that says no."""
    return [number for number, person in enumerate(profile.get("dependents") or [], 1)
            if isinstance(person, dict) and person.get("ctc_eligible") and person.get("ctc_ineligible_reason") and not person.get("_template_placeholder")]


def _two_answers(numbers: list[int]) -> str:
    return (f"Dependent #{', #'.join(map(str, numbers))} of the profile is marked `ctc_eligible` and has a `ctc_ineligible_reason` too. Ask the person which one is "
            "right. If the reason is, set `dependents[].ctc_eligible` to false. If not, clear the reason.")


def child_age_problem(profile: dict, year: object) -> str:
    """For the planners: a child who turns 17 in the year still had last year's yes, and every total of the plan then held 2,200 instead of 500."""
    if type(year) is not int:
        return ""
    people = [(number, person) for number, person in enumerate(profile.get("dependents") or [], 1)
              if isinstance(person, dict) and not person.get("_template_placeholder")]
    if unclear := [number for number, person in people if type(person.get("ctc_eligible")) not in (bool, type(None))]:
        return f"Dependent #{', #'.join(map(str, unclear))} of the profile has a `ctc_eligible` that is not true or false. Write it without quotes."
    if both := _yes_with_a_reason(profile):
        return _two_answers(both)
    if unborn := [number for number, person in people if (age := _age_on_the_last_day(person, year)) is not None and age < 0]:
        return (f"Dependent #{', #'.join(map(str, unborn))} of the profile has a date of birth after {year}. If the date is right, take this person out of "
                f"the {year} profile: a child counts from the year of birth. If not, correct `dependents[].dob`.")
    if unknown := [number for number, person in enumerate(profile.get("dependents") or [], 1)
                   if isinstance(person, dict) and person.get("ctc_eligible") and person.get("dob") and not person.get("_template_placeholder")
                   and _age_on_the_last_day(person, year) is None]:
        return f"Dependent #{', #'.join(map(str, unknown))} of the profile has a date of birth that is not a date. Record `dependents[].dob` as 2015-05-11."
    if not (old := too_old_for_the_child_credit(profile, year)):
        return ""
    return (f"Dependent #{', #'.join(map(str, old))} of the profile is marked `ctc_eligible` and is {CHILD_CREDIT_AGE} or older at the end of {year}. Correct "
            "`dependents[].dob`, or set `dependents[].ctc_eligible` to false: the credit for other dependents is what is left.")


def _child_answers(profile: dict, year: int) -> "tuple[list[str], list[str]]":
    """Where `ctc_eligible` and the other facts of a dependent disagree. The age can end the credit and never gives it: a no at 16 needs its reason."""
    both = _yes_with_a_reason(profile)
    stops, notes = [_two_answers(both)] if both else [], []
    old = too_old_for_the_child_credit(profile, year)
    for number, person in enumerate(profile.get("dependents") or [], 1):
        if not isinstance(person, dict) or person.get("_template_placeholder") or not isinstance(answer := person.get("ctc_eligible"), bool):
            continue
        age, reason, months = _age_on_the_last_day(person, year), person.get("ctc_ineligible_reason"), person.get("months_lived_with_you")
        who = f"Dependent #{number} of the profile"
        if age is None and person.get("dob"):
            stops.append(f"{who} has a date of birth that is not a date. Record `dependents[].dob` as 2015-05-11.")
        elif age is None and not answer and reason not in NOT_ELIGIBLE:
            notes.append(f"{who} has no date of birth, and `ctc_eligible` is false. The credit is larger for a child under {CHILD_CREDIT_AGE}: ask the "
                         "person, and record `dependents[].dob`.")
        elif age is not None and age < 0:
            stops.append(f"{who} has a date of birth after {year}. Correct `dependents[].dob`.")
        elif answer and age is None:
            notes.append(f"{who} is marked `ctc_eligible`, and the profile has no date of birth to show an age under {CHILD_CREDIT_AGE}. Ask for it, and record "
                         "`dependents[].dob`.")
        elif number in old:
            stops.append(f"{who} is {age} at the end of {year}, and the child credit is only for a child under {CHILD_CREDIT_AGE}. Correct `dependents[].dob`, or set "
                         "`dependents[].ctc_eligible` to false: the credit for other dependents is what is left.")
        elif not answer and age is not None and age < CHILD_CREDIT_AGE and reason not in NOT_ELIGIBLE:
            stops.append(f"{who} is {age} at the end of {year}, and `ctc_eligible` is false without a reason. Ask the person, and compare it with Schedule 8812. If the child "
                         "counts, set it to true. If not, record why in `dependents[].ctc_ineligible_reason`: "
                         + "; ".join(f"`{key}` ({text})" for key, text in NOT_ELIGIBLE.items()) + ".")
        elif answer and age and type(months) in (int, float) and months <= 6:
            notes.append(f"{who} counts for the child credit and lived with the taxpayer for {months:g} months. That needs more than half of the year, or a Form 8332 "
                         "that the other parent signed.")
    return stops, notes


def _typed_child_credit(lines: dict, profile: dict, law: dict, status: str, year: int,
                        business_income: float) -> "tuple[list[str], list[str]]":
    """The credit is at least that of the children who surely count, and at most that of everyone who can."""
    from agents.lib.projection import joint_return_key
    stops, asked = _child_answers(profile, year)
    if stops:
        return stops, []
    people = [person for person in profile.get("dependents") or [] if isinstance(person, dict) and not person.get("_template_placeholder")]
    sure = sum(person.get("ctc_eligible") is True for person in people)
    # Without an answer, an age or a reason that says no is still a no.
    ruled_out = [person for person in people if not isinstance(person.get("ctc_eligible"), bool)
                 and (person.get("ctc_ineligible_reason") in NOT_ELIGIBLE or (_age_on_the_last_day(person, year) or 0) >= CHILD_CREDIT_AGE)]
    others = sum(map(counts_for_500, people)) + sum(person.get("ctc_ineligible_reason") not in _NOT_EVEN_500 for person in ruled_out)
    possible = sum(person.get("ctc_eligible") is not False for person in people) - len(ruled_out)
    claimed, refund = lines.get("line_19_ctc") or 0, lines.get("line_28_refundable_actc") or 0
    notes = asked + ([f"The profile does not say if {possible - sure} dependent(s) count for the child credit. Answer `dependents[].ctc_eligible`."]
                     if possible > sure else [])
    if not sure and not claimed and not refund:
        return [], notes
    amount = _cached_figure(law, "child_tax_credit", "amount_per_child") if possible else 0.0
    start = _cached_figure(law, "child_tax_credit", "phase_out_start", joint_return_key(status)) if people else 0.0
    each = _cached_figure(law, "child_tax_credit", "refundable_limit") if possible else 0.0

    def worth(children: int, rest: int) -> float:
        return compute_child_tax_credit(children, amount, max(0, lines.get("line_11_agi") or 0), start, num_other_dependents=rest)["credit_allowed"]
    most, least = worth(possible, others), worth(sure, 0)
    who = f"The profile lists {possible} for the child credit and {others} other dependent(s)"
    fix = ("Work out Step 7 (compute_child_tax_credit) again. If the profile is wrong, correct `dependents[].ctc_eligible`: true only for a child under 17 "
           "at the end of the year with a Social Security number who meets the other rules of Schedule 8812.")
    if claimed + refund > most + _ROUNDING or refund > possible * each + _ROUNDING:
        return [f"{who}. That gives at most {_to_the_cent(most)} on lines 19 and 28 together at this income, and at most {_to_the_cent(possible * each)} "
                f"on line 28. The return has {_to_the_cent(claimed)} and {_to_the_cent(refund)}. {fix}"], []
    if possible > sure and (claimed + refund > worth(sure, others) + _ROUNDING or refund > sure * each + _ROUNDING):
        return [f"The return claims the child credit for a dependent without an answer: {possible - sure} of them. Ask the person, and answer "
                f"`dependents[].ctc_eligible` with `dependents[].dob`. {fix}"], []
    tax = lines.get("line_18_tax_plus_schedule2") or 0
    if claimed > tax + _ROUNDING:
        return [f"Line 19 holds {_to_the_cent(claimed)}, more than the tax on line 18, {_to_the_cent(tax)}. The rest can be a refund on line 28: record "
                f"`nonrefundable_used` on line 19 and `refundable_actc` on line 28. {fix}"], []
    other_credits = lines.get("line_20_schedule3_line8") or 0
    if claimed and claimed + other_credits > tax + _ROUNDING:
        notes.append(f"Lines 19 and 20 hold more credits than the tax on line 18, {_to_the_cent(tax)}. Most credits of line 20 come first: work out the Credit "
                     "Limit Worksheet of Schedule 8812 again, because what line 19 cannot use can be a refund on line 28.")
    flags = profile.get("flags") or {}
    if flags.get("claims_foreign_earned_income_exclusion") and refund:
        return ["Line 28 must be 0: a person who files Form 2555 cannot have the refund of the child credit (IRC 24(d)(3))."], []
    if flags.get("claims_foreign_earned_income_exclusion") or flags.get("lives_abroad"):
        return [], notes  # income left out under Form 2555 lowers the credit and ends its refund
    due = min(least, max(0, tax - other_credits))
    if claimed < due - _ROUNDING:
        return [f"{who}. Line 19 must hold at least {_to_the_cent(due)} at this income and tax, and it has {_to_the_cent(claimed)}. {fix}"], []
    back = min(least - claimed, sure * each)
    reviewed, wages = lines.get(REVIEWED_EARNED), lines.get("line_1z_total_wages") or 0
    if reviewed is not None and (isinstance(reviewed, bool) or not isinstance(reviewed, (int, float)) or not math.isfinite(reviewed) or reviewed < 0):
        raise ValueError(f"form_1040.{REVIEWED_EARNED} must be a number, 0 or more")
    earned = reviewed if reviewed is not None else wages + business_income
    share = .15 * max(0, earned - 2500)
    ask = (f"If the earned income is not {_to_the_cent(earned)}, as with nontaxable combat pay or a Schedule K-1, record line 18a of Schedule 8812 in "
           f"`form_1040.{REVIEWED_EARNED}`.")
    if refund > share + _ROUNDING:
        too_much = f"Line 28 holds {_to_the_cent(refund)}, and 15% of the earned income over 2,500 is {_to_the_cent(share)} (Schedule 8812 line 20)."
        homes = (profile.get("residency") or {}).get("domicile_state"), (profile.get("address") or {}).get("state")
        if possible < 3 and "PR" not in homes:
            return [f"{too_much} {ask} {fix}"], []
        notes.append(f"{too_much} Three children, or a home in Puerto Rico (Part II-B), can allow more: check it with Schedule 8812.")
    back = min(back, share)
    if year < _FIRST_SCHEDULE_3A and refund < back - _ROUNDING:
        return [f"{who}. The credit is larger than the tax, so line 28 must hold at least {_to_the_cent(back)}, and it has {_to_the_cent(refund)}. {ask} {fix}"], []
    return [], notes


def _typed_investment_tax(lines: dict, law: dict, status: str, more_income: bool) -> "float | None":
    """Form 8960 on interest, dividends and the gain, or on the reviewed line 12. None: only that line can say it."""
    from agents.lib.projection import _binary_status_key, _full_status_key
    reviewed = lines.get(REVIEWED_NII)
    income = sum(lines.get(line) or 0 for line in ("line_2b_taxable_interest", "line_3b_ordinary_dividends", "line_7_capital_gain")
                 ) if reviewed is None else reviewed
    unsaid = more_income and reviewed is None
    if income <= 0 and not unsaid or (lines.get("line_11_agi") or 0) <= 0:
        return 0.0
    key = "mfs" if _full_status_key(status) == "mfs" else _binary_status_key(status)
    if unsaid and lines["line_11_agi"] > _cached_figure(law, "niit", "threshold", key):
        return None
    return compute_niit(lines["line_11_agi"], income, _cached_figure(law, "niit", "threshold", key), rate=_cached_figure(law, "niit", "rate"))


def _typed_other_taxes(lines: dict, law: dict, status: str, wages: float, se_tax: float, computed_medicare_tax: float,
                       more_income: bool, hsa_tax: float = 0.0) -> "tuple[list[str], list[str]]":
    """Line 23 holds at least the taxes that the documents show. It can hold others, so more is only a note."""
    from agents.lib.tax_computations.federal.schedule_c import medicare_status_key
    medicare = computed_medicare_tax
    if wages > 0:
        medicare = max(medicare, compute_additional_medicare(
            wages, 0, _cached_figure(law, "additional_medicare_tax", "threshold", medicare_status_key(status)), 0,
            rate=_cached_figure(law, "additional_medicare_tax", "rate"))["additional_tax"])
    investment = _typed_investment_tax(lines, law, status, more_income)
    if investment is None:
        return ["The income is over the limit of Form 8960, and the return has rent, partnership or other income that can belong there. Work out the form "
                f"and record its line 12 in `form_1040.{REVIEWED_NII}`, then its tax on line 23."], []
    known, held = round(se_tax + medicare + investment + hsa_tax, 2), lines.get("line_23_other_taxes") or 0
    parts = "; ".join(f"{name} {_to_the_cent(tax)}" for name, tax in (
        ("self-employment tax", se_tax), ("Additional Medicare Tax (Form 8959)", medicare), ("the 20% on HSA money (Form 8889 line 17b)", hsa_tax),
        ("Net Investment Income Tax (Form 8960)", investment)) if tax)
    if held < known - _ROUNDING:
        less = (f" The last one is worked on interest, dividends and the capital gain. If expenses or a business gain make Form 8960 line 12 smaller, "
                f"record that line in `form_1040.{REVIEWED_NII}`." if investment and lines.get(REVIEWED_NII) is None else "")
        return [f"Line 23 holds {_to_the_cent(held)}, and the documents show at least {_to_the_cent(known)}: {parts}.{less}"], []
    if held > known + _ROUNDING:
        return [], [f"Line 23 holds {_to_the_cent(held - known)} more than the taxes that the documents show ({parts or 'none'}). Say which form it is from, such as "
                    "Form 5329 or Schedule H."]
    return [], []


def compare_typed_lines(lines: dict, profile: dict, law: dict, status: str, year: int, *, medicare_wages: float, highest_medicare_wages: float = 0.0,
                        unread_medicare_wages: float = 0.0, se_tax: float = 0.0, computed_medicare_tax: float = 0.0,
                        business_income: float = 0.0, more_investment_income: bool = False,
                        proved_withholding: float = 0.0, box_6: str = "", hsa_tax: float = 0.0) -> "tuple[list[str], list[str]]":
    """What stops the return, and what the person should look at.

    `highest_medicare_wages`: the largest box 5 of one W-2. `unread_medicare_wages`: box 1 above what `medicare_wages` counts, of each W-2 without a box 5.
    `proved_withholding`: what box 6 and the Forms W-2G prove on line 25c. `box_6`: "missing" when a W-2 with high pay has none in the
    ledger, "high" when it holds more than payroll withholds.
    `business_income`: net profit or loss less half of the self-employment tax. None: there is a business, and its result is not known."""
    stops, notes = _typed_child_credit(lines, profile, law, status, year, business_income)
    more, others = _typed_other_taxes(lines, law, status, medicare_wages, se_tax, computed_medicare_tax, more_investment_income, hsa_tax)
    notes += others
    from agents.lib.tax_computations.federal.schedule_c import medicare_status_key
    limit = ((((law.get("federal") or {}).get("additional_medicare_tax") or {}).get("threshold")) or {}).get(medicare_status_key(status))
    if unread_medicare_wages and limit and medicare_wages + unread_medicare_wages > limit:
        notes.append("A W-2 has no box 5 in the parse ledger, so Additional Medicare Tax cannot be checked. Read box 5 again (/tax-parse).")
    withheld = lines.get("line_25c_other_withholding") or 0
    if box_6 == "high":
        notes.append("Box 6 of the W-2s holds more than 1.45% of box 5 and 0.9% of the pay above 200,000. Read boxes 5 and 6 again: another box can "
                     "stand in their place. If they are right, the rest is a payment on line 25c too, with a reviewed `input.other_withholding`.")
    if box_6 == "missing" and withheld <= proved_withholding + _ROUNDING:
        more.append(f"One W-2 has more than {_WITHHOLD_ABOVE:,} in box 5, so its employer had to withhold Additional Medicare Tax, and line 25c does not hold it. "
                    "Read box 6 again (/tax-parse) and record it as `medicare_tax_withheld`.")
    elif highest_medicare_wages > _WITHHOLD_ABOVE and withheld < proved_withholding - _ROUNDING:
        more.append(f"line 25c holds {_to_the_cent(withheld)}, and box 6 of the W-2s with any Form W-2G shows at least {_to_the_cent(proved_withholding)}. "
                    "Form 8959 Part V: box 6 less 1.45% of box 5 is a payment. Without it the refund is too small.")
    return stops + more, notes


# Normalized income inputs a scenario operates on. Keys map 1:1 to baseline
# extraction in scenario.py. "capital_gains" is net LTCG (preferential); the
# qualified-dividend portion is also preferential. Everything else is ordinary.
# Payments (withholding/estimates) are intentionally absent — they shift the
# balance due, not the tax, and v1 reports only the tax effect.
SCENARIO_INPUT_KEYS = (
    "wages", "taxable_interest", "ordinary_dividends", "qualified_dividends",
    "capital_gains", "ira_distribution", "self_employment_net", "other_income",
)


def _scenario_se(held: dict, net: float, wages: float, ss_wage_base: "float | None") -> dict:
    """SE tax at a scenario's business income, on each owner's own wage base.

    `held` is what the return recorded (`scenario._held_from_return`). Household
    wages stood in for Schedule SE line 8d, so an employee spouse's pay used up
    the freelancer's Social Security limit. A wages change leaves line 8d as
    the return has it: a deferral does not move box 3, and a raise can only
    lower the SE tax held here."""
    owners = held.get("se_owners")
    if not owners:
        if net <= 0:
            return {"se_tax": 0.0, "deductible_half": 0.0, "se_earnings": 0.0}
        return compute_se_tax(net, ss_wage_base=ss_wage_base, w2_ss_wages=max(0.0, wages))
    change = round(net - held["se_net"], 2)
    if change and (len(owners) != 1 or owners[0]["exempt"]):
        raise ValueError("a self-employment change needs one business owner who pays the self-employment tax. "
                         "Two owners have separate Social Security limits, and an approved Form 4361 exempts "
                         "ministry income. Re-run /tax-compute with the change instead")
    totals = {"se_tax": 0.0, "deductible_half": 0.0, "se_earnings": 0.0}
    for owner in owners:
        earnings = round(owner["net"] + change, 2)
        if earnings > 0:
            priced = compute_se_tax(earnings, ss_wage_base=ss_wage_base, w2_ss_wages=owner["ss_wages"])
            totals = {key: round(value + priced[key], 2) for key, value in totals.items()}
    return totals


def _scenario_capital_gain(capital_gains: float, other_income: float, held: "dict | None", loss_limit: float) -> float:
    """What a scenario's long-term result adds to income.

    `other_income` already holds the year's net short-term gain. A loss comes off
    that gain first, and only the rest meets the yearly limit."""
    held = held or {}
    short = held.get("short_term_gain", 0.0)
    if short and capital_gains < -loss_limit and other_income != held.get("other_income_at_start", other_income):
        raise ValueError("A planned loss first comes off the short-term gain, which is part of other_income. The plan changes "
                         "other_income too, so the gain that is left is not known. Price the loss and the change of "
                         "other_income in separate scenarios.")
    return max(capital_gains, -short - loss_limit)


def _scenario_social_security(evidence, merged_inputs, *, ss_wage_base, capital_loss_limit, held=None):
    """Reprice recorded benefits from the original worksheet and cumulative deltas."""
    if evidence is None:
        return 0.0, 0.0
    if not isinstance(evidence, dict) or evidence.get("regular_worksheet_confirmed") is not True:
        raise ValueError("Social Security requires confirmed regular-worksheet evidence")
    original = evidence.get("origin")
    worksheet = evidence.get("worksheet")
    if (not isinstance(original, dict) or set(original) != set(SCENARIO_INPUT_KEYS)
            or not isinstance(worksheet, dict)):
        raise ValueError("Social Security scenario evidence is incomplete")
    required = {"ss_benefits", "other_income", "tax_exempt_interest", "adjustments",
                "filing_status", "lived_apart_from_spouse_all_year",
                "lump_sum_prior_year_benefits", "excluded_income_addbacks"}
    if set(worksheet) != required:
        raise ValueError("Social Security requires every original worksheet input")
    if worksheet["lump_sum_prior_year_benefits"] != 0:
        raise ValueError("Social Security lump-sum election scenarios require separate reviewed worksheets")
    baseline = compute_taxable_ss(**worksheet)
    worksheet = dict(worksheet)
    for key in required - {"filing_status", "lived_apart_from_spouse_all_year"}:
        worksheet[key] = _coerce_numeric(worksheet[key], default=None)
    if worksheet["ss_benefits"] <= 0:
        raise ValueError("Social Security repayment scenarios require separate reviewed worksheets")

    def gross_and_half(values, gains):
        clean = {}
        for key in SCENARIO_INPUT_KEYS:
            try:
                val = _coerce_numeric(values.get(key), default=None)
            except TypeError:
                raise ValueError("Social Security scenario income must be numeric") from None
            if val is None or not math.isfinite(val):
                raise ValueError("Social Security scenario income must be finite")
            clean[key] = val
        gross = sum(clean[k] for k in SCENARIO_INPUT_KEYS
                    if k not in {"qualified_dividends", "capital_gains"})
        gross += _scenario_capital_gain(clean["capital_gains"], clean["other_income"], gains, capital_loss_limit)
        half = _scenario_se(held or {}, clean["self_employment_net"], clean["wages"],
                            ss_wage_base)["deductible_half"]
        return gross, half

    # A planned short-term sale changes the held gain. The return's own worksheet had its own.
    at_start = (held or {}).get("gains_at_start", held)
    original_gross, original_half = gross_and_half(original, at_start)
    changed_gross, changed_half = gross_and_half(merged_inputs, held)
    revised = dict(worksheet)
    revised["other_income"] += changed_gross - original_gross
    revised["adjustments"] += changed_half - original_half
    if revised["adjustments"] < 0:
        raise ValueError("Social Security adjusted deductions need explicit reconciliation")
    taxable = compute_taxable_ss(**revised)["taxable_ss"]
    return taxable, round(taxable - baseline["taxable_ss"], 2)


def scenario_net_investment_income(inputs: dict, held: dict, loss_limit: float) -> float:
    """Form 8960 line 8: interest, ordinary dividends and the net capital gain or loss.

    Line 5a is Form 1040 line 7, so a net loss counts up to the yearly limit and
    the total can be below zero, which owes no tax. A Roth conversion or an IRA
    distribution is not investment income. A forecast year states its own figure."""
    if held.get("net_investment_income") is not None:
        return held["net_investment_income"]
    gain = max(-loss_limit, inputs["capital_gains"] + held.get("short_term_gain", 0.0))
    return round(inputs["taxable_interest"] + inputs["ordinary_dividends"] + gain, 2)


def compute_scenario(
    baseline: dict,
    delta: dict,
    *,
    brackets: list[dict],
    deduction: float,
    cg_zero_limit: float = None,
    cg_fifteen_limit: float = None,
    ss_wage_base: float = None,
    qbi_rate: float = 0.20,
    num_ctc_children: int = 0,
    ctc_per_child: float = None,
    ctc_phase_out_start: float = None,
    addl_medicare_threshold: float = None,
    addl_medicare_rate: float = 0.009,
    capital_loss_limit: float = CAPITAL_LOSS_LIMIT,
    qbi_minimum: "dict | None" = None,
    niit_threshold: "float | None" = None,
    niit_rate: float = 0.038,
    qbi_threshold: "float | None" = None,
    qbi_phase_in_range: "float | None" = None,
    ctc_refundable_limit: "float | None" = None,
    num_other_dependents: int = 0,
) -> dict:
    """Recompute the federal tax outcome for a normalized income set + a signed delta.

    Pure and rates-parameterized — the keystone shared by /tax-scenario (#3) and the
    Roth conversion ladder (#6). It is a SIMPLIFIED federal recompute (it does not
    reproduce every credit/schedule of a filed return); callers anchor the absolute
    figure to the real result.json line 24 and use only the *difference* between two
    compute_scenario calls. The tax itself is `federal_tax`, the same function
    that prices a projection.

    Args:
        baseline: Normalized income inputs (keys in SCENARIO_INPUT_KEYS). Missing keys
                  default to 0.
        delta: Signed additive adjustments (same key space). Applied on top of baseline.
        brackets: Ordinary-income brackets for the filing status.
        deduction: The return's line 12, standard or itemized, held across
                  the baseline and the scenario. It was the cache's standard
                  deduction for every filer, which priced an itemizer from a
                  taxable-income position too high by the difference (AA20);
                  the planning tools pass `scenario.return_deduction`.
        cg_zero_limit, cg_fifteen_limit: QDCG 0%/15% thresholds (binary status key).
                  Required whenever the scenario has qualified dividends or a net
                  long-term gain — `qdcg_worksheet_applies` raises otherwise; an
                  ordinary-income-only scenario runs without them.
        ss_wage_base: SS wage base for SE tax; None falls back to the flat SE rate.
        qbi_rate: Sec 199A rate.
        num_ctc_children, ctc_per_child, ctc_phase_out_start: CTC params; credit is 0
                  unless num_ctc_children and ctc_per_child are both set.
        ctc_refundable_limit: The most of the credit that can come back for each
                  child (Schedule 8812 line 16b). Required where the tax does not
                  use up the credit.
        num_other_dependents: Dependents with the smaller, nonrefundable credit.
        addl_medicare_threshold, addl_medicare_rate: Form 8959 params; skipped when
                  threshold is None.
        capital_loss_limit: Max net capital loss deductible against ordinary income
                  ($3,000; pass $1,500 for MFS).
        niit_threshold, niit_rate: Form 8960 params; the tax is 0 when threshold is None.
        qbi_minimum: `compute_qbi_deduction`'s §70105 arguments for an active
                  trade (tax_year, qbi_minimum, active_qualified_trade).

    Returns:
        Dict with the federal outcome (all rounded to 2 dp):
        gross_income, taxable_ss, adjustments, agi, taxable_income, tax_before_credits, ctc,
        se_tax, additional_medicare, ctc_refund, total_federal_tax, used_qdcg.
        The total is line 24 less `ctc_refund`, so it can be negative: income
        that only uses up an unused child credit lowers the refund by as much.

    Raises:
        ValueError: If any present baseline/delta value is non-numeric (including
            bool), or if brackets are empty (propagated from compute_bracket_tax).
    """
    def merged(key):
        # Missing keys default to 0, but a PRESENT non-numeric value (e.g. a
        # hand-edited/corrupted stacked scenario inputs block) is a hard error —
        # silently coercing it to 0 would compute a materially wrong tax. Consistent
        # with the anchor-numeric validation in scenario.resolve_base.
        try:
            b = _coerce_numeric(baseline.get(key, 0), default=None)
            d = _coerce_numeric(delta.get(key, 0), default=None)
        except TypeError:  # bool is never a valid amount
            raise ValueError(f"scenario input {key!r} must be numeric, got bool")
        if b is None or d is None:
            raise ValueError(f"scenario input {key!r} is not numeric")
        if not math.isfinite(b + d):
            raise ValueError(f"scenario input {key!r} must be finite")
        return b + d

    wages = merged("wages")
    taxable_interest = merged("taxable_interest")
    ordinary_dividends = merged("ordinary_dividends")
    qualified_dividends = merged("qualified_dividends")
    capital_gains = merged("capital_gains")
    ira_distribution = merged("ira_distribution")
    se_net = merged("self_employment_net")
    other_income = merged("other_income")
    # OBBBA Schedule 1-A (line 13b) is a fixed below-AGI deduction for this
    # return — NOT a delta-able income field, so it's read straight from the
    # baseline (constant across the $0-delta and the scenario, so the anchored
    # delta is unchanged in magnitude but priced from the correct, lower
    # taxable-income position — matters near bracket/QDCG/credit thresholds).
    # SECOND-ORDER caveat: a MAGI-INCREASING delta (Roth
    # conversion, wages, cap gains) also phases OUT more of the Schedule 1-A
    # deduction near a threshold — held fixed here, so a delta crossing a
    # phase-out band is modeled slightly too cheap. Not re-derived (the
    # keystone lacks the caps/limits); surfaced in the planning skills' caveats.
    try:
        schedule_1a_deduction = _coerce_numeric(
            baseline.get("schedule_1a_deduction", 0), default=None)
    except TypeError:
        raise ValueError("scenario input 'schedule_1a_deduction' must be numeric, got bool")
    if (schedule_1a_deduction is None
            or not math.isfinite(schedule_1a_deduction)
            or schedule_1a_deduction < 0):
        raise ValueError(
            "scenario input 'schedule_1a_deduction' must be a finite "
            "non-negative number")
    # The deducted SE-tip portion is excluded from QBI; an employee's tips
    # are not. It is a held below-AGI input, not an income delta (X7).
    se_tips = _sched_a_amount(baseline.get("schedule_1a_se_tips", 0), "schedule_1a_se_tips")

    # The return's line 12, validated as the fixed input beside it is: NaN
    # keeps `max(0.0, agi - nan)` at 0.0, a silent $0 of tax, and a negative
    # deduction raises taxable income.
    if (isinstance(deduction, bool) or not isinstance(deduction, (int, float))
            or not math.isfinite(deduction) or deduction < 0):
        raise ValueError(
            "scenario deduction must be a finite non-negative number (the "
            "return's line 12)")

    # What the return recorded beside its income: held, never a delta. Without
    # it (a forecast year, a hand-built input set) wages stand in for boxes 3
    # and 5 and the deductible half of SE tax is the only adjustment.
    held = baseline.get("held") or {}
    se = _scenario_se(held, se_net, wages, ss_wage_base)

    # A net capital LOSS offsets ordinary income only up to the annual limit
    # ($3,000; $1,500 MFS); the excess carries forward (not modeled here). A net GAIN
    # flows in full and also feeds the preferential QDCG bucket below.
    cap_gain_in_gross = _scenario_capital_gain(capital_gains, other_income, held, capital_loss_limit)
    gross = (wages + taxable_interest + ordinary_dividends + cap_gain_in_gross
             + ira_distribution + other_income + se_net)
    taxable_ss, ss_change = _scenario_social_security(
        baseline.get("social_security"), {k: merged(k) for k in SCENARIO_INPUT_KEYS},
        ss_wage_base=ss_wage_base, capital_loss_limit=capital_loss_limit, held=held)
    gross += ss_change
    adjustments = se["deductible_half"] + held.get("other_adjustments", 0.0)
    # Qualified dividends are a subset of ordinary dividends (which are already in
    # gross), so they can never exceed them. Clamp defensively: a malformed input
    # with qualified > ordinary must not move income into the preferential bucket
    # that does not exist in gross income (which would lower tax for free).
    eff_qualified = min(max(0.0, qualified_dividends), max(0.0, ordinary_dividends))

    # The return's own Form 8995 line 2 is already net of the SEP and health
    # insurance deductions, so a scenario moves it by the change.
    recorded_qbi = held.get("qbi_income")
    qbi_income, half, planned_sep = 0.0, 0.0, held.get("planned_sep", 0.0)
    if recorded_qbi is not None:
        qbi_income = max(0.0, recorded_qbi + (se_net - held["se_net"]) - (se["deductible_half"] - held["se_half"]) - planned_sep)
    elif se_net > 0:
        # §199A(c)(4) / Reg. §1.199A-3(b)(1)(vi): net the QBI base by the
        # deductible half of SE tax and a planned SEP-IRA contribution (SE health
        # insurance is not a scenario input). Omitting them overstates the QBI
        # deduction and understates the scenario tax for a self-employed filer.
        qbi_income, half = max(0.0, se_net - min(se_tips, se_net, schedule_1a_deduction) - planned_sep), se["deductible_half"]
    # Floor wages at 0 (mirrors the SE-tax call): a wage-reducing delta can drive
    # merged wages negative, and compute_additional_medicare rejects negative wages.
    # Beside a recorded box 5, a raise lifts it and a cut does not: the cut is
    # usually a 401(k) deferral, which box 5 includes, and holding it can
    # only make the saving read low.
    medicare_wages = (max(0.0, wages) if held.get("medicare_wages") is None else
                      held["medicare_wages"] + max(0.0, wages - held["wages"]))
    # With no wages or property on record, count none: the deduction is then the
    # least it can be. That is safe only for a change that starts under the
    # limit, so the planners refuse a start that is "assumed" or "unknown".
    trade = held.get("qbi_trade")
    facts = FederalFacts(
        total_income=gross, adjustments=adjustments, deduction=deduction,
        other_deductions=schedule_1a_deduction, qualified_dividends=eff_qualified,
        net_long_term_gain=max(0.0, capital_gains), qbi_income=qbi_income, half_se_tax=half,
        qbi_trade=trade or {"w2_wages": 0.0, "ubia": 0.0, "is_sstb": True},
        qbi_prior_loss=held.get("qbi_prior_loss", 0.0), reit_dividends=held.get("reit_dividends", 0.0), qbi_component=held.get("qbi_component", 0.0),
        qbi_component_limited=held.get("qbi_component_limited", 0.0),
        qbi_component_income=held.get("qbi_component_income", 0.0),
        qbi_component_prior_loss=held.get("qbi_component_prior_loss", 0.0),
        ctc_children=num_ctc_children, other_dependents=num_other_dependents,
        schedule_2_part_1=held.get("schedule_2_part_1", 0.0), schedule_3_credits=held.get("schedule_3_credits", 0.0), se_tax=se["se_tax"], se_earnings=se["se_earnings"],
        medicare_wages=medicare_wages, magi_addbacks=held.get("niit_magi_addbacks", 0.0),
        net_investment_income=scenario_net_investment_income(
            {"taxable_interest": taxable_interest, "ordinary_dividends": ordinary_dividends,
             "capital_gains": capital_gains}, held, capital_loss_limit))
    law = FederalLaw(
        brackets=brackets, cg_zero_limit=cg_zero_limit, cg_fifteen_limit=cg_fifteen_limit, qbi_rate=qbi_rate,
        qbi_minimum=qbi_minimum, ctc_per_child=ctc_per_child, ctc_phase_out_start=ctc_phase_out_start,
        addl_medicare_threshold=addl_medicare_threshold, addl_medicare_rate=addl_medicare_rate,
        niit_threshold=niit_threshold, niit_rate=niit_rate, qbi_threshold=qbi_threshold,
        qbi_phase_in_range=qbi_phase_in_range)
    priced = federal_tax(facts, law)
    refund = 0.0
    if num_ctc_children and ctc_per_child:
        # The owners' nets also hold a partner's pay, which Schedule C does not.
        owners = held.get("se_owners")
        profit = sum(owner["net"] for owner in owners) + se_net - held["se_net"] if owners else se_net
        refund = child_credit_refund(
            num_ctc_children, num_other_dependents, ctc_per_child, priced["agi"], ctc_phase_out_start or 0, ctc_refundable_limit,
            tax_left=line_22_tax(priced["tax_before_credits"], facts.schedule_2_part_1, facts.schedule_3_credits),
            earned=wages + profit - se["deductible_half"])
    limit, before_qbi = "", priced["taxable_income"] + priced["qbi_deduction"]
    if qbi_threshold is None:
        limit = "unknown" if qbi_income > half or facts.qbi_component_limited else ""
    elif _held_qbi_loss(facts, law, before_qbi):
        limit = "assumed"
    elif qbi_income > half and before_qbi > qbi_threshold:
        limit = "recorded" if trade else "assumed"
    # What limits the business deduction: nothing, the wages and property on
    # record, none of either, or an income limit that was not fetched.
    return {**priced, "taxable_ss": taxable_ss, "qbi_limit": limit, "ctc_refund": refund,
            "total_federal_tax": round(priced["total_federal_tax"] - refund, 2)}


# ---------------------------------------------------------------------------
# Form 8863 — Education credits (AOTC + LLC), §25A
# ---------------------------------------------------------------------------
# Statutory-fixed parameters (NOT indexed — hardcoded per the ACTC-floor
# precedent). §25A(b): AOTC = 100% of the first $2,000 of qualified expenses
# + 25% of the next $2,000, per student. §25A(c): LLC = 20% of up to $10,000
# of expenses PER RETURN. §25A(i)(5)/(6): 40% of the AOTC is refundable
# unless the taxpayer is a child subject to the §1(g) kiddie conditions.
# §25A(d) (post-CAA-2021, both credits): phase-out over MAGI $80K-$90K
# (single/HoH/QSS) / $160K-$180K (MFJ); MFS may claim NEITHER credit.
_AOTC_TIER1_EXPENSES = 2000.0
_AOTC_TIER1_RATE = 1.00
_AOTC_TIER2_EXPENSES = 2000.0
_AOTC_TIER2_RATE = 0.25
_AOTC_REFUNDABLE_FRACTION = 0.40
_LLC_EXPENSE_CAP = 10000.0
_LLC_RATE = 0.20
# NOTE the status grouping is NOT the usual binary map: Form 8863 groups QSS
# with Single/HoH at $80K-$90K (only MFJ gets the doubled range) — mapping
# QSS→mfj here would phase a QSS filer out too LATE and overstate the credit.
_ED_PHASEOUT = {
    "SINGLE": (80000.0, 90000.0),
    "HOH": (80000.0, 90000.0),
    "QSS": (80000.0, 90000.0),
    "MFJ": (160000.0, 180000.0),
}


def compute_qtp_coordination(
    *,
    qtp_qualified_expenses,
    credit_qualified_expenses,
    tax_free_assistance,
    credit: str | None,
    credit_expenses_allocated,
    credit_on_return: bool,
    aotc_eligible: bool,
    qtp_distributions: list,
) -> dict:
    """Coordinate one student's postsecondary QTP and credit expenses (Pub 970, ch. 7).

    Expenses are before tax-free assistance and after refunds. Each distribution
    carries its ledger doc_id, boxes 1–3, its box 7 distribution code (None when
    blank), use, recipient role and a confirmed recipient_on_return boolean. Keep one worksheet per beneficiary for the year.

    credit_expenses_allocated is what the credit takes into account, whichever
    return claims it, so it reduces the AQEE either way. credit_on_return says
    whether THIS return claims the credit: in Pub 970's Example 2 the parents
    claim it and the student's own return reports the earnings, so the
    student's row passes no expenses to compute_education_credits.
    """
    from agents.lib.tax_computations.federal.government_benefits import _money

    qtp_expenses = _money(qtp_qualified_expenses, "QTP qualified expenses")
    credit_expenses = _money(credit_qualified_expenses, "credit qualified expenses")
    assistance = _money(tax_free_assistance, "tax-free assistance")
    allocated = _money(credit_expenses_allocated, "credit expenses allocated")
    cap = {"AOTC": _AOTC_TIER1_EXPENSES + _AOTC_TIER2_EXPENSES, "LLC": _LLC_EXPENSE_CAP, None: 0.0}
    if credit not in cap:
        raise ValueError("select AOTC, LLC or no education credit")
    if type(aotc_eligible) is not bool or (credit == "AOTC" and not aotc_eligible):
        raise ValueError("confirm AOTC eligibility before allocating AOTC expenses")
    if type(credit_on_return) is not bool or (credit is None and credit_on_return):
        raise ValueError("confirm whether this return claims the selected credit")
    if credit_expenses > qtp_expenses:
        raise ValueError("credit qualified expenses exceed QTP qualified expenses")
    if allocated > max(0.0, round(credit_expenses - assistance, 2)):
        raise ValueError("credit allocation exceeds adjusted credit expenses")
    if allocated > cap[credit]:
        raise ValueError("credit allocation exceeds the selected credit's expense limit")
    if not isinstance(qtp_distributions, list):
        raise ValueError("qtp_distributions must be a list of Form 1099-Q rows")
    rows = []
    doc_ids = set()
    for row in qtp_distributions:
        if not isinstance(row, dict):
            raise ValueError("each Form 1099-Q row must be an object")
        doc_id = row.get("doc_id")
        if not isinstance(doc_id, str) or not doc_id.strip() or doc_id in doc_ids:
            raise ValueError("each Form 1099-Q needs a unique ledger doc_id")
        doc_ids.add(doc_id)
        if row.get("use") != "postsecondary":
            raise ValueError("QTP coordination supports postsecondary expenses only")
        # Required, so box 7 is read: excess Coverdell contributions carry
        # earnings taxable whatever the expenses, and a death or prohibited
        # transaction payout is not the student's expense. Disability (4)
        # excuses only the additional tax.
        code = row.get("box_7_code", "")
        if code in ("2", "3", "5", "6"):
            raise ValueError(f"Form 1099-Q box 7 code {code} needs separate preparation: excess "
                             "contributions (2, 3), death (5) or a prohibited transaction (6)")
        if code == "FMV":
            raise ValueError("a Coverdell ESA reporting FMV in box 7 leaves boxes 2 and 3 blank: its earnings "
                             "need the account's contribution records and separate preparation")
        if code not in (None, "1", "4"):
            raise ValueError("record Form 1099-Q box 7's distribution code, \"FMV\" when it holds a value, "
                             "or None when it is blank")
        recipient = row.get("recipient")
        on_return = row.get("recipient_on_return")
        if recipient not in ("beneficiary", "account_owner") or type(on_return) is not bool:
            raise ValueError("identify the Form 1099-Q recipient and confirm whether they file on this return")
        gross = _money(row.get("box_1"), "Form 1099-Q box 1")
        earnings = _money(row.get("box_2"), "Form 1099-Q box 2", signed=True)
        basis = _money(row.get("box_3"), "Form 1099-Q box 3")
        if gross != round(earnings + basis, 2):
            raise ValueError("Form 1099-Q box 1 must equal boxes 2 plus 3")
        rows.append({"doc_id": doc_id, "use": "postsecondary", "recipient": recipient,
                     "recipient_on_return": on_return, "box_1": gross, "box_2": earnings, "box_3": basis,
                     "box_7_code": code})
    gross_total = _money(sum(row["box_1"] for row in rows), "QTP gross distributions")
    earnings_total = _money(sum(row["box_2"] for row in rows), "QTP reported earnings", signed=True)
    aqee = max(0.0, round(qtp_expenses - assistance - allocated, 2))
    taxable_fraction = max(0.0, round(gross_total - aqee, 2)) / gross_total if gross_total else 0.0
    # A final-year loss is permitted in box 2. It contributes zero taxable
    # income and cannot offset the earnings of a separate distribution.
    positive_earnings = [max(0.0, row["box_2"]) for row in rows]
    taxable_on_return = _money(
        sum(earnings for earnings, row in zip(positive_earnings, rows) if row["recipient_on_return"])
        * taxable_fraction, "taxable QTP earnings on this return")
    return {
        "qtp_qualified_expenses": qtp_expenses, "credit_qualified_expenses": credit_expenses,
        "tax_free_assistance": assistance, "credit": credit, "credit_expenses_allocated": allocated,
        "credit_on_return": credit_on_return, "aotc_eligible": aotc_eligible,
        "qualified_expenses": allocated if credit_on_return else 0.0, "qtp_distributions": rows,
        "qtp_gross_distributions_total": gross_total, "qtp_earnings_total": earnings_total,
        "qtp_adjusted_qualified_expenses": aqee,
        "qtp_taxable_earnings": _money(sum(positive_earnings) * taxable_fraction, "taxable QTP earnings"),
        "qtp_taxable_earnings_on_return": taxable_on_return,
        # The scholarship and credit exceptions cover every taxable dollar
        # until the distributions pass the GROSS expenses (Form 5329 line 6);
        # with no taxable earnings here, no additional tax is due here.
        "qtp_over_distribution_on_return": gross_total > qtp_expenses and taxable_on_return > 0,
    }


def qtp_student_rows(result: dict) -> list[dict]:
    """The coordinated rows of form_8863.students; a pre-worksheet section has none."""
    section = result.get("form_8863")
    if section is None:
        return []
    if not isinstance(section, dict) or not isinstance(section.get("students", []), list):
        raise ValueError("form_8863.students must be a list")
    return [row for row in section.get("students", []) if isinstance(row, dict)
            and any(key.startswith("qtp_") for key in row)]


def compute_education_credits(
    magi: float,
    filing_status: str,
    students: list,
    tax_liability: float = None,
    no_refundable_aotc: bool = False,
) -> dict:
    """Form 8863 education credits — AOTC (per student) + LLC (per return).

    With no recorded election, AOTC-eligible students use the AOTC and the
    others pool into the LLC. A coordinated QTP worksheet gives the election.

    Args:
        magi: Modified AGI (AGI + FEIE/foreign-housing/Puerto-Rico exclusions
            — MAGI≈AGI for domestic filers).
        filing_status: canonical Single/MFJ/MFS/HoH/QSS. MFS → neither credit
            (§25A(g)(6)); QSS phases out on the SINGLE range (Form 8863).
        students: list of dicts, each with:
            qualified_expenses: adjusted qualified education expenses —
                tuition + required fees (+ course materials for AOTC), NET of
                tax-free scholarships/grants, employer assistance, and
                expenses used for tax-free 529/Coverdell distributions.
                Use compute_qtp_coordination for postsecondary QTPs. MUST belong to the
                taxpayer, spouse, or a dependent CLAIMED on this return
                (§25A(f)(1)(A)) — the caller screens claimants; a dependent
                student's own payments count as the parent's (§25A(g)(3)).
            aotc_eligible: bool — degree program, at least half-time, within
                the first 4 years, AOTC claimed fewer than 4 prior years, no
                felony drug conviction (all user-asserted facts).
            credit: optional recorded election: AOTC, LLC, or None with zero
                expenses. With the key absent, use the default assignment.
            credit_on_return: optional; False (a compute_qtp_coordination
                row whose credit another return claims) skips the student,
                with zero expenses.
            name: optional label echoed in the assignment.
        tax_liability: Credit Limit Worksheet amount (Form 1040 line 18 minus
            the nonrefundable credits claimed BEFORE education credits —
            currently just the FTC in this pipeline). None skips the limit
            (potential-credit behavior).
        no_refundable_aotc: Form 8863 line 7 checkbox — a taxpayer who was
            under 24 with the §25A(i)(5) kiddie conditions gets NO refundable
            AOTC (the 40% slice folds back into the nonrefundable pot).

    Returns dict with allowed, aotc_tentative, llc_tentative, phase-out
    ratios (FULL precision — compliant with the form's "at least three
    places" rounding rule and matches tax software), refundable_aotc
    (Form 1040 line 29),
    nonrefundable_credit (Schedule 3 line 3, tax-limited when tax_liability
    given), per-student assignment, and notes.
    """
    magi_v = _f2210_amount(magi, "magi", allow_negative=True)
    fs = _normalize_filing_status(filing_status)
    if not isinstance(no_refundable_aotc, bool):
        raise ValueError("no_refundable_aotc must be a bool")
    if tax_liability is not None:
        tax_liability = _f2210_amount(tax_liability, "tax_liability")
    if not isinstance(students, list) or not students:
        raise ValueError("students must be a non-empty list of student dicts")

    notes = []
    if fs == "MFS":
        return {
            "allowed": False,
            "aotc_tentative": 0.0, "llc_tentative": 0.0,
            "phase_out_ratio": 0.0,
            "refundable_aotc": 0.0, "aotc_nonrefundable": 0.0,
            "llc_after_phaseout": 0.0, "nonrefundable_credit": 0.0,
            "assignment": [],
            "notes": ["MFS may claim neither education credit (§25A(g)(6))."],
        }

    lower, upper = _ED_PHASEOUT[fs]
    if magi_v >= upper:
        ratio = 0.0
    elif magi_v <= lower:
        ratio = 1.0
    else:
        ratio = (upper - magi_v) / (upper - lower)
    if 0.0 < ratio < 1.0:
        notes.append(
            f"MAGI {magi_v:,.0f} is inside the {lower:,.0f}-{upper:,.0f} "
            f"phase-out — both credits scaled by {ratio:.4f} (full "
            f"precision; Form 8863 rounds to 3 decimals)."
        )
    elif ratio == 0.0:
        notes.append(
            f"MAGI {magi_v:,.0f} is at or above {upper:,.0f} — both "
            f"education credits fully phased out."
        )

    aotc_tentative = 0.0
    llc_pool = 0.0
    assignment = []
    for i, st in enumerate(students):
        if not isinstance(st, dict):
            raise ValueError(f"students[{i}] must be a dict")
        exp = _f2210_amount(st.get("qualified_expenses"),
                            f"students[{i}].qualified_expenses")
        eligible = st.get("aotc_eligible")
        if not isinstance(eligible, bool):
            raise ValueError(
                f"students[{i}].aotc_eligible must be a bool (the AOTC "
                f"eligibility facts are user-asserted — absence is not 'no')")
        election = st.get("credit", "AOTC" if eligible else "LLC")
        if election not in ("AOTC", "LLC", None) or (election == "AOTC" and not eligible):
            raise ValueError("selected education credit must be eligible")
        if election is None or st.get("credit_on_return") is False:
            if exp:
                raise ValueError("education expenses allocated without a credit claimed on this return")
            continue
        label = st.get("name") or f"student {i + 1}"
        if election == "AOTC":
            credit = (_AOTC_TIER1_RATE * min(exp, _AOTC_TIER1_EXPENSES)
                      + _AOTC_TIER2_RATE * max(
                          0.0, min(exp, _AOTC_TIER1_EXPENSES
                                   + _AOTC_TIER2_EXPENSES)
                          - _AOTC_TIER1_EXPENSES))
            aotc_tentative += credit
            if exp < _AOTC_TIER1_EXPENSES + _AOTC_TIER2_EXPENSES:
                # Within-year dominance over the LLC still holds, but §25A
                # caps AOTC at 4 LIFETIME years per student and the credit
                # is elective — a low-expense year burns a claim worth up
                # to $2,500 in a full year.
                notes.append(
                    f"{label}: AOTC claimed on {exp:,.0f} of expenses "
                    f"(under the $4,000 that earns the full $2,500) — this "
                    f"consumes one of the student's 4 lifetime AOTC years; "
                    f"to defer, keep aotc_eligible and record credit LLC "
                    f"or None if future years will have higher expenses.")
            assignment.append({"name": label, "credit": "AOTC",
                               "expenses_used": round(min(exp, 4000.0), 2),
                               "tentative": round(credit, 2)})
        else:
            llc_pool += exp
            assignment.append({"name": label, "credit": "LLC",
                               "expenses_used": round(exp, 2),
                               "tentative": None})

    llc_tentative = _LLC_RATE * min(llc_pool, _LLC_EXPENSE_CAP)
    if llc_pool > _LLC_EXPENSE_CAP:
        notes.append(
            f"LLC expense pool {llc_pool:,.0f} exceeds the $10,000 "
            f"per-RETURN cap — {llc_pool - _LLC_EXPENSE_CAP:,.0f} of "
            f"expenses earn no credit.")

    aotc_after = aotc_tentative * ratio
    llc_after = llc_tentative * ratio

    if no_refundable_aotc:
        refundable = 0.0
        aotc_nonref = aotc_after
        if aotc_after > 0:
            notes.append(
                "Form 8863 line 7 checkbox: taxpayer meets the §25A(i)(5) "
                "under-24 conditions — the 40% refundable slice folds back "
                "into the nonrefundable credit.")
    else:
        refundable = aotc_after * _AOTC_REFUNDABLE_FRACTION
        aotc_nonref = aotc_after - refundable

    nonref_total = aotc_nonref + llc_after
    if tax_liability is not None and nonref_total > tax_liability:
        notes.append(
            f"Nonrefundable education credits limited by tax: "
            f"{nonref_total:,.2f} tentative vs {tax_liability:,.2f} "
            f"available — the excess is NOT refundable and does not carry "
            f"forward.")
        nonref_total = tax_liability

    return {
        "allowed": True,
        "aotc_tentative": round(aotc_tentative, 2),
        "llc_tentative": round(llc_tentative, 2),
        "phase_out_ratio": ratio,
        "refundable_aotc": round(refundable, 2),
        "aotc_nonrefundable": round(aotc_nonref, 2),
        "llc_after_phaseout": round(llc_after, 2),
        "nonrefundable_credit": round(nonref_total, 2),
        "assignment": assignment,
        "notes": notes,
    }




# --- §6601/§6622 underpayment interest (M3) -------------------------------
# §6621 sets the underpayment rate = federal short-term rate + 3 points,
# announced QUARTERLY (effective Jan 1 / Apr 1 / Jul 1 / Oct 1). §6622 requires
# the interest to be COMPOUNDED DAILY. Interest on a late-paid balance runs from
# the return due date (unextended — an extension of time to file is not an
# extension of time to pay) to the pay date. This shares the underpayment_rates
# cache and the _f2210 rate/date validators with compute_form_2210, but differs
# in two deliberate ways: (1) DAILY COMPOUNDING, not the simple-interest 2210
# worksheet convention; (2) NO silent "last rate persists" extrapolation — a
# quarterly rate is authoritative only for ITS quarter, so past the last cached
# quarter the interest is reported as PARTIAL-through-a-date with a loud degrade,
# never a guessed rate across an uncovered quarter (the Oct-15-extension case the
# 2210 fetch window, Apr-of-TY..Apr-of-TY+1, does not reach).

























# --- W2: the state package ------------------------------------------------
#
# RE-EXPORTED so that `from agents.lib.tax_computations import compute_ny_tax`
# keeps working. Thirty modules and fifteen test modules import from this name;
# a split that changed it would be a rename dressed as a move, and the roadmap
# asked for a move. The private `_ny_*` helpers come across too — the New York
# tests reach for them by name, and a test that has to import from a deeper
# path than the code under test knows about is a seam in the wrong place.
# The shared primitives, imported back under the names the federal code below
# calls them by — this is not only a re-export. `_coerce_numeric` in particular
# is addressed as `tax_computations._coerce_numeric` from outside the package,
# by tests and by the review-subagent acceptance fixture.
from agents.lib.tax_computations.federal.ira_basis import compute_individual_8606  # noqa: E402,F401
from agents.lib.tax_computations.charitable import (  # noqa: E402,F401
    settle_charitable_ledger,
    validate_charitable_ledger,
)
from agents.lib.tax_computations._shared import (  # noqa: F401
    qdcg_worksheet_applies,
    _CHARITY_APPRECIATED_AGI_CAP,
    _SCHED_A_MEDICAL_FLOOR,
    _amount,
    _coerce_numeric,
    _f2210_amount,
    _medical_deductible,
    _multi_employer_excess,
    _normalize_filing_status,
    _prorated_mortgage_interest,
    _sched_a_amount,
    _split_remainder_last,
    _table_row_tax,
    _validated_withholding_list,
)
# The federal forms that have moved into `federal/`, re-exported under the
# addresses they already had. Twenty-three of the thirty-six names are reached
# from outside their own module; the other thirteen are each module's private
# machinery and are left there, because a re-export nothing imports is an
# address this file has to keep valid forever in exchange for nothing.

from agents.lib.tax_computations.federal.penalties import (  # noqa: E402,F401
    DE_MINIMIS_BALANCE,
    PRIOR_YEAR_AGI_THRESHOLD,
    PRIOR_YEAR_AGI_THRESHOLD_MFS,
    PRIOR_YEAR_FACTOR,
    PRIOR_YEAR_FACTOR_HIGH,
    _next_quarter_start,
    _quarter_start_on_or_before,
    compute_form_2210,
    compute_late_filing_penalty,
    compute_underpayment_interest,
    prior_year_agi_threshold,
    prior_year_prong,
)

from agents.lib.tax_computations.federal.international import (  # noqa: E402,F401
    FORM_8938_THRESHOLDS,
    _RETURN_DUE_POSTPONED,
    _return_due_date,
    check_form_8938_required,
    compute_ftc_limitation,
    compute_pfic_1291,
    compute_pfic_excess_distribution,
    compute_section_988,
)

from agents.lib.tax_computations.federal import salt as _salt_rule  # noqa: E402
from agents.lib.tax_computations.federal.amt import (  # noqa: E402,F401
    _resolve_amt_phaseout_rate,
    compute_form_6251,
    compute_form_8801_credit,
)


from agents.lib.tax_computations.federal.government_benefits import (  # noqa: E402,F401
    compute_government_benefits,
)
from agents.lib.tax_computations.federal.misc_income import (  # noqa: E402,F401
    classify_misc_income, compute_schedule1_other,
)
from agents.lib.tax_computations.federal.gambling_income import (  # noqa: E402,F401
    classify_w2g_income, compute_w2g_totals, compute_other_forms_withholding,
)

# California — same contract as New York below, and the same reason for it.
from agents.lib.tax_computations.state.ca import (  # noqa: E402,F401
    compute_ca_540,
    compute_ca_5805,
    compute_ca_exemption_credit,
    compute_ca_itemized,
    compute_ca_schedule_p,
    compute_ca_schedule_ca,
    compute_excess_sdi,
)
from agents.lib.tax_computations.state.ca_nonresident import (  # noqa: E402,F401
    ca_540nr_plan, compute_ca_540nr, compute_ca_540nr_amt,
)


# North Carolina — the same contract as California and New York above.
from agents.lib.tax_computations.state.ny_nonresident import (  # noqa: E402,F401
    compute_ny_it203, compute_nyc_part_year, ny_it203_plan,
)

from agents.lib.tax_computations.state.wa import compute_wa_capital_gains  # noqa: E402,F401

from agents.lib.tax_computations.state.generic import (  # noqa: E402,F401
    compute_state_modifications,
    state_local_requirements,
    state_rules_for_year,
)

from agents.lib.tax_computations.federal.rentals import (  # noqa: E402,F401
    compute_residential_depreciation,
    compute_rental_passive_losses,
    compute_residential_rental_return,
)

from agents.lib.tax_computations.state.ca_credits import (  # noqa: E402,F401
    compute_ca_amt_credit,
    compute_ca_ptet_owner,
    compute_ca_credit_order,
)

from agents.lib.tax_computations.state.nc import (  # noqa: E402,F401
    compute_nc_child_deduction,
    compute_nc_d400,
    compute_nc_deduction_choice,
    compute_nc_itemized,
    compute_nc_other_state_credit,
    compute_nc_schedule_s,
    compute_nc_tax,
)


# New York, re-exported so that `tax_computations.<name>` keeps working. The
# callers are skill MARKDOWN as well as code — an instruction file naming a
# function is not something a sweep can find and rewrite — so the addresses
# stay where they were and the code moves beneath them.
#
# The PUBLIC names plus `_ny_round_half_up`, which the New York tests reach for
# by name. Ten other privates were re-exported alongside it and referenced
# NOWHERE outside `state/ny.py`; a re-export nothing imports is an address this
# file has to keep valid forever in exchange for nothing.
from agents.lib.tax_computations.state.ny import (  # noqa: E402,F401
    NY_HOUSEHOLD_LINES,
    NY_HOUSEHOLD_METHODS,
    compute_city_and_yonkers_total,
    ny_household_refusals,
    compute_mctmt,
    compute_ny_agi,
    compute_ny_household_credit,
    compute_ny_itemized,
    compute_ny_modifications,
    compute_ny_pension_exclusion,
    compute_ny_ptet_owner,
    compute_ny_required_annual_payment,
    compute_ny_settlement,
    compute_ny_state_tax_total,
    compute_ny_tax,
    compute_nyc_taxable_income,
    compute_nyc_resident_tax,
    compute_yonkers_nonresident_earnings_tax,
    compute_yonkers_resident_surcharge,
    _ny_round_half_up,
)
