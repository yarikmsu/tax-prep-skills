"""What a total is made of, and what two boxes of a W-2 must do on the return."""
import copy
import json
from dataclasses import replace

import pytest

from agents.lib import filing_package as FP
from agents.lib import parse_records, return_builder, tie_out
from agents.lib.parse_utils import SourceText
from agents.lib.tax_computations import compute_form_2441
from agents.lib.tax_computations.federal import source_reconciliation
from agents.lib.tax_computations.federal.source_reconciliation import care_stops, deferral_stops
from evals import ca_filing_2025 as filing
from evals.fixture import _document

LAW = {"federal": {"retirement_401k": {"elective_deferral": 23500, "catch_up_50_plus": 7500, "catch_up_60_63": 11250}}}


def _records(*rows):
    """W-2 records: (person, boxes)."""
    return tie_out.load_ledger({"records": [
        {"doc_id": f"w2-{number}", "file": f"documents/w2-{number}.pdf", "form_type": "W-2", "payer": f"Employer {number}", "person": person,
         "key_boxes": boxes, "skipped": None} for number, (person, boxes) in enumerate(rows)]})


# Schedule 3: every dollar of lines 20 and 31 has a line of its own.

@pytest.mark.parametrize("line, part", [("line_20_schedule3_line8", "schedule_3_line_1_foreign_tax_credit"),
                                        ("line_20_schedule3_line8", "schedule_3_line_2_child_care_credit"),
                                        ("line_20_schedule3_line8", "schedule_3_lines_4_to_7_other_credits"),
                                        ("line_31_schedule3_part2", "schedule_3_line_10_extension_payment"),
                                        ("line_31_schedule3_part2", "schedule_3_line_11_excess_ss"),
                                        ("line_31_schedule3_part2", "schedule_3_lines_12_to_14_other_payments")])
def test_a_total_of_schedule_3_is_the_sum_of_its_lines(line, part):
    return_builder._check_the_parts({"form_1040": {line: 600, part: 600}})
    return_builder._check_the_parts({"form_1040": {line: 600, part: 600.49}})  # a whole-dollar total beside cents
    for total, named in ((600, 0), (0, 600), (600, 500), (600, 602), (600, None)):
        with pytest.raises(return_builder.Blocked, match="parts add up to"):
            return_builder._check_the_parts({"form_1040": {line: total, part: named}})
    with pytest.raises(return_builder.Blocked, match="negative"):
        return_builder._check_the_parts({"form_1040": {line: 600, part: -600}})


def test_the_parts_of_other_sections_count():
    return_builder._check_the_parts({"form_1040": {"line_20_schedule3_line8": 100}, "form_8863": {"nonrefundable_credit_schedule3_line3": 100}})
    return_builder._check_the_parts({"form_1040": {"line_31_schedule3_part2": 90}, "form_8962": {"line_26_net_ptc": 90}})
    with pytest.raises(return_builder.Blocked):
        return_builder._check_the_parts({"form_1040": {}, "form_8962": {"line_26_net_ptc": 90}})


def test_the_builder_asks_for_the_parts():
    with pytest.raises(return_builder.Blocked, match=r"line 31\) is 3,400.00"):
        return_builder.check({"form_1040": {**dict.fromkeys(return_builder.SLICE_FIELDS, 0), "line_31_schedule3_part2": 3400}})


# Pay above the one 401(k) limit of a person: Publication 525, "Excess deferrals", and Form 1040 line 1h.

def _deferral(rows, form=None, birth="1985-07-01", law=LAW, year=2025, **codes):
    people = {"primary": {"dob": birth}, "spouse": {"dob": birth}}
    return deferral_stops(_records(*[(who, {"w2_elective_deferrals": amount, **codes}) for who, amount in rows]), {"form_1040": form or {}}, people, law, year)


@pytest.mark.parametrize("rows, birth, year, excess", [
    ([("primary", 12000), ("primary", 11500)], "1985-07-01", 2025, 0), ([("primary", 12000), ("primary", 18000)], "1985-07-01", 2025, 6500),
    ([("primary", 23500), ("spouse", 23500)], "1985-07-01", 2025, 0), ([("primary", 30000)], "1985-07-01", 2025, 6500),
    ([("primary", 12000), ("primary", 18000)], "1975-12-31", 2025, 0), ([("primary", 12000), ("primary", 18000)], "1976-01-01", 2025, 6500),
    ([("primary", 16000), ("primary", 18750)], "1965-12-31", 2025, 0), ([("primary", 16000), ("primary", 18750)], "1961-12-31", 2025, 3750),
    ([("primary", 30000), ("spouse", 24500)], "1985-07-01", 2025, 7500), ([("primary", 32000)], "1963-01-01", 2024, 1000)])
def test_pay_above_the_limit_of_a_person_goes_on_line_1h(rows, birth, year, excess):
    said = _deferral(rows, birth=birth, year=year)
    assert bool(said) == bool(excess)
    if excess:
        assert f"{excess:,.2f} more pay" in said[0]
        assert not _deferral(rows, {"line_1h_other_earned_income": excess, "deferrals_above_limit_on_line_1h": excess}, birth, year=year)
        assert _deferral(rows, {"line_1h_other_earned_income": excess - 5, "deferrals_above_limit_on_line_1h": excess - 5}, birth, year=year)
        assert _deferral(rows, {"line_1h_other_earned_income": 8000}, birth, year=year) == said, "line 1h can hold other pay, such as ESPP income"
        assert "more than the whole line" in _deferral(rows, {"deferrals_above_limit_on_line_1h": excess}, birth, year=year)[0]
        # Roth money is in box 1 already.
        split = {"line_1h_other_earned_income": 500, "deferrals_above_limit_on_line_1h": 500, "deferrals_above_limit_not_on_line_1h": excess - 500}
        assert not _deferral(rows, split, birth, year=year, w2_roth_deferrals=9000)
        assert "the W-2s support 0.00 of that" in _deferral(rows, split, birth, year=year)[0]


@pytest.mark.parametrize("codes, most", [({}, 0), ({"w2_roth_deferrals": 2000}, 4000), ({"w2_403b_deferrals": 1500}, 3000), ({"w2_roth_deferrals": 9000}, 6500),
                                         ({"w2_roth_deferrals": 1000, "w2_403b_deferrals": 1000}, 4000), ({"w2_403b_deferrals": 1000}, 2000),
                                         ({"w2_403b_deferrals": 12000}, 3000), ({"w2_roth_deferrals": 1000, "w2_403b_deferrals": 9000}, 5000)])  # on each of two W-2s
def test_only_roth_money_and_a_403b_plan_stay_off_line_1h(codes, most):
    """The whole 6,500 stood in the exception field for two ordinary 401(k) plans, and nothing asked why."""
    for kept in (most, most + 5):
        form = {"line_1h_other_earned_income": 6500 - kept, "deferrals_above_limit_on_line_1h": 6500 - kept, "deferrals_above_limit_not_on_line_1h": kept,
                "deferrals_403b_catch_up_source": "reviews/pub_571.md"}
        said = _deferral([("primary", 12000), ("primary", 18000)], form, **codes)
        assert bool(said) is (kept > most or kept > 6500), said
    other = [("primary", 12000), ("primary", 18000), ("spouse", 20000)]
    form = {"deferrals_above_limit_not_on_line_1h": 6500}
    rows = _records(*[(who, {"w2_elective_deferrals": amount, "w2_roth_deferrals": amount if who == "spouse" else 0}) for who, amount in other])
    people = {"primary": {"dob": "1985-07-01"}, "spouse": {"dob": "1985-07-01"}}
    assert "the W-2s support 0.00" in deferral_stops(rows, {"form_1040": form}, people, LAW, 2025)[0], "the Roth money of a spouse says nothing about this person"


def test_the_catch_up_of_a_403b_plan_names_its_worksheet():
    """Code E says that the plan is a 403(b), and nothing about 15 years at one school. 402(g)(7): at most 3,000 a year."""
    rows, form = [("primary", 12000), ("primary", 18000)], {"line_1h_other_earned_income": 3500, "deferrals_above_limit_on_line_1h": 3500, "deferrals_above_limit_not_on_line_1h": 3000}
    for source in (None, "", "  "):
        assert "3,000.00 as the catch-up of 15 years" in _deferral(rows, form | {"deferrals_403b_catch_up_source": source}, w2_403b_deferrals=12000)[0]
    assert not _deferral(rows, form | {"deferrals_403b_catch_up_source": "reviews/pub_571.md"}, w2_403b_deferrals=12000)
    assert not _deferral(rows, form, w2_403b_deferrals=9000, w2_roth_deferrals=1500), "Roth money needs no worksheet"


def test_roth_money_is_not_taxed_again():
    """Box 1 has it. All of the pay was Roth money, and 6,500 of it stood on line 1h too."""
    def said(amount, first, second):
        rows = _records(("primary", {"w2_elective_deferrals": 12000, "w2_roth_deferrals": first}), ("primary", {"w2_elective_deferrals": 18000, "w2_roth_deferrals": second}))
        form = {"line_1h_other_earned_income": amount, "deferrals_above_limit_on_line_1h": amount, "deferrals_above_limit_not_on_line_1h": 6500 - amount}
        return deferral_stops(rows, {"form_1040": form}, {"primary": {"dob": "1985-07-01"}}, LAW, 2025)
    assert "only 0.00 of that pay was not taxed yet" in said(6500, 12000, 18000)[0] and not said(0, 12000, 18000)
    assert "only 4,000.00" in said(4500, 12000, 14000)[0] and not said(4000, 12000, 14000)
    assert not said(6500, 0, 18000), "the 12,000 before tax can be the part above the limit"


def test_a_part_without_its_total_is_refused():
    said = _deferral([("primary", 15000), ("primary", 0)], w2_403b_deferrals=15000)
    assert "are parts of w2_elective_deferrals" in said[0]


def test_an_excess_that_is_gone_is_not_taxed():
    """A corrected W-2 brought the pay under the limit, and 6,500 stayed on line 1h."""
    form = {"line_1h_other_earned_income": 6500, "deferrals_above_limit_on_line_1h": 6500}
    for rows in ([("primary", 11000), ("primary", 12000)], [], [("primary", 12000), ("primary", 17000)]):
        assert "taxes 6,500.00" in _deferral(rows, form)[0]
    assert not _deferral([("primary", 12000), ("primary", 18000)], form)


def test_an_age_or_a_limit_that_is_missing_is_asked_for():
    rows = [("primary", 12000), ("primary", 18000)]
    assert "primary.dob" in _deferral(rows, birth=None)[0]
    assert "Fetch federal.retirement_401k" in _deferral(rows, law={})[0]
    small = {"federal": {"retirement_401k": {"elective_deferral": 23500, "catch_up_50_plus": 7500}}}
    assert "catch_up_60_63" in _deferral(rows, birth="1964-01-01", law=small)[0] and not _deferral(rows, birth="1964-01-01", law=small, year=2024)
    assert "catch_up_50_plus" in _deferral(rows, birth="1970-01-01", law={"federal": {"retirement_401k": {"elective_deferral": 23500}}})[0]
    assert not _deferral(rows[:1], birth=None) and not _deferral(rows[:1], law={})
    assert "Say whose W-2" in _deferral([("joint", 12000), ("joint", 18000)])[0]
    assert "must be an amount" in _deferral(rows, {"deferrals_above_limit_not_on_line_1h": -1})[0]


# Form 2441 for 2025: the limit on care money from a job is 5,000 for both spouses together; two or more persons: 6,000 of costs, 20% above $43,000.

def _care(box_10=(3000,), paid=6000, taxable=0, line_2=None, agi=100000, year=2025, tax=7746, changes=None, pay=(), **more):
    """A couple with pay of 70,000 and 30,000 and two children in care. `pay` is what the W-2s show, where the form has something else."""
    facts = {"qualifying_persons": 2, "qualified_expenses": paid, "taxpayer_earned_income": 70000, "agi": agi, "filing_status": "MFJ",
             "spouse_earned_income": 30000, "dependent_care_benefits": sum(box_10) - taxable, "tax_liability": tax, "tax_year": year, **more}
    section = compute_form_2441(**facts)
    result = {"meta": {"filing_status": facts["filing_status"]}, "form_2441": section, "form_1040": {
        "line_11_agi": agi, "line_18_tax_plus_schedule2": tax, "line_1e_taxable_dependent_care_benefits": taxable,
        "schedule_3_line_2_child_care_credit": section["credit"] if line_2 is None else line_2}}
    profile = {"flags": {"has_dependent_care": True}, "dependent_care_detail": {
        "qualifying_persons": 2, "qualified_expenses": paid, "work_related_confirmed": True} | {name: count for name, count in facts.items() if "_months" in name}}
    for change in changes or ():
        change(result, profile)
    wages = pay or (facts["taxpayer_earned_income"], facts["spouse_earned_income"] or 0)
    ledger = _records(*[(who, {"wages": earned} | ({"dependent_care_benefits": amount} if amount is not None else {}))
                        for who, earned, amount in zip(("primary", "spouse"), wages, (*box_10, None, None), strict=False)])
    return care_stops(ledger, result, profile, year)


@pytest.mark.parametrize("paid, credit", [(3000, 0), (6000, 600)])
def test_the_care_credit_is_the_one_of_the_form(paid, credit):
    assert not _care(paid=paid) and not _care(paid=paid, line_2=credit)
    said = _care(paid=paid, line_2=600 - credit)
    assert f"gives a credit of {credit:,.2f}" in said[0] and f"has {600 - credit:,.2f}" in said[0]


@pytest.mark.parametrize("box_10, taxable, right", [
    ((5000,), 0, True), ((5000, 5000), 5000, True), ((5000, 5000), 0, False), ((5000, 5000), 4000, False), ((2500, 2500), 0, True)])
def test_care_money_above_the_limit_is_taxable(box_10, taxable, right):
    said = _care(box_10, paid=10000, taxable=taxable, agi=100000 + taxable)
    assert (said == []) is right
    assert right or "at most 5,000.00 is tax-free" in said[0]


def test_the_limit_is_the_one_of_the_year_and_of_the_status():
    assert not _care((7500,), paid=10000, year=2026) and _care((3750, 3750), paid=10000)
    apart = {"filing_status": "MFS"}
    assert "at most 2,500.00" in _care((5000,), paid=10000, **apart)[0]
    assert not _care((5000,), paid=10000, lived_apart_exception=True, spouse_earned_income=None, **apart)
    assert not _care((2500,), paid=10000, **apart)
    assert "at most 0.00" in _care((2500,), paid=10000, spouse_earned_income=0, **apart)[0]
    assert "spouse_earned_income is needed" in _care((2500,), paid=10000, spouse_earned_income=None, **apart)[0]


def test_care_money_is_no_more_tax_free_than_the_care_or_the_pay():
    assert "at most 4,000.00" in _care((5000,), paid=4000)[0]
    assert "at most 1,000.00" in _care((5000,), spouse_earned_income=1000)[0]
    assert "at most 900.00" in _care((5000,), taxpayer_earned_income=900)[0]
    assert not _care((5000,), spouse_earned_income=0, spouse_student_disabled_months=12)
    assert "at most 1,000.00" in _care((5000,), paid=10000, spouse_earned_income=0, spouse_student_disabled_months=2)[0]
    assert "at most 500.00" in _care((5000,), paid=10000, spouse_earned_income=0, spouse_student_disabled_months=2, qualifying_persons=1,
                                     changes=[lambda _, profile: profile["dependent_care_detail"].update(qualifying_persons=1)])[0]


def test_care_money_above_the_limit_of_one_job_is_wages_already():
    """The W-2 says it on its back: "Any amount over your employer's plan limit is also included in box 1"."""
    def two_plans(result, _):
        result["form_2441"] |= {"box_10_already_in_box_1": 2000, "box_10_already_in_box_1_source": "The plan of this employer stops at 3,000"}

    def without_a_source(result, _):
        result["form_2441"]["box_10_already_in_box_1"] = 3000

    def a_wrong_w2(result, _):
        result["form_2441"] |= {"box_10_already_in_box_1": 0, "box_10_already_in_box_1_source": "The payroll office wrote that box 1 leaves it out"}
    assert not _care((8000,), paid=10000, dependent_care_benefits=5000)
    twice = _care((8000,), paid=10000, taxable=3000, agi=103000)
    assert "leaves 5,000.00 of care money" in twice[0] and "3,000.00 of box 10 is in box 1 already" in twice[0]
    # Two jobs with 5,000 each: nobody has taxed the second 5,000.
    assert "leaves 10,000.00" in _care((5000, 5000), paid=10000, dependent_care_benefits=5000)[0]
    assert not _care((8000, 5000), paid=10000, taxable=5000, agi=105000, dependent_care_benefits=5000)
    assert not _care((5000,), paid=10000, dependent_care_benefits=3000, changes=[two_plans])
    assert not _care((8000,), paid=10000, dependent_care_benefits=5000, changes=[without_a_source]), "the W-2 itself says so"
    assert "box_10_already_in_box_1_source" in _care((5000,), paid=10000, dependent_care_benefits=2000, changes=[without_a_source])[0]
    assert not _care((8000,), paid=10000, taxable=3000, agi=103000, changes=[a_wrong_w2])
    assert "box_10_already_in_box_1" in _care((1000,), paid=10000, dependent_care_benefits=0, changes=[two_plans])[0], "more than the whole box"


@pytest.mark.parametrize("change, says", [
    (lambda _, profile: profile["dependent_care_detail"].update(qualified_expenses=0), "worked with another qualified_expenses"),
    (lambda _, profile: profile["dependent_care_detail"].update(qualifying_persons=0), "worked with another qualifying_persons"),
    (lambda _, profile: profile["dependent_care_detail"].update(work_related_confirmed=False), "work_related_confirmed"),
    (lambda _, profile: profile["dependent_care_detail"].pop("work_related_confirmed"), "work_related_confirmed")])
def test_care_that_was_not_for_work_gives_no_credit(change, says):
    for facts in ({"box_10": ()}, {}):
        assert says in _care(changes=[change], **facts)[0]


def _business(*rows, se=None):
    return {"schedule_c": {"line_31_net": sum(net for _, net in rows), "activities": [{"person": person, "line_31_net": net} for person, net in rows]},
            "schedule_se": {"by_owner": se or {}}}


_LETTER = {"pay_adjustment_source": "A letter of the employer"}


@pytest.mark.parametrize("formed, pay, section, form, right", [
    ((70000, 30000), (99000, 1000), {}, {}, False),  # the credit is at most 20% of the pay of the second spouse
    ((99000, 1000), (99000, 1000), {}, {}, True), ((99000, 1000), (70000, 30000), {}, {}, False),
    ((70000, 30000), (60000, 40000), {}, {}, True),  # another amount with the same credit
    # A business belongs to one spouse, and it is less half of its tax.
    ((70000, 30000), (70000, 1000), _business(("spouse", 29000)), {}, True), ((70000, 30000), (70000, 1000), _business(("primary", 29000)), {}, False),
    ((70000, 30000), (70000, 1000), _business(("spouse", 2000)), {}, False), ((70000, 1000), (70000, 30000), _business(("spouse", -29000)), {}, True),
    ((70000, 1000), (70000, 30000), _business(("primary", -29000)), {}, False),
    ((70000, 4000), (70000, 0), _business(("spouse", 4000), se={"spouse": {"line_13_deductible_half": 283}}), {}, False),
    ((70000, 3717), (70000, 0), _business(("spouse", 4000), se={"spouse": {"line_13_deductible_half": 283}}), {}, True),
    # Profit of a partnership counts where Schedule SE has it. Profit of an S corporation is no pay.
    ((70000, 30000), (70000, 1000), _business(se={"spouse": {"other_net_profit": 29000}}), {}, True),
    ((70000, 30000), (70000, 0), {}, {"schedule_e_k1_income": 40000}, False),
    # A minister has the same pay in box 1 and in other_net_profit.
    ((70000, 3000), (70000, 3000), _business(se={"spouse": {"other_net_profit": 3000}}), {}, True),
    ((70000, 1000), (70000, 3000), _business(se={"spouse": {"other_net_profit": -2000}}), {}, True),
    ((70000, 3000), (70000, 3000), _business(se={"spouse": {"other_net_profit": -2000}}), {}, False),
    # Amounts with no owner count once.
    ((70000, 30000), (70000, 1000), {"schedule_c": {"line_31_net": 29000}}, {}, True), ((70000, 1000), (70000, 30000), {"schedule_c": {"line_31_net": -29000}}, {}, True),
    ((70000, 30000), (70000, 1000), {}, {"line_1h_other_earned_income": 29000}, True),
    ((30000, 30000), (1000, 1000), {}, {"line_1h_other_earned_income": 29000}, False),
    ((70000, 30000), (70000, 1000), {"form_2441": {"spouse_pay_adjustment": 29000, **_LETTER}}, {}, True),
    ((70000, 30000), (70000, 1000), {"form_2441": {"spouse_pay_adjustment": 29000}}, {}, False),
    ((70000, 2000), (70000, 30000), {"form_2441": {"spouse_pay_adjustment": -28000, **_LETTER}}, {}, True),  # box 11
    ((70000, 30000), (70000, 30000), {"form_2441": {"spouse_pay_adjustment": -28000, **_LETTER}}, {}, False)])
def test_the_pay_of_each_spouse_is_the_one_of_the_papers(formed, pay, section, form, right):
    def more(result, _):
        for name, fields in section.items():
            result.setdefault(name, {}).update(fields)
        result["form_1040"].update(form)
    said = _care((), pay=pay, taxpayer_earned_income=formed[0], spouse_earned_income=formed[1], changes=[more])
    assert (said == []) is right, said
    assert right or "pay_adjustment_source" in said[0]


def test_months_as_a_student_beside_pay_count_as_one_sum():
    """Nine months of 500 and pay of 3,000 in the other three: the function takes 7,500 and no months."""
    def student(months):
        return [lambda _, profile: profile["dependent_care_detail"].update(spouse_student_disabled_months=months)]
    assert not _care((), pay=(70000, 3000), spouse_earned_income=7500, changes=student(9))
    assert "spouse_earned_income" in _care((), pay=(70000, 1000), spouse_earned_income=7500, changes=student(2))[0]
    # One month counts for one spouse, and only on a joint return.
    both = [lambda _, profile: profile["dependent_care_detail"].update(taxpayer_student_disabled_months=12, spouse_student_disabled_months=12)]
    assert "spouse_earned_income" in _care((), pay=(0, 0), taxpayer_earned_income=6000, spouse_earned_income=6000, changes=both)[0]
    assert not _care((), pay=(0, 0), taxpayer_earned_income=3000, spouse_earned_income=3000, changes=both)
    assert "taxpayer_earned_income" in _care((), pay=(0, 0), filing_status="HOH", taxpayer_earned_income=6000, spouse_earned_income=None, changes=both)[0]
    for months in (90, -1, 2.5, True):
        assert "whole numbers from 0 to 12" in _care((), pay=(70000, 0), changes=student(months))[0]
    # With months in the form too, they would count twice.
    twice = {"filing_status": "MFJ", "taxpayer_earned_income": 0, "spouse_earned_income": 4500, "spouse_student_disabled_months": 9, "qualifying_persons": 2}
    profile = {"dependent_care_detail": {"spouse_student_disabled_months": 9}}
    assert source_reconciliation._with_pay_of_the_papers([], {}, profile, twice)["spouse_earned_income"] == 0


def _months(**months):
    return [lambda _, profile: profile["dependent_care_detail"].update({f"{who}_student_disabled_months": count for who, count in months.items()})]


@pytest.mark.parametrize("in_the_form, in_the_profile, right", [(12, 12, True), (12, 0, False), (12, None, False), (12, 9, False), (9, 12, False), (0, 12, False), (0, 0, True)])
def test_the_months_of_the_form_are_those_of_the_profile(in_the_form, in_the_profile, right):
    """The last answer was no student at all, and the credit of 1,200 stayed. The other way round the household lost it."""
    said = _care((), pay=(70000, 0), spouse_earned_income=0, spouse_student_disabled_months=in_the_form, changes=_months(spouse=in_the_profile))
    assert (said == []) is right, said
    assert right or "dependent_care_detail.spouse_student_disabled_months" in said[0]


def test_months_that_cannot_change_the_credit_are_not_asked_for():
    assert not _care((), changes=_months(spouse=9)), "30,000 of pay is more than the care"
    assert not _care((), paid=10000, filing_status="HOH", spouse_earned_income=None, changes=_months(taxpayer=9)), "only a joint return counts them"
    # Pay of 3,000 in nine months of study: the function asks for a sum by month. When each month had more than 500, that sum is the pay, and the person says so.
    few = {"pay": (70000, 3000), "spouse_earned_income": 3000}
    assert "sum by month" in _care((), changes=_months(spouse=9), **few)[0]
    told = [*_months(spouse=9), lambda result, _: result["form_2441"].update(student_months_pay_source="answers.md: 600 in each of five months")]
    assert not _care((), changes=told, **few)
    # The K-1 of one spouse explains nothing about the months of the other.
    partner = [*_months(spouse=12), lambda result, _: result["form_2441"].update(taxpayer_pay_adjustment=70000, pay_adjustment_source="K-1 box 14")]
    assert "worked without them" in _care((), pay=(0, 0), spouse_earned_income=0, changes=partner)[0]


def test_a_sum_by_month_has_its_months_in_it():
    assert not _care((), pay=(70000, 0), spouse_earned_income=4500, changes=_months(spouse=9))
    assert "worked without them" in _care((), pay=(70000, 0), spouse_earned_income=0, changes=_months(spouse=9))[0]


def test_months_of_both_spouses_count_for_one():
    form = {"pay": (0, 0), "taxpayer_earned_income": 3000, "spouse_earned_income": 0}
    assert not _care((), changes=_months(taxpayer=12, spouse=12), spouse_student_disabled_months=6, **form)
    assert "for the taxpayer" in _care((), changes=_months(taxpayer=0, spouse=12), taxpayer_student_disabled_months=1, spouse_student_disabled_months=11, **form)[0]


def test_months_that_make_care_money_tax_free_are_asked_for():
    """No credit is left, and 5,000 of care money was taxed for a spouse who studied all year."""
    form = {"pay": (70000, 0), "spouse_earned_income": 0, "taxable": 5000, "agi": 105000}
    assert "worked without them" in _care((5000,), paid=5000, changes=_months(spouse=12), **form)[0]
    assert "worked without them" in _care((5000,), paid=5000, tax=0, changes=_months(spouse=12), **form)[0], "no credit in either case"
    assert not _care((5000,), paid=5000, changes=_months(spouse=0), **form)
    alone = {"filing_status": "HOH", "pay": (3000, 0), "taxpayer_earned_income": 3000, "spouse_earned_income": None, "taxable": 2000, "agi": 105000}
    assert not _care((5000,), paid=5000, changes=_months(taxpayer=9), **alone), "a month counts only on a joint return"


def test_the_pay_limits_the_care_money_too_and_a_separate_return_has_one_w2():
    assert "spouse_earned_income" in _care((5000,), paid=10000, pay=(70000, 1000))[0]
    assert not _care((2500,), paid=10000, filing_status="MFS", pay=(70000, 0)), "the W-2 of the spouse stands on the other return"


@pytest.mark.parametrize("amount", [float("nan"), float("inf"), "29000", True])
def test_a_change_of_the_pay_is_an_amount(amount):
    for name in ("form_2441", "schedule_se"):
        fields = {"spouse_pay_adjustment": amount, **_LETTER} if name == "form_2441" else {"by_owner": {"spouse": {"other_net_profit": amount}}}
        said = _care((), pay=(70000, 1000), changes=[lambda result, _, name=name, fields=fields: result.setdefault(name, {}).update(fields)])
        assert "must be an amount in dollars" in said[0]


def test_pay_needs_its_person_only_where_there_are_two():
    whose = [replace(_records(("primary", {"wages": 1000}))[0], person="joint")]
    inputs = {"filing_status": "HOH", "taxpayer_earned_income": 70000, "qualifying_persons": 2}
    assert source_reconciliation._with_pay_of_the_papers(whose, {}, {}, inputs)["taxpayer_earned_income"] == 1000
    with pytest.raises(ValueError, match="say whose W-2"):
        source_reconciliation._with_pay_of_the_papers(whose, {}, {}, {**inputs, "filing_status": "MFJ", "spouse_earned_income": 30000})


def test_a_loss_and_another_spelling_of_the_status_are_no_change():
    assert not _care(agi=0, changes=[lambda result, _: result["form_1040"].update(line_11_agi=-20000)])
    for form, meta in (("mfj", "MFJ"), ("MFJ", "mfj")):
        assert not _care(filing_status=form, changes=[lambda result, _, meta=meta: result["meta"].update(filing_status=meta)])


def test_care_money_of_the_profile_needs_its_box():
    def told(_, profile):
        profile["dependent_care_detail"]["employer_dcb"] = 5000
    assert "no W-2 record has box 10" in _care((), changes=[told])[0]
    assert not _care((5000,), changes=[told])


def test_forfeited_and_carried_money_changes_what_was_received():
    def forfeited(result, _):
        result["form_2441"]["line_14_benefits_forfeited_or_carried_on"] = 1000
        result["form_2441"]["inputs"]["dependent_care_benefits"] = 4000

    def carried_in(result, _):
        result["form_2441"]["line_13_benefits_carried_in"] = 1000
    assert not _care((5000,), paid=4000, line_2=0, changes=[forfeited])
    assert not _care((3000,), dependent_care_benefits=4000, changes=[carried_in])
    assert "must add up" in _care((3000,), dependent_care_benefits=4000)[0]
    assert "No W-2 record has box 10" in _care((), dependent_care_benefits=4000)[0]


def test_box_10_without_the_form_is_taxed_as_wages():
    def no_form(result, profile):
        result["form_2441"], result["form_1040"]["schedule_3_line_2_child_care_credit"], profile["flags"] = {}, 0, {}
    assert "box 10 of the W-2s shows 3,000.00" in _care(changes=[no_form])[0]
    assert not _care(box_10=(), changes=[no_form])

    def only_the_answer(result, profile):
        no_form(result, profile)
        profile["flags"] = {"has_dependent_care": True}
    assert "Form 2441 is missing" in _care(box_10=(), changes=[only_the_answer])[0]

    def not_for_work(result, profile):
        only_the_answer(result, profile)
        profile["dependent_care_detail"]["work_related_confirmed"] = False
    assert not _care(box_10=(), changes=[not_for_work])


@pytest.mark.parametrize("name, change", [
    ("agi", lambda result, profile: result["form_1040"].update(line_11_agi=90000)),
    ("filing_status", lambda result, profile: result["meta"].update(filing_status="HoH")),
    ("qualified_expenses", lambda result, profile: profile["dependent_care_detail"].update(qualified_expenses=3000)),
    ("qualifying_persons", lambda result, profile: profile["dependent_care_detail"].update(qualifying_persons=1))])
def test_a_form_worked_before_a_change_is_worked_again(name, change):
    assert f"worked with another {name} " in _care(changes=[change])[0]


def test_the_care_credit_is_no_more_than_the_tax():
    assert not _care(tax=400) and "at most the tax that is left, 400.00" in _care(tax=400, tax_liability=None)[0]
    assert "at most the tax that is left, 7,746.00" in _care(tax_liability=100)[0]

    def foreign(result, _):
        result["form_1040"]["schedule_3_line_1_foreign_tax_credit"] = 7600
    assert "at most the tax that is left, 146.00" in _care(changes=[foreign])[0]


def test_the_tie_out_asks_for_both():
    ledger = _records(("primary", {"w2_elective_deferrals": 12000}), ("primary", {"w2_elective_deferrals": 18000, "dependent_care_benefits": 3000}))
    report = tie_out.evaluate(ledger, {"meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": {}}, [record.file for record in ledger],
                              profile={"primary": {"dob": "1985-07-01"}}, tax_law=LAW)
    said = " ".join(report.missing_result_targets)
    assert "6,500.00 more pay" in said and "Form 2441 is missing" in said


# Box 2 of a W-2: money that nobody withheld would come back as a refund.

def _w2(folder, printed, boxes=None, **more):
    (folder / "documents").mkdir(exist_ok=True)
    _document(folder / "documents/w2.pdf", "Synthetic 2025 W-2", [("Box 1 Wages", "120000"), ("Box 2 Federal income tax withheld", "17000"),
                                                                 ("Box 12 D", "22500"), *printed])
    record = {"doc_id": "w2", "file": "documents/w2.pdf", "form_type": "W-2", "payer": "Employer", "person": "primary", "skipped": None,
              "key_boxes": {"wages": 120000, "federal_withholding_w2": 17000}, **more}
    record["boxes"] = {"1": "120,000.00", **(boxes or {"2": "17,000.00"})}
    parse_records.write_record(folder, record)
    return record


def _said(folder, capsys):
    code = parse_records._main(["--workspace", str(folder), "--check"])
    return code, capsys.readouterr().err


@pytest.mark.parametrize("boxes", [None, {"Box 2 Federal income tax withheld": "17,000.00"}, {"2": 17000}, {"box 2": "$17,000"}, {"2. Federal income tax withheld": 17000}])
def test_the_right_box_2_passes(tmp_path, capsys, boxes):
    _w2(tmp_path, [], boxes)
    assert _said(tmp_path, capsys)[0] == 0


@pytest.mark.parametrize("form, boxes, wrong", [
    ("Form W-2", {"Box 2": "17,000"}, ["federal_withholding_w2"]), ("W-2 2025 (Copy B)", {"Box 2": "17,000"}, ["federal_withholding_w2"]),
    ("W-2", {"Box 10": "7,500"}, ["dependent_care_benefits"]), ("W-2", {"2. Federal income tax withheld": "17,000"}, ["federal_withholding_w2"]), ("W-2", {"Box 10": "0.00", "Box 2": 22500}, []), ("W-2c", {"Box 2": "17,000"}, []),
    ("1099-INT", {"Box 2": "17,000"}, []), ("W-2G", {"Box 2": "17,000"}, []), ("W-2", {"Box 3": "90,000", "Box 5": "90,000"}, [])])
def test_the_boxes_of_every_w2_are_compared(form, boxes, wrong):
    record = {"form_type": form, "boxes": boxes, "key_boxes": {"wages": 85000, "federal_withholding_w2": 22500}, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == wrong


@pytest.mark.parametrize("key_boxes", [{"wages": 85000}, {"wages": 85000, "federal_withholding_w2": 0}])
def test_withholding_that_the_record_lost_is_asked_for(key_boxes):
    """Box 2 stood in the record, and its category did not: 9,400 of tax paid was missing, and the return was ready."""
    record = {"form_type": "W-2", "boxes": {"Box 2": "9,400.00"}, "key_boxes": key_boxes, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == ["federal_withholding_w2"]
    assert not parse_records._boxes_that_disagree({**record, "boxes": {"Box 2": "0.00"}})
    assert not parse_records._boxes_that_disagree({**record, "boxes": {"Box 2": ""}})
    assert not parse_records._boxes_that_disagree({**record, "skipped": "duplicate"})
    assert not parse_records._boxes_that_disagree({**record, "read_by_person": ["federal_withholding_w2"]})


@pytest.mark.parametrize("boxes, amount, wrong", [
    ({"12a": "D 23,500.00"}, None, True), ({"12a": "D 23,500.00"}, 23500, False), ({"Box 12 D": "23,500.00"}, None, True), ({"box 12a D": 23500}, 23500, False),
    ({"12a": "D 12,000.00", "12b": "AA 5,000.00", "12c": "DD 9,000.00"}, 17000, False), ({"12a": "D 12,000.00", "12b": "AA 5,000.00"}, 12000, True),
    ({"Box 12": "D 12,000.00, E 1,000.00, BB 500.00, W 3,000.00"}, 13500, False), ({"12a": "DD 9,000.00", "12b": "W 3,000.00", "12c": "C 85.00"}, None, False),
    ({"12a": "Code D: $23,500.00"}, None, True),
    # The code and the amount as two entries, and an amount whose code nobody wrote down: only the person can say what that one is.
    ({"12a code": "D", "12a amount": 23500}, None, True), ({"12a code": "D", "12a amount": 23500}, 23500, False), ({"12a code": "DD", "12a amount": 9000}, None, False),
    ({"12d": 23500}, None, True), ({"12d": 23500}, 23500, False), ({"12d": 23500}, 0, False), ({"12d": 23500}, 5000, True), ({"12d": "0.00"}, None, False),
    ({"Box 12D": 23500}, None, True), ({"Box 12AA": 5000}, None, True), ({"12a": "D 12,000", "12AA": 5000}, 17000, False),
    # The name of a plan is no amount, and SIMPLE and SEP plans share the limit.
    ({"12a": "D 401(k) 23,500.00"}, 23500, False), ({"12a": "E 403(b) 5,000"}, None, True), ({"12a": "D 401k 23,500"}, 23500, False),
    ({"12a": "D 12,000.00", "12b": "S 10,000.00"}, 22000, False), ({"12a": "G 9,000.00"}, None, False), ({"12DD": 9000}, None, False),
    ({"12a": "D 401(k) deferrals 23,500.00"}, None, True), ({"Box 12V": 30000, "Box 12G": 9000, "12P": 300}, None, False),
    ({"Box 12 code 1": "D", "Box 12 amount 1": 12000, "Box 12 code 2": "AA", "Box 12 amount 2": 5000}, 17000, False),
    ({"Box 12 code 1": "D", "Box 12 amount 1": 12000, "Box 12 code 2": "AA", "Box 12 amount 2": 5000}, 5000, True)])
def test_the_codes_of_box_12_are_added_up(boxes, amount, wrong):
    record = {"form_type": "W-2", "boxes": boxes, "key_boxes": {"wages": 85000} | ({} if amount is None else {"w2_elective_deferrals": amount}), "skipped": None}
    assert parse_records._boxes_that_disagree(record) == (["w2_elective_deferrals"] if wrong else [])


@pytest.mark.parametrize("roth, wrong", [(5000, []), (17000, ["w2_roth_deferrals"]), (0, ["w2_roth_deferrals"])])
def test_the_roth_part_is_the_one_of_box_12(roth, wrong):
    """An amount that keeps pay off line 1h must stand on the W-2."""
    record = {"form_type": "W-2", "boxes": {"12a": "D 12,000.00", "12b": "AA 5,000.00"}, "skipped": None,
              "key_boxes": {"wages": 85000, "w2_elective_deferrals": 17000, "w2_roth_deferrals": roth}}
    assert parse_records._boxes_that_disagree(record) == wrong
    record["boxes"]["12d"] = 300  # an amount without its code can be Roth money, and no more than itself
    assert parse_records._boxes_that_disagree(record) == wrong


@pytest.mark.parametrize("form, boxes, recorded, wrong", [
    ("1099-INT", {"Box 4": "1,200.00"}, None, True), ("1099-INT", {"Box 4": "1,200.00"}, 1200, False), ("1099-INT", {"4": 1200}, 5000, True),
    ("1099-DIV", {"Box 4 Federal income tax withheld": "85.00"}, 0, True), ("SSA-1099", {"Box 6 Voluntary federal income tax withheld": "960.00"}, None, True),
    ("1099-R", {"Federal tax withheld": "85.00"}, 85, False), ("SSA-1099", {"Box 4": "300.00"}, None, False), ("SSA-1099", {"6": "960.00"}, None, True),
    ("1099-INT 2025", {"Box 4": "85.00"}, None, True), ("Form 1099-R (Copy B)", {"Box 4": "85.00"}, None, True), ("Consolidated 1099", {"1099-INT box 4": 85}, None, True),
    ("1099-SA", {"Box 4": "300.00"}, None, False),
    ("1099-Q", {"Box 4": "300.00"}, None, False), ("1099-INT", {"Box 14": "300.00", "Box 17 State tax withheld": "85.00"}, None, False),
    ("Consolidated 1099", {"1099-DIV federal tax withheld": 85, "1099-INT federal tax withheld": 15}, 100, False),
    ("Consolidated 1099", {"1099-DIV federal tax withheld": 85, "1099-INT federal tax withheld": 15}, 40, True),
    ("Consolidated 1099", {"1099-DIV federal tax withheld": 85, "1099-INT federal tax withheld": 15}, 85, True),
    ("Consolidated 1099", {"1099-DIV box 4": 85, "1099-INT box 4": 85, "1099-B box 4": 15}, 100, True),
    ("Consolidated 1099", {"1099-DIV federal tax withheld": 0, "1099-INT federal tax withheld": 85}, None, True),
    ("Consolidated 1099", {"1099-DIV box 4": 85, "1099-INT box 4": 15, "Total federal tax withheld": 100}, 100, False),
    ("Consolidated 1099", {"1099-INT box 4": 85, "Total federal tax withheld": 85}, 85, False),
    ("Consolidated 1099", {"1099-INT box 4": 85, "1099-DIV box 4": 85}, 85, True), ("RRB-1099-R", {"Box 4": 18000, "Box 9 Federal income tax withheld": 1200}, 1200, False),
    ("RRB-1099-R", {"Box 4": 18000}, None, False), ("1098", {"Box 4": "300.00"}, None, False)])
def test_the_withholding_of_every_1099_is_compared(form, boxes, recorded, wrong):
    record = {"form_type": form, "boxes": boxes, "key_boxes": {} if recorded is None else {"federal_withholding_1099": recorded}, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == (["federal_withholding_1099"] if wrong else [])
    assert not parse_records._boxes_that_disagree({**record, "read_by_person": ["federal_withholding_1099"]})


INTEREST, ORDINARY, QUALIFIED = "taxable_interest", "ordinary_dividends", "qualified_dividends"


@pytest.mark.parametrize("form, boxes, key_boxes, wrong", [
    ("1099-INT", {"Box 1 Interest income": "2,000.00", "Box 4": "480.00"}, {INTEREST: 2000}, []), ("1099-INT", {"1": 2000}, {INTEREST: 480}, [INTEREST]),
    ("1099-INT", {"1": 2000}, {INTEREST: 0}, [INTEREST]), ("1099-INT", {"Box 1": 2000}, {}, [INTEREST]), ("1099-INT", {"Box 1": "0.00"}, {}, []),
    ("1099-INT", {"Box 1": 2000, "Box 3 Interest on U.S. Savings Bonds": 300}, {INTEREST: 2300}, []), ("1099-INT", {"Box 1": 2000, "Box 3": 300}, {INTEREST: 2000}, [INTEREST]),
    ("1099-INT", {"Box 1": 2000, "Box 2 Early withdrawal penalty": 85, "Box 8 Tax-exempt interest": 700}, {INTEREST: 2000}, []),
    ("1099-INT", {"Box 1": 2000, "Box 10 Market discount": 40}, {INTEREST: 2040}, []), ("1099-INT", {"Box 1": 2000, "Box 10 Market discount": 40}, {INTEREST: 2000}, []),
    ("1099-OID", {"Box 1": 500}, {INTEREST: 0}, [INTEREST]), ("1099-OID", {"Box 1": 500, "Box 5 Market discount": 40, "Box 8": 60}, {INTEREST: 560}, []),
    ("Consolidated 1099", {"1099-INT box 1": 50, "1099-OID box 1": 3000}, {INTEREST: 50}, [INTEREST]),
    ("1099-DIV", {"1a. Total ordinary dividends": 900}, {}, [ORDINARY]), ("1099-INT", {"1,5": 900, "1.5": 900}, {}, []),
    ("1099-DIV", {"1a": 900, "1b": 700}, {ORDINARY: 900, QUALIFIED: 700}, []), ("1099-DIV", {"1a": 900, "1b": 700}, {ORDINARY: 900}, [QUALIFIED]),
    ("1099-DIV", {"Box 1a Total ordinary dividends": 900, "Box 1b Qualified dividends": 0}, {ORDINARY: 900, QUALIFIED: 900}, [QUALIFIED]),
    ("1099-DIV", {"Box 1a": 900, "Box 1b": 700}, {ORDINARY: 700, QUALIFIED: 700}, [ORDINARY]),
    ("1099-DIV", {"1a Total ordinary dividends (fund A)": 900, "1a Total ordinary dividends (fund B)": 100}, {ORDINARY: 1000}, []),
    ("1099-DIV", {"Box 3 Nondividend distributions": 60, "Box 5 Section 199A dividends": 20}, {}, []),
    ("Consolidated 1099", {"1099-INT box 1": 50, "1099-DIV box 1a": 900, "1099-DIV box 1b": 700}, {INTEREST: 50, ORDINARY: 900, QUALIFIED: 700}, []),
    ("Consolidated 1099", {"1099-INT box 1": 50, "1099-OID box 1": 30, "1099-OID box 2": 5}, {INTEREST: 85}, []),
    ("Consolidated 1099", {"1099-INT box 1": 50, "1099-DIV box 1a": 900}, {INTEREST: 900, ORDINARY: 900}, [INTEREST]),
    # A label without its form can be the box of either one.
    ("1099-DIV/INT", {"Box 1": 50, "Box 3": 60}, {INTEREST: 50}, []), ("1099-DIV/INT", {"1a": 900}, {}, []), ("1099-DIV/INT", {"1099-INT box 1": 50, "Box 3": 60}, {INTEREST: 900}, [INTEREST])])
def test_interest_and_dividends_are_those_of_their_own_box(form, boxes, key_boxes, wrong):
    """The tax withheld stood there as interest, and 20,000 of interest was 0: the refund was 4,800 too high."""
    record = {"form_type": form, "boxes": boxes, "key_boxes": key_boxes | ({"federal_withholding_1099": 480} if "Box 4" in boxes else {}), "skipped": None}
    assert parse_records._boxes_that_disagree(record) == wrong
    assert not parse_records._boxes_that_disagree({**record, "read_by_person": [INTEREST, ORDINARY, QUALIFIED]})
    assert not parse_records._boxes_that_disagree({**record, "skipped": "duplicate"})


def test_interest_beside_a_1099_misc_is_compared_too():
    record = {"form_type": "Consolidated 1099 (DIV, INT, MISC, B)", "boxes": {"1099-INT box 1": 20000, "1099-INT box 4": 480}, "key_boxes": {INTEREST: 0},
              "misc_income": {"box_1": 0}, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == [INTEREST]


@pytest.mark.parametrize("form, box, off", [("1099-INT", "Box 4", True), ("1099-INT", "Box 2 Early withdrawal penalty", True), ("1099-INT", "Box 11 Bond premium", False),
                                            ("1099-DIV", "Box 7 Foreign tax paid", True), ("1099-DIV", "Box 5", False), ("1099-OID", "Box 6 Acquisition premium", False)])
def test_tax_or_a_penalty_does_not_make_the_income_less(form, box, off):
    """It is printed on the paper too, so the check of printed amounts accepts it."""
    category, first = (ORDINARY, "1a") if form == "1099-DIV" else (INTEREST, "1")
    record = {"form_type": form, "boxes": {first: 2000, box: 85}, "key_boxes": {category: 1915, "federal_withholding_1099": 85}, "skipped": None,
              "amount_parts": {category: [2000, -85]}}
    assert (category in parse_records._boxes_that_disagree(record)) is off


@pytest.mark.parametrize("recorded, parts, wrong", [(1500, [2000, -500], False), (0, [2000, -2000], False), (1500, None, True), (1500, [1000, 500], True), (1500, [1800, -300], True)])
def test_interest_below_its_box_says_what_comes_off(recorded, parts, wrong):
    """The half of a nominee, or a bond premium."""
    record = {"form_type": "1099-INT", "boxes": {"Box 1": 2000}, "key_boxes": {INTEREST: recorded}, "skipped": None, "amount_parts": {INTEREST: parts} if parts else {}}
    assert parse_records._boxes_that_disagree(record) == [INTEREST] * wrong


def test_tax_withheld_does_not_become_less_with_a_part():
    record = {"form_type": "1099-INT", "boxes": {"Box 4": 480}, "key_boxes": {"federal_withholding_1099": 400}, "skipped": None, "amount_parts": {"federal_withholding_1099": [480, -80]}}
    assert parse_records._boxes_that_disagree(record) == ["federal_withholding_1099"]


def test_two_w2s_in_one_file_are_one_sum():
    record = {"form_type": "W-2", "boxes": {"Box 1 (first)": 50000, "Box 1 (second)": 35000, "2 (first)": 9400, "2 (copy C)": 9400}, "skipped": None,
              "key_boxes": {"wages": 85000, "federal_withholding_w2": 9400}, "amount_parts": {"wages": [50000, 35000]}}
    assert parse_records._boxes_that_disagree(record) == []
    assert parse_records._boxes_that_disagree({**record, "key_boxes": {"wages": 50000, "federal_withholding_w2": 9400}}) == ["wages"]


def test_a_1099_misc_has_a_check_of_its_own():
    record = {"form_type": "1099-MISC", "boxes": {"Box 4": 500}, "key_boxes": {"federal_withholding_1099": 700}, "misc_income": {"box_4": 500}, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == [] and parse_records._boxes_that_disagree({**record, "misc_income": None})


@pytest.mark.parametrize("lines, right, wrong", [
    ([85, 15, 85, 15], [100, 200], [85, 15, 185]), ([85, 85, 15], [185], [100, 85, 170]), ([85, 15, 100, 20, 120], [120], [100, 105]),
    ([85, 15, 100], [100], [85, 115]), ([0, 1200], [1200], [0]), ([], [0], [85]), ([0, 0], [0], []), ([1200, 1200], [1200, 2400], [600]),
    ([*range(100, 1300, 100)], [7800], [100])])
def test_the_lines_of_a_statement_come_to_one_total(lines, right, wrong):
    found = tie_out.totals_of(lines)
    assert set(right) <= set(found) and not set(wrong) & set(found)


def test_parts_of_a_sum_do_not_hide_a_part_that_was_left_out():
    record = {"form_type": "W-2", "boxes": {"12a": "D 12,000.00", "12b": "AA 5,000.00", "12c": "E 4,000.00"}, "skipped": None,
              "key_boxes": {"wages": 85000, "w2_elective_deferrals": 17000}, "amount_parts": {"w2_elective_deferrals": [12000, 5000]}}
    assert parse_records._boxes_that_disagree(record) == ["w2_elective_deferrals"]


@pytest.mark.parametrize("boxes, says", [
    ({"Box 2 Federal income tax withheld": "17,000.00"}, "beside the box of federal_withholding_w2"), (None, "prints another amount beside")])
def test_an_amount_of_another_box_is_not_the_withholding(tmp_path, capsys, boxes, says):
    record = _w2(tmp_path, [], boxes, key_boxes={"wages": 120000, "federal_withholding_w2": 22500})
    if not boxes:  # the tie-out has no boxes, and reads the document itself
        ledger = tie_out.load_ledger({"records": [{name: value for name, value in record.items() if name != "boxes"}]})
        assert says in " ".join(tie_out.unprinted_amounts(ledger, SourceText(tmp_path), 2025)[0])
    else:
        code, said = _said(tmp_path, capsys)
        assert code == 2 and says in said
    _w2(tmp_path, [], boxes, key_boxes={"wages": 120000, "federal_withholding_w2": 22500},
        read_by_person=["federal_withholding_w2"])
    assert _said(tmp_path, capsys)[0] == 0


def _problem(folder, lines, form="W-2", record=None, **boxes):
    (folder / "documents").mkdir(exist_ok=True)
    _document(folder / "documents/w2-0.pdf", form, [(line, "") for line in lines])
    [found] = _records(("primary", {"wages": 85000, "federal_withholding_w2": 9400, **boxes} if form == "W-2" else boxes))
    return tie_out._other_box_as_withholding(replace(found, form_type=form, **record or {}), SourceText(folder))


@pytest.mark.parametrize("lines", [
    ["1 Wages, tips, other compensation 2 Federal income tax withheld", "85,000.00 9,400.00"],  # the layout of the form
    ["2 Federal income tax withheld 3 Social security wages", "9,400.00 90,000.00"], ["2 Federal income tax withheld 9,400.00 4 Social security tax 5,580.00"],
    ["Federal income tax withheld: $9,400.00"], ["2 Federal income tax withheld 9400"],
    ["2 Federal income tax withheld 2025 Form W-2", "9,400.00"], ["No label"]])
def test_labels_that_do_not_contradict_the_record(tmp_path, lines):
    assert _problem(tmp_path, lines) == ""
    if len(lines) == 1 and lines != ["No label"]:
        assert "prints another amount" in _problem(tmp_path, lines, federal_withholding_w2=5580)


def test_two_boxes_with_one_amount_are_a_copy(tmp_path):
    assert "w2_elective_deferrals" in _problem(tmp_path, ["No label"], w2_elective_deferrals=9400)
    assert _problem(tmp_path, ["No label"], federal_withholding_w2=0, w2_elective_deferrals=0) == ""
    assert "taxable_interest" in _problem(tmp_path, ["No label"], "1099-INT", taxable_interest=1200, federal_withholding_1099=1200)


def test_a_printed_amount_that_the_record_lost_is_asked_for(tmp_path):
    line = ["2 Federal income tax withheld 9,400.00"]
    assert "prints another amount" in _problem(tmp_path, line, federal_withholding_w2=0)
    assert _problem(tmp_path, ["2 Federal income tax withheld 0.00"], federal_withholding_w2=0) == ""
    assert _problem(tmp_path, line, record={"read_by_person": ("federal_withholding_w2",)}, federal_withholding_w2=0) == ""
    interest = ["4 Federal income tax withheld 85.00"]
    assert "federal_withholding_1099" in _problem(tmp_path, interest, "1099-INT", taxable_interest=1200)
    assert _problem(tmp_path, interest, "1099-INT", taxable_interest=1200, federal_withholding_1099=85) == ""
    assert _problem(tmp_path, interest, "1098", mortgage_interest=1200) == "", "only a W-2 or a 1099 has that box"
    # A statement with two forms, and one whose whole payment was withheld.
    both = [*interest, "4 Federal income tax withheld 15.00"]
    assert _problem(tmp_path, both, "1099-CONSOLIDATED", federal_withholding_1099=100) == ""
    assert "prints another amount" in _problem(tmp_path, both, "1099-CONSOLIDATED", federal_withholding_1099=40)
    parts = {"amount_parts": {"federal_withholding_1099": (85, 15, 25)}}  # their own check looks each part up in the document
    assert _problem(tmp_path, both, "1099-CONSOLIDATED", parts, federal_withholding_1099=125) == ""
    assert "prints another amount" in _problem(tmp_path, [*both, "4 Federal income tax withheld 1,200.00"], "1099-CONSOLIDATED", parts, federal_withholding_1099=125)
    subtotal = [*both, "4 Federal income tax withheld 25.00", "Federal income tax withheld 100.00"]
    assert _problem(tmp_path, subtotal, "1099-CONSOLIDATED", parts, federal_withholding_1099=125) == ""
    assert _problem(tmp_path, ["No label"], "1099-CONSOLIDATED", parts, taxable_interest=125, federal_withholding_1099=125) == ""
    for lines in (both * 2, [*both, "Federal income tax withheld 100.00"], ["Federal income tax withheld 2025", *both]):  # a summary, and the pages of the forms
        assert _problem(tmp_path, lines, "1099-CONSOLIDATED", federal_withholding_1099=100) == ""
    assert "prints another amount" in _problem(tmp_path, [*interest, "4 Federal income tax withheld 0.00"], "1099-CONSOLIDATED", taxable_interest=1200)
    assert _problem(tmp_path, line, record={"key_boxes": (("wages", 85000),), "w2_box_status": {"2": "unread"}}) == ""
    assert "prints another" in _problem(tmp_path, line, record={"key_boxes": (("wages", 85000),), "w2_box_status": {"2": "blank"}})
    assert _problem(tmp_path, ["4 Federal income tax withheld 1,200.00"], "1099-R", retirement_gross=1200, federal_withholding_1099=1200) == ""


# The people come from the profile at every build.

def test_a_corrected_name_reaches_the_return(tmp_path, capsys):
    filing.make_workspace(tmp_path)
    filing.prepare_return(tmp_path, filing.parse_sources(tmp_path))
    assert return_builder._main(["--workspace", str(tmp_path)]) == 0
    assert return_builder._main(["--workspace", str(tmp_path), "--check"]) == 0
    profile = json.loads((tmp_path / "taxpayer_profile.json").read_text())
    before = copy.deepcopy(profile)
    profile["primary"]["last_name"] = "Newfixture"
    filing.write_json(tmp_path / "taxpayer_profile.json", profile)
    capsys.readouterr()
    assert return_builder._main(["--workspace", str(tmp_path), "--check"]) == 2
    said = capsys.readouterr().err
    assert "primary.name" in said and "Newfixture" not in said and before["primary"]["first_name"] not in said
    assert return_builder._main(["--workspace", str(tmp_path)]) == 0
    assert "primary.name" in capsys.readouterr().out
    result = json.loads((tmp_path / "result.json").read_text())
    assert result["taxpayers"]["primary"]["name"].endswith("Newfixture") and result["taxpayers"]["address"]
    assert return_builder._main(["--workspace", str(tmp_path), "--check"]) == 0


def _built_with(folder, change, **more):
    """A built return whose profile changes afterwards."""
    filing.make_workspace(folder)
    result = filing.prepare_return(folder, filing.parse_sources(folder))
    assert return_builder._main(["--workspace", str(folder)]) == 0
    if more:
        result = json.loads((folder / "result.json").read_text())
        filing.write_json(folder / "result.json", result | more)
    profile = json.loads((folder / "taxpayer_profile.json").read_text())
    change(profile)
    filing.write_json(folder / "taxpayer_profile.json", profile)


@pytest.mark.parametrize("mode", [[], ["--check"]])
def test_a_full_number_in_the_profile_never_reaches_the_return(tmp_path, capsys, mode):
    _built_with(tmp_path, lambda profile: profile["primary"].update(ssn_last4="000" + "-12-" + "4321"))
    before = (tmp_path / "result.json").read_bytes()
    assert return_builder._main(["--workspace", str(tmp_path), *mode]) == 1
    said = capsys.readouterr()
    assert (tmp_path / "result.json").read_bytes() == before and "last four digits" in said.err and "-12-" not in said.err + said.out


@pytest.mark.parametrize("status", [None, "Married Filing Jointly"])
def test_a_status_that_nobody_can_read_is_no_crash(tmp_path, capsys, status):
    _built_with(tmp_path, lambda profile: profile.update(filing_status=status), meta={"tax_year": 2025})
    assert return_builder._main(["--workspace", str(tmp_path), "--check"]) in (0, 1, 2)
    assert "Traceback" not in capsys.readouterr().err


def test_a_return_whose_lines_are_kept_by_hand_takes_the_new_name_too(tmp_path, capsys):
    _built_with(tmp_path, lambda profile: profile["primary"].update(last_name="Newfixture"), form_8621_pfic={"funds": [{"fund_id": "f1"}]})
    assert return_builder._main(["--workspace", str(tmp_path), "--check"]) == 2 and "primary.name" in capsys.readouterr().err
    assert return_builder._main(["--workspace", str(tmp_path)]) == 2
    assert json.loads((tmp_path / "result.json").read_text())["taxpayers"]["primary"]["name"].endswith("Newfixture")
    capsys.readouterr()
    return_builder._main(["--workspace", str(tmp_path), "--check"])
    assert "changed after the return was built" not in capsys.readouterr().err


def test_the_package_names_the_form_of_each_credit():
    lines = FP._paper_checklists({"form_1040": {"schedule_3_line_2_child_care_credit": 600, "schedule_3_lines_4_to_7_other_credits": 50}})[0]
    assert any("line 2 holds $600.00. Attach Form 2441" in line for line in lines) and any("lines 4 to 7 hold $50.00" in line for line in lines)
    lines = FP._paper_checklists({"form_1040": {"line_20_schedule3_line8": 100, "schedule_3_line_1_foreign_tax_credit": 100}})[0]
    assert not any("Schedule 3 line" in line and "Attach" in line for line in lines)
