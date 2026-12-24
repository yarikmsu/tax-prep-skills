"""AA121: the federal Tax Table where Form 1040 requires it.

Below its ceiling Form 1040 prices line 16, and each ordinary-tax line of the
two capital-gain worksheets, with the Tax Table: the brackets at each row's
midpoint, rounded half up to the dollar. Exact brackets sit a few dollars either
side of it, so the filed return used to differ from the one the IRS processes.

Expected figures are read off the printed TY2025 Tax Table (Publication 1040
(2025), https://www.irs.gov/pub/irs-prior/p1040--2025.pdf) and its Tax
Computation Worksheet, with Rev. Proc. 2024-40's brackets; each comment names
the row. The return builder's own cases are in test_return_builder.py.
"""

import copy
import json
import math
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents.lib import projection as P  # noqa: E402
from agents.lib import tax_law_fetcher as F  # noqa: E402
from agents.lib.tax_computations import (  # noqa: E402
    TAX_TABLE_COLUMNS,
    check_tax_table,
    compute_bracket_tax,
    compute_qdcg_tax,
    compute_regular_tax,
    compute_scenario,
    compute_schedule_d_tax_worksheet,
)
from agents.lib.tax_computations.federal import applicable_law  # noqa: E402
from tests.filing_law import TY2025_TAX_TABLE, ty2025_brackets  # noqa: E402

SINGLE = ty2025_brackets("single")
P1040 = "https://www.irs.gov/pub/irs-prior/p1040--2025.pdf"
NOW = datetime(2026, 2, 1, 12, 0, 0)


# The pinned $30,000-$30,050 row, which the cases below misread one field at a time.
ROW_30000 = next(i for i, row in enumerate(TY2025_TAX_TABLE["pinned_rows"]) if row["at_least"] == 30000)


def _table():
    return copy.deepcopy(TY2025_TAX_TABLE)


def _without(*floors):
    """The printed table with the pinned rows starting at `floors` dropped."""
    return dict(_table(), pinned_rows=[row for row in TY2025_TAX_TABLE["pinned_rows"]
                                       if row["at_least"] not in floors])


def test_the_30000_single_row_is_3365():
    # Row $30,000-$30,050 at its $30,025 midpoint: $1,192.50 + 12% x $18,100
    # = $3,364.50, printed $3,365. Exact brackets on $30,000 give $3,361.50,
    # and a half-even rounding of the midpoint tax would give $3,364.
    assert compute_regular_tax(30000, SINGLE, _table()) == 3365
    assert compute_bracket_tax(30000, SINGLE)[0] == 3361.50


@pytest.mark.parametrize("amount,printed", [
    (30000, 3365), (30049.99, 3365),  # row $30,000-$30,050
    (30050, 3371),                    # row $30,050-$30,100
    (0, 0), (4.99, 0),                # row $0-$5
    (5, 1),                           # row $5-$15
    (24.99, 2),                       # row $15-$25
    (25, 4),                          # row $25-$50
    (2999.99, 299),                   # row $2,975-$3,000
    (3000, 303),                      # row $3,000-$3,050
])
def test_both_edges_of_a_row(amount, printed):
    # Each row is "at least" its floor "but less than" its ceiling, and the
    # rows below $3,000 are narrower than $50.
    assert compute_regular_tax(amount, SINGLE, _table()) == printed


def test_99999_is_the_table_and_100000_the_tax_computation_worksheet():
    # $99,999 is row $99,950-$100,000, $16,909. $100,000 is the Tax
    # Computation Worksheet: $100,000 x 22% - $5,086.00 = $16,914.00.
    assert compute_regular_tax(99999, SINGLE, _table()) == 16909
    assert compute_regular_tax(100000, SINGLE, _table()) == 16914.00
    assert compute_regular_tax(100000, SINGLE, {"worksheet_min_income": 100000, "max_taxable_income": 100000}) == 16914.00


def test_every_column_prices_every_pinned_row():
    brackets = {column: ty2025_brackets(column) for column in TAX_TABLE_COLUMNS}
    check_tax_table(_table(), brackets)
    for row in TY2025_TAX_TABLE["pinned_rows"]:
        for column in TAX_TABLE_COLUMNS:
            assert compute_regular_tax(row["at_least"], brackets[column], _table()) == row[column]


def test_the_qdcg_worksheet_prices_each_ordinary_line_on_its_own_amount():
    # $120,000 taxable with $30,000 of qualified dividends: line 5 is $90,000,
    # so line 22 is row $90,000-$90,050, $14,720, while line 24 on $120,000 is
    # the Tax Computation Worksheet, $120,000 x 24% - $7,153 = $21,647. Line 18
    # 30,000 x 15% = 4,500; line 25 $19,220. Exact brackets price line 22 at
    # $14,714 and line 25 at $19,214.
    filed = compute_qdcg_tax(120000, 30000, 0, SINGLE, 48350, 533400, tax_table=_table())
    assert (filed["ordinary_tax"], filed["regular_tax"], filed["final_tax"]) == (14720, 21647, 19220)
    assert compute_qdcg_tax(120000, 30000, 0, SINGLE, 48350, 533400)["final_tax"] == 19214


def test_the_schedule_d_worksheet_prices_line_44_with_the_table_and_line_46_with_the_worksheet():
    # $105,000 taxable, $10,000 of qualified dividends and a $5,000 §1250 gain
    # (Schedule D lines 15, 16 and 19). Line 10 15,000, line 13 10,000, line 18
    # 90,000, line 20 min(95,000, 105,000), line 21 95,000: line 44 is row
    # $95,000-$95,050, $15,820. Line 31 10,000 x 15% = 1,500; line 39 is 0, the
    # gain sitting inside line 21. Line 46 on $105,000 is the Tax Computation
    # Worksheet, $105,000 x 24% - $7,153 = $18,047; line 47 $17,320. Exact
    # brackets price line 44 at $15,814 and line 47 at $17,314.
    def worksheet(table):
        return compute_schedule_d_tax_worksheet(
            105000, 10000, 5000, 5000, 0, 5000, SINGLE, 48350, 533400,
            form_4952_line_4g=0, form_4952_line_4e=0, tax_table=table)
    filed = worksheet(_table())
    assert (filed["line_21"], filed["line_44"], filed["line_46"], filed["final_tax"]) == (95000, 15820, 18047, 17320)
    assert worksheet(None)["final_tax"] == 17314


def test_planning_keeps_exact_brackets():
    # The table is opt-in: projection and scenarios price $30,000 single at
    # $3,361.50 even with the table in the cache, so a marginal answer has no
    # $50 steps.
    law = {"tax_year": 2025, "federal": {
        "filing_statuses": {"single": {"standard_deduction": 15750, "brackets": SINGLE}},
        "capital_gains_rates": {"zero_pct_limit": {"single": 48350}, "fifteen_pct_limit": {"single": 533400}},
        "child_tax_credit": {"amount_per_child": 2200, "phase_out_start": {"mfj": 400000, "single": 200000}},
        "additional_medicare_tax": {"rate": 0.009, "threshold": {"single": 200000, "mfj": 250000, "mfs": 125000}},
        "social_security": {"wage_base": 176100},
        "tax_table": _table(),
    }}
    proj = P.ProjectedInputs(
        wages=45750, federal_withholding=0, state_withholding=0, medicare_wages=45750, medicare_withheld=0,
        ss_wages=45750, capital_gains=0, qualified_dividends=0, ordinary_dividends=0, taxable_interest=0,
        self_employment_net=0, other_income=0, estimated_fed_paid=0, estimated_state_paid=0,
        elapsed_fraction=1.0, paychecks_remaining=0, itemized_deductions=0, state_itemized_deductions=0,
        charitable_cash_gifts=0)
    federal = P.project_federal_tax(proj, {"filing_status": "Single", "dependents": []}, law, requested_year=2025)
    assert (federal.taxable_income, federal.tax_before_credits) == (30000, 3361.50)
    scenario = compute_scenario({"wages": 45750}, {}, brackets=SINGLE, deduction=15750)
    assert (scenario["taxable_income"], scenario["tax_before_credits"]) == (30000, 3361.50)
    assert compute_qdcg_tax(30000, 0, 0, SINGLE, 48350, 533400)["final_tax"] == 3361.50


def test_an_amount_reached_by_subtraction_finds_its_own_row():
    # QDCG line 5 is 54,716.06 - (2,432.66 + 21,283.40) = 31,000 exactly, but
    # the float difference is 30,999.999999999996. Read at the cent, line 22 is
    # row $31,000-$31,050 ($3,485), not $30,950-$31,000 ($3,479).
    assert compute_qdcg_tax(54716.06, 2432.66, 21283.40, SINGLE, 48350, 533400,
                            tax_table=_table())["ordinary_tax"] == 3485
    # Schedule D Tax Worksheet line 21 is line 14: 96,830.58 less line 13
    # (19,059.31 + 19,681.04 - 1,359.77 = 37,380.58) = 59,450 exactly. Line 44
    # is row $59,450-$59,500 ($7,999), not $59,400-$59,450 ($7,988).
    worksheet = compute_schedule_d_tax_worksheet(
        96830.58, 19059.31, 19681.04, 19681.04, 0, 1359.77, SINGLE, 48350, 533400,
        form_4952_line_4g=0, form_4952_line_4e=0, tax_table=_table())
    assert (worksheet["line_21"], worksheet["line_44"]) == (59450, 7999)
    # Line 5 exactly $100,000 (152,766.83 - 26,450.37 - 26,316.46) is the Tax
    # Computation Worksheet, $16,914, not the last row's $16,909. Line 18
    # 52,766.83 x 15% = 7,915.02; line 24 is $152,766.83 x 24% - $7,153 =
    # $29,511.04; line 25 $24,829.02.
    at_ceiling = compute_qdcg_tax(152766.83, 26450.37, 26316.46, SINGLE, 48350, 533400, tax_table=_table())
    assert (at_ceiling["ordinary_tax"], at_ceiling["final_tax"]) == (16914, 24829.02)


def test_a_moved_boundary_or_a_cut_ceiling_needs_a_row_the_table_does_not_print():
    # The $25 rows end at $3,000. Moved to $3,500, the printed $3,000-$3,050
    # pin is no row of the cached segments, and the $3,475-$3,500 row the
    # moved run would close is not printed.
    moved = _table()
    moved["row_segments"][2]["not_over"] = moved["row_segments"][3]["over"] = 3500
    with pytest.raises(ValueError, match="3,000-3,050 is not a row"):
        check_tax_table(moved, {"single": SINGLE})
    # A ceiling misread as $50,000 with the segments cut to it and the pins
    # above it dropped: the run now closes on $49,950-$50,000, which must be
    # pinned. That row IS printed, so this catches a fetch that keeps only
    # the pins it has; reading the table's last row is what catches the rest.
    cut = _table()
    cut["max_taxable_income"] = cut["row_segments"][3]["not_over"] = 50000
    cut["pinned_rows"] = [row for row in cut["pinned_rows"] if row["less_than"] <= 50000]
    cut["worksheet_min_income"] = 50000  # Isolate the missing end pin.
    with pytest.raises(ValueError, match="49,950-50,000 row, which closes"):
        check_tax_table(cut, {"single": SINGLE})


def test_valid_printed_end_row_cannot_shorten_the_table():
    # The $64,850 row is genuine. A table ending after it has matching
    # pins and widths, but Publication 1040 p.14 begins above that amount.
    cut = _table()
    cut["max_taxable_income"] = cut["row_segments"][-1]["not_over"] = 64900
    cut["pinned_rows"] = [row for row in cut["pinned_rows"] if row["less_than"] <= 64900]
    with pytest.raises(ValueError, match="first Tax Computation Worksheet row"):
        check_tax_table(cut, {"single": SINGLE})
    with pytest.raises(ValueError, match="first Tax Computation Worksheet row"):
        compute_regular_tax(70000, SINGLE, cut)
    del cut["worksheet_min_income"]
    with pytest.raises(ValueError, match="worksheet_min_income"):
        compute_regular_tax(70000, SINGLE, cut)


def test_two_wrong_readings_are_corrected_as_one_block(tmp_path):
    _cache(tmp_path)
    for key in ("max_taxable_income", "worksheet_min_income"):
        _set(tmp_path, "federal.tax_table." + key, 10000)
    with pytest.raises(F.TaxLawSetError, match="is 100,000 and worksheet_min_income is 10,000.*whole federal.tax_table"):
        _set(tmp_path, "federal.tax_table.max_taxable_income", 100000)
    block = {"max_taxable_income": 100000, "worksheet_min_income": 100000, "row_segments": [], "pinned_rows": []}
    _set(tmp_path, "federal.tax_table", block)
    assert _read(tmp_path)["federal"]["tax_table"] == block


@pytest.mark.parametrize("first,second", [("worksheet_min_income", "max_taxable_income"),
                                          ("max_taxable_income", "worksheet_min_income")])
def test_cache_checks_the_two_readings_in_either_order(tmp_path, first, second):
    _cache(tmp_path)
    _set(tmp_path, "federal.tax_table." + first, 100000)
    with pytest.raises(F.TaxLawSetError, match="first Tax Computation Worksheet row"):
        _set(tmp_path, "federal.tax_table." + second, 64900)
    assert _read(tmp_path)["federal"]["tax_table"][second] is None


def test_rows_below_the_ceiling_refuse_without_their_segments():
    with pytest.raises(ValueError, match="row_segments is not fetched"):
        compute_regular_tax(30000, SINGLE, {"worksheet_min_income": 100000, "max_taxable_income": 100000})
    with pytest.raises(ValueError, match="max_taxable_income is not fetched"):
        compute_regular_tax(150000, SINGLE, {"row_segments": TY2025_TAX_TABLE["row_segments"]})
    for bad in (-1, float("nan"), math.inf):
        with pytest.raises(ValueError, match="finite nonnegative"):
            compute_regular_tax(bad, SINGLE, _table())


def _broken(path, value):
    table = _table()
    node = table
    *parents, leaf = path
    for key in parents:
        node = node[key]
    node[leaf] = value
    return table


@pytest.mark.parametrize("table,message", [
    (_broken(["max_taxable_income"], 100000.5), "positive whole-dollar"),
    (_broken(["max_taxable_income"], float("nan")), "positive whole-dollar"),
    (_broken(["max_taxable_income"], True), "positive whole-dollar"),
    (_broken(["row_segments", 0, "over"], 1), "must be 0"),
    (_broken(["row_segments", 2, "over"], 30), "must be 25"),
    (_broken(["row_segments", 2, "row_width"], 30), "whole rows of 30"),
    (_broken(["row_segments", 3, "not_over"], 99950), "end at 99,950"),
    (_broken(["row_segments", 1], {"over": 5, "not_over": 25}), "exactly"),
    (_broken(["pinned_rows", ROW_30000, "at_least"], 30010), "not a row"),
    (_broken(["pinned_rows", ROW_30000, "less_than"], 30100), "not a row"),
    (_broken(["pinned_rows", ROW_30000, "single"], 3364.5), "whole-dollar"),
    (_broken(["pinned_rows", ROW_30000, "hoh"], None), "whole-dollar"),
    (_broken(["pinned_rows", 1], {"at_least": 15, "less_than": 25, "single": 2}), "exactly"),
    (_without(5), "5-15 row, which opens the 10-wide segment from 5 to 25"),
    (_without(15), "15-25 row, which closes the 10-wide segment from 5 to 25"),
    (_without(2975), "2,975-3,000 row, which closes the 25-wide segment"),
    (_without(3000), "3,000-3,050 row, which opens the 50-wide segment"),
    (_without(99950), "99,950-100,000 row, which closes the 50-wide segment"),
    (_broken(["pinned_rows"], TY2025_TAX_TABLE["pinned_rows"][::-1]), "above the one before"),
])
def test_the_block_is_validated_at_the_boundary(table, message):
    with pytest.raises(ValueError, match=message):
        check_tax_table(table)


def test_a_pinned_row_the_brackets_do_not_give_is_refused():
    # Another year's brackets, or a misread row, still yield whole dollars;
    # only the printed row catches it. TY2025 single read with MFJ brackets.
    table = _broken(["pinned_rows", ROW_30000, "single"], 3364)
    with pytest.raises(ValueError, match="30,000-30,050 row reads 3,364 for single.*give 3,365"):
        check_tax_table(table, {"single": SINGLE})
    with pytest.raises(ValueError, match="for single"):
        check_tax_table(_table(), {"single": ty2025_brackets("mfj")})
    check_tax_table(table, {"mfj": ty2025_brackets("mfj")})  # each column only against its own


def test_a_fetch_may_write_the_block_a_key_at_a_time():
    check_tax_table({"max_taxable_income": 100000}, {"single": SINGLE}, complete=False)
    check_tax_table({"worksheet_min_income": 100000, "max_taxable_income": 100000, "row_segments": TY2025_TAX_TABLE["row_segments"]},
                    complete=False)
    with pytest.raises(ValueError, match="together"):
        check_tax_table({"worksheet_min_income": 100000, "max_taxable_income": 100000, "row_segments": TY2025_TAX_TABLE["row_segments"]})


def _cache(tmp_path):
    F.save_tax_law(2025, F.create_empty_tax_law(2025), str(tmp_path))


def _set(tmp_path, path, value, source=P1040):
    return F.set_figure(2025, path, value, source, str(tmp_path), now=NOW)


def _read(tmp_path):
    return json.loads((tmp_path / "tax_law_2025.json").read_text(encoding="utf-8"))


def test_the_cache_writer_holds_the_pinned_rows_to_the_brackets(tmp_path):
    _cache(tmp_path)
    _set(tmp_path, "federal.filing_statuses.single.brackets", SINGLE)
    with pytest.raises(F.TaxLawSetError, match="for single"):
        _set(tmp_path, "federal.tax_table", _broken(["pinned_rows", ROW_30000, "single"], 3364))
    _set(tmp_path, "federal.tax_table", _table())
    assert _read(tmp_path)["federal"]["tax_table"] == TY2025_TAX_TABLE
    # Brackets written after the table are held to it too.
    with pytest.raises(F.TaxLawSetError, match="for single"):
        _set(tmp_path, "federal.filing_statuses.single.brackets", ty2025_brackets("mfj"))
    assert F.validate_cache(_read(tmp_path), 2025) == []


@pytest.mark.parametrize("path,value,message", [
    ("federal.tax_table.row_segments", [], "non-empty"),
    ("federal.tax_table.row_segments", [{"over": 0, "not_over": 5, "row_width": 5},
                                        {"over": 10, "not_over": 100000, "row_width": 50}], "must be 5"),
    ("federal.tax_table.pinned_rows", [], "non-empty"),
    ("federal.tax_table.pinned_rows", [{"at_least": 0, "less_than": 5, "single": 0}], "exactly"),
    ("federal.tax_table.max_taxable_income", 100000.5, "whole-dollar"),
    ("federal.tax_table.worksheet_min_income", 100000.5, "whole-dollar"),
])
def test_a_misread_leaf_is_refused_when_written(tmp_path, path, value, message):
    _cache(tmp_path)
    with pytest.raises(F.TaxLawSetError, match=message):
        _set(tmp_path, path, value)


def test_segments_that_stop_short_of_the_ceiling_are_refused(tmp_path):
    _cache(tmp_path)
    _set(tmp_path, "federal.tax_table.max_taxable_income", 100000)
    with pytest.raises(F.TaxLawSetError, match="end at 3,000"):
        _set(tmp_path, "federal.tax_table.row_segments", TY2025_TAX_TABLE["row_segments"][:3])


def test_the_block_stays_opt_in(tmp_path):
    # The seed the freshness auditor's replay is pinned to is unchanged, and a
    # block holding only the ceiling is no cache-wide gap.
    assert "tax_table" not in F.create_empty_tax_law(2025)["federal"]
    assert "tax_table" not in F.cache_schema({"federal": {}}, 2025)["federal"]
    assert F.cache_schema({"federal": {"tax_table": {}}}, 2025)["federal"]["tax_table"] == {
        "max_taxable_income": None, "worksheet_min_income": None, "row_segments": [], "pinned_rows": []}
    _cache(tmp_path)
    _set(tmp_path, "federal.tax_table.max_taxable_income", 100000)
    assert _read(tmp_path)["federal"]["tax_table"]["row_segments"] == []
    fresh = F.check_freshness(2025, str(tmp_path))
    assert not any("tax_table" in field for field in fresh["null_fields"]), fresh["null_fields"]


@pytest.mark.parametrize("line_15,qualified,long_term,rows", [
    (30000, 0, 0, True),        # line 16 is a table row
    (100000, 0, 0, False),      # the Tax Computation Worksheet
    (120000, 30000, 0, True),   # QDCG line 22 prices $90,000 with the table
    (130000, 20000, 10000, False),
    (None, 0, 0, True),         # unreadable: the rows may be needed
])
def test_the_filing_gate_requires_the_ceiling_always_and_the_rows_below_it(line_15, qualified, long_term, rows):
    result = {"form_1040": {"line_15_taxable_income": line_15, "line_3a_qualified_dividends": qualified},
              "schedule_d": {"part_ii_long_term": {"line_15_net_long_term": long_term}}}
    law = {"federal": {"tax_table": _table()}}
    expected = {"federal.tax_table.max_taxable_income", "federal.tax_table.worksheet_min_income"}
    if rows:
        expected |= {"federal.tax_table.row_segments", "federal.tax_table.pinned_rows"}
    assert applicable_law._tax_table_figures(result, law) == expected
    # Without the ceiling nothing can be ruled out.
    assert "federal.tax_table.row_segments" in applicable_law._tax_table_figures(result, {})


def test_the_filing_gate_nets_schedule_d_as_the_builder_does():
    # $150,000 taxable, a $60,000 long-term gain and a $20,000 short-term loss:
    # the worksheets take the smaller of Schedule D lines 15 and 16, $40,000,
    # so the smallest amount priced is $110,000 and no row is needed. Raw line
    # 15 would have put it at $90,000 and asked for rows the return never reads.
    result = {"form_1040": {"line_15_taxable_income": 150000, "line_3a_qualified_dividends": 0},
              "schedule_d": {"part_i_short_term": {"line_7_net_short_term": -20000},
                             "part_ii_long_term": {"line_15_net_long_term": 60000}}}
    law = {"federal": {"tax_table": {"worksheet_min_income": 100000, "max_taxable_income": 100000}}}
    assert applicable_law._tax_table_figures(result, law) == {"federal.tax_table.max_taxable_income", "federal.tax_table.worksheet_min_income"}
    # With no loss the worksheet subtracts the whole $60,000: $90,000, a row.
    result["schedule_d"]["part_i_short_term"]["line_7_net_short_term"] = 0
    assert "federal.tax_table.row_segments" in applicable_law._tax_table_figures(result, law)
    # Exactly $100,000 left by subtraction in floats (99,999.99999999999) is
    # read at the cent, as the builder reads it: the worksheet, no rows.
    result = {"form_1040": {"line_15_taxable_income": 138483.99, "line_3a_qualified_dividends": 19531.77},
              "schedule_d": {"part_ii_long_term": {"line_15_net_long_term": 18952.22}}}
    assert applicable_law._tax_table_figures(result, law) == {"federal.tax_table.max_taxable_income", "federal.tax_table.worksheet_min_income"}


def test_a_cache_without_the_table_stays_fresh_for_planning(tmp_path):
    # Planning never reads the table, so an absent block is no cache-wide gap:
    # a FRESH-only consumer (the multi-year Roth plan) keeps working until the
    # covered year's table prints. Filing refuses it per return instead
    # (`applicable_law` and `return_builder` require the ceiling).
    from agents.lib import roth_plan
    import tests.test_ty2026_readiness as readiness
    law = readiness._complete_federal_ty2026_tax_law()
    law["federal"].pop("tax_table", None)
    law["state"] = F.create_state_template("TX", 2026)
    F.save_tax_law(2026, law, str(tmp_path))
    fresh = F.check_freshness(2026, str(tmp_path))
    assert fresh["status"] == "FRESH", fresh
    assert not any("tax_table" in field for field in fresh["null_fields"])
    roth_plan.fresh_laws({"years": [{"law": {"mode": "fetched"}, "year": 2026, "premium_law": None}]}, tmp_path)


def test_the_pfic_step_and_the_credit_limit_name_the_table():
    # A PFIC return is out of the builder's scope, so the skill's step 6b
    # prices line 16 by hand and must pass the table itself.
    from agents.lib.tax_computations.federal import international

    text = (REPO / ".agents/skills/tax-compute/references/tax-and-credits.md").read_text(encoding="utf-8")
    step = text[text.index("**6b."):text.index("**6c.")]
    assert "tax_table=federal.tax_table" in step and "compute_regular_tax" in step
    assert "Tax Table" in international.regular_tax_for_credit.__doc__
