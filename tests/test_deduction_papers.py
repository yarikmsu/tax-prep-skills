"""Schedule A's mortgage interest, property tax and gifts against the papers in the folder.

The amounts are those of a joint couple with a $26,000 Form 1098, two $7,000 tax
installments and one $5,000 gift. A digit read wrong (62,000) had no gate at all.
"""

import pytest

from agents.lib import parse_utils
from agents.lib import tie_out as T
from agents.lib.tax_computations import compute_schedule_a
from agents.lib.tax_computations.state.ca import compute_ca_itemized
from evals.fixture import _document
from tests.test_charitable_ledger import opening, worksheet

PAPERS = {"mortgage_interest": 26000.0, "real_estate_taxes": 14000.0, "charitable_gifts": 5000.0}
INPUTS = {"mortgage_interest": 26000.0, "mortgage_points": 0.0, "real_estate_taxes": 14000.0,
          "charitable_cash": 5000.0, "charitable_noncash": 0.0}


def _record(category, amount, **fields):
    return {"doc_id": category.split("_")[0], "file": f"documents/{category}.pdf", "form_type": "Statement", "payer": "Payer",
            "person": "joint", "key_boxes": {category: amount}} | fields


def _report(papers=PAPERS, schedule_a=None, more=(), **inputs):
    ledger = T.load_ledger({"records": [_record(*paper) for paper in papers.items()] + list(more)})
    section = {"use_itemized": True, "inputs": INPUTS | inputs} if schedule_a is None else schedule_a
    result = {"meta": {"tax_year": 2025}, "schedule_a": section}
    return T.evaluate(ledger, result, [record.file for record in ledger])


def _about(lines, name):
    """What the comparison of the papers says. These invented papers are large and were read once, which is another matter."""
    return [line for line in lines if name in line and "NO second-read" not in line]


def test_the_same_amounts_say_nothing():
    report = _report()
    for name in PAPERS:
        assert not _about(report.missing_result_targets, name) and not _about(report.advisories, name)


@pytest.mark.parametrize("name, inputs", [
    ("mortgage_interest", {"mortgage_interest": 62000.0}), ("mortgage_points", {"mortgage_points": 900.0}),
    ("real_estate_taxes", {"real_estate_taxes": 41000.0})])
def test_a_deduction_above_its_papers_stops(name, inputs):
    """Too large a deduction is too little tax."""
    [line] = _about(_report(**inputs).missing_result_targets, name)
    assert "more than the papers show" in line


@pytest.mark.parametrize("gift", [{"charitable_noncash": 300.0}, {"charitable_cash": 5300.0}])
def test_a_gift_above_its_papers_is_named(gift):
    """A small cash gift can rest on a bank record that nobody put in the folder."""
    report = _report(**gift)
    assert not _about(report.missing_result_targets, "charitable_gifts")
    assert "more than the papers show" in _about(report.advisories, "charitable_gifts")[0]


@pytest.mark.parametrize("name, inputs", [
    ("mortgage_interest", {"mortgage_interest": 20000.0}), ("real_estate_taxes", {"real_estate_taxes": 0.0}),
    ("charitable_gifts", {"charitable_cash": 500.0})])
def test_a_deduction_below_its_papers_is_named(name, inputs):
    report = _report(**inputs)
    assert not _about(report.missing_result_targets, name)
    assert "less than the papers show" in _about(report.advisories, name)[0]


def test_a_share_of_refinance_points_is_recorded_from_the_closing_statement(tmp_path):
    """No paper prints the yearly share, so it is only named as worked out."""
    points = _record("mortgage_points", 200.0, doc_id="closing", file="documents/closing.pdf")
    report = _report(more=[points], mortgage_points=200.0)
    assert not _about(report.missing_result_targets + report.advisories, "mortgage_points")
    (tmp_path / "documents").mkdir()
    _document(tmp_path / "documents/closing.pdf", "Closing statement", [("Points", "6,000.00")])
    stops, notes = T.unprinted_amounts(T.load_ledger({"records": [points]}), parse_utils.SourceText(tmp_path))
    assert not stops and "worked out" in notes[0]


@pytest.mark.parametrize("papers", [PAPERS, {}])
@pytest.mark.parametrize("section", [
    {"use_itemized": True, "inputs": None}, {"use_itemized": True, "inputs": {}}, {"use_itemized": True},
    {"use_itemized": True, "inputs": {"charitable_cash": 5000.0}}])
@pytest.mark.parametrize("lines", [{"mortgage_deductible": 62000.0}, {}])
def test_a_schedule_a_in_use_needs_its_inputs(papers, section, lines):
    """The template ships `inputs` as null, so leaving it there passed 62,000 of interest."""
    report = _report(papers, section | lines)
    assert "whole output of compute_schedule_a" in _about(report.missing_result_targets, "schedule_a.inputs")[0]


LINES = {"medical_deductible": 0.0, "salt_before_cap": 23000.0, "salt_deductible": 23000.0, "mortgage_deductible": 26000.0,
         "investment_interest": 100.0, "charitable_deductible": 5000.0, "obbba_70111_reduction": 100.0, "itemized_total": 54000.0}


@pytest.mark.parametrize("line, value", [
    ("mortgage_deductible", 62000.0), ("salt_before_cap", 26000.0), ("salt_deductible", 26000.0),
    ("charitable_deductible", 5600.0), ("itemized_total", 90000.0), ("itemized_total", 54100.0)])
def test_a_line_above_its_own_parts_stops(line, value):
    """After a stop, only some figures were corrected and the return kept a wrong one. Income and sales tax never add up."""
    inputs = INPUTS | {"state_local_income_taxes": 9000.0, "state_local_sales_taxes": 3000.0}
    section = {"use_itemized": True, "inputs": inputs} | LINES
    assert not _about(_report(schedule_a=section).missing_result_targets, "schedule_a")
    report = _report(schedule_a=section | {line: value})
    assert "work Schedule A again" in _about(report.missing_result_targets, f"schedule_a.{line} ")[0]


def test_a_gift_carried_from_last_year_is_not_above_its_inputs():
    inputs = INPUTS | {"charitable_prior_ledger": {"rows": []}}
    report = _report(schedule_a={"use_itemized": True, "inputs": inputs, "charitable_deductible": 9000.0})
    assert not _about(report.missing_result_targets, "charitable_deductible")


def test_two_papers_of_one_lender_need_their_own_identity():
    """The same Form 1098 downloaded twice doubled the interest, and Schedule A agreed with the sum."""
    copy = _record("mortgage_interest", 26000.0, doc_id="copy", file="documents/copy.pdf", form_type="Form 1098 (corrected)")
    assert any("share a payer" in issue for issue in _report(more=[copy], mortgage_interest=52000.0).source_issues)
    alone = _record("mortgage_interest", 26400.0, doc_id="alone", file="documents/alone.pdf", person="primary")
    assert _report(more=[alone], mortgage_interest=52400.0).source_issues, "one paper names both borrowers"
    spouses = [_record("mortgage_interest", 13000.0, doc_id=person, file=f"documents/{person}.pdf", person=person)
               for person in ("primary", "spouse")]
    assert not _report({}, more=spouses).source_issues, "each borrower has a loan"
    named = [_record("mortgage_interest", 26000.0, doc_id=name, file=f"documents/{name}.pdf",
                     source_form={"tax_year": 2025, "series_id": name}) for name in ("first", "second")]
    assert not _report({}, more=named, mortgage_interest=52000.0).source_issues


@pytest.mark.parametrize("category, payer, named", [
    ("real_estate_taxes", "Redwood Home Loans", True), ("charitable_gifts", "Payer", True), ("real_estate_taxes", "County", False)])
def test_two_papers_with_one_amount_are_named(category, payer, named):
    """A tax bill and box 10 of a Form 1098 can show one payment. Two equal installments are real too."""
    amount = PAPERS[category] if named else 900.0
    again = _record(category, amount, doc_id="again", file="documents/again.pdf", payer=payer)
    said = [line for line in _report(more=[again]).advisories if "show the same amount" in line]
    assert bool(said) is named


def test_a_deduction_with_no_paper_stops_and_a_gift_is_named():
    report = _report(papers={})
    assert _about(report.missing_result_targets, "mortgage_interest") and _about(report.missing_result_targets, "real_estate_taxes")
    assert "more than the papers show (0.00)" in _about(report.advisories, "charitable_gifts")[0]


def test_unused_lines_need_no_paper():
    empty = dict.fromkeys(INPUTS, 0.0)
    report = _report({}, {"use_itemized": False, "inputs": empty})
    assert not [line for line in report.missing_result_targets + report.advisories if "Schedule A" in line]


@pytest.mark.parametrize("section", [{}, {"use_itemized": False, "inputs": None, "mortgage_deductible": 0}, None])
def test_papers_that_no_schedule_a_used_are_named(section):
    """The larger deduction was never looked for."""
    result = {"meta": {"tax_year": 2025}} | ({} if section is None else {"schedule_a": section})
    ledger = T.load_ledger({"records": [_record("mortgage_interest", 26000.0)]})
    report = T.evaluate(ledger, result, ["documents/mortgage_interest.pdf"])
    assert "Schedule A was not worked" in _about(report.advisories, "mortgage_interest")[0]


def test_rounding_to_the_dollar_is_not_a_difference():
    report = _report(papers=PAPERS | {"mortgage_interest": 25999.6})
    assert not _about((report.missing_result_targets + report.advisories), "mortgage_interest")


@pytest.mark.parametrize("value", ["26000", True, float("nan"), -5.0])
def test_an_input_that_is_not_an_amount_stops(value):
    assert "is not an amount" in _about(_report(mortgage_interest=value).missing_result_targets, "mortgage_interest")[0]


def test_a_misread_paper_stops_and_two_installments_do_not(tmp_path):
    (tmp_path / "documents").mkdir()
    _document(tmp_path / "documents/mortgage_interest.pdf", "Form 1098", [("1 Mortgage interest received", "26,000.00")])
    _document(tmp_path / "documents/real_estate_taxes.pdf", "Secured property tax", [
        ("First installment", "7,000.00"), ("Second installment", "7,000.00")])
    tax = _record("real_estate_taxes", 14000.0, amount_parts={"real_estate_taxes": [7000.0, 7000.0]})
    for interest, stops in ((26000.0, 0), (62000.0, 1)):
        ledger = T.load_ledger({"records": [_record("mortgage_interest", interest), tax]})
        said, _ = T.unprinted_amounts(ledger, parse_utils.SourceText(tmp_path))
        assert len(said) == stops and all("does not print the recorded mortgage_interest" in line for line in said)


TOP = {"federal": {"qbi_deduction_rate": .2, "filing_statuses": {"single": {"brackets": [{"rate": .35, "min": 300000}, {"rate": .37, "min": 600000}]}}}}


def _at_the_end(agi=165000, worked_at=None, year=2025, status="Single", law=TOP, form=None, change=None, above=None, profile=None, worked_as="Single", more=None, gift=0, **expenses):
    """What the last check says of a Schedule A worked at `worked_at` on a return whose income is `agi`."""
    worked_at = agi if worked_at is None else worked_at
    cut = {"top_bracket_income": max(0, worked_at - 600000) if above is None else above, "non_itemizer_charitable": gift} if year == 2026 else {}
    cap = (40000 if year == 2025 else 40400) / (2 if worked_as == "MFS" else 1)
    section = compute_schedule_a(worked_at, worked_as, year, 15750 if year == 2025 else 16100, cap,
                                 modified_agi=worked_at, **cut, **expenses) | (change or {})
    meta = {"tax_year": year, "filing_status": status} if profile is None else {"tax_year": None, "filing_status": None}
    result = {"meta": meta, "form_1040": {"line_11_agi": agi} | (form or {}), "schedule_a": section} | (more or {})
    papers = {name: expenses[name] for name in PAPERS if name in expenses}
    ledger = T.load_ledger({"records": [_record(*paper) for paper in papers.items()]})
    report = T.evaluate(ledger, result, [record.file for record in ledger], tax_law=law, profile=profile)
    return _about(report.missing_result_targets, "schedule_a"), _about(report.advisories, "schedule_a")


@pytest.mark.parametrize("expenses", [
    {"medical_expenses": 32000}, {"real_estate_taxes": 50000}, {"mortgage_interest": 35000, "average_mortgage_balance": 1000000},
    {"charitable_cash": 30000}, {"investment_interest": 20000}])
@pytest.mark.parametrize("cents", [0, .4])
def test_a_schedule_a_of_the_final_income_says_nothing(expenses, cents):
    assert _at_the_end(165000 + cents, 165000, **expenses) == ([], [])


@pytest.mark.parametrize("line, value, limit, expenses", [
    ("salt_deductible", 50000, "40,000.00", {"real_estate_taxes": 50000}),
    ("mortgage_deductible", 35000, "26,250.00", {"mortgage_interest": 35000, "average_mortgage_balance": 1000000}),
    ("charitable_deductible", 120000, "99,000.00", {"charitable_cash": 120000})])
def test_an_amount_copied_past_its_limit_stops(line, value, limit, expenses):
    """$35,000 x 750,000 / 1,000,000 = 26,250; 60% of 165,000 = 99,000."""
    [stop], _ = _at_the_end(change={line: value, "itemized_total": value}, **expenses)
    assert line in stop and limit in stop and "Work Schedule A again" in stop


def test_a_schedule_a_of_an_earlier_income_stops():
    """The floor of $32,000 of medical costs is 7.5% of the income: 32,000 - 12,375 = 19,625, not 26,375."""
    [stop], _ = _at_the_end(165000, 75000, medical_expenses=32000)
    assert "medical_deductible (26,375.00)" in stop and "19,625.00" in stop
    [stop], _ = _at_the_end(530000, 165000, real_estate_taxes=40000)
    assert "salt_deductible (40,000.00)" in stop and "31,000.00" in stop  # 40,000 - 30% of (530,000 - 500,000)


def test_a_schedule_a_below_its_limit_is_named():
    stops, [note] = _at_the_end(75000, 165000, medical_expenses=32000)
    assert not stops and "less than the law allows" in note and "26,375.00" in note


@pytest.mark.parametrize("change, status, why", [
    ({}, "HoH", "filing status"), ({"inputs": INPUTS}, "Single", "tax year"),
    ({"inputs": INPUTS | {"tax_year": 2025, "filing_status": "Single"}}, "Single", "is not what compute_schedule_a records")])
def test_a_schedule_a_that_cannot_be_worked_again_stops(change, status, why):
    [stop], _ = _at_the_end(status=status, change=change, mortgage_interest=26000, real_estate_taxes=14000, charitable_cash=5000)
    assert why in stop


def test_the_cut_of_the_highest_bracket_is_worked_at_the_final_income():
    """Section 68: 2/37 of the smaller of the itemized deductions and the income above the start of the 37% bracket."""
    gifts = {"charitable_cash": 100000}
    assert _at_the_end(1000000, year=2026, **gifts) == ([], [])
    # 0.5% of 1,000,000 is no deduction, and 2/37 of the other 95,000 is 5,135.14.
    [stop], _ = _at_the_end(1000000, year=2026, change={"obbba_70111_reduction": 0, "itemized_total": 95000}, **gifts)
    assert "itemized_total (95,000.00)" in stop and "89,864.86, after a cut of 5,135.14" in stop
    # A smaller deduction than the law allows has a smaller cut too. It is only named.
    stops, [note] = _at_the_end(900000, 1000000, year=2026, **gifts)
    assert not stops and "charitable_deductible (95,000.00) is less" in note
    # 650,000 less 30,000 of business and Schedule 1-A deductions is 20,000 above the start. The cut comes before the final
    # business deduction. That one can end higher, or lower for a trade in the phase-in range: here at most 20% of 100,000.
    trade = {"form_8995_qbi": {"trades": {"shop": {"net": 100000}}}}
    for business, more, stopped in ((20000, {}, 0), (25000, {}, 0), (10000, trade, 0), (10000, {}, 1)):
        form = {"line_13a_qbi_deduction": business, "line_13b_schedule_1a_deductions": 10000}
        stops, notes = _at_the_end(650000, year=2026, form=form, above=20000, more=more, **gifts)
        assert len(stops) == stopped and not notes
    # A REIT's part counts too. A form worked by hand names no trades, so there the most is 20% of the income itself.
    for more, stopped in (({"trades": {}, "line_9_reit_component": 20000}, 0), ({"trades": {}, "line_31_reit_component": 20000}, 0),
                          ({"trades": {}, "line_9_reit_component": 100}, 1), ({"form": "8995-A", "line_16": 90000}, 0), ({"line_5_qbi_component": 0}, 1)):
        stops, _ = _at_the_end(650000, year=2026, form={"line_13a_qbi_deduction": 0, "line_13b_schedule_1a_deductions": 10000}, above=20000,
                               more={"form_8995_qbi": more}, **gifts)
        assert len(stops) == stopped, more
    # A trade does not excuse a cut that is not there, and nor does another line that is too low.
    no_cut = {"obbba_70111_reduction": 0, "itemized_total": 95000}
    [stop], _ = _at_the_end(1000000, year=2026, more={"form_8995_qbi": {"trades": {"shop": {"net": 50}}}}, change=no_cut, **gifts)
    assert "is more than the law allows" in stop
    [stop], [note] = _at_the_end(1000000, 1100000, year=2026, change=no_cut | {"itemized_total": 94500}, **gifts)
    assert "itemized_total (94,500.00) is more" in stop and "charitable_deductible (94,500.00) is less" in note


def test_a_cut_of_a_higher_income_is_named():
    """All of the interest is left at 590,000, below the start of the bracket. At 800,000 the cut was 2/37 of 100,000."""
    stops, [note] = _at_the_end(590000, 800000, year=2026, mortgage_interest=100000)
    assert not stops and "itemized_total (94,594.59) is less" in note and "100,000.00, after a cut of 0.00" in note


def test_the_year_and_status_can_stand_in_the_profile():
    assert _at_the_end(profile={"tax_year": 2025, "filing_status": "Single"}, medical_expenses=32000) == ([], [])


def test_an_unused_schedule_a_that_cannot_be_worked_again_is_named():
    stops, [note] = _at_the_end(75000, 300000, medical_expenses=32000, investment_interest=100)
    assert not stops and "Nothing shows whether itemizing is better" in note


def test_itemizing_that_became_better_is_named():
    stops, [note] = _at_the_end(75000, 300000, medical_expenses=32000)
    assert not stops and "10,625.00 better" in note  # 32,000 - 5,625 - 15,750
    # With the amount for age on line 12, and a gift that a person who does not itemize can take.
    stops, [note] = _at_the_end(75000, 300000, medical_expenses=32000, form={"line_12_standard_deduction": 17750, "line_13c_charitable_non_itemizer": 1000})
    assert not stops and "7,625.00 better" in note
    assert _at_the_end(75000, 300000, medical_expenses=32000, form={"line_12_standard_deduction": 26375}) == ([], [])


def test_a_standard_deduction_that_is_larger_is_named():
    """Schedule A was given the basic 15,750. From age 65 the standard deduction is 17,750, more than the 16,500 itemized."""
    law = {"federal": {"filing_statuses": {"single": TOP["federal"]["filing_statuses"]["single"] | {"standard_deduction": 15750}},
                       "additional_standard_deduction": {"married": 1600, "unmarried": 2000}}}
    person = {"tax_year": 2025, "filing_status": "Single"}
    older = person | {"flags": {"age_65_plus_primary": True}}
    stops, [note] = _at_the_end(law=law, profile=older, mortgage_interest=16500)
    assert not stops and "17,750.00, with what age 65, blindness and gifts add) is larger than the itemized 16,500.00" in note
    assert _at_the_end(law=law, profile=person, mortgage_interest=16500) == ([], [])
    assert _at_the_end(law=law, profile=older | {"ca_exemptions": {"primary_can_be_claimed": True}}, mortgage_interest=16500) == ([], [])


def test_a_larger_standard_deduction_brings_the_gift_with_it():
    """From 2026 a person who does not itemize also deducts up to 1,000 of gifts: 16,100 and 1,000 are more
    than 16,500 and the 175 that the floor of 0.5% leaves of the gift on Schedule A."""
    law = {"federal": {"filing_statuses": {"single": TOP["federal"]["filing_statuses"]["single"] | {"standard_deduction": 16100}}}}
    person = {"tax_year": 2026, "filing_status": "Single"}
    change = {"use_itemized": True}
    papers = dict(year=2026, law=law, profile=person, mortgage_interest=16500, charitable_cash=1000, change=change)
    assert _at_the_end(**papers) == ([], [])
    stops, [note] = _at_the_end(**papers, gift=1000)
    assert not stops and "17,100.00" in note and "larger than the itemized 16,675.00" in note


def test_a_separate_filer_whose_spouse_does_not_itemize_hears_the_condition():
    """Section 63(c)(6): both itemize or neither does, unless the other one files as head of household."""
    stops, [note] = _at_the_end(75000, 300000, status="MFS", worked_as="MFS", medical_expenses=32000)
    assert not stops and "only if the spouse itemizes too, or files as head of household" in note
    _, [note] = _at_the_end(75000, 300000, status="MFS", worked_as="MFS", medical_expenses=32000, mfs_spouse_itemizes=True, change={"use_itemized": False})
    assert "better than the standard deduction" in note and "head of household" not in note
    # That spouse itemizes, so a small itemized deduction is right.
    assert _at_the_end(75000, status="MFS", worked_as="MFS", mortgage_interest=2000, mfs_spouse_itemizes=True) == ([], [])


STATE = {"state": {"standard_deduction": {"single": 5706, "mfj": 11412}, "itemized_phaseout": {"single": 252203, "mfj": 504411}}}


def _california(agi=200000, worked_at=None, status="Single", method="itemized", change=None, form=None, papers=None, **expenses):
    """What the last check says of a California worksheet made at `worked_at` on a return whose federal income is `agi`."""
    worked_at, key = agi if worked_at is None else worked_at, "mfj" if status in ("MFJ", "QSS") else "single"
    law, separate = STATE["state"], {"married_filing_separately": True, "mfs_spouse_itemizes": True} if status == "MFS" else {}
    section = compute_ca_itemized(worked_at, worked_at, 2025, ca_standard_deduction=law["standard_deduction"][key],
                                  phaseout_threshold=law["itemized_phaseout"][key], **separate | expenses)
    filed = {"ca_filing_status": status, "ca_deduction_method": method, "ca_deduction": section["itemized_total"] if method == "itemized" else 5706}
    result = {"meta": {"tax_year": 2025, "filing_status": status}, "form_1040": {"line_11_agi": agi},
              "schedule_ca_itemized": section | (change or {}), "california_540": filed | (form or {})}
    papers = {name: expenses[name] for name in PAPERS if name in expenses} if papers is None else papers
    ledger = T.load_ledger({"records": [_record(*paper) for paper in papers.items()]})
    report = T.evaluate(ledger, result, [record.file for record in ledger], tax_law=STATE)
    return [[line for line in lines if "alifornia" in line or "_ca_" in line] for lines in (report.missing_result_targets, report.advisories)]


HOME = {"mortgage_interest": 35000.0, "real_estate_taxes": 50000.0}


@pytest.mark.parametrize("agi, status", [(200000, "Single"), (400000, "Single"), (600000, "MFJ"), (600000, "QSS"), (400000, "MFS")])
def test_california_at_the_final_income_says_nothing(agi, status):
    assert _california(agi, status=status, average_mortgage_balance=1200000, medical_expenses=40000, **HOME) == [[], []]


def test_california_of_an_earlier_income_stops():
    """California cuts 6% of the income above 252,203: 8,867.82 at 400,000 and nothing at 200,000."""
    stops, _ = _california(400000, 200000, **HOME)
    assert ["85,000.00) is not the 76,132.18" in stop for stop in stops] == [True, True]
    # Too small a deduction is the same mistake: the person pays too much.
    assert ["76,132.18) is not the 85,000.00" in stop for stop in _california(200000, 400000, **HOME)[0]] == [True, True]


@pytest.mark.parametrize("where", [{"change": {"itemized_total": 90000}}, {"form": {"ca_deduction": 90000}}])
def test_an_amount_that_the_worksheet_does_not_give_stops(where):
    [stop], notes = _california(**where, **HOME)
    assert "(90,000.00) is not the 85,000.00" in stop and not notes


def test_california_against_the_papers():
    [stop], _ = _california(papers=PAPERS | {"mortgage_interest": 35000}, **HOME)
    assert "real_estate_taxes: California's Schedule CA uses 50,000.00, more than the papers show" in stop


@pytest.mark.parametrize("change, form, why", [
    ({"inputs": None}, {}, "schedule_ca_itemized.inputs is not recorded"),
    ({"inputs": {"tax_year": 2025}}, {}, "filing status than the return's"),
    ({}, {"ca_filing_status": "MFS"}, "filing status than the return's")])
def test_a_california_worksheet_that_cannot_be_worked_again_stops(change, form, why):
    [stop], _ = _california(change=change, form=form, **HOME)
    assert why in stop


def test_a_worksheet_of_gifts_from_several_years_is_bound_to_its_income():
    gifts = {"charitable_prior_ledger": opening("CA"), "charitable_worksheet": worksheet("CA"), "charitable_cash": 3000.0}
    home = {"papers": {"mortgage_interest": 35000.0, "real_estate_taxes": 50000.0, "charitable_gifts": 3000.0}} | HOME | gifts
    assert _california(100000.4, 100000, **home) == [[], []]
    [stop], _ = _california(120000, 100000, **home)
    assert "must be reviewed for this year, AGI" in stop


def test_california_figures_of_another_year_stop():
    inputs = compute_ca_itemized(200000, 200000, 2025, ca_standard_deduction=5540, phaseout_threshold=244857, **HOME)["inputs"]
    [stop], _ = _california(change={"inputs": inputs}, **HOME)
    assert "is not the one of the tax-law file" in stop


def test_a_california_standard_deduction_that_became_the_smaller_is_named():
    """Medical costs of 12,000 less 7.5% of the income: nothing at 200,000 and 7,500 at 60,000."""
    assert _california(200000, method="standard", medical_expenses=12000) == [[], []]
    stops, [note] = _california(60000, 200000, method="standard", medical_expenses=12000)
    assert not stops and "itemizing for California is 1,794.00 better" in note
    stops, [note] = _california(method="standard", change={"inputs": None}, **HOME)
    assert not stops and "85,000.00 of mortgage interest" in note
    # A worksheet that was made without the papers of the home does not hide them.
    stops, notes = _california(method="standard", papers=HOME)
    assert not stops and ["less than the papers show" in note for note in notes] == [True, True]


@pytest.mark.parametrize("method, itemizes, home, right", [
    ("itemized", False, 12000, False), ("standard", False, 12000, True), ("standard", True, 2000, False), ("itemized", True, 2000, True)])
def test_a_separate_california_return_follows_the_spouse(method, itemizes, home, right):
    """FTB: "either both itemize your deductions ... or both take the standard deduction"."""
    stops, notes = _california(status="MFS", method=method, mortgage_interest=home, mfs_spouse_itemizes=itemizes, mfs_spouse_is_a_separate_filer=True)
    assert ["both itemize or both" in stop for stop in stops] == ([] if right else [True])
    assert not notes  # a deduction that the law bars is no advice


def test_a_spouse_who_files_as_head_of_household_binds_nobody():
    """Such a person may take either deduction, so the better one is only named: 12,000 less 5,706."""
    free = {"mfs_spouse_itemizes": False, "mfs_spouse_is_a_separate_filer": False}
    stops, [note] = _california(status="MFS", method="standard", mortgage_interest=12000, **free)
    assert not stops and "6,294.00 better" in note
    assert _california(status="MFS", mortgage_interest=12000, **free) == [[], []]
    # When that spouse itemizes, this person has no standard deduction.
    [stop], _ = _california(status="MFS", method="standard", mortgage_interest=2000, **free | {"mfs_spouse_itemizes": True})
    assert "both itemize or both" in stop


def test_a_dependent_who_could_itemize_is_told():
    """The worksheet of a person whom somebody can claim gives less than the standard deduction: here 1,350."""
    form = {"ca_deduction": 1350.0}
    stops, [note] = _california(method="dependent_worksheet", form=form, real_estate_taxes=5000)
    assert not stops and "3,650.00 better" in note
    assert _california(method="dependent_worksheet", form=form, real_estate_taxes=1350) == [[], []]
    _, [note] = _california(method="dependent_worksheet", form=form, change={"inputs": None}, real_estate_taxes=5000)
    assert "standard deduction of 1,350.00" in note


def test_losses_worked_by_hand_are_added_and_named():
    """compute_ca_itemized has no casualty or gambling loss: 85,000 of home costs and 5,000 of such losses are 90,000."""
    stops, [note] = _california(change={"other_by_hand": 5000}, form={"ca_deduction": 90000}, **HOME)
    assert not stops and "5,000.00 of casualty or gambling losses" in note
    [stop], _ = _california(change={"other_by_hand": 5000}, **HOME)
    assert "ca_deduction (85,000.00) is not the 90,000.00" in stop
    [stop], [] = _california(change={"other_by_hand": -5000}, form={"ca_deduction": 80000}, **HOME)
    assert "is not the 85,000.00" in stop


def test_investment_interest_of_another_income_needs_its_limit_again():
    assert _california(200000.4, 200000, investment_interest=20000, **HOME) == [[], []]
    [stop], _ = _california(185000, 200000, investment_interest=20000, **HOME)
    assert "Form 4952's limit" in stop
