"""AA120 step 2: a reviewed Form 8962 on its Form 1040 path.

The engine does not compute Form 8962; it records the worked form's Part II and
III and holds them to the form's own arithmetic (TY2025 Form 8962 lines 24-29,
its instructions for line 28 and Table 5, and the TY2026 draft that repeals the
limitation and reserves lines 28 and 29). Line 26 reaches Form 1040 line 31
through Schedule 3 line 9, the repayment line 17 through Schedule 2 line 1a,
and line 25 is tied to each Form 1095-A's column C total. The figures below are
hand-worked from those lines; Table 5's "any other filing status" row for
200-300% of the poverty line is $1,950.
"""

import json
import math
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from agents.lib import capabilities, material_evidence, receipt  # noqa: E402
from agents.lib import filing_package as FP  # noqa: E402
from agents.lib import parse_records as PR  # noqa: E402
from agents.lib import return_builder as RB  # noqa: E402
from agents.lib import tie_out as T  # noqa: E402
from agents.lib.tax_law_fetcher import (  # noqa: E402
    TaxLawSetError,
    cache_schema,
    check_freshness,
    create_empty_tax_law,
    save_tax_law,
    set_figure,
)
from tests.filing_law import (  # noqa: E402
    TABLE_ENDING_AT_FIVE,
    pin_synthetic_law,
    write_synthetic_filing_inputs,
    write_synthetic_filing_law,
)

LIMIT = RB.REPAYMENT_LIMITATION
IRS_8962 = "https://www.irs.gov/pub/irs-prior/i8962--2025.pdf"


def _section(line_24, line_25, line_28=None, line_29=None, *, year=2025, part_v=False):
    """A worked Form 8962 whose lines 26 and 27 follow from 24 and 25."""
    return {"tax_year": year, "part_iv_allocation": False, "part_v_alternative_calculation": part_v,
            "line_24_total_ptc": line_24, "line_25_advance_ptc": line_25,
            "line_26_net_ptc": max(0.0, round(line_24 - line_25, 2)),
            "line_27_excess_advance_ptc": max(0.0, round(line_25 - line_24, 2)),
            "line_28_repayment_limitation": line_28,
            "line_29_excess_advance_ptc_repayment": line_29}


NET_CREDIT = _section(4200.00, 3600.00, line_29=0)          # line 26 = 600
LIMITED_REPAYMENT = _section(1000.00, 3500.00, 1950, 1950)  # line 27 = 2,500, limited to 1,950
UNLIMITED_REPAYMENT = _section(1000.00, 3500.00, None, 2500)  # line 5 at 400% or more: 28 blank


# TY2025 Table 5 (Form 8962 instructions, line 28): single, then any other status,
# for line 5 under 200, 200 to under 300 and 300 to under 400.
TABLE_5 = {"single": [375, 975, 1625], "other": [750, 1950, 3250]}


def _ptc_block(limited=True):
    return {"repayment_limitation_applies": limited,
            "repayment_limitations": json.loads(json.dumps(TABLE_5))}


def _law(limited=True):
    return {"federal": {"premium_tax_credit": _ptc_block(limited)}}


def _ptc(section, law=None, year=2025, status="MFJ"):
    return RB.premium_tax_credit({"meta": {"tax_year": year, "filing_status": status}, "form_8962": section},
                                 _law() if law is None else law)


# --------------------------------------------------------------------------
# The worked form's arithmetic
# --------------------------------------------------------------------------

def test_a_net_credit_is_line_24_less_line_25_and_repays_nothing():
    assert _ptc(NET_CREDIT) == RB.PremiumTaxCredit(net_credit=600.0, repayment=0.0)


def test_an_excess_advance_payment_repays_the_smaller_of_lines_27_and_28():
    assert _ptc(LIMITED_REPAYMENT) == RB.PremiumTaxCredit(net_credit=0.0, repayment=1950.0)


def test_a_limitation_above_the_excess_repays_the_excess():
    """Line 29 is the SMALLER of lines 27 and 28."""
    assert _ptc(_section(3000.00, 3500.00, 1950, 500)).repayment == 500.0


def test_a_blank_line_28_repays_the_whole_excess():
    """Instructions, line 29: "If line 28 is blank, enter the amount from line
    27 on line 29"."""
    assert _ptc(UNLIMITED_REPAYMENT).repayment == 2500.0


def test_a_year_without_the_limitation_repays_line_27_with_lines_28_and_29_reserved():
    """TY2026 draft: "the taxpayer must repay the full excess amount"; lines 28
    and 29 are "Reserved for future use" and line 27 goes to Schedule 2 line
    1a."""
    section = _section(1000.00, 3500.00, year=2026)
    assert _ptc(section, _law(False), 2026) == RB.PremiumTaxCredit(0.0, 2500.0)
    for line, value in (("line_28_repayment_limitation", 1950), ("line_29_excess_advance_ptc_repayment", 2500)):
        with pytest.raises(RB.Blocked, match="Record lines 28 and 29 as null"):
            _ptc(dict(section, **{line: value}), _law(False), 2026)


def test_the_untouched_template_is_no_form_8962():
    template = json.loads((REPO / "agents/templates/result_template.json").read_text())["form_8962"]
    assert _ptc(template) is None
    assert _ptc(None) is None


@pytest.mark.parametrize("line, value, message", [
    ("line_26_net_ptc", 650.00, "line 26 is 650.00, and lines 24 and 25 give 600.00"),
    ("line_27_excess_advance_ptc", 50.00, "line 27 is 50.00, but lines 24 and 25 give 0.00"),
    ("line_29_excess_advance_ptc_repayment", 25.00, "lines 28 and 29 are skipped"),
    ("line_28_repayment_limitation", 1950, "lines 28 and 29 are skipped"),
])
def test_a_net_credit_off_the_form_is_refused(line, value, message):
    with pytest.raises(RB.Blocked, match=message):
        _ptc(dict(NET_CREDIT, **{line: value}))


@pytest.mark.parametrize("line_28, line_29, message", [
    (1950, 1500, "line 29 must be 1,950.00"),      # repayment under-stated
    (1950, 2500, "line 29 must be 1,950.00"),
    (1950, None, "line 29 must be 1,950.00"),
    (None, 1950, "line 29 must be 2,500.00"),      # a blank line 28 repays it all
    (0, 0, "line 28 is 0.00, which is not on Table 5"),
])
def test_a_repayment_off_the_form_is_refused(line_28, line_29, message):
    with pytest.raises(RB.Blocked, match=message):
        _ptc(dict(LIMITED_REPAYMENT, line_28_repayment_limitation=line_28,
                  line_29_excess_advance_ptc_repayment=line_29))


def test_a_repayment_without_the_covered_year_rule_is_refused():
    for law in ({}, {"federal": {"premium_tax_credit": _ptc_block(None)}},
                {"federal": {"premium_tax_credit": _ptc_block("true")}}):
        with pytest.raises(RB.Blocked, match="fetch federal.premium_tax_credit.repayment_limitation_applies"):
            _ptc(LIMITED_REPAYMENT, law)
    assert _ptc(NET_CREDIT, {}) == RB.PremiumTaxCredit(600.0, 0.0)  # no excess, no rule needed


@pytest.mark.parametrize("value", [None, -1.0, math.nan, math.inf, 3600.005, "3600", True])
def test_a_figure_that_is_not_dollars_and_cents_is_refused(value):
    with pytest.raises(RB.Blocked, match="line_25_advance_ptc must be a non-negative amount"):
        _ptc(dict(NET_CREDIT, line_25_advance_ptc=value))


def test_a_missing_line_or_another_year_is_refused():
    section = dict(NET_CREDIT)
    del section["line_29_excess_advance_ptc_repayment"]
    with pytest.raises(RB.Blocked, match="line_29_excess_advance_ptc_repayment is missing"):
        _ptc(section)
    with pytest.raises(RB.Blocked, match="tax_year must be the return's tax year"):
        _ptc(dict(NET_CREDIT, tax_year=2024))
    with pytest.raises(RB.Blocked, match="must be an object"):
        _ptc([NET_CREDIT])


# Form 8962 line 9: Part IV (allocation) is refused, Part V moves line 26
# --------------------------------------------------------------------------

def test_part_v_with_line_24_above_line_25_enters_zero_on_line_26():
    """Instructions, line 26: "If you elected the alternative calculation for
    year of marriage, and line 24 is greater than line 25, enter -0- on line 26
    and skip lines 27 through 29." """
    section = dict(_section(3000.00, 2000.00, line_29=0, part_v=True), line_26_net_ptc=0)
    assert _ptc(section) == RB.PremiumTaxCredit(0.0, 0.0)
    with pytest.raises(RB.Blocked, match="Part V alternative calculation for year of marriage") as refused:
        _ptc(dict(section, line_26_net_ptc=1000.00))
    assert "exceeds" not in str(refused.value) and "less" not in str(refused.value)


def test_without_part_v_line_26_is_the_excess_and_the_refusal_names_part_v():
    section = dict(_section(3000.00, 2000.00, line_29=0), line_26_net_ptc=0)
    with pytest.raises(RB.Blocked, match="lines 24 and 25 give 1,000.00.*part_v_alternative_calculation true"):
        _ptc(section)


def test_part_v_with_an_excess_advance_payment_repays_as_usual():
    assert _ptc(_section(1000.00, 3500.00, 1950, 1950, part_v=True)).repayment == 1950.0


def test_a_line_9_answer_alone_is_a_form_and_not_the_template():
    template = json.loads((REPO / "agents/templates/result_template.json").read_text())["form_8962"]
    with pytest.raises(RB.Blocked, match="tax_year must be the return's tax year"):
        _ptc(dict(template, part_iv_allocation=True))


def test_the_export_check_reads_table_5_by_the_profile_status():
    result = {"meta": {"tax_year": 2025}, "form_1040": {}, "form_8962": _section(1000.00, 3500.00, 975, 975)}
    ledger = T.load_ledger({"records": [_1095a(3500.00)]})
    inputs = dict.fromkeys(["documents/1095A.pdf", _WORKED], "0" * 64)
    for status, problem in (("Single", ""), ("MFJ", "which is not on Table 5 for this filing status")):
        profile = {"filing_status": status, "flags": {"has_advance_premium_credit": True}}
        assert problem in material_evidence._form_8962_problem(result, profile, _law(), ledger, inputs,
                                                               set(), "reviewed")
        if not problem:
            assert material_evidence._form_8962_problem(result, profile, _law(), ledger, inputs,
                                                        set(), "reviewed") == ""


def test_part_iv_allocation_is_refused_as_unsupported():
    with pytest.raises(RB.Blocked, match="Part IV .* is not supported"):
        _ptc(dict(NET_CREDIT, part_iv_allocation=True))


@pytest.mark.parametrize("part", ["part_iv_allocation", "part_v_alternative_calculation"])
@pytest.mark.parametrize("value", [None, "no", 0])
def test_both_line_9_answers_are_required_booleans(part, value):
    with pytest.raises(RB.Blocked, match=f"form_8962.{part} must be true or false"):
        _ptc(dict(NET_CREDIT, **{part: value}))
    section = dict(NET_CREDIT)
    del section[part]
    with pytest.raises(RB.Blocked, match=f"form_8962.{part} must be true or false"):
        _ptc(section)


@pytest.mark.parametrize("status, line_28, ok", [
    ("MFJ", 1950, True), ("MFS", 750, True), ("HoH", 3250, True), ("QSS", 1950, True),
    ("Single", 975, True), ("Single", 1950, False), ("MFJ", 975, False), ("MFJ", 0.01, False),
    ("MFJ", 2000, False),
])
def test_line_28_is_a_table_5_amount_for_the_filing_status(status, line_28, ok):
    """TY2025 Table 5: Single $375 / $975 / $1,625, any other status $750 /
    $1,950 / $3,250, blank at 400% of the poverty line or more."""
    section = _section(1000.00, 3500.00, line_28, min(2500.00, line_28))
    if ok:
        assert _ptc(section, status=status).repayment == min(2500.00, line_28)
    else:
        with pytest.raises(RB.Blocked, match="which is not on Table 5 for this filing status"):
            _ptc(section, status=status)


def test_a_limited_repayment_without_table_5_or_a_status_is_refused():
    law = _law()
    law["federal"]["premium_tax_credit"]["repayment_limitations"]["other"] = []
    with pytest.raises(RB.Blocked, match="no Table 5 amounts for line 28: fetch "
                                         "federal.premium_tax_credit.repayment_limitations.other"):
        _ptc(LIMITED_REPAYMENT, law)
    # Only the column the filing status reads is needed.
    assert _ptc(_section(1000.00, 3500.00, 975, 975), law, status="Single").repayment == 975.0
    with pytest.raises(RB.Blocked, match="filing_status"):
        _ptc(LIMITED_REPAYMENT, status=None)


# --------------------------------------------------------------------------
# Lines 26 and 29 reach Form 1040 only through the builder
# --------------------------------------------------------------------------

def _builder_law(limited=True):
    return {"federal": {
        "filing_statuses": {"mfj": {"standard_deduction": 30000,
                                    "brackets": [{"rate": 0.10, "min": 0, "max": 20000},
                                                 {"rate": 0.20, "min": 20000, "max": None}]}},
        "capital_gains_rates": {"zero_pct_limit": {"mfj": 90000}, "fifteen_pct_limit": {"mfj": 550000}},
        "tax_table": json.loads(json.dumps(TABLE_ENDING_AT_FIVE)),
        "premium_tax_credit": _ptc_block(limited)}}


def _build(tmp_path, section, *, law=None, meta_status="MFJ", **lines):
    template = json.loads((REPO / "agents/templates/result_template.json").read_text())["form_1040"]
    form = {k: v for k, v in template.items() if not k.startswith("_")}
    form.update(lines)
    meta = {"tax_year": 2025, **({"filing_status": meta_status} if meta_status else {})}
    result = {"meta": meta, "form_1040": form,
              "schedule_d": {"part_i_short_term": {"line_7_net_short_term": 0},
                             "part_ii_long_term": {"line_15_net_long_term": 0}},
              "form_8962": section}
    (tmp_path / "documents").mkdir(exist_ok=True)
    (tmp_path / "result.json").write_text(json.dumps(result))
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps({"filing_status": "MFJ", "tax_year": 2025}))
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(law or _builder_law()))
    PR.write_ledger(tmp_path)
    result, profile, ledger, tax_law, _ = RB.load(tmp_path)
    return RB.build(result, tax_law, ledger, RB._filing_status(profile, result), profile)


def test_the_net_credit_is_a_payment_inside_line_31(tmp_path):
    derived = _build(tmp_path, NET_CREDIT, line_31_schedule3_part2=600.00)
    assert derived["line_33_total_payments"] == 600.0
    assert derived["line_35a_refund"] == 600.0
    assert derived["line_17_schedule2_part1"] == 0.0


@pytest.mark.parametrize("line_31", [0, 599.99])
def test_a_line_31_that_leaves_the_net_credit_out_is_refused(tmp_path, line_31):
    with pytest.raises(RB.Blocked, match="Schedule 3 line 9"):
        _build(tmp_path, NET_CREDIT, line_31_schedule3_part2=line_31)


def test_the_extension_payment_check_counts_the_net_credit(tmp_path):
    with pytest.raises(RB.Blocked, match="Schedule 3 line 10"):
        _build(tmp_path, NET_CREDIT, line_31_schedule3_part2=1000.00,
               schedule_3_line_10_extension_payment=500.00)


def test_the_repayment_is_schedule_2_line_1a_inside_line_17(tmp_path):
    """Schedule 2 line 3 = line 1z (line 1a, the repayment) + line 2 (AMT)."""
    derived = _build(tmp_path, LIMITED_REPAYMENT)
    assert derived["line_17_schedule2_part1"] == 1950.0
    assert derived["line_24_total_tax"] == 1950.0
    assert derived["line_37_amount_owed"] == 1950.0


def test_a_line_17_holding_the_repayment_is_not_refused_but_one_above_it_is(tmp_path):
    assert _build(tmp_path, LIMITED_REPAYMENT, line_17_schedule2_part1=1950.00)["line_17_schedule2_part1"] == 1950.0
    with pytest.raises(RB.Blocked, match="Form 8962 excess advance credit repayment of 1,950.00"):
        _build(tmp_path, LIMITED_REPAYMENT, line_17_schedule2_part1=1950.01)
    with pytest.raises(RB.Blocked, match="line 17"):
        _build(tmp_path, None, line_17_schedule2_part1=1950.00)  # never typed in


def test_the_builder_reads_table_5_by_the_profile_status_when_meta_has_none(tmp_path):
    assert _build(tmp_path, LIMITED_REPAYMENT, meta_status=None)["line_17_schedule2_part1"] == 1950.0


def test_the_builder_refuses_a_form_off_its_arithmetic(tmp_path):
    with pytest.raises(RB.Blocked, match="line 29 must be 1,950.00"):
        _build(tmp_path, dict(LIMITED_REPAYMENT, line_29_excess_advance_ptc_repayment=0))


# --------------------------------------------------------------------------
# Line 25 against each Form 1095-A's column C
# --------------------------------------------------------------------------

def _1095a(column_c, doc_id="marketplace-1095a", file="documents/1095A.pdf", **extra):
    return {"doc_id": doc_id, "file": file, "form_type": "1095-A", "payer": "Health Insurance Marketplace",
            "person": "primary", "key_boxes": {T.ADVANCE_PTC: column_c}, "skipped": None, **extra}


def _tie(records, section):
    ledger = T.load_ledger({"records": records})
    result = {"meta": {"tax_year": 2025}, "form_1040": {}}
    if section is not None:
        result["form_8962"] = section
    return T.evaluate(ledger, result, [r["file"] for r in records])


def test_line_25_below_the_1095a_column_c_total_is_refused():
    """A dropped advance payment is a dropped repayment."""
    report = _tie([_1095a(2000.00), _1095a(1700.00, "second", "documents/1095A-2.pdf")], NET_CREDIT)
    [check] = [c for c in report.sum_checks if c.category == T.ADVANCE_PTC]
    assert (check.ledger_total, check.result_total, check.ok) == (3700.0, 3600.0, False)
    assert report.failed


def test_line_25_at_or_above_the_1095a_total_ties():
    for column_c in (3600.00, 3000.00):
        report = _tie([_1095a(column_c)], NET_CREDIT)
        assert not report.failed, report


def test_advance_payments_with_no_form_8962_are_refused():
    report = _tie([_1095a(3600.00)], None)
    assert report.failed
    assert any("no 'form_8962' section" in t for t in report.missing_result_targets)


def test_a_1095a_with_no_advance_payment_needs_no_form_8962():
    """Coverage with neither advance credit nor a claim (step 1) files final."""
    assert not _tie([_1095a(0)], None).failed


def test_a_1095a_record_without_its_column_c_total_is_refused():
    """Column C misfiled under another category leaves line 25 tied to nothing."""
    misfiled = dict(_1095a(None), key_boxes={"federal_withholding_1099": 3600.00})
    report = _tie([misfiled], NET_CREDIT)
    assert report.failed
    assert any("records advance_premium_tax_credit" in t for t in report.missing_result_targets)
    void = dict(_1095a(None), key_boxes={}, skipped="VOID: sent in error")
    assert not _tie([void], None).failed


@pytest.mark.parametrize("reason", ["VOID: sent in error", "superseded by a corrected Form 1095-A",
                                    "  void  "])
def test_a_void_or_superseded_1095a_may_be_skipped(reason):
    skip = dict(_1095a(None), key_boxes={}, skipped=reason)
    assert not _tie([skip, _1095a(3600.00, "own", "documents/own.pdf")], NET_CREDIT).failed


@pytest.mark.parametrize("reason", ["policy shared with another tax family (Part IV)",
                                    "adult child's own policy", "duplicate"])
def test_any_other_skipped_1095a_is_refused(reason):
    """A skip carries no amounts, so skipping a shared policy's form would
    take its advance payments out of line 25 unseen."""
    skip = dict(_1095a(None), key_boxes={}, skipped=reason)
    report = _tie([skip, _1095a(3600.00, "own", "documents/own.pdf")], NET_CREDIT)
    assert report.failed
    assert any("a skipped Form 1095-A takes its advance payments out of line 25" in t
               and "Part IV" in t for t in report.missing_result_targets)


def test_a_line_25_mismatch_names_part_iv():
    report = _tie([_1095a(4000.00)], _section(0.00, 2000.00, 1950, 1950))
    rendered = T.render_markdown(report)
    assert "⛔ MISMATCH — Form 8962 line 25 is below the Forms 1095-A column C total" in rendered
    assert "A Part IV allocation of a policy shared with another tax family is not supported" in rendered


@pytest.mark.parametrize("form_type, found", [
    ("1095-A", True), ("Form 1095 A", True), ("1095\u2013A", True), ("1095\u2011A", True),
    ("1095_A", True), ("Health Insurance Marketplace Statement", True), ("FORM 1095-A (CORRECTED)", True),
    ("1095-B", False), ("1095-C", False), ("W-2", False),
])
def test_every_spelling_of_form_1095a_is_one(form_type, found):
    record = T.load_ledger({"records": [dict(_1095a(None), form_type=form_type, key_boxes={"taxable_interest": 1.0})]})[0]
    assert T.is_form_1095a(record) is found


# --------------------------------------------------------------------------
# The covered year's repayment rule is fetched, never a year switch
# --------------------------------------------------------------------------

def test_the_repayment_rule_is_an_opt_in_true_or_false_figure(tmp_path):
    seed = create_empty_tax_law(2025)
    assert "premium_tax_credit" not in seed["federal"]  # the auditor's seed does not move
    assert cache_schema(seed, 2025, requested_federal_block="premium_tax_credit")["federal"][
        "premium_tax_credit"] == {"repayment_limitation_applies": None,
                                  "repayment_limitations": {"single": [], "other": []}}
    save_tax_law(2025, seed, str(tmp_path))
    for bad in ("true", 1, 0):
        with pytest.raises(TaxLawSetError, match="expected true or false"):
            set_figure(2025, LIMIT, bad, IRS_8962, workspace=str(tmp_path))
    set_figure(2025, LIMIT, True, IRS_8962, workspace=str(tmp_path))
    data = json.loads((tmp_path / "tax_law_2025.json").read_text())
    assert data["federal"]["premium_tax_credit"]["repayment_limitation_applies"] is True
    assert data["_sources"]["federal.premium_tax_credit"] == IRS_8962


@pytest.mark.parametrize("bad", [[375, 975], [375, 975, 1625, 2000], [975, 375, 1625], [375, 375, 1625],
                                 [375, 975, 1625.5], [0, 975, 1625], [True, 975, 1625], "375", [375, 975, None]])
def test_table_5_is_three_whole_dollar_amounts_lowest_band_first(tmp_path, bad):
    save_tax_law(2025, create_empty_tax_law(2025), str(tmp_path))
    with pytest.raises(TaxLawSetError, match="Table 5's three whole-dollar amounts"):
        set_figure(2025, f"{RB.REPAYMENT_LIMITS}.single", bad, IRS_8962, workspace=str(tmp_path))
    for column, amounts in TABLE_5.items():
        set_figure(2025, f"{RB.REPAYMENT_LIMITS}.{column}", amounts, IRS_8962, workspace=str(tmp_path))
    data = json.loads((tmp_path / "tax_law_2025.json").read_text())
    assert data["federal"]["premium_tax_credit"]["repayment_limitations"] == TABLE_5


def test_an_unfetched_repayment_rule_is_not_a_freshness_gap(tmp_path):
    data = create_empty_tax_law(2025)
    data["federal"]["premium_tax_credit"] = _ptc_block(None) | {"repayment_limitations": {"single": [], "other": []}}
    save_tax_law(2025, data, str(tmp_path))
    assert not any("premium_tax_credit" in f for f in check_freshness(2025, str(tmp_path))["null_fields"])


def _filing_law(limited):
    from tests.filing_law import ty2025_brackets
    law = {"tax_year": 2025, "federal": {
        "filing_statuses": {"mfj": {"standard_deduction": 31500, "brackets": ty2025_brackets("mfj")},
                            "single": {"standard_deduction": 15750, "brackets": ty2025_brackets("single")}},
        "tax_table": json.loads(json.dumps(TABLE_ENDING_AT_FIVE))}}
    if limited is not None:
        law["federal"]["premium_tax_credit"] = _ptc_block(limited)
    return pin_synthetic_law(law, retrieved=datetime(2026, 2, 1))


def _filing_issues(section, limited, **lines):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": lines, "form_8962": section}
    return filing_issues(result, {"tax_year": 2025, "filing_status": "MFJ"}, _filing_law(limited),
                         now=datetime(2026, 3, 1))


def test_filing_law_requires_the_pinned_rule_only_for_a_repayment():
    assert _filing_issues(LIMITED_REPAYMENT, None) == [f"{LIMIT}: required covered-year figure is missing."]
    assert _filing_issues(LIMITED_REPAYMENT, True) == []
    assert _filing_issues(NET_CREDIT, None) == []


@pytest.mark.parametrize("status, column", [("MFJ", "other"), ("Single", "single")])
def test_filing_law_requires_the_table_5_column_only_in_a_limited_year(status, column):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    law = _filing_law(True)
    law["federal"]["premium_tax_credit"]["repayment_limitations"][column] = []
    law = pin_synthetic_law(law, retrieved=datetime(2026, 2, 1))
    result = {"meta": {"tax_year": 2025, "filing_status": status}, "form_1040": {}, "form_8962": LIMITED_REPAYMENT}
    profile = {"tax_year": 2025, "filing_status": status}
    assert filing_issues(result, profile, law, now=datetime(2026, 3, 1)) == [
        f"{RB.REPAYMENT_LIMITS}.{column}: required covered-year figure is missing."]
    unlimited = _filing_law(False)
    unlimited["federal"]["premium_tax_credit"]["repayment_limitations"] = {"single": [], "other": []}
    assert filing_issues(dict(result, form_8962=_section(1000.00, 3500.00)), profile,
                         pin_synthetic_law(unlimited, retrieved=datetime(2026, 2, 1)), now=datetime(2026, 3, 1)) == []


def test_a_line_17_that_is_only_the_repayment_asks_for_no_amt_law_or_review():
    """Line 17 is AMT plus the repayment; only an AMT needs Form 6251's law."""
    assert _filing_issues(LIMITED_REPAYMENT, True, line_17_schedule2_part1=1950.00) == []
    issues = _filing_issues(LIMITED_REPAYMENT, True, line_17_schedule2_part1=2000.00)
    assert any(issue.startswith("federal.amt.") for issue in issues), issues

    profile = {"tax_year": 2025, "filing_status": "MFJ"}
    law = _builder_law()
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"},
              "form_1040": {"line_17_schedule2_part1": 1950.00}, "form_8962": LIMITED_REPAYMENT}
    assert "input.amt" not in material_evidence._required_filing_inputs(result, profile, law)
    result["form_1040"]["line_17_schedule2_part1"] = 2000.00
    assert material_evidence._required_filing_inputs(result, profile, law)["input.amt"] is True


# --------------------------------------------------------------------------
# The required form closes on the reviewed route, and only on it
# --------------------------------------------------------------------------

_WORKED = "reviews/form-8962-worked.pdf"
_SOURCES = ["result.json", "taxpayer_profile.json", "tax_law_2025.json", "parse_ledger.json",
            "documents/1095A.pdf", _WORKED]


def _marketplace_workspace(tmp_path, section, *, column_c=3600.00, limited=True, advance=True, **lines):
    """A Marketplace filer who acknowledged the gate and worked Form 8962."""
    flags = dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
    flags.update(has_marketplace_insurance=True, has_advance_premium_credit=advance,
                 claims_premium_tax_credit=True)
    profile = {"tax_year": 2025, "address": {"state": "FL"}, "filing_status": "MFJ", "flags": flags,
               "acknowledged_limitations": ["marketplace_insurance"]}
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(profile))
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ",
                       "limitations": ["Form 8962 is reviewed, not computed."]},
              "form_1040": {"line_9_total_income": 100000, **lines}}
    if section is not None:
        result["form_8962"] = section
    (tmp_path / "result.json").write_text(json.dumps(result))
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(
        {"tax_year": 2025, "federal": {"premium_tax_credit": _ptc_block(limited)}}))
    write_synthetic_filing_law(tmp_path)
    write_synthetic_filing_inputs(tmp_path)
    (tmp_path / "documents").mkdir()
    if column_c is not None:
        (tmp_path / "documents" / "1095A.pdf").write_bytes(b"%PDF-1.4 synthetic Form 1095-A\n")
        PR.write_record(tmp_path, {k: v for k, v in _1095a(column_c).items() if k != "skipped"})
    PR.write_ledger(tmp_path)
    (tmp_path / "reviews").mkdir()
    (tmp_path / _WORKED).write_bytes(b"%PDF-1.4 synthetic worked Form 8962\n")
    return tmp_path


def _review(tmp_path, sources=_SOURCES, outcome="reviewed"):
    material_evidence.record(tmp_path, material_evidence.FORM_8962_ITEM, "Form 8962", outcome, list(sources))


def _gates(tmp_path):
    gate = subprocess.run([sys.executable, "-m", "agents.lib.capabilities", "--workspace", str(tmp_path)],
                          capture_output=True, text=True, cwd=REPO)
    assert gate.returncode == 0, gate.stdout + gate.stderr
    for name in ("return_builder", "tie_out"):
        receipt.record(tmp_path, name, receipt.PASS)


def _package(tmp_path, *flags):
    return subprocess.run([sys.executable, "-m", "agents.lib.filing_package", "--result",
                           str(tmp_path / "result.json"), "--workspace", str(tmp_path), "--json", *flags],
                          capture_output=True, text=True, cwd=REPO)


@pytest.mark.parametrize("section, lines", [
    (NET_CREDIT, {"line_31_schedule3_part2": 600.00}),
    (LIMITED_REPAYMENT, {"line_17_schedule2_part1": 1950.00}),
], ids=["net-credit", "excess-repayment"])
def test_a_reviewed_form_8962_reaches_a_final_package(tmp_path, section, lines):
    ws = _marketplace_workspace(tmp_path, section, column_c=section["line_25_advance_ptc"], **lines)
    _review(ws)
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 0, final.stderr
    package = json.loads(final.stdout)
    assert package["validated"] is True
    assert {"key": "form_8962", "title": "Form 8962 (Premium Tax Credit)", "sequence": "73"} in package["assembly_order"]
    assert any("Do NOT attach Form 1095-A" in line for line in package["attachment_checklist"])
    assert "Open material item" not in final.stderr


def test_without_the_review_the_acknowledged_form_stays_a_draft(tmp_path):
    ws = _marketplace_workspace(tmp_path, NET_CREDIT, line_31_schedule3_part2=600.00)
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 2
    assert "Open material item: Form 8962 (Marketplace (ACA) health insurance)." in final.stderr
    assert "Open material item: Form 8962 premium tax credit and each Form 1095-A it reads." in final.stderr


@pytest.mark.parametrize("change, reason", [
    ({"sources": [s for s in _SOURCES if s != "documents/1095A.pdf"]}, "Attach each Form 1095-A"),
    ({"sources": [s for s in _SOURCES if s != _WORKED]}, "Attach the worked Form 8962"),
    ({"sources": [s for s in _SOURCES if s != "parse_ledger.json"]}, "parse ledger needs fresh review"),
    ({"outcome": "computed"}, "as reviewed: the engine does not compute it"),
    ({"column_c": None, "sources": [s for s in _SOURCES if s != "documents/1095A.pdf"]},
     "Record each Form 1095-A the form reads in the parse ledger"),
    ({"section": dict(NET_CREDIT, line_26_net_ptc=700.00)}, "line 26 is 700.00"),
    ({"section": None}, "Record the worked Form 8962 in result.json form_8962"),
])
def test_a_review_that_does_not_bind_the_worked_form_and_its_1095as_is_refused(tmp_path, change, reason):
    ws = _marketplace_workspace(tmp_path, change.get("section", NET_CREDIT),
                                column_c=change.get("column_c", 3600.00), line_31_schedule3_part2=600.00)
    _review(ws, change.get("sources", _SOURCES), change.get("outcome", "reviewed"))
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 2, final.stdout
    assert reason in final.stderr


def test_a_part_iv_allocation_keeps_the_return_a_draft(tmp_path):
    """The builder refuses the section, so --check fails, and the review of
    it is refused at export: the return can only be a draft."""
    section = dict(NET_CREDIT, part_iv_allocation=True)
    builder = tmp_path / "builder"
    builder.mkdir()
    with pytest.raises(RB.Blocked, match="Part IV"):
        _build(builder, section, line_31_schedule3_part2=600.00)
    (tmp_path / "package").mkdir()
    ws = _marketplace_workspace(tmp_path / "package", section, line_31_schedule3_part2=600.00)
    _review(ws)
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 2
    assert ("Open material item: Form 8962 premium tax credit and each Form 1095-A it reads. "
            "Form 8962 Part IV (allocation of policy amounts with another taxpayer) is not supported") in final.stderr
    draft = _package(ws, "--draft")
    assert draft.returncode == 0 and json.loads(draft.stdout)["validated"] is False


@pytest.mark.parametrize("line_25, column_c", [(0.00, 0.00), (3600.00, 0.00), (0.00, 3600.00)])
def test_a_yes_to_advance_credit_with_no_advance_credit_is_refused(tmp_path, line_25, column_c):
    """The answer says column C has amounts; a 0 on line 25 or in the ledger
    turns the whole credit into a refund."""
    section = _section(4200.00, line_25, line_29=0)
    ws = _marketplace_workspace(tmp_path, section, column_c=column_c,
                                line_31_schedule3_part2=section["line_26_net_ptc"])
    _review(ws)
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 2
    assert "flags.has_advance_premium_credit says advance credit was paid" in final.stderr


def test_a_claim_with_no_advance_credit_files_final(tmp_path):
    ws = _marketplace_workspace(tmp_path, _section(4200.00, 0.00, line_29=0), column_c=0.00, advance=False,
                                line_31_schedule3_part2=4200.00)
    _review(ws)
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 0, final.stderr
    assert json.loads(final.stdout)["validated"] is True


@pytest.mark.parametrize("edit", ["result.json", "documents/1095A.pdf"])
def test_an_edited_result_or_a_re_read_1095a_reopens_the_form(tmp_path, edit):
    ws = _marketplace_workspace(tmp_path, NET_CREDIT, line_31_schedule3_part2=600.00)
    _review(ws)
    _gates(ws)
    assert _package(ws).returncode == 0
    path = ws / edit
    path.write_bytes(path.read_bytes() + b"\n")
    _gates(ws)
    final = _package(ws)
    assert final.returncode == 2
    assert "Open material item: Form 8962 (Marketplace (ACA) health insurance)." in final.stderr
    assert "A source changed or is missing." in final.stderr


def test_a_form_8962_on_the_return_needs_its_review_whatever_the_profile_says():
    profile = {"flags": {"has_marketplace_insurance": False}}
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": {}, "form_8962": NET_CREDIT}
    assert material_evidence._required_filing_inputs(result, profile)[material_evidence.FORM_8962_ITEM] is True


def test_only_a_current_reviewed_route_closes_the_form(tmp_path):
    (tmp_path / "worked.pdf").write_bytes(b"worked")
    form = {"form.marketplace_insurance": "Form 8962 (Marketplace (ACA) health insurance)"}
    digest = receipt._file_digest(tmp_path / "worked.pdf")
    route = {"label": "Form 8962", "outcome": "reviewed", "inputs": {"worked.pdf": digest}}
    item = material_evidence.FORM_8962_ITEM
    assert material_evidence.open_items(tmp_path, {item: route}, form) == []
    for outcome in ("computed", "not_applicable"):
        assert material_evidence.open_items(tmp_path, {item: dict(route, outcome=outcome)}, form)[0] == (
            "Open material item: Form 8962 (Marketplace (ACA) health insurance).")
    (tmp_path / "worked.pdf").write_bytes(b"worked again")
    assert material_evidence.open_items(tmp_path, {item: route}, form) == [
        "Open material item: Form 8962 (Marketplace (ACA) health insurance).",
        "Open material item: Form 8962. A source changed or is missing."]
    assert material_evidence.open_items(tmp_path, {}, form) == [
        "Open material item: Form 8962 (Marketplace (ACA) health insurance)."]


def test_a_filer_who_needs_no_form_8962_is_unchanged(tmp_path):
    """Step 1: coverage with neither answer true needs no form and no review."""
    profile = {"flags": dict.fromkeys(capabilities._REQUIRED_GATE_FLAGS, False)
               | {"has_marketplace_insurance": True, "has_advance_premium_credit": False,
                  "claims_premium_tax_credit": False}}
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": {}}
    assert capabilities.required_form_items(profile) == {}
    assert material_evidence.FORM_8962_ITEM not in material_evidence._required_filing_inputs(result, profile)
    assert material_evidence.open_items(tmp_path, {}, {}) == []
    assert FP.assembly_order({"meta": {"limitations": ["x"]}, "form_1040": {"line_9_total_income": 1},
                              "form_8962": json.loads((REPO / "agents/templates/result_template.json")
                                                      .read_text())["form_8962"]}) == [
        {"key": "form_1040", "title": "Form 1040", "sequence": None}]
