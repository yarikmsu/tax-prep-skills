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

from agents.lib import capabilities, material_evidence, parse_utils, receipt  # noqa: E402
from agents.lib import filing_package as FP  # noqa: E402
from agents.lib import parse_records as PR  # noqa: E402
from agents.lib import return_builder as RB  # noqa: E402
from agents.lib import tie_out as T  # noqa: E402
from agents.lib.tax_computations.federal import source_reconciliation  # noqa: E402
from agents.lib.tax_law_fetcher import (  # noqa: E402
    TaxLawSetError,
    cache_schema,
    check_freshness,
    create_empty_tax_law,
    create_state_template,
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


# TY2025 uses the 2024 poverty lines (Form 8962 instructions, Tables 1-1 to
# 1-3): a family of one to eight, and the amount added per person above eight.
POVERTY_TABLES = {
    "contiguous": {"rows": [15060, 20440, 25820, 31200, 36580, 41960, 47340, 52720], "each_additional": 5380},
    "alaska": {"rows": [18810, 25540, 32270, 39000, 45730, 52460, 59190, 65920], "each_additional": 6730},
    "hawaii": {"rows": [17310, 23500, 29690, 35880, 42070, 48260, 54450, 60640], "each_additional": 6190},
}
# The fixture's tax family is one person in one of the 48 states (Table 1-1).
POVERTY_LINE = 15060.00
# The line 5 a Table 5 amount sits in: one value inside each band.
_BAND_OF = {375: 150, 750: 150, 975: 250, 1950: 250, 1625: 350, 3250: 350}


def _part_i(line_5):
    """Lines 2a-5 that Worksheet 2 turns into `line_5` (401: above 400%)."""
    household = round(POVERTY_LINE * (4.05 if line_5 == 401 else line_5 / 100), 2)
    return {"line_1_tax_family_size": 1, "line_2a_modified_agi": household,
            "line_2b_dependents_modified_agi": 0.00, "line_3_household_income": household,
            "line_4_federal_poverty_line": POVERTY_LINE, "line_5": line_5}


def _section(line_24, line_25, line_28=None, line_29=None, *, year=2025, part_v=False, line_5=None):
    """A worked Form 8962 whose lines 26 and 27 follow from 24 and 25, and
    whose line 5 is in line 28's Table 5 band (above 400% when it is blank)."""
    if line_5 is None:
        line_5 = 401 if line_28 is None else _BAND_OF.get(line_28, 250)
    return {"tax_year": year, "part_iv_allocation": False, "part_v_alternative_calculation": part_v,
            **_part_i(line_5),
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
            "repayment_limitations": json.loads(json.dumps(TABLE_5)),
            "poverty_lines": json.loads(json.dumps(POVERTY_TABLES))}


def _law(limited=True):
    return {"federal": {"premium_tax_credit": _ptc_block(limited)}}


def _profile(status="MFJ", state="FL", dependents=()):
    return {"filing_status": status, "address": {"state": state}, "dependents": list(dependents)}


def _ptc(section, law=None, year=2025, status="MFJ", profile=None):
    return RB.premium_tax_credit({"meta": {"tax_year": year, "filing_status": status}, "form_8962": section},
                                 _law() if law is None else law, None,
                                 _profile(status or "MFJ") if profile is None else profile)


# --------------------------------------------------------------------------
# The worked form's arithmetic
# --------------------------------------------------------------------------

def test_a_net_credit_is_line_24_less_line_25_and_repays_nothing():
    assert _ptc(NET_CREDIT) == RB.PremiumTaxCredit(net_credit=600.0, repayment=0.0)


def test_an_excess_advance_payment_repays_the_smaller_of_lines_27_and_28():
    assert _ptc(LIMITED_REPAYMENT) == RB.PremiumTaxCredit(net_credit=0.0, repayment=1950.0,
                                                          modified_agi=37650.0, part_i_in_whole_dollars=True)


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
    (0, 0, "line 28 is 0.00, below Table 5's 1,950.00 for line 5 of 250"),
])
def test_a_repayment_off_the_form_is_refused(line_28, line_29, message):
    with pytest.raises(RB.Blocked, match=message):
        _ptc(_section(1000.00, 3500.00, line_28, line_29))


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


@pytest.mark.parametrize("field, value", [("part_iv_allocation", True), ("line_5", 250),
                                          ("line_4_federal_poverty_line", POVERTY_LINE)])
def test_a_line_9_answer_alone_is_a_form_and_not_the_template(field, value):
    template = json.loads((REPO / "agents/templates/result_template.json").read_text())["form_8962"]
    with pytest.raises(RB.Blocked, match="tax_year must be the return's tax year"):
        _ptc(dict(template, **{field: value}))


def test_the_export_check_reads_table_5_by_the_profile_status():
    result = {"meta": {"tax_year": 2025}, "form_1040": {}, "form_8962": _section(1000.00, 3500.00, 975, 975)}
    ledger = T.load_ledger({"records": [_1095a(3500.00)]})
    inputs = dict.fromkeys(["documents/1095A.pdf", _WORKED], "0" * 64)
    for status, problem in (("Single", ""), ("MFJ", "line 28 is 975.00, below Table 5's 1,950.00 for line 5 of 250")):
        profile = dict(_profile(status), flags={"has_advance_premium_credit": True})
        assert problem in material_evidence._form_8962_problem(result, profile, _law(), ledger, inputs,
                                                               set(), "reviewed")
        if not problem:
            assert material_evidence._form_8962_problem(result, profile, _law(), ledger, inputs,
                                                        set(), "reviewed") == ""


def test_the_repayment_readers_take_the_profile_status_when_meta_has_none():
    """p9_meta: a limited repayment on a result with no meta.filing_status was
    read as AMT and the package refused, while the builder used the profile."""
    result = {"meta": {"tax_year": 2025}, "form_1040": {"line_17_schedule2_part1": 1950.00},
              "form_8962": LIMITED_REPAYMENT}
    assert RB.schedule_2_line_1a(result, _law()) == 0.0          # unreadable without a status
    assert RB.schedule_2_line_1a(result, _law(), "MFJ") == 0.0          # nor without the profile
    assert RB.schedule_2_line_1a(result, _law(), "MFJ", _profile()) == 1950.0
    profile = dict(_profile(), tax_year=2025)
    assert "input.amt" not in material_evidence._required_filing_inputs(result, profile, _law())
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    assert not [i for i in filing_issues(result, profile, _filing_law(True), now=datetime(2026, 3, 1))
                if i.startswith("federal.amt.")]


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


@pytest.mark.parametrize("status, line_5, line_28, ok", [
    ("MFJ", 250, 1950, True), ("MFS", 150, 750, True), ("HoH", 350, 3250, True), ("QSS", 250, 1950, True),
    ("Single", 250, 975, True), ("Single", 150, 375, True), ("Single", 350, 1625, True),
    ("Single", 250, 1950, False), ("MFJ", 250, 975, False), ("MFJ", 250, 0.01, False),
    ("MFJ", 250, 2000, False),
    ("MFJ", 401, 750, False), ("MFJ", 401, 3250, False),  # above 400%: no limitation at all
    ("MFJ", 150, 1950, False), ("MFJ", 350, 1950, False), ("MFJ", 250, None, False),
])
def test_line_28_is_line_5_s_table_5_amount_for_the_filing_status(status, line_5, line_28, ok):
    """TY2025 Table 5: Single $375 / $975 / $1,625, any other status $750 /
    $1,950 / $3,250, for line 5 under 200 / 200 to under 300 / 300 to under
    400; blank at 400 or more."""
    repaid = 2500.00 if line_28 is None else min(2500.00, line_28)
    section = _section(1000.00, 3500.00, line_28, repaid, line_5=line_5)
    if ok:
        assert _ptc(section, status=status).repayment == repaid
    else:
        with pytest.raises(RB.Blocked, match=f"line 5 (of|is) {line_5}"):
            _ptc(section, status=status)


@pytest.mark.parametrize("line_5, line_28", [(99, 750), (199, 750), (200, 1950), (299, 1950),
                                           (300, 3250), (399, 3250), (400, None), (401, None)])
def test_table_5_band_edges(line_5, line_28):
    """"Less than 200", "At least 200 but less than 300", "At least 300 but
    less than 400", "400 or more ... leave line 28 blank"."""
    repaid = 2500.00 if line_28 is None else min(2500.00, line_28)
    ratio = 4.0 if line_5 == 400 else None
    section = _section(1000.00, 3500.00, line_28, repaid, line_5=line_5)
    if ratio:  # exactly 4.0 times the poverty line is 400, not 401
        household = round(POVERTY_LINE * ratio, 2)
        section.update(line_2a_modified_agi=household, line_3_household_income=household)
    assert _ptc(section).repayment == repaid


def _with_family(section, family, *, state_rows=POVERTY_TABLES["contiguous"], line_2b=0.00):
    """`section` re-worked for a tax family of `family`: line 4 from the table,
    and line 3 moved so line 5 stays in the same band."""
    rows, extra = state_rows["rows"], state_rows["each_additional"]
    line_4 = float(rows[family - 1] if family <= 8 else rows[7] + (family - 8) * extra)
    household = round(line_4 * section["line_5"] / 100, 2) if section["line_5"] < 401 else round(line_4 * 4.05, 2)
    return dict(section, line_1_tax_family_size=family, line_4_federal_poverty_line=line_4,
                line_2a_modified_agi=round(household - line_2b, 2), line_2b_dependents_modified_agi=line_2b,
                line_3_household_income=household)


@pytest.mark.parametrize("status, dependents, family, ok", [
    ("MFJ", 0, 1, True), ("MFJ", 0, 2, True), ("MFJ", 0, 3, False), ("Single", 0, 2, False),
    ("HoH", 2, 3, True), ("HoH", 2, 4, False), ("MFS", 1, 2, True), ("QSS", 1, 3, False),
    ("MFJ", 8, 10, True), ("MFJ", 0, 0, False),
])
def test_line_1_is_at_most_the_filer_the_joint_spouse_and_the_dependents(status, dependents, family, ok):
    """"Your tax family generally includes you, your spouse if you are filing a
    joint return, and your dependents"; the exceptions only take people out.
    A larger line 1 raises line 4 and lowers line 5's band."""
    profile = _profile(status, dependents=[{"name": f"child {n}"} for n in range(dependents)])
    section = _with_family(LIMITED_REPAYMENT, max(family, 1))
    section["line_1_tax_family_size"] = family
    if ok:
        assert _ptc(section, status=status, profile=profile).repayment == 1950.0
    else:
        with pytest.raises(RB.Blocked, match="line 1 \\(tax family size\\) must be a whole number from 1 to"):
            _ptc(section, status=status, profile=profile)


@pytest.mark.parametrize("state, region, family", [("FL", "contiguous", 1), ("DC", "contiguous", 3),
                                                    ("AK", "alaska", 2), ("HI", "hawaii", 2),
                                                    ("ak", "alaska", 1), ("FL", "contiguous", 10)])
def test_line_4_is_the_poverty_line_for_line_1_and_the_state(state, region, family):
    """Tables 1-1 to 1-3: "If your family size was more than 8 people, add
    $5,380 for each additional person" (Alaska $6,730, Hawaii $6,190)."""
    profile = _profile("MFJ", state, dependents=[{}] * (family - 1))
    section = _with_family(LIMITED_REPAYMENT, family, state_rows=POVERTY_TABLES[region])
    assert _ptc(section, profile=profile).repayment == 1950.0
    if family == 10:
        assert section["line_4_federal_poverty_line"] == 52720 + 2 * 5380
    for wrong in (section["line_4_federal_poverty_line"] + 1000, 1000000.00):
        bent = dict(section, line_4_federal_poverty_line=wrong)
        with pytest.raises(RB.Blocked, match="line 4 must be"):
            _ptc(bent, profile=profile)


def test_a_bent_line_4_or_line_2b_cannot_pick_a_lower_band():
    """p12_bend: line 4 typed 1,000,000 or line 2b of -60,000 turned a 10,000
    repayment into 750. Above 400% the repayment is line 27, whole."""
    honest = _section(2000.00, 12000.00, None, 10000)
    assert _ptc(honest).repayment == 10000.0
    with pytest.raises(RB.Blocked, match="line 4 must be 15,060.00"):
        _ptc(dict(honest, line_4_federal_poverty_line=1000000.00, line_5=8, line_28_repayment_limitation=750,
                  line_29_excess_advance_ptc_repayment=750))
    with pytest.raises(RB.Blocked, match="line 2b is the modified AGI of your dependents"):
        _ptc(dict(honest, line_2b_dependents_modified_agi=-60000.00))


def test_line_2b_may_be_negative_only_beside_dependents():
    with_dependent = _profile("HoH", dependents=[{"name": "child"}])
    section = _with_family(LIMITED_REPAYMENT, 2, line_2b=-500.00)
    assert _ptc(section, status="HoH", profile=with_dependent).repayment == 1950.0
    with pytest.raises(RB.Blocked, match="the profile lists no dependents: it is 0"):
        _ptc(_with_family(LIMITED_REPAYMENT, 1, line_2b=-500.00))


_PLACEHOLDER = json.loads((REPO / "agents/templates/taxpayer_profile_template.json").read_text())["dependents"]


def test_the_template_s_placeholder_dependent_is_not_a_dependent():
    """p22: a profile still carrying the template's placeholder widened line 1
    and freed line 2b, turning a 10,000 repayment into 975."""
    assert _PLACEHOLDER and all(d.get("_template_placeholder") is True for d in _PLACEHOLDER)
    placeholder = _profile("Single", dependents=_PLACEHOLDER)
    with pytest.raises(RB.Blocked, match="line 1 \\(tax family size\\) must be a whole number from 1 to 1"):
        _ptc(_with_family(_section(1000.00, 3500.00, 975, 975), 2), status="Single", profile=placeholder)
    with pytest.raises(RB.Blocked, match="the profile lists no dependents: it is 0"):
        _ptc(_with_family(_section(1000.00, 3500.00, 975, 975), 1, line_2b=-500.00), status="Single",
             profile=placeholder)
    real = _profile("Single", dependents=[{"name": "child"}, *_PLACEHOLDER])
    assert _ptc(_with_family(_section(1000.00, 3500.00, 975, 975), 2, line_2b=-500.00), status="Single",
                profile=real).repayment == 975.0


def test_every_dependent_count_in_the_builder_shares_one_reader():
    assert RB.confirmed_dependents([{"name": "a"}, *_PLACEHOLDER]) == 1
    assert RB.confirmed_dependents([]) == 0
    for bad in (None, {"a": 1}, ["x"], [{"_template_placeholder": "yes"}]):
        with pytest.raises(ValueError, match="record the confirmed dependent list"):
            RB.confirmed_dependents(bad)
    source = (REPO / "agents/lib/return_builder.py").read_text()
    assert source.count("_template_placeholder") == 3  # the reader and its docstring only


@pytest.mark.parametrize("profile, law_edit, message", [
    ({"filing_status": "MFJ", "dependents": []}, None, "record the profile's address.state"),
    (None, "rows", "fetch federal.premium_tax_credit.poverty_lines.contiguous"),
    ({"filing_status": "MFJ", "address": {"state": "FL"}, "dependents": {"a": 1}}, None,
     "record the confirmed dependent list"),
])
def test_line_4_needs_the_state_the_table_and_a_dependents_list(profile, law_edit, message):
    law = _law()
    if law_edit:
        law["federal"]["premium_tax_credit"]["poverty_lines"]["contiguous"]["rows"] = []
    with pytest.raises(RB.Blocked, match=message):
        _ptc(LIMITED_REPAYMENT, law, profile=profile)
    with pytest.raises(RB.Blocked, match="read against the taxpayer profile"):
        RB.premium_tax_credit({"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_8962": LIMITED_REPAYMENT},
                              _law())


@pytest.mark.parametrize("reason", RB.PUB_974_REASONS)
def test_a_pub_974_limitation_above_table_5_is_accepted_when_named(reason):
    """Line 28 instructions send a self-employed health insurance deduction and
    an enrollee not lawfully present to Pub. 974: the limitation may be higher
    than Table 5's, so more is repaid, never less."""
    above = _section(1000.00, 3500.00, 2700.00, 2500.00, line_5=250)
    with pytest.raises(RB.Blocked, match="record form_8962.line_28_pub_974_reason") as refused:
        _ptc(above)
    assert "lower" not in str(refused.value) and "must be" not in str(refused.value)
    assert _ptc(dict(above, line_28_pub_974_reason=reason)).repayment == 2500.0
    blank = _section(1000.00, 3500.00, None, 2500.00, line_5=250)
    assert _ptc(dict(blank, line_28_pub_974_reason=reason)).repayment == 2500.0
    below = _section(1000.00, 3500.00, 975.00, 975.00, line_5=250)
    with pytest.raises(RB.Blocked, match="below Table 5's 1,950.00"):
        _ptc(dict(below, line_28_pub_974_reason=reason))


def test_a_pub_974_reason_is_one_of_the_two_cases():
    above = _section(1000.00, 3500.00, 2700.00, 2500.00, line_5=250)
    for reason in ("other", True, ""):
        with pytest.raises(RB.Blocked, match="line_28_pub_974_reason names the Pub. 974 case"):
            _ptc(dict(above, line_28_pub_974_reason=reason))


def test_a_wrong_band_cannot_shrink_a_repayment_above_400_percent():
    """Line 27 of $10,000 above 400% of the poverty line is repaid in full,
    never limited to $750 (p8_band)."""
    with pytest.raises(RB.Blocked, match="line 5 is 401: Table 5 gives no repayment limitation at 400 or more"):
        _ptc(_section(2000.00, 12000.00, 750, 750, line_5=401))
    assert _ptc(_section(2000.00, 12000.00, None, 10000)).repayment == 10000.0


@pytest.mark.parametrize("ratio, line_5", [
    (0.9984, 99), (1.8565, 185), (1.9999, 199), (2.0, 200), (2.9999, 299), (3.0, 300),
    (3.997, 399), (4.0, 400), (4.0001, 401),
])
def test_line_5_is_worksheet_2_with_decimals_dropped(ratio, line_5):
    """Worksheet 2: "Divide ... Do not round; instead, multiply this number by
    100 ... and then drop any numbers after the decimal point. For example,
    for 0.9984, enter the result as 99; for 1.8565, enter the result as 185;
    and for 3.997, enter the result as 399." More than 400% enters 401."""
    household = round(POVERTY_LINE * ratio, 2)
    lines = {"line_2a_modified_agi": household, "line_2b_dependents_modified_agi": 0.00,
             "line_3_household_income": household, "line_4_federal_poverty_line": POVERTY_LINE}
    assert RB._household_income_percentage(dict(lines, line_5=line_5)) == (household, line_5)
    for wrong in (line_5 - 1, line_5 + 1):
        with pytest.raises(RB.Blocked, match=f"line 5 must be {line_5}, Worksheet 2"):
            RB._household_income_percentage(dict(lines, line_5=wrong))


def test_part_i_arithmetic_and_shape_are_refused_when_off():
    base = _part_i(250)
    assert RB._household_income_percentage(dict(base, line_2a_modified_agi=46550.00,
                                                line_2b_dependents_modified_agi=-8900.00)) == (46550.0, 250)
    floored = dict(base, line_2a_modified_agi=-500.00, line_2b_dependents_modified_agi=-100.00,
                   line_3_household_income=0.00, line_5=0)
    assert RB._household_income_percentage(floored) == (-500.0, 0)  # line 3 floors at 0
    with pytest.raises(RB.Blocked, match="line 3 is 37,650.00, but lines 2a and 2b give 37,649.49"):
        RB._household_income_percentage(dict(base, line_2a_modified_agi=37649.49))
    # A rounded line 3 beside cents in line 2a is mixed rounding.
    with pytest.raises(RB.Blocked, match="line 3 is 37,650.00, but lines 2a and 2b give 37,649.50"):
        RB._household_income_percentage(dict(base, line_2a_modified_agi=37649.50))
    with pytest.raises(RB.Blocked, match="line 4 is the federal poverty line"):
        RB._household_income_percentage(dict(base, line_4_federal_poverty_line=0.00))
    for line, value in (("line_5", "250"), ("line_5", True), ("line_5", None), ("line_5", 250.004),
                        ("line_3_household_income", -1.0)):
        with pytest.raises(RB.Blocked):
            RB._household_income_percentage(dict(base, **{line: value}))
    for line in RB._PTC_PART_I:
        section = dict(LIMITED_REPAYMENT)
        del section[line]
        with pytest.raises(RB.Blocked):
            _ptc(section)


def test_part_i_is_not_needed_without_a_limited_repayment():
    bare = {k: v for k, v in NET_CREDIT.items() if k not in RB._PTC_PART_I}
    assert _ptc(bare) == RB.PremiumTaxCredit(600.0, 0.0)
    unlimited = {k: v for k, v in _section(1000.00, 3500.00, year=2026).items() if k not in RB._PTC_PART_I}
    assert _ptc(unlimited, _law(False), 2026).repayment == 2500.0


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


def _build(tmp_path, section, *, law=None, meta_status="MFJ", records=(), profile=None, **lines):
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
    (tmp_path / "taxpayer_profile.json").write_text(json.dumps(dict(profile or _profile(), tax_year=2025)))
    (tmp_path / "tax_law_2025.json").write_text(json.dumps(law or _builder_law()))
    for number, key_boxes in enumerate(records):
        (tmp_path / "documents" / f"doc{number}.pdf").write_bytes(b"%PDF-1.4 synthetic\n")
        PR.write_record(tmp_path, {"doc_id": f"d{number}", "file": f"documents/doc{number}.pdf",
                                   "form_type": "synthetic information return", "payer": "synthetic",
                                   "person": "primary", "key_boxes": key_boxes})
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


# Worksheet 1-1: line 2a is AGI + tax-exempt interest + Form 2555 + (6a - 6b).
_INCOME = [{"wages": 40000.00}, {"tax_exempt_interest": 1500.00}, {"ss_benefits": 12000.00}]


@pytest.mark.parametrize("line_2a, line_5, refused", [(45000.00, 298, False), (41500.00, 275, False),
                                                       (41499.99, 275, True), (41499.50, 275, True),
                                                       (41499.00, 275, True), (40000.00, 265, True)])
def test_line_2a_may_not_fall_below_the_return_s_agi_and_additions(tmp_path, line_2a, line_5, refused):
    """Wages 40,000 and tax-exempt interest 1,500: Worksheet 1-1 lines 1 and 2
    put line 2a at 41,500 or more (line 3, Form 2555, is never negative), to
    the cent. 41,499.50 is no rounding of 41,500 (a whole-dollar form shows
    41,500), and a half-dollar allowance let line 5 drop a band. The builder
    reads the DERIVED lines 11 and 2a, not the ones recorded."""
    section = dict(LIMITED_REPAYMENT, line_2a_modified_agi=line_2a, line_3_household_income=line_2a,
                   line_5=line_5)
    if refused:
        with pytest.raises(RB.Blocked, match="line 2a \\(modified AGI\\) is .* below the"):
            _build(tmp_path, section, records=_INCOME[:2], line_12_standard_deduction=30000)
    else:
        derived = _build(tmp_path, section, records=_INCOME[:2], line_12_standard_deduction=30000)
        assert derived["line_11_agi"] == 40000.0


def test_the_floor_counts_untaxed_social_security(tmp_path):
    """Line 4: "If line 6a is more than line 6b, subtract line 6b from line 6a"."""
    section = dict(LIMITED_REPAYMENT, line_2a_modified_agi=41500.00, line_3_household_income=41500.00,
                   line_5=275)
    with pytest.raises(RB.Blocked, match="below the 53,500.00"):
        _build(tmp_path, section, records=_INCOME, line_12_standard_deduction=30000)


def test_a_whole_dollar_line_2a_rounds_its_floor_half_up(tmp_path):
    """Form 1040 instructions: "If you do round to whole dollars, you must round
    all amounts ... drop amounts under 50 cents and increase amounts from 50 to
    99 cents to the next dollar." Wages 40,000.40 put the floor at 41,500.40:
    41,500 is its rounding, 41,499 is not, and 41,500.40 to the cent passes."""
    for line_2a, refused in ((41500.00, False), (41500.40, False), (41499.00, True), (41500.39, True)):
        section = dict(LIMITED_REPAYMENT, line_2a_modified_agi=line_2a, line_3_household_income=line_2a,
                       line_5=275)
        workspace = tmp_path / str(line_2a)
        workspace.mkdir()
        income = [{"wages": 40000.40}, {"tax_exempt_interest": 1500.00}]
        if refused:
            with pytest.raises(RB.Blocked, match="line 2a \\(modified AGI\\)"):
                _build(workspace, section, records=income, line_12_standard_deduction=30000)
        else:
            _build(workspace, section, records=income, line_12_standard_deduction=30000)


def _at_the_400_percent_cliff(line_2a, line_3, line_5, line_28, line_29):
    """p21: MFJ, a family of two (line 4 20,440: 400% is 81,760.00), AGI
    81,760.00, line 27 10,000. The honest line 5 is 400: no limitation."""
    section = _with_family(_section(2000.00, 12000.00, line_28, line_29, line_5=line_5), 2)
    return dict(section, line_2a_modified_agi=line_2a, line_3_household_income=line_3, line_5=line_5)


@pytest.mark.parametrize("line_2a, line_3, message", [
    (81760.00, 81759.50, "line 3 is 81,759.50, but lines 2a and 2b give 81,760.00"),
    (81759.50, 81759.50, "line 2a \\(modified AGI\\) is 81,759.50, below the 81,760.00"),
], ids=["line-3-half-dollar-under", "line-2a-half-dollar-under"])
def test_half_a_dollar_cannot_drop_line_5_a_band(tmp_path, line_2a, line_3, message):
    with pytest.raises(RB.Blocked, match=message):
        _build(tmp_path, _at_the_400_percent_cliff(line_2a, line_3, 399, 3250, 3250),
               records=[{"taxable_interest": 81760.00}], line_12_standard_deduction=30000)


def test_a_dollar_under_with_cents_is_refused_too(tmp_path):
    """p21 both_one_dollar_below: AGI 81,760.49, line 2a 81,759.99, line 3 81,759.49."""
    with pytest.raises(RB.Blocked, match="line 3 is 81,759.49, but lines 2a and 2b give 81,759.99"):
        _build(tmp_path, _at_the_400_percent_cliff(81759.99, 81759.49, 399, 3250, 3250),
               records=[{"taxable_interest": 81760.49}], line_12_standard_deduction=30000)
    assert RB._whole_dollars(81760.49) != 81759.99  # nor is line 2a a rounding of its floor


def test_the_honest_400_percent_return_repays_in_full(tmp_path):
    derived = _build(tmp_path, _at_the_400_percent_cliff(81760.00, 81760.00, 400, None, 10000),
                     records=[{"taxable_interest": 81760.00}], line_12_standard_deduction=30000)
    assert derived["line_17_schedule2_part1"] == 10000.0


@pytest.mark.parametrize("exact, rounded", [
    (81760.00, 81760.00), (81759.99, 81760.00), (81759.50, 81760.00), (81759.49, 81759.00),
    (81760.49, 81760.00), (81760.50, 81761.00), (-500.40, -500.00), (-500.50, -500.00),
])
def test_whole_dollars_round_half_up(exact, rounded):
    """"drop amounts under 50 cents and increase amounts from 50 to 99 cents to
    the next dollar": half up, never half to even (81,760.50 is 81,761)."""
    assert RB._whole_dollars(exact) == rounded


def _with_one_dependent(line_2a, line_2b, line_3):
    """p36's shape on a joint return with one real dependent: a family of three
    (line 4 25,820, 200% 51,640.00), AGI 51,000.30, line 27 2,500."""
    line_5 = round(line_3 * 100) * 100 // 2582000
    section = _with_family(_section(1000.00, 3500.00, 1950 if line_5 >= 200 else 750,
                                    1950 if line_5 >= 200 else 750, line_5=line_5), 3)
    return dict(section, line_2a_modified_agi=line_2a, line_2b_dependents_modified_agi=line_2b,
                line_3_household_income=line_3, line_5=line_5)


@pytest.mark.parametrize("line_2a, line_2b, line_3, refused", [
    (51000.30, 639.70, 51640.00, False),   # all to the cent: line 5 200, limit 1,950
    (51000.00, 640.00, 51640.00, False),   # all whole dollars: line 5 200
    (51000.00, 639.70, 51639.70, True),    # 2a rounded down, 2b and 3 in cents: line 5 199, limit 750
])
def test_a_rounded_line_2a_needs_lines_2b_and_3_rounded_too(tmp_path, line_2a, line_2b, line_3, refused):
    """Form 1040 instructions: "If you do round to whole dollars, you must round
    all amounts." p36: 2a through the rounded floor beside cents in 2b and 3
    moved line 5 from 200 to 199."""
    section = _with_one_dependent(line_2a, line_2b, line_3)
    profile = _profile("MFJ", dependents=[{"name": "child"}])
    if refused:
        with pytest.raises(RB.Blocked, match="line 2b or line 3 carries cents"):
            _build(tmp_path, section, records=[{"wages": 51000.30}], profile=profile,
                   line_12_standard_deduction=30000)
    else:
        derived = _build(tmp_path, section, records=[{"wages": 51000.30}], profile=profile,
                         line_12_standard_deduction=30000)
        assert derived["line_17_schedule2_part1"] == 1950.0


def test_the_floor_is_asked_only_where_table_5_is_read(tmp_path):
    assert _build(tmp_path, NET_CREDIT, records=_INCOME[:1], line_31_schedule3_part2=600.00,
                  line_12_standard_deduction=30000)["line_33_total_payments"] == 600.0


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
    assert not _tie(_void_pair(), None).failed


def _superseded_pair(**changes):
    """An original and the CORRECTED Form 1095-A that replaces it, with the
    disposition evidence `source_reconciliation` asks of any superseded form."""
    original = dict(_1095a(None), key_boxes={}, skipped="superseded by a corrected Form 1095-A",
                    source_sha256="1" * 64,
                    source_form={"tax_year": 2025, "account_last4": "1111", "series_id": "policy-a", "superseded_by": "corrected"})
    corrected = dict(_1095a(3600.00, "corrected", "documents/1095A-corrected.pdf"),
                     form_type="1095-A CORRECTED", source_sha256="2" * 64,
                     source_form={"tax_year": 2025, "account_last4": "1111", "series_id": "policy-a", "corrected": True})
    for record, fields in changes.items():
        {"original": original, "corrected": corrected}[record].update(fields)
    return [original, corrected]


def _void_pair(**changes):
    """A Form 1095-A sent in error and the VOID form the Marketplace sent for
    the same policy: the instructions use neither, so both are skipped."""
    policy = {"tax_year": 2025, "series_id": "policy-v", "account_last4": "1111"}
    original = dict(_1095a(None, "sent-in-error", "documents/1095A-error.pdf"), key_boxes={},
                    skipped="void: the Marketplace's VOID form replaces it", source_form=dict(policy))
    void = dict(_1095a(None, "void", "documents/1095A-void.pdf"), form_type="1095-A VOID", key_boxes={},
                skipped="VOID: sent in error", source_form=dict(policy))
    for record, fields in changes.items():
        {"original": original, "void": void}[record].update(fields)
    return [original, void]


@pytest.mark.parametrize("title", ["Form 1095-A", "Health Insurance Marketplace Statement", "Form 1095",
                                   "Form1095-A", "Form1095A", "1095A2025"])
def test_every_marketplace_title_takes_a_policy_number_with_letters(title):
    record = dict(_1095a(3600.00, "own", "documents/own.pdf"), form_type=title,
                  source_form={"tax_year": 2025, "series_id": "policy-a", "account_last4": "12AB"})
    assert not _tie([record], NET_CREDIT).failed
    # Its own title makes it one, with no column C recorded either.
    [bare] = T.load_ledger({"records": [{**record, "key_boxes": {}, "skipped": "duplicate"}]})
    assert T.is_form_1095a(bare)
    # An employer's coverage form is not a Marketplace policy.
    with pytest.raises(T.TieOutError, match="only four account digits"):
        _tie([{**record, "form_type": "Form 1095-C"}], NET_CREDIT)


@pytest.mark.parametrize("reason", ["VOID: sent in error", "  void  ", "Void"])
def test_a_void_form_and_the_form_it_voids_may_both_be_skipped(reason):
    """p13 void_pair: "Do not use the information on the Form 1095-A with the
    'VOID' box checked or the previously received Form 1095-A"."""
    pair = _void_pair(void={"skipped": reason, "form_type": "Form 1095-A (VOID)"})
    assert not _tie([*pair, _1095a(3600.00, "own", "documents/own.pdf")], NET_CREDIT).failed
    assert not _tie(pair, None).failed


_OTHER_POLICY = {"tax_year": 2025, "series_id": "policy-w"}


@pytest.mark.parametrize("fields", [
    {"person": "spouse"}, {"payer": "Another Marketplace"},
    {"source_form": {"tax_year": 2024, "series_id": "policy-v"}}, {"source_form": _OTHER_POLICY},
    {"source_form": {"tax_year": 2025, "series_id": "policy-v", "account_last4": "1111"}},
    {"form_type": "1095-A (VOID box not checked)"}, {"form_type": "1095-A, VOID: no"},
    {"form_type": "1095-A unchecked VOID"}, {"form_type": "1095-A"},
], ids=["person", "payer", "year", "series", "policy-number", "not-checked", "void-no", "unchecked", "no-void-form"])
def test_a_void_skip_without_its_partner_for_the_same_policy_is_refused(fields):
    """A void skip needs both forms of one policy; the original here carries
    policy number 2222 where the field is compared."""
    original, void = _void_pair()
    original["source_form"]["account_last4"] = "2222"
    void.update(fields)
    failed, refusals = _skip_refusals([original, void, _1095a(3600.00, "own", "documents/own.pdf")])
    assert failed and len(refusals) == 2, refusals


def _policy_v(doc_id, form_type="1095-A", **source):
    return dict(_1095a(None, doc_id, f"documents/{doc_id}.pdf"), form_type=form_type, key_boxes={},
                skipped="void: sent in error", source_form={"tax_year": 2025, "series_id": "policy-v", **source})


@pytest.mark.parametrize("records", [
    [_policy_v("void", "1095-A VOID"), _policy_v("l1"), _policy_v("l2")],
    [_policy_v("void", "1095-A VOID"), _policy_v("l1", account_last4="1111"), _policy_v("l2", account_last4="2222")],
    [_policy_v("v1", "1095-A VOID"), _policy_v("v2", "1095-A VOID"), _policy_v("orig")],
], ids=["one-void-two-live", "account-on-live-only", "two-voids-one-original"])
def test_a_void_form_pairs_one_to_one(records):
    """p23: one VOID form excused every live form sharing its series_id."""
    failed, refusals = _skip_refusals([*records, _1095a(3600.00, "own", "documents/own.pdf")])
    assert failed and len(refusals) == 3, refusals
    assert any("records share one filer, payer, source_form.tax_year and series_id" in t
               and "account_last4" in t for t in refusals), refusals


def test_a_void_typed_form_kept_in_the_sums_excuses_nothing():
    """p25: a live policy typed with the printed header (VOID) and kept, beside
    a second policy of the same series skipped as void. A VOID form is never
    used, so the skipped form's partner must be skipped too."""
    kept = dict(_1095a(3600.00, "a", "documents/a.pdf"),
                form_type="1095-A Health Insurance Marketplace Statement VOID CORRECTED",
                source_form={"tax_year": 2025, "series_id": "mkt-ident"})
    skipped = dict(_1095a(None, "b", "documents/b.pdf"), key_boxes={}, skipped="void",
                   source_form={"tax_year": 2025, "series_id": "mkt-ident"})
    failed, refusals = _skip_refusals([kept, skipped])
    assert failed and any(t.startswith("b: a skipped Form 1095-A takes") for t in refusals), refusals


def test_policy_numbers_tell_two_policies_of_one_series_apart():
    """With account_last4 on every form, each VOID form pairs with its own."""
    records = [_policy_v("void-1", "1095-A VOID", account_last4="1111"), _policy_v("orig-1", account_last4="1111"),
               _policy_v("void-2", "1095-A VOID", account_last4="2222"), _policy_v("orig-2", account_last4="2222")]
    assert not _tie([*records, _1095a(3600.00, "own", "documents/own.pdf")], NET_CREDIT).failed


def test_a_void_form_s_partner_must_be_a_form_1095a():
    _, void = _void_pair()
    other = dict(_1095a(None, "statement", "documents/statement.pdf"), form_type="1099-INT",
                 key_boxes={"taxable_interest": 10.00}, source_form={"tax_year": 2025, "series_id": "policy-v"})
    failed, refusals = _skip_refusals([void, other, _1095a(3600.00, "own", "documents/own.pdf")])
    assert failed and refusals


@pytest.mark.parametrize("form_type", ["1095-A Health Insurance Marketplace Statement VOID",
                                       "1095-A (VOID box not checked)"])
def test_a_live_policy_skipped_under_the_printed_header_is_refused(form_type):
    """p14: the printed header carries the VOID label whether or not the box is
    ticked, so a lone "VOID" form type proves nothing."""
    skip = dict(_1095a(None, "sp", "documents/sp.pdf"), form_type=form_type, person="spouse",
                key_boxes={}, skipped="VOID")
    failed, refusals = _skip_refusals([_1095a(3600.00, "own", "documents/own.pdf"), skip])
    assert failed and refusals


def test_an_original_its_corrected_form_replaces_may_be_skipped():
    assert not _tie(_superseded_pair(), NET_CREDIT).failed


def _skip_refusals(records):
    report = _tie(records, NET_CREDIT)
    return report.failed, [t for t in report.missing_result_targets if "a skipped Form 1095-A" in t]


@pytest.mark.parametrize("reason, form_type", [
    ("superseded by a corrected Form 1095-A", "1095-A"),          # names no corrected form
    ("VOID: sent in error", "1095-A"),                            # the form is not marked VOID
    ("voided? no - shared policy with ex-spouse", "1095-A VOID"),  # "voided" is not the word
    ("supersededly", "1095-A"), ("void-ish", "1095-A"),
    ("policy shared with another tax family (Part IV)", "1095-A"), ("duplicate", "1095-A"),
    ("VOID", "Marketplace Statement"), ("superseded", "Form 1095"),
])
def test_a_skip_without_its_proof_is_refused(reason, form_type):
    """A skip carries no amounts, so a live form skipped on a word alone took
    its advance payments out of line 25 (p7_round2: skip_superseded, skip_void,
    skip_voided_by, all validated)."""
    skip = dict(_1095a(None), form_type=form_type, key_boxes={}, skipped=reason)
    failed, refusals = _skip_refusals([skip, _1095a(3600.00, "own", "documents/own.pdf")])
    assert failed and refusals
    assert "Part IV" in refusals[0]
    # The message names the evidence, never a reason string that passes.
    for passing in ('"VOID"', '"superseded"', "starting", "reason"):
        assert passing not in refusals[0], refusals[0]


@pytest.mark.parametrize("record, fields", [
    ("original", {"source_form": {"tax_year": 2025, "series_id": "policy-a", "superseded_by": "nobody"}}),
    ("corrected", {"form_type": "1095-A"}),                                  # not marked CORRECTED
    ("corrected", {"skipped": "superseded by a later form", "key_boxes": {}}),  # not in the sums
    ("corrected", {"form_type": "1099-INT CORRECTED", "key_boxes": {"taxable_interest": 10.0}}),
])
def test_superseded_must_name_a_live_corrected_1095a(record, fields):
    failed, refusals = _skip_refusals(_superseded_pair(**{record: fields}))
    # The original's own refusal: a skipped target is refused in its own right too.
    assert failed and any(t.startswith("marketplace-1095a: a skipped Form 1095-A") for t in refusals), refusals


def test_a_superseded_pair_with_different_policy_numbers_is_refused():
    """A second live policy given the first one's series_id passed as
    superseded; the policy numbers' last four differ where both are recorded."""
    pair = _superseded_pair(original={"source_form": {"tax_year": 2025, "series_id": "policy-a",
                                                       "superseded_by": "corrected", "account_last4": "1111"}},
                            corrected={"source_form": {"tax_year": 2025, "series_id": "policy-a", "corrected": True,
                                                       "account_last4": "2222"}})
    failed, refusals = _skip_refusals(pair)
    assert failed and refusals
    pair[1]["source_form"]["account_last4"] = "1111"
    assert not _tie(pair, NET_CREDIT).failed


@pytest.mark.parametrize("form_type", ["1095-A uncorrected", "1095-A (CORRECTED box not checked)", "1095-A"])
def test_a_superseded_skip_needs_a_form_marked_corrected(form_type):
    failed, refusals = _skip_refusals(_superseded_pair(corrected={"form_type": form_type}))
    assert failed and refusals


@pytest.mark.parametrize("form_type, void, corrected", [
    ("1095-A VOID box not checked, CORRECTED box checked", False, False),
    ("1095-A VOID: no, CORRECTED: yes", False, False), ("1095-A CORRECTED: no, VOID: yes", False, False),
    ("Form 1095-A CORRECTED (not VOID)", False, False), ("Form 1095-A VOID (not CORRECTED)", False, False),
    ("1095-A (VOID box not checked)", False, False), ("1095-A CORRECTED box: empty", False, False),
    ("1095-A VOID = false", False, False), ("1095-A VOID unticked", False, False),
    ("1095-A VOID", True, False), ("1095-A CORRECTED", False, True),
    ("1095-A Health Insurance Marketplace Statement VOID CORRECTED", True, True),
])
def test_a_negation_cancels_every_mark_near_it(form_type, void, corrected):
    """Binding a negation to one mark read "VOID box not checked, CORRECTED box
    checked" as VOID (p31). Cancelling every mark within three words only ever
    refuses: write the plain "1095-A VOID" or "1095-A CORRECTED"."""
    assert (T._marked(form_type, "VOID"), T._marked(form_type, "CORRECTED")) == (void, corrected)


def test_a_corrected_form_typed_not_void_is_refused():
    failed, refusals = _skip_refusals(_superseded_pair(corrected={"form_type": "Form 1095-A CORRECTED (not VOID)"}))
    assert failed and refusals


@pytest.mark.parametrize("form_type", ["1095-A VOID box not checked, CORRECTED box checked",
                                       "1095-A VOID: no, CORRECTED: yes"])
def test_a_corrected_form_cannot_pass_as_the_void_partner_of_its_original(form_type):
    """p32: an original and its corrected form, both skipped void, the
    corrected one typed with VOID next to a negation. dffc928 refused it."""
    original = _policy_v("orig")
    corrected = _policy_v("corr", form_type)
    failed, refusals = _skip_refusals([original, corrected, _1095a(3600.00, "own", "documents/own.pdf")])
    assert failed and len(refusals) == 2, refusals


def test_superseded_by_another_policy_s_corrected_form_is_refused():
    """The disposition evidence `source_reconciliation` already checks for any
    superseded form: one policy's lineage, never a second live policy."""
    report = _tie(_superseded_pair(original={"source_form": {
        "tax_year": 2025, "series_id": "policy-b", "superseded_by": "corrected"}}), NET_CREDIT)
    assert report.failed
    assert any("no matching evidence for its duplicate, superseded or included disposition" in issue
               for issue in report.source_issues)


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
    ("Marketplace Statement", True), ("Form 1095", True), ("FORM 1095 (CORRECTED)", True),
    ("1095-B", False), ("1095-C", False), ("Form 1095-B", False), ("1095B", False), ("W-2", False),
    ("FTB 3895 California Health Insurance Marketplace Statement", False),
    ("California Health Insurance Marketplace Statement", False), ("Form 3895", False),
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
                                  "repayment_limitations": {"single": [], "other": []},
                                  "poverty_lines": {region: {"rows": [], "each_additional": None}
                                                    for region in ("contiguous", "alaska", "hawaii")}}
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


@pytest.mark.parametrize("bad", [{"rows": [15060] * 8, "each_additional": 5380},
                                 {"rows": POVERTY_TABLES["contiguous"]["rows"][:7], "each_additional": 5380},
                                 {"rows": POVERTY_TABLES["contiguous"]["rows"], "each_additional": 5380.5},
                                 {"rows": [15060.5, *POVERTY_TABLES["contiguous"]["rows"][1:]], "each_additional": 5380}])
def test_the_poverty_tables_are_eight_whole_dollar_rows_and_the_extra(tmp_path, bad):
    save_tax_law(2025, create_empty_tax_law(2025), str(tmp_path))
    with pytest.raises(TaxLawSetError, match="poverty lines|each person above eight"):
        set_figure(2025, f"{RB.POVERTY_LINES}.alaska", bad, IRS_8962, workspace=str(tmp_path))
    for region, table in POVERTY_TABLES.items():
        set_figure(2025, f"{RB.POVERTY_LINES}.{region}", table, IRS_8962, workspace=str(tmp_path))
    data = json.loads((tmp_path / "tax_law_2025.json").read_text())
    assert data["federal"]["premium_tax_credit"]["poverty_lines"] == POVERTY_TABLES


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
    law["state"] = create_state_template("FL", 2025)  # the profiles' state of residence
    return pin_synthetic_law(law, retrieved=datetime(2026, 2, 1))


def _filing_issues(section, limited, **lines):
    from agents.lib.tax_computations.federal.applicable_law import filing_issues
    result = {"meta": {"tax_year": 2025, "filing_status": "MFJ"}, "form_1040": lines, "form_8962": section}
    return filing_issues(result, dict(_profile(), tax_year=2025), _filing_law(limited),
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
    profile = dict(_profile(status), tax_year=2025)
    assert filing_issues(result, profile, law, now=datetime(2026, 3, 1)) == [
        f"{RB.REPAYMENT_LIMITS}.{column}: required covered-year figure is missing."]
    for state, region in (("FL", "contiguous"), ("AK", "alaska"), ("HI", "hawaii")):
        law = _filing_law(True)
        law["federal"]["premium_tax_credit"]["poverty_lines"][region]["rows"] = []
        law = pin_synthetic_law(law, retrieved=datetime(2026, 2, 1))
        issues = filing_issues(result, dict(profile, address={"state": state}), law, now=datetime(2026, 3, 1))
        # (AK and HI also ask for their state law block, which these fixtures leave out.)
        assert f"{RB.POVERTY_LINES}.{region}.rows: required covered-year figure is missing." in issues, issues
    unlimited = _filing_law(False)
    unlimited["federal"]["premium_tax_credit"]["repayment_limitations"] = {"single": [], "other": []}
    assert filing_issues(dict(result, form_8962=_section(1000.00, 3500.00)), profile,
                         pin_synthetic_law(unlimited, retrieved=datetime(2026, 2, 1)), now=datetime(2026, 3, 1)) == []


def test_a_line_17_that_is_only_the_repayment_asks_for_no_amt_law_or_review():
    """Line 17 is AMT plus the repayment; only an AMT needs Form 6251's law."""
    assert _filing_issues(LIMITED_REPAYMENT, True, line_17_schedule2_part1=1950.00) == []
    issues = _filing_issues(LIMITED_REPAYMENT, True, line_17_schedule2_part1=2000.00)
    assert any(issue.startswith("federal.amt.") for issue in issues), issues

    profile = dict(_profile(), tax_year=2025)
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


def _marketplace_workspace(tmp_path, section, *, column_c=3600.00, limited=True, advance=True,
                           extra_records=(), **lines):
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
    for record in extra_records:
        (tmp_path / record["file"]).write_bytes(f"%PDF-1.4 synthetic {record['doc_id']}\n".encode())
        PR.write_record(tmp_path, record)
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


def test_every_form_1095a_a_skipped_one_too_is_bound_to_the_review(tmp_path):
    """A skip takes a form out of line 25, so the reviewer attaches and sees
    it: a void pair reaches a final package only with both files bound."""
    pair = _void_pair()
    ws = _marketplace_workspace(tmp_path, NET_CREDIT, extra_records=pair, line_31_schedule3_part2=600.00)
    _review(ws)
    _gates(ws)
    held = _package(ws)
    assert held.returncode == 2
    assert "Attach each Form 1095-A in the parse ledger, a skipped one included, as a source." in held.stderr
    _review(ws, [*_SOURCES, *(record["file"] for record in pair)])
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


@pytest.mark.parametrize("pair", [_void_pair, _superseded_pair])
@pytest.mark.parametrize("missing", [(0,), (1,), (0, 1)])
def test_policy_lineage_alone_cannot_excuse_a_skip(pair, missing):
    records = pair()
    for i in missing:
        del records[i]["source_form"]["account_last4"]
    failed, refusals = _skip_refusals(records)
    assert failed and any("account_last4" in refusal for refusal in refusals)


def test_marketplace_answer_must_agree_with_received_form():
    ledger = T.load_ledger({"records": [_1095a(3600.00)]})
    report = T.evaluate(ledger, {"form_8962": NET_CREDIT}, [ledger[0].file],
                        profile={"flags": {"has_marketplace_insurance": False}})
    assert report.failed and any("has_marketplace_insurance" in msg for msg in report.missing_result_targets)


# The blank TY2026 Form 1095-A's own extracted text, and the start of the TY2025 FTB 3895's.
_PRINTED_1095A = ("1095-A Health Insurance Marketplace Statement VOID OMB No. 1545-2232", "Form", "2026",
                  "Part I Recipient Information",
                  "1 Marketplace identifier 2 Marketplace-assigned policy number 3 Policy issuer's name",
                  "Part II Covered Individuals")


def _screen(tmp_path, filename, lines, form_type="Exchange notice"):
    from reportlab.pdfgen.canvas import Canvas

    from agents.lib.secure_fs import secure_path

    record = dict(_1095a(None), file=f"documents/{filename}", form_type=form_type, key_boxes={}, skipped="unrelated")
    ledger = T.load_ledger({"records": [record]})
    path = tmp_path / ledger[0].file
    path.parent.mkdir()
    secure_path(path.parent)
    pdf = Canvas(str(path))
    for number, line in enumerate(lines):
        pdf.drawString(36, 720 - 14 * number, line)
    pdf.showPage()
    pdf.save()
    secure_path(path)
    report = T.evaluate(ledger, {}, [ledger[0].file], source_workspace=tmp_path)
    return ([m for m in report.missing_result_targets if "1095-A" in m],
            [a for a in report.advisories if "Not screened" in a])


@pytest.mark.parametrize("filename, lines, refused", [
    ("scan3.pdf", _PRINTED_1095A, True),
    ("1095-A.pdf", ("A letter",), True), ("form_1095a_2025.pdf", ("A letter",), True),
    ("Health Insurance Marketplace Statement.pdf", ("A letter",), True),
    ("Form1095A.pdf", ("A letter",), True), ("Form1095A2025.pdf", ("A letter",), True),
    ("2025Form1095A.pdf", ("A letter",), True),
    # The same characters inside a longer number or word are not the form.
    ("stmt881095A.pdf", ("Interest",), False), ("ref1095A88213.pdf", ("Interest",), False),
    ("ref1095AB.pdf", ("Interest",), False),
    # An account number, the B form, and a letter or an organizer that names the form.
    ("chase-1095.pdf", ("Interest",), False), ("1095-2025-B.pdf", ("Coverage",), False),
    ("letter.pdf", ("Enclosed is your Form 1095-A, Health Insurance Marketplace Statement",), False),
    ("8962.pdf", ("Enter the Marketplace-assigned policy number from Form 1095-A, line 2",), False),
    # A street number is no reason to pass over the form.
    ("scan4.pdf", (*_PRINTED_1095A, "3895 Main Street"), True),
    ("state.pdf", ("TAXABLE YEAR California Health Insurance CALIFORNIA FORM", "2025 Marketplace Statement 3895",
                   "Marketplace identifier Marketplace-assigned policy number Policy issuer's name",
                   "Part I Covered Individuals", "See federal Form 1095-A"), False)])
def test_only_the_form_itself_needs_a_form_1095a_record(tmp_path, filename, lines, refused):
    refusals, unread = _screen(tmp_path, filename, lines)
    assert bool(refusals) is refused and not unread
    assert not refusals or all(T.source_display_name(f"documents/{filename}") in m for m in refusals)


def test_a_pdf_with_no_readable_text_is_named_for_a_person_to_open(tmp_path):
    refusals, unread = _screen(tmp_path, "scan3.pdf", ())
    assert not refusals and len(unread) == 1
    assert T.source_display_name("documents/scan3.pdf") in unread[0]


def test_an_off_lock_parser_fails_the_screen_instead_of_blaming_the_documents(tmp_path, monkeypatch):
    monkeypatch.setattr(parse_utils, "_off_lock_parsers", lambda: "pdfplumber 0.0.1 (lock pins 9.9.9)")
    refusals, unread = _screen(tmp_path, "scan3.pdf", _PRINTED_1095A)
    assert len(refusals) == 1 and not unread
    assert "pdfplumber 0.0.1" in refusals[0] and "requirements.txt" in refusals[0]
    assert not T.evaluate([], {}, [], source_workspace=tmp_path).missing_result_targets


@pytest.mark.parametrize("pair", [_void_pair, _superseded_pair])
def test_a_policy_number_may_end_in_letters(pair):
    records = pair()
    for record in records:
        record["source_form"]["account_last4"] = "12AB"
    assert _skip_refusals(records) == (False, [])
    records[0]["source_form"]["account_last4"] = "12AC"
    assert _skip_refusals(records)[0]
    for form_type, last4 in (("1099-INT", "12AB"), ("1095-A", "12ab"), ("1095-A", "2AB")):
        with pytest.raises(ValueError, match="account_last4"):
            source_reconciliation.validate_form({"account_last4": last4}, False, form_type)
