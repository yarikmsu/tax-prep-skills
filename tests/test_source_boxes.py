"""A record is held to the labelled boxes of its own paper: the box, the sale and the year. A misreading that every record repeats agrees with every record."""
import json
import re
import time
import types
from types import SimpleNamespace

import pytest

from agents.lib import material_evidence, parse_records, parse_utils
from agents.lib import tie_out as T
from agents.lib.tax_computations.federal import ira_basis
from agents.lib.tax_computations.federal import source_reconciliation as source_boxes
from evals.fixture import _document
from evals.households import _pages

INTEREST, GAIN, GROSS, TAXABLE = "taxable_interest", "capital_gain_distributions", "retirement_gross", "retirement_taxable"


# Amounts beside their labels.

@pytest.mark.parametrize("form, boxes, key_boxes, wrong", [
    # Equal amounts in two boxes are no copies: 10,000 of bank interest and 10,000 of Treasury interest are 20,000.
    ("1099-INT", {"Box 1": 10000, "Box 3": 10000}, {INTEREST: 10000}, [INTEREST]), ("1099-INT", {"Box 1": 10000, "Box 3": 10000}, {INTEREST: 20000}, []),
    ("1099-INT", {"Box 1": 10000, "Box 1 (summary)": 10000}, {INTEREST: 10000}, []),
    ("1099-DIV", {"Box 2a Total capital gain distributions": 20000}, {}, [GAIN]), ("1099-DIV", {"Box 2a": 20000}, {GAIN: 3000}, [GAIN]),
    ("1099-DIV", {"Box 2a": 20000}, {GAIN: 20000}, []), ("1099-DIV", {"Box 2a": 0}, {}, []), ("1099-DIV", {"Box 2b Unrecap. Sec. 1250 gain": 700}, {}, []),
    ("1099-R", {"Box 1": 40000, "Box 2a": 32000}, {GROSS: 40000, TAXABLE: 0}, [TAXABLE]), ("1099-R", {"Box 1": 40000, "Box 2a": 32000}, {GROSS: 40000}, [TAXABLE]),
    ("1099-R", {"Box 1": 40000, "Box 2a": 32000}, {TAXABLE: 32000}, [GROSS]), ("1099-R", {"Box 1": 40000, "Box 2a": 0}, {GROSS: 40000, TAXABLE: 0}, []),
    ("1099-R", {"Box 1": 40000, "Box 2a": ""}, {GROSS: 40000}, []), ("SSA-1099", {"Box 5 Net benefits": 24000}, {}, ["ss_benefits"]),
    ("SSA-1099", {"Box 3": 25000, "Box 5": 24000}, {"ss_benefits": 24000}, []), ("Consolidated 1099", {"1099-DIV box 2a": 900}, {}, [GAIN])])
def test_each_category_is_that_of_its_own_box(form, boxes, key_boxes, wrong):
    record = {"form_type": form, "boxes": boxes, "key_boxes": key_boxes, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == wrong
    assert not parse_records._boxes_that_disagree({**record, "read_by_person": wrong})


@pytest.mark.parametrize("change, missing", [
    ({}, ["ordinary_dividends"]), ({"boxes": {"1a": "5,000.00"}}, []), ({"boxes": {"4": "0.00"}}, ["ordinary_dividends"]), ({"read_by_person": ["ordinary_dividends"]}, []),
    ({"key_boxes": {"ordinary_dividends": 0}}, []), ({"key_boxes": {"foreign_tax_paid": 9}}, []), ({"file": "documents/a.csv"}, []), ({"foreign": True}, []),
    ({"form_type": "Schedule K-1"}, []), ({"skipped": "a copy"}, []),
    ({"form_type": "W-2", "key_boxes": {"wages": 9, "federal_withholding_w2": 1}, "boxes": {"1": "9.00"}}, ["federal_withholding_w2"]), ({"form_type": "W-2c", "key_boxes": {"wages": 9}}, [])])
def test_a_material_amount_keeps_its_box(change, missing):
    """The IRS layout prints a row of labels over a row of amounts, so the text alone cannot say which amount belongs to which box."""
    record = {"form_type": "1099-DIV", "file": "documents/a.pdf", "key_boxes": {"ordinary_dividends": 5000}, "skipped": None, **change}
    assert parse_records._amounts_without_a_box(record) == missing


def test_the_build_asks_for_the_box(tmp_path, capsys):
    record = _files(tmp_path, "1099-R", [("1 Gross distribution", "40,000.00"), ("2a Taxable amount", "32,000.00")], key_boxes={GROSS: 40000, TAXABLE: 32000}, retirement_kind="pension")
    parse_records.write_record(tmp_path, record)
    assert parse_records._main(["--workspace", str(tmp_path), "--build-ledger"]) == 2
    assert f"does not keep the box of {GROSS}, {TAXABLE}" in capsys.readouterr().err
    parse_records.write_record(tmp_path, {**record, "boxes": {"1": "40,000.00", "2a": "32,000.00"}})
    code = parse_records._main(["--workspace", str(tmp_path), "--build-ledger"])
    assert code == 0, capsys.readouterr().err


def test_a_nominee_part_of_a_capital_gain_distribution_is_said():
    record = {"form_type": "1099-DIV", "boxes": {"Box 2a": 2000}, "key_boxes": {GAIN: 1000}, "amount_parts": {GAIN: [2000, -1000]}, "skipped": None}
    assert parse_records._boxes_that_disagree(record) == []


@pytest.mark.parametrize("line, found", [
    ("1a Total ordinary dividends (includes 1b) 5,000.00 6,150.00", [(("DIV", "1a"), 5000)]), ("2a Total capital gain distr. $ 20,000.00 2b Unrecap. gain 0.00", [(("DIV", "2a"), 20000)]),
    ("Box 2a Taxable amount 32,000.00", [(("R", "2a"), 32000)]), ("2b Taxable amount not determined 32,000.00", []), ("2a Taxable amount not determined 5.00", []),
    ("3 Interest on U.S. Savings Bonds and Treas. obligations 12.50", [(("INT", "3"), 12.5)]), ("5 Net benefits (500.00)", [(("SSA", "5"), -500)]),
    ("1 Interest income 2 Early withdrawal penalty 85.00", []), ("1 Interest income\n85.00", []), ("1d Proceeds 1e Cost or other basis\n9,000.00 5,000.00", []),
    ("1 Wages, tips, other compensation 85,000.00 2 Federal income tax withheld 9,400.00", [(("W2", "1"), 85000)]), ("Interest income 90.00", [])])
def test_only_an_amount_behind_its_own_label_is_read(line, found):
    assert source_boxes.captioned(line) == found


# A document, its record, and what the two gates say.

def _files(folder, form, lines, boxes=None, *, year=2025, title=None, **record):
    (folder / "documents").mkdir()
    _document(folder / "documents/form.pdf", title or f"Form {form} - {year}", lines)
    (folder / "taxpayer_profile.json").write_text(json.dumps({"tax_year": 2025}))
    record = {"doc_id": "form", "file": "documents/form.pdf", "form_type": form, "payer": "Synthetic", "person": "primary", "key_boxes": {}, "skipped": None,
              **({"boxes": boxes} if boxes is not None else {}), **record}
    return record


def _stops(folder, record):
    record = {**record, "key_boxes": record["key_boxes"] or {"us_obligation_interest": 0}}  # a record must hold something
    ledger = T.load_ledger({"records": [{key: value for key, value in record.items() if key != "boxes"}]})
    return T.unprinted_amounts(ledger, parse_utils.SourceText(folder), 2025)


@pytest.mark.parametrize("form, line, right, wrong", [
    ("1099-DIV", ("2a Total capital gain distr.", "20,000.00"), {GAIN: 20000}, {}), ("1099-R", ("2a Taxable amount", "32,000.00"), {TAXABLE: 32000}, {TAXABLE: 0}),
    ("SSA-1099", ("5 Net benefits", "24,000.00"), {"ss_benefits": 24000}, {}), ("W-2", ("1 Wages, tips, other compensation", "85,000.00"), {"wages": 85000}, {})])
def test_the_text_holds_a_record_that_kept_no_boxes(tmp_path, form, line, right, wrong):
    record = _files(tmp_path, form, [line, ("More", "1.00")])
    assert not _stops(tmp_path, {**record, "key_boxes": right})[0]
    [said] = _stops(tmp_path, {**record, "key_boxes": wrong})[0]
    category = next(iter(right))
    assert f"beside the box of {category}" in said and "read_by_person" in said
    assert not _stops(tmp_path, {**record, "key_boxes": {category: 0}, "read_by_person": [category]})[0]


def test_interest_of_box_3_without_its_label_is_no_stop(tmp_path):
    record = _files(tmp_path, "1099-INT", [("1 Interest income", "10,000.00"), ("Treasury", "9,900.00")])
    parts = {"amount_parts": {INTEREST: [10000, 9900]}}
    assert _stops(tmp_path, {**record, **parts, "key_boxes": {INTEREST: 19900}})[0]
    assert not _stops(tmp_path, {**record, **parts, "key_boxes": {INTEREST: 19900, "us_obligation_interest": 9900}})[0]


# The year of the form.

@pytest.mark.parametrize("text, years", [
    ("Form 1099-INT - 2025", {2025}), ("2024 Form 1099-INT", {2024}), ("Form W-2 Wage and Tax Statement 2024", {2024}), ("For calendar year 20 24", {2024}),
    ("Northgate 2025 Consolidated Form 1099", {2025}), ("Tax year: 2024", {2024}), ("OMB No. 1545-0112\n2025\nForm 1099-DIV", {2025}), ("Form SSA-1099 2025", {2025}),
    ("Form 1099-INT (Rev. January 2024)", set()), ("Rev. January 2024 Form 1099-INT", set()), ("(Rev. 1-2024) Form 1099-INT", set()), ("$2024 1099-B", set()),
    ("2025 Tax Reporting Statement\nFebruary 14, 2026\nForm 1099-INT", {2025}), ("Feb. 14, 2025\nForm 1099-INT\nFor calendar year 2024", {2024}),
    ("Date acquired 2024-02-01", set()), ("Form 1099-INT 2024.50", set())])
def test_the_year_of_a_form_is_not_any_year_on_it(text, years):
    assert source_boxes.form_years(text) == years


@pytest.mark.parametrize("form, title, boxes, stops", [
    ("1099-INT", "Form 1099-INT - 2024", None, True), ("1099-INT", "Form 1099-INT - 2026", None, True), ("1099-INT", "Form 1099-INT - 2025", None, False),
    ("1099-INT", "Statement", None, False), ("1099-INT", "2025 Form 1099-INT, and 2024 Form 1099-INT beside it", None, False),
    ("1099-INT", "Statement", {"Tax year": "2024"}, True), ("1099-INT", "Statement", {"Tax year": "2025"}, False), ("W-2", "2024 Form W-2", None, True),
    ("Property tax bill", "Tax year 2024", {"Tax year": "2024"}, False)])
def test_income_of_another_year_is_not_taken(tmp_path, form, title, boxes, stops):
    record = _files(tmp_path, form, [("Interest", "20,000.00")], boxes, title=title, key_boxes={"us_obligation_interest": 20000})

    def stopped(**more):
        return bool([line for line in _stops(tmp_path, {**record, **more})[0] if "is a form for" in line]
                    or parse_records._boxes_of_another_sale_or_year({**record, **more}, 2025))
    assert stopped() is stops
    assert not stopped(read_by_person=["tax_year"]) and "the person read the year" in " ".join(_stops(tmp_path, {**record, "read_by_person": ["tax_year"]})[1])


def test_a_state_refund_names_an_earlier_year():
    """Box 3 of a Form 1099-G for 2025 is the year of the refund."""
    assert [source_boxes.its_form_has_a_year(form) for form in ("1099-G", "1099-INT", "W-2", "1098", "SSA-1099", "Consolidated 1099", "Form 5498-SA", "Schedule K-1")] == [
        False, True, True, True, True, True, False, False]


def test_a_record_that_claims_another_year_is_not_active(tmp_path):
    record = _files(tmp_path, "1099-INT", [("Interest", "20,000.00")], title="Statement", key_boxes={"us_obligation_interest": 20000}, source_form={"tax_year": 2024})
    assert "is a form for 2024" in " ".join(_stops(tmp_path, record)[0])


# Each sale of a Form 1099-B.

def _sale(box, proceeds, basis, wash=0, name="lot"):
    return dict(broker_account="main", sale_id=name, box=box, direct=True, proceeds=proceeds, reported_basis=basis, **({"wash_sale": wash} if wash else {}))


COST, TERM, WASH = source_boxes.COST_BOX, source_boxes.TERM_BOX, source_boxes.WASH_BOX


@pytest.mark.parametrize("boxes, sales, wrong", [
    ({}, [_sale("D", 35000, 5000)], []), ({}, [_sale("D", 35000, 35000)], [COST]), ({}, [_sale("D", 35000, 0)], [COST]), ({}, [_sale("A", 35000, 5000)], [TERM]),
    ({"Box 2 Type of gain": "Short-term"}, [_sale("A", 35000, 5000)], []), ({"Box 2 Type of gain": "Short-term"}, [_sale("D", 35000, 5000)], [TERM]),
    # Box 2 comes before the dates: an inherited share is long from the first day.
    ({"Box 2 Type of gain": "", "1b Date acquired": "2025-02-03"}, [_sale("D", 35000, 5000)], [TERM]), ({"1b Date acquired": "2025-02-03"}, [_sale("D", 35000, 5000)], []),
    ({"Box 2 Type of gain": "", "1b Date acquired": "12/03/2024"}, [_sale("A", 35000, 5000)], []), ({"Box 2 Type of gain": "", "1b Date acquired": "12/02/2024"}, [_sale("D", 35000, 5000)], []),
    ({"Box 2 Type of gain": "", "1b Date acquired": "Various"}, [_sale("A", 35000, 5000)], []), ({"1g Wash sale loss disallowed": "300.00"}, [_sale("D", 35000, 5000)], ["box 1g (wash_sale)"]),
    ({"1d Proceeds": "20,000.00", "1d Proceeds (2)": "15,000.00", "1e Cost": "3,000.00", "1e Cost (2)": "2,000.00"}, [_sale("D", 20000, 3000), _sale("D", 15000, 2000, name="b")], []),
    ({"1d Proceeds": "20,000.00", "1d Proceeds (2)": "15,000.00", "1e Cost": "3,000.00", "1e Cost (2)": "2,000.00"}, [_sale("D", 20000, 3000), _sale("D", 15000, 0, name="b")], [COST])])
def test_a_lot_is_that_of_its_boxes(boxes, sales, wrong):
    paper = {"1b Date acquired": "2024-02-01", "1c Date sold": "2025-12-03", "1d Proceeds": "35,000.00", "1e Cost": "5,000.00", "Box 2 Type of gain": "Long-term", **boxes}
    assert source_boxes.lots_beside_labels(sales, paper.items()) == wrong
    record = {"form_type": "1099-B", "boxes": paper, "broker_sales": sales, "key_boxes": {}, "skipped": None}
    assert bool(parse_records._boxes_of_another_sale_or_year(record, 2025)) is bool(wrong)
    assert not parse_records._boxes_of_another_sale_or_year({**record, "read_by_person": ["broker_sales"]}, 2025)


STATEMENT = """2025 Form 1099-B
Gross proceeds 37,000.00 52,400.00
Description, date acquired, date sold 1d Proceeds 1e Cost 1g Wash sale Gain or loss
SHORT-TERM, BASIS REPORTED TO THE IRS (BOX A)
90 sh. Calder Foods, 2025-02-11, 2025-08-19 7,000.00 9,000.00 0.00 -2,000.00
LONG-TERM, BASIS REPORTED TO THE IRS (BOX D)
50 sh. Meridian Industries, 2019-03-04, 2025-06-10 7,500.00 4,500.00 0.00 3,000.00
10 sh. Of an estate, 2025-01-04, 2025-06-10 800.00 700.00 0.00 100.00
12 sh. Stock plan, 2019-03-04, 2025-06-11 600.00 0.00 0.00 600.00
Total long-term 8,900.00 5,200.00 0.00 3,700.00"""


@pytest.mark.parametrize("sale, wrong", [
    (_sale("A", 7000, 9000), []), (_sale("D", 7000, 9000), [TERM]), (_sale("A", 7000, 4500), [COST]), (_sale("A", 7000, 0), [COST]), (_sale("A", 7000, 7000), [COST]),
    (_sale("D", 7500, 4500), []), (_sale("D", 7500, 9000), [COST]), (_sale("D", 7500, 0), [COST]), (_sale("A", 7500, 4500), [TERM]), (_sale("D", 7500, 4500.4), []),
    (_sale("D", 800, 700), []), (_sale("A", 800, 700), [TERM]), (_sale("A", 7000, 2000), [COST]), (_sale("D", 7500, 3000), [COST]), (_sale("D", 600, 0), []), (_sale("D", 8900, 5200), []), (_sale("D", 37000, 1), []), (_sale("E", 7500, 0), []), (_sale("D", 123, 1), [])])
def test_a_lot_is_that_of_its_own_row(sale, wrong):
    """The cost of the next sale is printed too, and 0.00 of the wash sale column is no cost."""
    assert source_boxes.lots_in_text([sale], STATEMENT) == wrong


HEAD = "LONG-TERM, BASIS REPORTED TO THE IRS (BOX D)\n"


@pytest.mark.parametrize("sale, text, wrong", [
    # The gain stands after the cost, whatever its size.
    (_sale("D", 35000, 30000), HEAD + "X 2019-03-04, 2025-06-10 35,000.00 5,000.00 0.00 30,000.00", [COST]), (_sale("D", 35000, 5000), HEAD + "X 2019-03-04, 2025-06-10 35,000.00 5,000.00 0.00 30,000.00", []),
    # A wash sale that the lot lost, in a row or behind the broker's W.
    (_sale("D", 1000, 1500), HEAD + "X 2019-03-04 1,000.00 1,500.00 200.00 -300.00", [WASH]), (_sale("D", 1000, 1500, 200), HEAD + "X 2019-03-04 1,000.00 1,500.00 200.00 -300.00", []),
    (_sale("D", 1000, 1500), HEAD + "X 2019-03-04 1,000.00 1,500.00 200.00 W (500.00)", [WASH]), (_sale("D", 1000, 1500, 200), HEAD + "X 2019-03-04 1,000.00 1,500.00 200.00 W (500.00)", []),
    (_sale("D", 1000, 1500), HEAD + "X 2019-03-04 1,000.00 1,500.00 -500.00\nX 2019-03-04 1,000.00 1,500.00 200.00 -300.00", []),
    # The broker's heading, not a sentence and not the section above.
    (_sale("B", 900, 700), HEAD + "UNDETERMINED TERM TRANSACTIONS FOR NONCOVERED TAX LOTS\nX Various 06/10/25 900.00 700.00 0.00 200.00", []),
    (_sale("A", 900, 700), "Your long-term gains can have a lower rate.\nX 2025-01-04, 2025-06-10 900.00 700.00 0.00 200.00", []),
    (_sale("D", 900, 700), "Your long-term gains can have a lower rate.\nX 2025-01-04, 2025-06-10 900.00 700.00 0.00 200.00", [TERM])])
def test_a_row_is_read_in_its_order(sale, text, wrong):
    assert source_boxes.lots_in_text([sale], text) == wrong


@pytest.mark.parametrize("box, name, amounts, lots, wrong", [
    ("1g", "wash_sale", [300, 0], [0, 0], True), ("1g", "wash_sale", [300, 0], [300, 0], False), ("1e", "reported_basis", [3000, 2000], [3000, 3000], True),
    ("1e", "reported_basis", [3000, 2000, 5000], [3000, 2000], False), ("1e", "reported_basis", [*range(100, 112), sum(range(100, 112))], list(range(100, 112)), False),
    ("1d", "proceeds", [3000, 2000], [3000, 0], True), ("1d", "proceeds", [3000, 2000], [5000, 0], False)])
def test_each_printed_amount_belongs_to_one_lot(box, name, amounts, lots, wrong):
    sales = [{"box": "D", name: lot} for lot in lots]
    assert source_boxes._columns_that_differ(sales, {box: [float(amount) for amount in amounts]}) == ([f"box {box} ({name})"] if wrong else [])


@pytest.mark.parametrize("form, label", [("Consolidated 1099", "1099-B 1g Wash sale"), ("Consolidated 1099 (DIV, INT, MISC, B)", "1g Wash sale loss")])
def test_the_lots_of_a_consolidated_statement_are_compared(form, label):
    record = {"form_type": form, "boxes": {label: "300.00"}, "broker_sales": [_sale("D", 1000, 1500)], "key_boxes": {}, "skipped": None}
    assert WASH in parse_records._boxes_of_another_sale_or_year(record, 2025)[0]
    assert not parse_records._boxes_of_another_sale_or_year({**record, "broker_sales": [_sale("D", 1000, 1500, 300)]}, 2025)


def test_one_printed_cost_is_not_the_cost_of_two_lots():
    sales = [{"box": "A", "reported_basis": 3000}, {"box": "D", "reported_basis": 3000}]
    assert source_boxes._columns_that_differ(sales, {"1e": [3000.0]}) == [COST]


def test_the_sales_that_a_consolidated_record_lost_are_asked_for():
    record = {"form_type": "Consolidated 1099", "boxes": {"1099-B box 1d": "35,000.00"}, "key_boxes": {}, "skipped": None}
    assert "box 1d" in parse_records._boxes_of_another_sale_or_year(record, 2025)[0]


@pytest.mark.parametrize("text, recorded, parts, wrong", [
    ("1 Interest income 500.00\nForm 1099-OID\nX 120.00", 620, [500, 120], []), ("1 Interest income 0.00\nForm 1099-OID\nX 120.00", 120, [120], []),
    ("1 Interest income 500.00\nForm 1099-OID\nX 120.00", 120, [120], [INTEREST]), ("1 Interest income 500.00\n1 Original issue discount 120.00", 620, None, []),
    ("1 Interest income 500.00\n1 Original issue discount 120.00", 500, None, [INTEREST]), ("1 Interest income 500.00\n10 Market discount 30.00", 530, None, []),
    ("1 Interest income 500.00\n10 Market discount 30.00", 500, None, []), ("1 Interest income 500.00", 620, [500, 120], [INTEREST])])
def test_original_issue_discount_is_interest_too(text, recorded, parts, wrong):
    assert source_boxes.income_beside_labels(text, {INTEREST: recorded}, {INTEREST: parts} if parts else {}) == wrong


def test_the_tie_out_reads_the_rows_of_a_statement(tmp_path):
    record = _files(tmp_path, "Consolidated 1099", [("x", "1.00")], key_boxes={"capital_proceeds": 7500}, source_sha256="a" * 64)
    _pages(tmp_path / "documents/form.pdf", ("2025 Form 1099-B", [("LONG-TERM, BASIS REPORTED TO THE IRS (BOX D)",), (
        "50 sh. Meridian, 2019-03-04, 2025-06-10", "7,500.00", "4,500.00", "0.00", "3,000.00"), ("90 sh. Calder, 2019-03-04, 2025-06-10", "8,000.00", "7,000.00", "0.00", "1,000.00")]))
    assert not _stops(tmp_path, {**record, "broker_sales": [_sale("D", 7500, 4500)]})[0]
    [said] = _stops(tmp_path, {**record, "broker_sales": [_sale("D", 7500, 7000)]})[0]
    assert "do not agree with box 1e" in said
    assert not _stops(tmp_path, {**record, "broker_sales": [_sale("D", 7500, 7000)], "read_by_person": ["broker_sales"]})[0]


# Lines 4b and 5b against box 2a.

def _paid(doc="plan", kind="pension", person="primary", facts=None, **boxes):
    """A payment with the code 7 in box 7: no direct rollover."""
    return SimpleNamespace(doc_id=doc, key_boxes=tuple(boxes.items()), skipped=None, retirement_kind=kind, person=person, form_type="1099-R",
                           form_facts={"distribution_code": "7"} if facts is None else facts)


def _row(**changes):
    return {"doc_id": "plan", "taxable": 0, "reason": "rollover", "destination": "traditional_ira", "source_ref": "reviews/plan.md", **changes}


@pytest.mark.parametrize("row, expected, problem", [
    (None, 32000, ""), (_row(), 0, ""), (_row(destination="roth_ira"), None, "goes into a Roth"), (_row(destination=None), None, "needs its destination"),
    (_row(reason="simplified_method", taxable=30500), 30500, ""), (_row(taxable=40001), None, "from 0 to box 1"), (_row(taxable=-1), None, "from 0 to box 1"),
    (_row(taxable=True), None, "from 0 to box 1"), (_row(reason="code G"), None, "reason must be one of"), (_row(source_ref=" "), None, "source_ref"),
    (_row(reason="qcd"), None, "retirement_kind of the record is pension"), (_row(doc_id="other"), None, "no active record")])
def test_the_taxable_part_of_a_payment_is_box_2a_or_has_its_reason(row, expected, problem):
    result = {"retirement_support": {"rows": [row] if row else []}}
    total, problems = ira_basis.taxable_by_document([_paid(retirement_gross=40000, retirement_taxable=32000)], result)
    assert problem in " ".join(problems) and bool(problems) is bool(problem)
    assert expected is None or total == expected


def test_a_number_in_a_document_name_is_not_repeated():
    name = "plan-" + "-".join(("900", "12", "3456"))
    said = [ira_basis.taxable_by_document([_paid(name, retirement_gross=9)], {})[1], ira_basis.taxable_by_document([], {"retirement_support": {"rows": [_row(doc_id=name)]}})[1],
            ira_basis.taxable_by_document([_paid(name, retirement_gross=9)], {"retirement_support": {"rows": [_row(doc_id=name, reason="x")]}})[1],
            [material_evidence._typed_part_problem(material_evidence.RETIREMENT_ITEM, {"retirement_support": {"rows": [_row(doc_id=name)]}}, set())]]
    assert all(lines and name not in " ".join(lines) for lines in said)


def test_a_page_of_many_amounts_is_read_in_time():
    """A page can be made to print any number of amounts. The sums stay few."""
    boxes = [box for box, category in source_boxes.INCOME_BOXES.items() if category == INTEREST]
    many = [(box, float(2 ** power)) for box in boxes for power in range(10)] + [(box, float(amount)) for box in boxes for amount in (1, 2, 3, 3, 5, 6, 8, 9, 11, 14)]
    started = time.perf_counter()
    assert len(source_boxes.income_of(many[:50])[INTEREST]) <= 5000 and len(source_boxes.income_of(many[50:])[INTEREST]) <= 5000
    assert time.perf_counter() - started < 20


def test_a_blank_box_2a_is_worked_out():
    blank = [_paid(retirement_gross=40000)]
    assert "no box 2a" in ira_basis.taxable_by_document(blank, {})[1][0]
    assert ira_basis.taxable_by_document(blank, {"retirement_support": {"rows": [_row(reason="simplified_method", taxable=39000)]}}) == (39000, [])
    assert ira_basis.taxable_by_document([], {}) == (None, [])
    assert "own doc_id" in ira_basis.taxable_by_document(blank, {"retirement_support": {"rows": [_row(), _row()]}})[1][0]


def test_the_ira_worksheets_hold_their_own_documents():
    result = {"form_8606": {"schema": ira_basis.SCHEMA, "taxable_to_1040": 500}}
    paid = [_paid("ira", "traditional_ira", retirement_gross=7000, retirement_taxable=7000), _paid(retirement_gross=100, retirement_taxable=60)]
    assert ira_basis.taxable_by_document(paid, result) == (560, [])
    assert "already hold ira" in ira_basis.taxable_by_document(paid, {**result, "retirement_support": {"rows": [_row(doc_id="ira")]}})[1][0]
    assert ira_basis.taxable_by_document(paid[:1], {})[0] == 7000, "without them box 2a stands"


@pytest.mark.parametrize("line, support, failed", [(32000, [], False), (0, [], True), (40000, [], True), (0, [_row()], False), (32000, [_row()], True)])
def test_the_return_agrees_with_the_documents(line, support, failed):
    ledger = T.load_ledger({"records": [{"doc_id": "plan", "file": "documents/plan.pdf", "form_type": "1099-R", "payer": "Plan", "person": "primary", "skipped": None,
                                         "retirement_kind": "pension", "key_boxes": {GROSS: 40000, TAXABLE: 32000}, "form_facts": {"distribution_code": "7"}}]})
    result = {"form_1040": {"line_5a_pensions": 40000, "line_5b_taxable_pensions": line}, "retirement_support": {"rows": support}}
    assert T.evaluate(ledger, result, ["documents/plan.pdf"]).failed is failed


def test_a_reason_needs_the_review_of_its_paper():
    item = material_evidence.RETIREMENT_ITEM
    result = {"form_1040": {}, "retirement_support": {"rows": [_row()]}}
    assert material_evidence._required_filing_inputs(result, {"filing_status": "Single"}, {}, ledger=[])[item] is True
    assert item not in material_evidence._required_filing_inputs({"form_1040": {}, "retirement_support": {"rows": []}}, {"filing_status": "Single"}, {}, ledger=[])
    assert "for plan has no source_ref" in material_evidence._typed_part_problem(item, result, {"reviews/other.md"})
    assert material_evidence._typed_part_problem(item, result, {"reviews/plan.md"}) == ""


# The second read of a document with a large amount.

DIGEST = "a" * 64


def _twice(second, digest=DIGEST, **changes):
    record = {"doc_id": "w2", "file": "documents/w2.pdf", "form_type": "W-2", "payer": "Employer", "person": "primary", "skipped": None, "source_sha256": DIGEST,
              "key_boxes": {"wages": 101250, "federal_withholding_w2": 9000}, **changes}
    if second is not None:
        record["second_read"] = {"source_sha256": digest, "amounts": second} if isinstance(second, dict) else second
    [loaded] = T.load_ledger({"records": [record]})
    return T.not_read_twice(loaded), T.read_differently(loaded)


BOTH = {"wages": 101250, "federal_withholding_w2": 9000}


@pytest.mark.parametrize("second, changes, missing, differ", [
    (None, {}, list(BOTH), []), ("match", {}, list(BOTH), []), ("mismatch_resolved", {}, list(BOTH), []), (BOTH, {}, [], []),
    ({"wages": 101250}, {}, ["federal_withholding_w2"], []), ({**BOTH, "wages": 110250}, {}, [], ["wages"]), ({**BOTH, "wages": 101250.4}, {}, [], []),
    # An amount that only the second reader saw. A zero is no news.
    ({**BOTH, "dependent_care_benefits": 5000}, {}, [], ["dependent_care_benefits"]), ({**BOTH, "dependent_care_benefits": 0}, {}, [], []),
    # The person read the paper: that decides between two readers, and stands for a second one.
    ({**BOTH, "wages": 110250}, {"read_by_person": ["wages"]}, [], []), (None, {"read_by_person": ["wages"]}, ["federal_withholding_w2"], []),
    (None, {"read_by_person": list(BOTH)}, [], []),
    # Small documents, skipped ones, and one converted to dollars.
    (None, {"key_boxes": {"wages": 9999.99}}, [], []), ({"wages": 5}, {"key_boxes": {"wages": 9000}}, [], ["wages"]), (None, {"key_boxes": {"wages": 10000}}, ["wages"], []),
    (None, {"key_boxes": {}, "skipped": "a copy"}, [], []), (None, {"foreign": True}, list(BOTH), []), ({**BOTH, "wages": 21000}, {"foreign": True}, [], ["wages"]), (BOTH, {"key_boxes": {**BOTH, "ss_wages": 0}}, [], []),
    # A Form W-2c is no exception, and an amount that nobody prints needs no reader. When one reads it, it counts.
    ({"wages": 101250}, {"form_type": "W-2c"}, ["federal_withholding_w2"], []), (BOTH, {"key_boxes": {**BOTH, "qualified_overtime_premium": 3000}}, [], []),
    ({**BOTH, "qualified_overtime_premium": 900}, {"key_boxes": {**BOTH, "qualified_overtime_premium": 3000}}, [], ["qualified_overtime_premium"]),
    # The county bill counts the property tax of Form 1098 box 10.
    ({"mortgage_interest": 19750, "real_estate_taxes": 12400}, {"form_type": "1098", "key_boxes": {"mortgage_interest": 19750}}, [], ["real_estate_taxes"]),
    ({"mortgage_interest": 19750, "real_estate_taxes": 12400}, {"form_type": "1098", "key_boxes": {"mortgage_interest": 19750, "real_estate_taxes": 0},
                                                              "amount_parts": {"real_estate_taxes": [12400, -12400]}}, [], []),
    # The cost of the sales is an amount too.
    ({"capital_proceeds": 95000}, {"form_type": "1099-B", "key_boxes": {"capital_proceeds": 95000}, "broker_sales": [_sale("D", 95000, 90000)]}, ["reported_basis"], []),
    ({"capital_proceeds": 95000, "reported_basis": 40000}, {"form_type": "1099-B", "key_boxes": {"capital_proceeds": 95000}, "broker_sales": [_sale("D", 95000, 90000)]}, [], ["reported_basis"]),
    ({"capital_proceeds": 95000, "reported_basis": 40000}, {"form_type": "1099-B", "key_boxes": {"capital_proceeds": 95000}, "broker_sales": [_sale("D", 95000, 90000)],
                                                           "read_by_person": ["broker_sales"]}, [], []),
    # What comes off the box of interest stands on another paper.
    ({"taxable_interest": 12000}, {"form_type": "1099-INT", "key_boxes": {"taxable_interest": 11000}, "amount_parts": {"taxable_interest": [12000, -1000]}}, [], []),
    ({"taxable_interest": 1000}, {"form_type": "1099-INT", "key_boxes": {"taxable_interest": 11000}, "amount_parts": {"taxable_interest": [12000, -1000]}}, [], ["taxable_interest"])])
def test_two_readers_of_a_large_document(second, changes, missing, differ):
    assert _twice(second, **changes) == (missing, differ)


def test_property_tax_that_the_county_bill_counts_passes_both_checks(tmp_path):
    parts = {"amount_parts": {"real_estate_taxes": [12400, -12400]}, "key_boxes": {"mortgage_interest": 19750, "real_estate_taxes": 0}}
    loan = _files(tmp_path, "1098", [("1 Mortgage interest received", "19,750.00"), ("10 Property tax", "12,400.00")], **parts)
    _document(tmp_path / "documents/bill.pdf", "County tax bill 2025", [("Paid", "12,400.00")])
    bill = {**loan, "doc_id": "bill", "file": "documents/bill.pdf", "form_type": "Property tax bill", "key_boxes": {"real_estate_taxes": 12400}}
    del bill["amount_parts"]
    ledger = T.load_ledger({"records": [loan, bill]})
    assert T.unprinted_amounts(ledger, parse_utils.SourceText(tmp_path), 2025)[0] == []


def test_a_large_business_cost_is_read_twice():
    def costs(second):
        row = types.SimpleNamespace(key_boxes=(), business_costs={"rent": {"amount": 45000}}, broker_sales=None, skipped=None, form_type="Schedule C expenses", read_by_person=(),
                                    source_sha256=DIGEST, second_read=second and {"source_sha256": DIGEST, "amounts": second}, amount_parts=None)
        return T.not_read_twice(row), T.read_differently(row)
    assert costs(None) == (["rent"], []) and costs({"rent": 45000}) == ([], []) and costs({"rent": 4500}) == ([], ["rent"])
    assert T._second_read_problem({"source_sha256": DIGEST, "amounts": {"rent": 9}}, {"rent": {}}) == ""


def test_the_sales_of_a_consolidated_statement_are_no_split_of_its_1099_k():
    boxes = {"form_1099k_box_1a": 500, "self_employment_gross": 500, "capital_proceeds": 40000}
    changes = {"form_type": "Consolidated 1099", "key_boxes": boxes, "business_activity_id": "shop"}
    assert _twice({"form_1099k_box_1a": 500, "capital_proceeds": 240000}, **changes) == ([], ["capital_proceeds"])
    assert _twice(None, **changes)[0] == ["form_1099k_box_1a", "capital_proceeds"]


def test_a_document_that_changed_is_read_again():
    assert _twice(BOTH, digest="b" * 64) == (list(BOTH), [])


@pytest.mark.parametrize("second, says", [
    ("verified", "must be"), ({}, "must be"), ({"amounts": BOTH}, "must be"), ({"source_sha256": DIGEST, "amounts": BOTH, "by": "me"}, "must be"),
    ({"source_sha256": "x", "amounts": BOTH}, "needs the source_sha256"), ({"source_sha256": DIGEST, "amounts": {}}, "needs a number"),
    ({"source_sha256": DIGEST, "amounts": {"wages": "9"}}, "needs a number"), ({"source_sha256": DIGEST, "amounts": {"wages": float("nan")}}, "needs a number"),
    ({"source_sha256": DIGEST, "amounts": {"wages": True}}, "needs a number"), ({"source_sha256": DIGEST, "amounts": {"salary": 9}}, "unknown categories: salary")])
def test_a_second_read_keeps_its_amounts(second, says):
    assert says in T._second_read_problem(second)
    with pytest.raises(T.TieOutError, match="second_read"):
        T.load_ledger({"records": [{"doc_id": "w2", "file": "documents/w2.pdf", "form_type": "W-2", "payer": "E", "person": "primary", "key_boxes": BOTH, "skipped": None,
                                    "second_read": second}]})


@pytest.mark.parametrize("second, failed, advice", [(None, False, True), (BOTH, False, False), ({**BOTH, "wages": 110250}, True, False)])
def test_the_tie_out_stops_when_two_readers_differ(second, failed, advice):
    record = {"doc_id": "w2", "file": "documents/w2.pdf", "form_type": "W-2", "payer": "Employer", "person": "primary", "skipped": None, "source_sha256": DIGEST, "key_boxes": BOTH}
    if second:
        record["second_read"] = {"source_sha256": DIGEST, "amounts": second}
    ledger = T.load_ledger({"records": [record]})
    report = T.evaluate(ledger, {"form_1040": {"line_1a_w2_wages": 101250, "line_25a_w2_withholding": 9000}}, ["documents/w2.pdf"])
    assert any("two readers of the document do not agree on wages" in line for line in report.missing_result_targets) is failed
    assert any("NO second-read" in line for line in report.advisories) is advice
    assert bool(material_evidence._large_amounts_read_once(ledger)) is advice, "the final package stops where the tie-out only advises"


def test_the_share_of_a_1099_k_that_was_business_is_the_answer_of_the_person():
    gross = {"form_1099k_box_1a": 30000, "self_employment_gross": 20000, "personal_1099k": 10000}
    changes = {"form_type": "1099-K", "key_boxes": gross, "business_activity_id": "shop"}
    assert _twice(None, **changes)[0] == ["form_1099k_box_1a"]
    assert _twice({"form_1099k_box_1a": 30000, "self_employment_gross": 30000}, **changes) == ([], [])



# What comes off an income.

def _less(amount, reason="nominee", category=INTEREST, **proof):
    return {category: [{"amount": amount, "reason": reason, **(proof or {"confirmed_by_person": True})}]}


def _bank(name="bank", interest=40000, parts=None, taken=None, category=INTEREST, **changes):
    more = {"amount_parts": {category: parts}} if parts else {}
    return {"doc_id": name, "file": f"documents/{name}.pdf", "form_type": "1099-INT", "payer": name, "person": "primary", "skipped": None, "source_sha256": DIGEST,
            "key_boxes": {category: interest}, **more, **({"taken_off": taken} if taken else {}), **changes}


PAY = {"doc_id": "pay", "file": "documents/pay.pdf", "form_type": "W-2", "payer": "Employer", "person": "primary", "skipped": None, "key_boxes": {"federal_withholding_w2": 30000}}


@pytest.fixture
def papers(tmp_path):
    """The bank prints 40,000 of interest and a bond premium of 250, the broker the same 40,000, the job 30,000 of tax, and the owner's form 9,000."""
    (tmp_path / "documents").mkdir()
    for name, title, lines in (("bank", "Form 1099-INT", [("Interest", "40,000.00"), ("Bond premium", "250.00")]), ("broker", "Form 1099-INT", [("Interest", "40,000.00")]),
                               ("pay", "Form W-2", [("Federal tax", "30,000.00")]), ("cents", "Form 1099-INT", [("Interest", "40,000.37")]),
                               ("two", "Form 1099-INT", [("Interest", "25,000.00"), ("Treasury interest", "15,000.00"), ("Total", "40,000.00")]), ("owner", "Form 1099-INT to the owner", [("Interest", "9,000.00")])):
        _document(tmp_path / f"documents/{name}.pdf", title, lines)

    def review(*records):
        return T.unprinted_amounts(T.load_ledger({"records": list(records)}), parse_utils.SourceText(tmp_path))
    return review


OWNER = _bank("owner", key_boxes={}, skipped="the form that the person gave to the owner of the money")


@pytest.mark.parametrize("record, others, problem", [
    (_bank(interest=0, parts=[40000, -40000]), [], "without a reason"), (_bank(interest=10000, parts=[40000, -30000]), [PAY], "without a reason"),
    (_bank(interest=39000, parts=[40000, -500, -500], taken=_less(500)), [], "without a reason"),
    # The paper must print the adjustment, and not as a box that has its own meaning.
    (_bank(interest=39750, parts=[40000, -250], taken=_less(250, "bond_premium", doc_id="bank")), [], ""), (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, doc_id="bank")), [], "is the box itself"),
    # Its whole dollars, its total and its copy are the box too.
    (_bank("cents", .37, [40000.37, -40000], _less(40000, doc_id="cents")), [], "is the box itself"), (_bank("two", 0, [25000, 15000, -40000], _less(40000, doc_id="two")), [], "is the box itself"),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, doc_id="broker")), [_bank("broker", key_boxes={}, skipped="a copy of the same form")], "is the box itself"),
    (_bank("two", 15000, [25000, 15000, -25000], _less(25000, doc_id="two")), [], "is the box itself"),
    (_bank(interest=10000, parts=[40000, -30000], taken=_less(30000, doc_id="pay")), [PAY], "another box"), (_bank(interest=31000, parts=[40000, -9000], taken=_less(9000, doc_id="owner")), [OWNER], ""),
    (_bank(interest=31000, parts=[40000, -9000], taken=_less(9000, doc_id="nobody")), [], "not in the ledger"), (_bank(interest=39999, parts=[40000, -1], taken=_less(1, doc_id="bank")), [], "does not print"),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000)), [], ""),
    # Another record counts it: the same amount, in the same category, and once.
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="broker")), [_bank("broker", payer="Bank")], ""),
    # Two payers with an equal amount are two payments, unless the person says otherwise.
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="broker")), [_bank("broker")], "different payers"),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="broker", confirmed_by_person=True)), [_bank("broker")], ""),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="bank")), [], "count its own amount"),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="broker")), [], "names has no"),
    (_bank(interest=10000, parts=[40000, -30000], taken=_less(30000, "counted_in", doc_id="pay")), [PAY], "names has no"),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="broker")), [_bank("broker", skipped="a copy", key_boxes={})], "names has no"),
    (_bank(interest=0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="broker")),
     [_bank("broker", 0, parts=[40000, -40000], taken=_less(40000, "counted_in", doc_id="bank"))], "names has no"),
    (_bank(interest=39750, parts=[40000, -250], taken=_less(250, "counted_in", doc_id="broker")), [_bank("broker")], "another amount"),
    (_bank(interest=0, parts=[40000, -20000, -20000], taken={INTEREST: 2 * _less(20000, "counted_in", doc_id="broker")[INTEREST]}),
     [_bank("broker", 20000, read_by_person=[INTEREST])], "counts less")])
def test_an_income_is_less_than_its_box_only_for_a_reason(papers, record, others, problem):
    """40,000 of interest less 40,000 gave a refund of 7,813 where 1,787 was due: the box itself was the proof."""
    stops, notes = papers(record, *others)
    said = " ".join(line for line in stops if record["file"] in line)
    assert problem in said and bool(said) is bool(problem), stops
    assert problem or any("was taken off" in line for line in notes)
    assert "40000" not in said + " ".join(notes) and "40,000" not in said + " ".join(notes)


def test_a_deduction_can_be_less_than_its_box_without_a_reason():
    """Less of a deduction or of tax withheld is more tax. An income that this list does not know needs a reason."""
    assert not any(map(T._less_is_less_tax, ("iso_bargain", "collectibles_long_term_gain", "qtp_earnings", "real_estate_taxes", "federal_withholding_1099", "hsa_contributions", "foreign_tax_paid", "rent of the shop")))
    assert all(map(T._less_is_less_tax, {*source_boxes.INCOME_BOXES.values(), "self_employment_gross", "capital_proceeds", "hsa_distributions"} - {"qualified_dividends"}))
    assert T._LESS_IS_NOT_LESS_TAX <= T._ALL_CATEGORIES


@pytest.mark.parametrize("taken, says", [
    ([], "an object of lists"), ({"wages": {}}, "a list of rows"), ({"real_estate_taxes": []}, "a category of income"), ({"salary": []}, "a category of income"),
    ({INTEREST: [{"amount": 250, "reason": "nominee"}]}, "either doc_id"), ({INTEREST: [{"amount": 250, "reason": "nominee", "doc_id": "a", "confirmed_by_person": True}]}, "either doc_id"),
    ({INTEREST: [{"amount": 250, "reason": "counted_in", "doc_id": "a", "confirmed_by_person": "yes"}]}, "is true, or"),
    (_less(250, "a mistake"), "must be one of"), (_less(250, ["nominee"]), "must be one of"), (_less(250, confirmed_by_person="yes"), "is true, or"), (_less(250, "counted_in"), "needs the doc_id"),
    (_less(250, doc_id=7), "must be a string"), (_less("250"), "more than zero"), (_less(-250), "more than zero"), (_less(float("nan")), "more than zero"), (_less(300), "with a minus"), (_less(10 ** 400), "amount of money"),
    ({INTEREST: 2 * _less(250)[INTEREST]}, "with a minus"), (_less(250, category="ordinary_dividends"), "with a minus")])
def test_a_reason_has_its_form(taken, says):
    with pytest.raises(T.TieOutError, match=says):
        T.load_ledger({"records": [_bank(interest=39750, parts=[40000, -250], taken_off=taken)]})


def test_only_interest_and_dividends_have_a_nominee():
    assert T.load_ledger({"records": [_bank(interest=750, parts=[1000, -250], taken=_less(250, category=GAIN), category=GAIN)]})
    with pytest.raises(T.TieOutError, match="must be one of counted_in"):
        T.load_ledger({"records": [_bank(interest=750, parts=[1000, -250], taken=_less(250, category="wages"), category="wages")]})


def test_shares_of_one_box_add_up_to_it(papers):
    """Two parts of a box prove each other only when together they are the box."""
    shares = {INTEREST: 10000, "ordinary_dividends": 30000}
    parts = {INTEREST: [40000, -30000], "ordinary_dividends": [40000, -10000]}
    assert not papers(_bank(key_boxes=shares, amount_parts=parts))[0]
    assert "without a reason" in papers(_bank(key_boxes=shares, amount_parts={INTEREST: parts[INTEREST]}, read_by_person=["ordinary_dividends"]))[0][0]
    # Two boxes in one file, and one of them is shared.
    both = {INTEREST: 49000, "ordinary_dividends": 31000}
    assert not papers(_bank(key_boxes=both, amount_parts={INTEREST: [40000, 40000, -31000], "ordinary_dividends": [40000, -9000]}))[0]
    # 40,000 less 40,000 beside another 0 is no share.
    nothing = dict.fromkeys(shares, 0)
    assert len(papers(_bank(key_boxes=nothing, amount_parts=dict.fromkeys(shares, [40000, -40000])))[0]) == 2


@pytest.mark.parametrize("parts, missing", [([40000, -40000], [INTEREST]), ([40000, -31000], [INTEREST]), ([9000, -9000], []), ([6000, 6000, -5000], [INTEREST]), ([6000, 3000], [])])
def test_the_box_needs_a_second_reader_and_not_what_is_left_of_it(parts, missing):
    [record] = T.load_ledger({"records": [_bank(interest=sum(parts), parts=parts, taken=None)]})
    assert T.not_read_twice(record) == missing


# The year of a Form 1099-G.

BENEFIT, REFUND = {"unemployment_compensation": 20000}, {"state_refund_1099g": 900}


@pytest.mark.parametrize("text, key_boxes, years", [
    ("2024 Form 1099-G", BENEFIT, {2024}), ("2024 Form 1099G", BENEFIT, {2024}), ("Form 1099G 2024", BENEFIT, {2024}), ("Form 1099G 2024", REFUND, set()), ("Form 1099-G 2024", BENEFIT, {2024}), ("Form 1099-G (Rev. March 2024) For calendar year 2025", BENEFIT, {2025}),
    ("Form 1099-G For calendar year 2024", REFUND, {2024}),  # paid in 2024: no income of 2025
    ("Form 1099-G 3 Box 2 amount is for tax year 2024", {**BENEFIT, **REFUND}, set()), ("Form 1099-G tax year 2024", REFUND, set()), ("Form 1099-G 2024", REFUND, set())])
def test_the_year_of_a_1099_g_is_not_that_of_its_refund(text, key_boxes, years):
    assert source_boxes.years_of_1099_g(text, key_boxes) == years


@pytest.mark.parametrize("label, key_boxes, years", [
    ("Calendar year", BENEFIT, {2024}), ("Calendar year", REFUND, {2024}), ("Tax year", BENEFIT, {2024}), ("Tax year", REFUND, set()), ("Tax year", {**BENEFIT, **REFUND}, set()),
    ("Box 3 tax year", BENEFIT, set()), ("3 Tax year", BENEFIT, set()), ("Tax year", {**BENEFIT, "state_refund_1099g": 0}, {2024})])
def test_the_year_beside_a_label_of_a_1099_g(label, key_boxes, years):
    assert source_boxes.years_beside_1099_g({label: "2024", "Box 1": "2024"}, key_boxes) == years


@pytest.mark.parametrize("title, boxes, stops", [
    ("2024 Form 1099-G", None, True), ("2026 Form 1099-G", None, True), ("2025 Form 1099-G", None, False), ("Statement", {"Calendar year": "2024"}, True), ("Statement", {"Calendar year": "2025"}, False)])
def test_unemployment_of_another_year_is_not_taken(tmp_path, title, boxes, stops):
    """20,000 of 2024 was taxed in 2025: the whole form was left out of the check for its box 3."""
    benefits = dict(tax_year=2025, form_revision="03/2024", box_1=20000, box_10=None, unemployment_repaid=0, unemployment_contribution_reduction=0, reviewed=True, family_programs=[])
    record = _files(tmp_path, "1099-G", [("Paid", "20,000.00")], boxes, title=title, key_boxes={**BENEFIT, "government_family_leave": 0}, government_benefits=benefits)

    def stopped(**more):
        return bool([line for line in _stops(tmp_path, {**record, **more})[0] if "is a form for" in line]
                    or parse_records._boxes_of_another_sale_or_year({**record, **more}, 2025))
    assert stopped() is stops and not stopped(read_by_person=["tax_year"])


# Two sales with equal proceeds.

TWINS = "Description Proceeds Cost Gain\nX Short-term 2025-02-03 2025-12-03 35,000.00 5,000.00 30,000.00\nY Long-term 2024-02-01 2025-12-03 35,000.00 30,000.00 5,000.00"


@pytest.mark.parametrize("lots, wrong", [
    ("A 5000 D 30000", []), ("D 30000 A 5000", []), ("A 30000 D 5000", [TERM]), ("D 5000 A 30000", [TERM]), ("D 5000 D 30000", [TERM]), ("A 5000 A 30000", [TERM]), ("A 5000 D 30000 D 30000", []),
    # The first sale stands twice, and the other is lost.
    ("A 5000 A 5000", [COST]), ("D 30000 D 30000", [COST]), ("A 5000", []), ("A 5000 D 5005", [COST])])
def test_each_sale_has_a_row_of_its_own(lots, wrong):
    """Any cost and any term of a row with the same proceeds passed: 30,000 of short-term gain became long-term."""
    words = lots.split()
    sales = [_sale(box, 35000, int(cost), name=str(number)) for number, (box, cost) in enumerate(zip(words[::2], words[1::2], strict=True))]
    assert source_boxes.lots_in_text(sales, TWINS) == wrong


def test_a_statement_with_fewer_rows_than_sales_holds_each_to_its_row():
    """A row that the reader of the text cannot see is no mistake of the record, and thousands of equal sales are still read in time."""
    one = "\n".join(TWINS.splitlines()[:2])
    assert source_boxes.lots_in_text([_sale("A", 35000, 5000), _sale("A", 35000, 5000, name="b")], one) == []
    twice = TWINS + "\n" + TWINS.replace("Short-term ", "").replace("Long-term ", "")
    right, lost = [_sale("A", 35000, 5000), _sale("D", 35000, 30000, name="b")], [_sale("D", 35000, 30000), _sale("D", 35000, 30000, name="b")]
    for text in (twice, TWINS + "\n" + TWINS):  # each sale stands twice, so its second copy is no second sale
        assert source_boxes.lots_in_text(right, text) == [] and source_boxes.lots_in_text(lost, text) == [COST]
    zeros = TWINS + "\n" + TWINS.replace("5,000.00 30", "5,000.00 0.00 30").replace("30,000.00 5", "30,000.00 0.00 5")  # Form 8949 has a column for the wash sale
    assert source_boxes.lots_in_text(right, zeros) == [] and source_boxes.lots_in_text(lost, zeros) == [COST]
    # Four real sales are not two that are printed twice.
    assert source_boxes.lots_in_text([*right, *right], TWINS + "\n" + TWINS) == [] and source_boxes.lots_in_text([*right, *lost], TWINS + "\n" + TWINS) == [COST]
    # Equal in every amount, and not in the term.
    alike = TWINS.replace(" 5,000.00 30,000.00", " 30,000.00 5,000.00")
    pair = [_sale("A", 35000, 30000), _sale("D", 35000, 30000, name="b")]
    for text in (alike, alike + "\n" + alike):
        assert source_boxes.lots_in_text(pair, text) == [] and source_boxes.lots_in_text(lost, text)
    many = [_sale("A", 10, 9, name=str(number)) for number in range(1500)]
    started = time.perf_counter()
    assert source_boxes.lots_in_text(many, "\n".join(["X Short-term 2025-02-03 2025-12-03 10.00 9.00 1.00"] * 1500)) == []
    assert time.perf_counter() - started < 20


@pytest.mark.parametrize("whole, part", [("ordinary_dividends", "qbi_dividends"), (INTEREST, "us_obligation_interest"), ("ordinary_dividends", "fund_ordinary_dividends"),
                                         ("self_employment_gross", "federal_withholding_1099"), (GAIN, "unrecaptured_section_1250_gain")])
def test_a_part_of_a_box_is_no_share_beside_it(papers, whole, part):
    """REIT dividends of 10,000 are inside the ordinary ones. As a share they took 10,000 off, and no line said so."""
    record = _bank(key_boxes={whole: 30000, part: 10000}, amount_parts={whole: [40000, -10000], part: [40000, -30000]})
    assert any(f"something off {whole}" in line for line in papers(record)[0])


def test_social_security_paid_back_comes_off(papers):
    """Two forms in one file, and one of them has box 5 below zero. The box itself and the tax withheld do not."""
    def said(amount, **more):
        return papers(_bank("bank", form_type="SSA-1099", key_boxes={"ss_benefits": 40000 - amount, **more}, amount_parts={"ss_benefits": [40000, -amount]}))[0]
    assert not said(250) and "no box 5 below zero" in said(40000)[0] and "no box 5 below zero" in said(250, federal_withholding_1099=250)[0] and said(300)


def test_business_income_goes_through_the_book(papers):
    """Two payments of 40,000 became one when the Form 1099-NEC was "counted in" the Form 1099-K."""
    gross = "self_employment_gross"
    record = _bank(interest=0, parts=[40000, -40000], category=gross, taken=_less(40000, "counted_in", gross, doc_id="broker"))
    assert "receipt-level book" in papers(record, _bank("broker", category=gross))[0][0]


def test_california_reads_the_premium_of_a_municipal_bond_too():
    bonds = {"tax_exempt_interest": 39750, "municipal_interest": 39750}
    rows = {name: _less(250, "bond_premium", doc_id="bank")[INTEREST] for name in bonds}
    assert T.load_ledger({"records": [_bank(key_boxes=bonds, amount_parts=dict.fromkeys(bonds, [40000, -250]), taken_off=rows)]})


@pytest.mark.parametrize("read, same", [(40000, True), (0, False), (39999.5, True)])
def test_the_second_reader_reads_the_box(read, same):
    """A reader who saw no interest confirmed a box of 40,000 that was all taken off."""
    [record] = T.load_ledger({"records": [_bank(interest=0, parts=[40000, -40000], taken=_less(40000), second_read={"source_sha256": DIGEST, "amounts": {INTEREST: read}})]})
    assert bool(T.read_differently(record)) is not same


def test_pay_that_another_sheet_counts_agrees_with_its_box():
    """The sheet of a second state repeats box 1."""
    sheet = {"form_type": "W-2", "boxes": {"1": "60,000.00"}, "key_boxes": {"wages": 0}, "amount_parts": {"wages": [60000, -60000]}, "skipped": None}
    assert parse_records._boxes_that_disagree(sheet) == ["wages"]
    assert not parse_records._boxes_that_disagree({**sheet, "taken_off": _less(60000, "counted_in", "wages", doc_id="w2")})


# What a retirement payment can leave out of income.

def _less_taxed(reason, taxable=0, kind="traditional_ira", dob="1950-03-31", gross=40000, person="primary", law=None, box_2a=True, code="7", **row):
    boxes = {"retirement_gross": gross, **({"retirement_taxable": gross if box_2a is True else box_2a} if box_2a is not False else {})}
    result = {"meta": {"tax_year": 2025}, "retirement_support": {"rows": [_row(reason=reason, taxable=taxable, destination=None, **row)]}}
    return ira_basis.taxable_by_document([_paid("plan", kind, person, {"distribution_code": code}, **boxes)], result, {"primary": {"dob": dob}, "spouse": {"dob": "1980-01-01"}}, law)[1]


@pytest.mark.parametrize("change, problem", [
    ({}, ""), ({"kind": "inherited_ira"}, ""), ({"kind": "pension"}, "retirement_kind of the record is pension"), ({"kind": None}, "is blank"), ({"paid_on": None}, "needs paid_on"),
    ({"paid_on": "spring"}, "needs paid_on"), ({"paid_on": "2024-12-31"}, "a date in 2025"), ({"dob": None}, "primary.dob"), ({"dob": "1963-06-07"}, "not 70 and a half"),
    # 70 and a half comes six months after the 70th birthday, on the last day of a shorter month.
    ({"dob": "1955-03-01"}, ""), ({"dob": "1955-03-02"}, "not 70 and a half"), ({"dob": "1954-08-31", "paid_on": "2025-02-28"}, ""), ({"dob": "1954-08-31", "paid_on": "2025-02-27"}, "not 70 and a half"),
    ({"dob": "1955-03-31", "paid_on": "2025-09-29"}, "not 70 and a half"), ({"dob": "1955-03-31", "paid_on": "2025-09-30"}, ""), ({"person": "spouse"}, "not 70 and a half"), ({"person": "joint"}, "primary or spouse.dob"),
    ({"kind": "pension", "dob": None, "paid_on": None, "taxable": 40000}, "")])
def test_a_payment_to_charity_needs_the_age_of_its_owner(change, problem):
    """A person of 62 gave 40,000 from an IRA, and the return left it out of income."""
    said = " ".join(_less_taxed("qcd", **{"paid_on": "2025-09-01", **change}))
    assert problem in said and bool(said) is bool(problem), said


@pytest.mark.parametrize("gross, limit, problem", [
    (100000, None, ""), (100500, None, "fetch federal.qualified_charitable_distribution.annual_limit"), (108000, 108000, ""), (108500, 108000, "over 108,000"), (100000, 5, "")])
def test_payments_to_charity_have_a_yearly_limit(gross, limit, problem):
    said = " ".join(_less_taxed("qcd", gross=gross, paid_on="2025-09-01", law={"federal": {"qualified_charitable_distribution": {"annual_limit": limit}}}))
    assert problem in said and bool(said) is bool(problem), said


@pytest.mark.parametrize("change, problem", [
    ({"taxable": 37000}, ""), ({"taxable": 28000}, "at most 3,000"), ({"taxable": 37000, "kind": "traditional_ira"}, "belongs to a payment of pension"), ({"taxable": 37000, "kind": None}, "is blank"),
    # Box 2a already leaves out the own money of the person.
    ({"taxable": 31000, "box_2a": 34000}, ""), ({"taxable": 30000, "box_2a": 34000}, "at most 3,000"), ({"taxable": 36000, "box_2a": False}, "at most 3,000")])
def test_health_premiums_of_a_retired_officer_have_their_limit(change, problem):
    """IRC 402(l): 3,000 a year, from a plan of the employer. 12,000 passed."""
    said = " ".join(_less_taxed("insurance_premiums", **{"kind": "pension", **change}))
    assert problem in said and bool(said) is bool(problem), said


def test_the_limit_of_health_premiums_is_that_of_a_person():
    def said(*people):
        paid = [_paid(str(number), "pension", who, retirement_gross=9000, retirement_taxable=9000) for number, who in enumerate(people)]
        rows = [_row(doc_id=record.doc_id, reason="insurance_premiums", taxable=6000) for record in paid]
        return ira_basis.taxable_by_document(paid, {"meta": {"filing_status": "MFJ"}, "retirement_support": {"rows": rows}})
    assert said("primary", "spouse") == (12000, []) and "at most 3,000" in said("primary", "primary")[1][0]


@pytest.mark.parametrize("reason, kind, problem", [
    ("simplified_method", "traditional_ira", True), ("simplified_method", "pension", False), ("qualified_roth", "traditional_ira", True), ("qualified_roth", "roth_ira", False),
    ("qualified_roth", "pension", False), ("after_tax_money", "traditional_ira", False), ("simplified_method", None, False)])
def test_a_reason_belongs_to_its_kind_of_account(reason, kind, problem):
    assert bool(_less_taxed(reason, kind=kind, code="Q" if reason == "qualified_roth" else "7")) is problem


def test_the_worksheets_of_form_8606_share_the_limit_of_charity():
    row = {"doc_id": "ira", "excluded": 120000, "exclusion_reason": "qcd"}
    sheet = {"schema": ira_basis.SCHEMA, "taxable_to_1040": 0, "by_taxpayer": {"primary": {"inputs": {"distributions": [row]}}}}
    assert "over 100,000" in ira_basis.taxable_by_document([], {"form_8606": sheet})[1][0]


def test_a_payment_that_is_taxed_less_than_its_form_is_disclosed():
    paid = [_paid(retirement_gross=40000, retirement_taxable=32000), _paid("ira", "traditional_ira", retirement_gross=10, retirement_taxable=10)]
    result = {"retirement_support": {"rows": [_row(), _row(doc_id="ira", taxable=10)]}}
    [note] = ira_basis.retirement_notes(paid, result)
    assert "plan: less is taxed" in note and "moved to an account of the same tax kind" in note and "reviews/plan.md" in note
    assert ira_basis.retirement_notes(paid, {}) == []


@pytest.mark.parametrize("lines, total", [
    ({"line_4a_ira_distributions": 0, "line_4b_taxable_ira": 20000}, 20000), ({"line_4a_ira_distributions": None, "line_4b_taxable_ira": 20000}, 20000),
    ({"line_5a_pensions": 0, "line_5b_taxable_pensions": 20000}, 20000), ({"line_5a_pensions": 40000, "line_5b_taxable_pensions": 15000}, 40000),
    ({"line_4b_taxable_ira": 20000, "line_5a_pensions": 7000, "line_5b_taxable_pensions": 0}, 27000), ({"line_4a_ira_distributions": 0}, 0)])
def test_a_blank_line_4a_or_5a_means_that_all_is_taxable(lines, total):
    """The instructions of Form 1040 leave it blank then, and a correct return was refused."""
    assert T._result_total({"form_1040": lines}, GROSS) == total


def test_the_worksheets_say_what_they_leave_out():
    sheet = {"schema": ira_basis.SCHEMA, "by_taxpayer": {"primary": {"inputs": {"distributions": [{"doc_id": "ira", "excluded": 8000, "exclusion_reason": "hsa_funding"}, {"excluded": 0}]}}}}
    [note] = ira_basis.retirement_notes([], {"form_8606": sheet})
    assert "ira: Form 8606 leaves an amount out" in note and "hsa funding" in note


@pytest.mark.parametrize("part", [{}, [], {"inputs": None}, {"inputs": {"distributions": 5}}, {"inputs": {"distributions": ["x", {"excluded": "8"}]}}])
def test_a_broken_worksheet_is_no_crash(part):
    result = {"form_8606": {"schema": ira_basis.SCHEMA, "by_taxpayer": {"primary": part}}}
    assert ira_basis.retirement_notes([], result) == [] and ira_basis._limits_of_a_person([], result, {}) == []


@pytest.mark.parametrize("row, stops", [({"line": "20", "amount": 8000}, True), ({"line": "Line 20", "amount": 100, "person": "primary"}, True), ({"line": "20", "amount": 8000, "person": "spouse"}, False),
                                        ({"line": "20", "amount": 0}, False), ({"line": "21", "amount": 900}, False)])
def test_a_deduction_makes_a_payment_to_charity_smaller(row, stops):
    """IRC 408(d)(8)(A). An IRA deduction of 8,000 and a payment of 8,000 to a charity lowered the income by 16,000."""
    paid = [_paid(kind="traditional_ira", retirement_gross=8000, retirement_taxable=8000)]
    result = {"meta": {"filing_status": "MFJ"}, "retirement_support": {"rows": [_row(reason="qcd", taxable=0)]}, "schedule_1_support": {"rows": [row]}}
    assert bool(ira_basis._limits_of_a_person(paid, result, {})) is stops


def test_the_premium_limit_needs_the_person_on_a_joint_return():
    paid = [_paid("a", "pension", "primary", retirement_gross=9000), _paid("b", "pension", "joint", retirement_gross=9000)]
    result = {"retirement_support": {"rows": [_row(doc_id=name, reason="insurance_premiums", taxable=6000) for name in "ab"]}}
    assert "at most 3,000" in ira_basis._limits_of_a_person(paid, result, {})[0], "one person, whatever the record says"
    assert "record whose pension" in ira_basis._limits_of_a_person(paid, {**result, "meta": {"filing_status": "MFJ"}}, {})[0]


# The ninth review: what an equal or a printed amount does not prove.

@pytest.mark.parametrize("reason, text, lines", [
    ("bond_premium", "11 Bond premium 250.00", 1), ("bond_premium", "Account closing value 250.00", 0), ("bond_premium", "Bond premium 0.00\nAccount closing value 250.00", 0),
    # The form prints its amounts under a row of labels, and a broker prints a column.
    ("bond_premium", "11 Bond premium 12 Bond premium on Treasury obligations\n$ 250.00 $ 0.00", 1), ("bond_premium", "Security Interest Bond premium\nXYZ Corp 1,000.00 250.00", 1),
    ("bond_premium", "11 Bond premium\n250.00", 1), ("bond_premium", "Bond premium\nMarket value\n250.00", 0), ("bond_premium", "Bond premium\nMarket value 250.00", 0),
    ("bond_premium", "Bond premium 250.00\nBond premium 250.00", 1), ("bond_premium", "Bond premium A 250.00\nBond premium B 250.00", 2),
    ("accrued_interest", "Accrued interest paid 250.00", 1), ("oid_adjustment", "Acquisition premium 250.00", 1), ("held_too_short", "Nonqualified dividends 250.00", 1),
    ("reported_before", "Interest reported in earlier years 250.00", 1), ("in_wages", "Dividends on restricted stock 250.00", 1), ("nominee", "Market value 250.00", 0),
    # Other boxes of the form never lower the taxable interest.
    ("bond_premium", "13 Bond premium on tax-exempt bond 250.00", 0), ("oid_adjustment", "10 Market discount 250.00", 0), ("nominee", "2 Early withdrawal penalty 250.00", 0), ("oid_adjustment", "Original issue discount 250.00", 1),
    ("accrued_interest", "1f Accrued market discount 250.00", 0), ("bond_premium", "Tax-exempt bond premium 250.00", 0), ("bond_premium", "Bond premium, tax-exempt 250.00", 0),
    # The word of the income itself is no reason, and a table ends at the next heading.
    ("nominee", "Interest checking 250.00", 0), ("nominee", "Interest of the other owner 250.00", 1), ("reported_before", "Interest reported to the IRS 250.00", 0), ("in_wages", "Ordinary dividends 250.00", 0),
    ("bond_premium", "Bond premium\nAccount value 280.00 250.00", 0), ("bond_premium", "Security Interest Bond premium\nXYZ Corp 10.00 5.00\nYour account\nValue 280.00 250.00", 0)])
def test_the_label_of_an_amount_names_the_reason(reason, text, lines):
    assert T._lines_with_the_reason(reason, 250, text) == lines
    assert T._lines_with_the_reason("nominee", 250, "Interest 250.00", True) == 1 and T._lines_with_the_reason("bond_premium", 250, "Interest 250.00", True) == 0
    assert T._lines_with_the_reason("nominee", 250, "9 Specified private activity bond interest 250.00", True) == 0
    assert T._lines_with_the_reason("bond_premium", 250, "13 Bond premium on tax-exempt bond 250.00", taxable=False) == 1
    assert T._LABEL_OF_A_REASON.keys() == {name for names in T._TAKEN_OFF_REASONS.values() for name in names}


def _paper(tmp_path, name, *lines, title="Form 1099-INT"):
    (tmp_path / "documents").mkdir(exist_ok=True)
    _document(tmp_path / f"documents/{name}.pdf", title, list(lines))


def _said_of(tmp_path, *records):
    return " ".join(T.unprinted_amounts(T.load_ledger({"records": list(records)}), parse_utils.SourceText(tmp_path))[0])


def test_one_bond_premium_comes_off_once(tmp_path):
    """A premium of 12,000 came off three times, and the closing value of the account came off as one."""
    _paper(tmp_path, "bank", ("Interest", "40,000.00"), ("Bond premium", "12,000.00"), ("Account closing value", "30,000.00"))
    for parts, problem in (((12000,), ""), ((12000, 12000), "fewer rows"), ((30000,), "not as bond premium")):
        taken = {INTEREST: [{"amount": part, "reason": "bond_premium", "doc_id": "bank"} for part in parts]}
        said = _said_of(tmp_path, _bank(interest=40000 - sum(parts), parts=[40000, *(-part for part in parts)], taken=taken))
        assert problem in said and bool(said) is bool(problem), said


@pytest.mark.parametrize("here, there, payer, problem", [
    ([], [], "Bank", ""), ([], [], "Broker", "different payers"), ([], [("Fund", "North Bond Fund")], "Broker", ""), ([("Broker", "Eastside Brokerage")], [], "Eastside", ""),
    ([("Account", "1111-2222")], [("Account number", "3333-4444")], "North Fund", "different accounts"), ([("Account", "1111-2222")], [("Account number", "XXXX-2222")], "North Fund", ""),
    ([("Account", "Alpha")], [("Account closing value", "30.00")], "North Fund", ""),
    ([("Paid", "2025-04-01")], [("Paid", "2025-08-05")], "North Fund", "different days"), ([("Paid", "2025-04-01")], [("Paid on", "04/01/2025")], "North Fund", "")])
def test_two_papers_count_the_same_money_only_with_a_link(tmp_path, here, there, payer, problem):
    """Two payers paid 20,000 each, and the second payment was taken off as a copy of the first."""
    _paper(tmp_path, "bank", ("Interest", "20,000.00"), *here)
    _paper(tmp_path, "broker", ("Interest", "20,000.00"), *there)
    mine = "Bank" if payer == "Bank" else "North Trust"
    said = _said_of(tmp_path, _bank(interest=0, parts=[20000, -20000], taken=_less(20000, "counted_in", doc_id="broker"), payer=mine), _bank("broker", 20000, payer=payer))
    assert problem in said and bool(said) is bool(problem), said


@pytest.mark.parametrize("category, days, taken, problem", [
    ("qualified_dividends", 10, None, ""), ("qualified_dividends", 60, None, ""), ("qualified_dividends", 61, None, "without a reason"), ("qualified_dividends", None, None, "without a reason"),
    ("qbi_dividends", 45, None, ""), ("qbi_dividends", 46, None, "without a reason"), ("qualified_dividends", None, {}, ""),
    ("qualified_dividends", 10, {"doc_id": "fund"}, ""), ("qualified_dividends", 121, {"doc_id": "fund"}, "is the box itself")])
def test_dividends_lose_the_lower_rate_only_for_a_reason(tmp_path, category, days, taken, problem):
    """40,000 of qualified dividends were taxed at the full rate, with 121 days on the paper and no word about it."""
    label = "Qualified dividends" if category == "qualified_dividends" else "Section 199A dividends"
    _paper(tmp_path, "fund", ("Ordinary dividends", "40,000.00"), (label, "40,000.00"), *([("Days held in 121-day window", str(days))] if days is not None else []), title="Form 1099-DIV")
    record = _bank("fund", form_type="1099-DIV", key_boxes={"ordinary_dividends": 40000, category: 0}, amount_parts={category: [40000, -40000]},
                   **({"taken_off": _less(40000, "held_too_short", category, **taken)} if taken is not None else {}))
    said = _said_of(tmp_path, record)
    assert problem in said and bool(said) is bool(problem), said


def test_the_premium_of_a_tax_exempt_bond_comes_off_its_own_interest(tmp_path):
    _paper(tmp_path, "bank", ("8 Tax-exempt interest", "4,000.00"), ("13 Bond premium on tax-exempt bond", "250.00"))
    record = _bank(interest=3750, parts=[4000, -250], category="tax_exempt_interest", taken=_less(250, "bond_premium", "tax_exempt_interest", doc_id="bank"))
    assert not _said_of(tmp_path, record)


def _listed(*sales):
    return "\n".join(line for name, day, proceeds, cost, term in sales for line in (
        f"Box 1b Date acquired {name} {day}", f"Box 1c Date sold {name} 12/03/2025", f"Box 1d Proceeds {name} {proceeds:,.2f}", f"Box 1e Cost or other basis {name} {cost:,.2f}",
        *([f"Box 2 Type of gain {name} {term}"] if term else [])))


LISTED = _listed(("A", "02/03/2025", 35000, 5000, "Short-term"), ("B", "02/01/2024", 35000, 30000, "Long-term"))
BY_DATES = _listed(("A", "02/03/2025", 35000, 5000, ""), ("B", "02/01/2024", 35000, 30000, ""))
BY_BOX = "\n".join(sorted(BY_DATES.splitlines(), key=lambda line: line[:6]))
ONE_LINE = "1d Proceeds 35,000.00 1e Cost 5,000.00\n2 Short-term\n1d Proceeds 35,000.00 1e Cost 30,000.00\n2 Long-term"


@pytest.mark.parametrize("text", [LISTED, BY_DATES, BY_BOX, ONE_LINE, LISTED + "\n" + LISTED])
@pytest.mark.parametrize("lots, wrong", [
    ([("A", 5000), ("D", 30000)], []), ([("A", 30000), ("D", 5000)], True), ([("D", 5000), ("A", 30000)], True), ([("D", 5000), ("D", 30000)], True), ([("A", 5000), ("A", 30000)], True)])
def test_sales_that_stand_as_lists_of_boxes(text, lots, wrong):
    """Each sale stood as a list of its boxes, and two of them could change their cost and their term: 2,700 less tax."""
    sales = [_sale(box, 35000, cost, name=name) for name, (box, cost) in zip("ab", lots, strict=True)]
    assert bool(source_boxes.lots_in_text(sales, text)) is bool(wrong)
    pairs = [tuple(re.fullmatch(r"(.*?) ?(\S+)", line).groups()) for line in text.splitlines()]
    if text != ONE_LINE:  # a record keeps one box in each label
        assert bool(source_boxes.lots_beside_labels(sales, pairs)) is bool(wrong)


def test_a_wash_sale_in_a_list_belongs_to_its_own_sale():
    """Only the second sale has a box 1g, so the boxes cannot be paired by their number."""
    text = LISTED + "\nBox 1g Wash sale loss disallowed B 700.00"
    right, lost = ([_sale("A", 35000, 5000, name="a"), _sale("D", 35000, 30000, wash, name="b")] for wash in (700, 0))
    assert source_boxes.lots_in_text(right, text) == [] and WASH in source_boxes.lots_in_text(lost, text)
    first = text.replace("loss disallowed B", "loss disallowed A").splitlines()
    first.insert(5, first.pop())
    moved = [_sale("A", 35000, 5000, name="a"), _sale("D", 35000, 30000, 700, name="b")]
    assert WASH in source_boxes.lots_in_text(moved, "\n".join(first))


@pytest.mark.parametrize("bought", ["", "Various"])
def test_a_blank_date_does_not_take_the_date_of_the_next_sale(bought):
    text = (f"1b Date acquired {bought}\n1c Date sold 12/03/2025\n1d Proceeds 35,000.00\n1e Cost 5,000.00\n"
            "1b Date acquired 02/03/2025\n1c Date sold 12/03/2025\n1d Proceeds 36,000.00\n1e Cost 30,000.00\n2 Short-term")
    assert source_boxes.lots_in_text([_sale("E", 35000, 5000, name="a"), _sale("A", 36000, 30000, name="b")], text) == []
    assert source_boxes.lots_in_text([_sale("E", 35000, 5000, name="a"), _sale("D", 36000, 30000, name="b")], text) == [TERM]
    heading = "1b Date acquired\n1c Date sold\n1d Proceeds\n1e Cost\n"
    assert source_boxes.lots_in_text([_sale("E", 35000, 5000, name="a"), _sale("D", 36000, 30000, name="b")], heading + text) == [TERM]


def test_another_box_on_the_line_is_not_the_cost():
    text = "\n".join(f"Box 1d Proceeds {proceeds}\nBox 1e Cost or other basis {cost} 4 Federal income tax withheld 0.00" for proceeds, cost in (("35,000.00", "5,000.00"), ("36,000.00", "30,000.00")))
    assert source_boxes.lots_in_text([_sale("D", 35000, 5000, name="a"), _sale("D", 36000, 30000, name="b")], text) == []
    assert source_boxes.lots_in_text([_sale("D", 35000, 30000, name="a"), _sale("D", 36000, 5000, name="b")], text) == [COST]


def test_a_list_that_does_not_pair_its_boxes_says_nothing():
    odd = "1d Proceeds 35,000.00\n1d Proceeds 36,000.00\n1e Cost 5,000.00"
    assert source_boxes._labelled_sales((line, line) for line in odd.splitlines()) == []
    assert source_boxes._labelled_sales([("1d Proceeds", "35,000.00"), ("1e Cost", "5,000.00")]) == []


def test_a_printed_cost_of_zero_is_a_cost():
    """The row says that the cost is 0.00, so the proceeds themselves are not the cost."""
    row = "ABC 02/01/2024 12/03/2025 35,000.00 0.00 35,000.00"
    assert source_boxes.lots_in_text([_sale("D", 35000, 0)], row) == [] and source_boxes.lots_in_text([_sale("D", 35000, 35000)], row) == [COST]


GROSS_LINE = "Box 1 Gross distribution 15,000.00"


@pytest.mark.parametrize("text, form, counted", [
    (f"Form 1099-SA\n{GROSS_LINE}", "1099-SA", False), (f"Form 1099-Q\n{GROSS_LINE}", "1099-R", False), (f"Form 1099-R\n{GROSS_LINE}", "1099-SA", True), (GROSS_LINE, "1099-SA", False), (GROSS_LINE, "1099-R", True),
    (GROSS_LINE, "Statement", True), (f"Form 1099-R\nno money here\nForm 1099-SA\n{GROSS_LINE}", "Consolidated", False), (f"Form 1099-SA\nno money here\nForm 1099-R\n{GROSS_LINE}", "Consolidated", True),
    (f"{GROSS_LINE}\nForm 1099-SA", "Statement", False), (f"{GROSS_LINE}\nForm 1099-SA\nForm 1099-R", "Statement", True)])
def test_a_gross_distribution_is_that_of_the_form_above_it(text, form, counted):
    """Box 1 of a Form 1099-SA has the same words, and a correct HSA return was refused for money out of a pension."""
    assert source_boxes.income_beside_labels(text, {}, {}, form=form) == (["retirement_gross"] if counted else [])


def test_the_record_says_the_form_when_the_paper_does_not(tmp_path):
    _paper(tmp_path, "hsa", ("Box 1 Gross distribution", "15,000.00"), title="Statement")
    record = _bank("hsa", form_type="1099-SA", key_boxes={"hsa_distributions": 15000})
    assert not _said_of(tmp_path, record) and "retirement_gross" in _said_of(tmp_path, {**record, "form_type": "Statement"})


# The ninth review: what one form says holds the next one.

@pytest.mark.parametrize("form, boxes, facts", [
    ("W-2", {"1": "50,000.00", "13 Retirement plan": "X"}, {"retirement_plan": True}), ("W-2", {"13 Retirement plan": ""}, {"retirement_plan": False}), ("W-2", {"13 Retirement plan": "not checked"}, {"retirement_plan": False}),
    ("W-2", {"13 Retirement plan": "\u2612"}, {"retirement_plan": True}), ("W-2", {"13": "Retirement plan"}, {"retirement_plan": True}), ("W-2", {"13": "Retirement plan: no"}, {"retirement_plan": False}), ("W-2", {"13 Retirement plan": "see note"}, {}),
    ("W-2", {"13 Retirement plan": None}, {}), ("W-2", {"13 Statutory employee": "X"}, {}), ("W-2 copy B", {"13 Retirement plan": "yes", "Second W-2, 13 Retirement plan": "no"}, {"retirement_plan": True}),
    # Box 13 has three checkboxes, and only the mark beside its own words counts.
    ("W-2", {"13": "Statutory employee [ ] Retirement plan [ ] Third-party sick pay [ ]"}, {"retirement_plan": False}), ("W-2", {"13": "Statutory employee [ ] Retirement plan [X] Third-party sick pay [ ]"}, {"retirement_plan": True}),
    ("W-2", {"13": "Statutory employee: X, Retirement plan: \u2610"}, {"retirement_plan": False}), ("W-2", {"13": "Statutory employee: no; Retirement plan: yes"}, {"retirement_plan": True}), ("W-2", {"13": "Retirement plan: N"}, {"retirement_plan": False}),
    ("W-2", {"13": "[ ] Statutory employee [X] Retirement plan [ ] Third-party sick pay"}, {"retirement_plan": True}), ("W-2", {"13": "[X] Statutory employee [ ] Retirement plan [ ] Third-party sick pay"}, {"retirement_plan": False}),
    ("W-2", {"13": "\u2612 Retirement plan"}, {"retirement_plan": True}), ("W-2", {"13": "Statutory employee, Retirement plan"}, {}), ("W-2", {"13": "Retirement plan (see the letter)"}, {}),
    ("W-2", {"13 Statutory employee / Retirement plan / Third-party sick pay": "X"}, {}), ("W-2", {"13 Statutory employee / Retirement plan / Third-party sick pay": ""}, {"retirement_plan": False}),
    ("1099-R", {"7a": "G"}, {"distribution_code": "G"}), ("1099-R", {"7": "Code G"}, {"distribution_code": "G"}), ("1099-R", {"7": "g"}, {"distribution_code": "G"}), ("1099-R", {"7": "(G)"}, {"distribution_code": "G"}),
    ("1099-R", {"7": "Direct rollover (G)"}, {"distribution_code": "G"}), ("1099-R", {"7": "G - Direct rollover"}, {"distribution_code": "G"}), ("1099-R", {"7": "N/A"}, {}), ("1099-R", {"7 Distribution code(s)": "Distribution code(s): G"}, {"distribution_code": "G"}),
    ("1099-R", {"7": "Code(s) G - Direct rollover"}, {"distribution_code": "G"}), ("1099-R", {"7": "G (no)"}, {"distribution_code": "G"}), ("1099-R", {"7": "[g]"}, {"distribution_code": "G"}),
    ("W-2", {"13": "No retirement plan"}, {"retirement_plan": False}), ("W-2", {"13": "No retirement plan checked"}, {"retirement_plan": False}), ("W-2", {"13": "Not marked: retirement plan"}, {"retirement_plan": False}), ("W-2", {"13": "Statutory employee no Retirement plan X"}, {"retirement_plan": True}), ("1099-R", {"7": "1, B"}, {"distribution_code": "1B"}), ("1099-R", {"7": "7D"}, {"distribution_code": "7D"}),
    ("1099-R", {"7 Distribution code": "G"}, {"distribution_code": "G"}), ("1099-R", {"Box 7": "4G", "5": "3,000.00"}, {"distribution_code": "4G", "own_money": 3000}), ("1099-R", {"7 IRA/SEP/SIMPLE": "Y"}, {}),
    ("1099-R", {"7": "7 - normal"}, {"distribution_code": "7"}), ("1099-R", {"7": "none"}, {}), ("1099-R", {"5": "0.00"}, {}), ("1099-INT", {"7": "G", "5": "10.00"}, {}),
    ("Consolidated 1099", {"1099-R box 7": "G", "1099-INT box 5": "9.00", "1099-DIV box 7": "1"}, {"distribution_code": "G"})])
def test_the_ledger_takes_the_facts_of_a_form_from_its_boxes(form, boxes, facts):
    record = {"doc_id": "a", "form_type": form, "key_boxes": {}, "skipped": None, "boxes": boxes, "form_facts": {"distribution_code": "typed"}}
    assert parse_records._ledger_view(record).get("form_facts", {}) == facts, "and never from the agent"
    assert "form_facts" not in parse_records._ledger_view({**record, "skipped": "a copy"}) and "form_facts" not in parse_records._ledger_view({**record, "boxes": None})


@pytest.mark.parametrize("facts", [{"other": 1}, [], {"retirement_plan": "yes"}, {"distribution_code": 7}, {"own_money": -1}, {"own_money": True}, {"own_money": float("nan")}])
def test_the_facts_of_a_form_have_their_shape(facts):
    with pytest.raises(T.TieOutError, match="--build-ledger"):
        T.load_ledger({"records": [_bank(form_facts=facts)]})


@pytest.mark.parametrize("reason, facts, change, problem", [
    ("rollover", {"distribution_code": "G"}, {}, "went into a Roth account"), ("other", {"distribution_code": "4G"}, {}, "went into a Roth account"), ("rollover", {"distribution_code": "H"}, {}, "went into a Roth account"),
    ("rollover", {"distribution_code": "G"}, {"payer_error": True}, ""), ("rollover", {"distribution_code": "G"}, {"payer_error": "yes"}, "is true, or it is left out"), ("rollover", {"distribution_code": "G"}, {"taxable": 32000}, ""),
    ("rollover", {"distribution_code": "1"}, {}, ""), ("rollover", {}, {}, "does not keep the code in box 7"), ("other", {}, {}, "does not keep the code in box 7"), ("rollover", {}, {"kind": "traditional_ira"}, ""),
    ("after_tax_money", {"distribution_code": "7", "own_money": 8000}, {}, "already leaves out the own money"), ("simplified_method", {"distribution_code": "7", "own_money": 8000}, {"taxable": 31000}, "already leaves out"),
    ("after_tax_money", {"distribution_code": "7", "own_money": 5000}, {}, ""), ("simplified_method", {}, {}, "does not keep the code in box 7"),
    ("qualified_roth", {"distribution_code": "7"}, {}, "no code of a Roth account"), ("qualified_roth", {"distribution_code": "B7"}, {}, "")])
def test_a_smaller_taxable_amount_agrees_with_the_other_boxes(reason, facts, change, problem):
    """One entry `rollover` turned 32,000 that went into a Roth plan into nothing."""
    change = {"kind": "pension", **change}
    paid = _paid("plan", change.pop("kind"), facts=facts, retirement_gross=40000, retirement_taxable=32000)
    result = {"retirement_support": {"rows": [_row(reason=reason, **change)]}}
    said = " ".join(ira_basis.taxable_by_document([paid], result)[1])
    assert problem in said and bool(said) is bool(problem), said
    if change.get("payer_error") is True:
        assert "no corrected form was seen" in ira_basis.retirement_notes([paid], result)[0]


@pytest.mark.parametrize("deducted, row, problem", [
    (0, {}, ""), (3000, {}, "at most 7,000.00 may"), (3000, {"taxable": 3000}, ""), (0, {"earlier_deductions": 4000}, "at most 6,000.00 may"), (3000, {"earlier_deductions": 4000, "taxable": 7000}, ""),
    (3000, {"earlier_deductions": 4000, "taxable": 6000}, "at most 3,000.00 may"), (3000, {"taxable": 5000}, "Write in the row of the qcd"), (3000, {"taxable": 5000, "paid_to_charity": 8000}, ""), (3000, {"taxable": 5000, "paid_to_charity": 10000}, ""),
    (3000, {"taxable": 5000, "paid_to_charity": 7000}, "at most 4,000.00 may"), (3000, {"taxable": 7000, "earlier_deductions": 0}, "Write in the row of the qcd"), (12000, {"taxable": 10000}, ""),
    (0, {"taxable": 2000, "paid_to_charity": 5000, "earlier_deductions": 0}, "at most 5,000.00 may"), (0, {"taxable": 5000, "paid_to_charity": 5000}, ""),
    (0, {"paid_to_charity": 11000}, "from 0 to box 1"), (0, {"earlier_deductions": -1}, "from 0 to box 1"), (0, {"earlier_deductions": True}, "from 0 to box 1")])
def test_a_payment_to_charity_is_less_the_deductions(deducted, row, problem):
    paid = [_paid(kind="traditional_ira", retirement_gross=10000, retirement_taxable=10000)]
    result = {"meta": {"tax_year": 2025}, "retirement_support": {"rows": [_row(reason="qcd", destination=None, paid_on="2025-09-01", **row)]}, "schedule_1_support": {"rows": [{"line": "20", "amount": deducted}]}}
    said = " ".join(ira_basis.taxable_by_document(paid, result, {"primary": {"dob": "1950-03-31"}})[1])
    assert problem in said and bool(said) is bool(problem), said
    notes = ira_basis.retirement_notes(paid, result)
    assert ("Nobody recorded in earlier_deductions" in " ".join(notes)) is ("earlier_deductions" not in row and row.get("taxable") != 10000)


def test_a_return_of_one_person_has_one_limit():
    paid = [_paid(who, "traditional_ira", who, retirement_gross=5000, retirement_taxable=5000) for who in ("primary", "joint")]
    result = {"meta": {"filing_status": "Single"}, "retirement_support": {"rows": [_row(doc_id="primary", reason="qcd", taxable=3000), _row(doc_id="joint", reason="qcd", taxable=0)]},
              "schedule_1_support": {"rows": [{"line": "20", "amount": 3000}]}}
    assert ira_basis._limits_of_a_person(paid, result, {}) == []


def test_the_worksheets_of_form_8606_know_the_deductions_too():
    def said(excluded, ordinary=0, **more):
        sheet = {"inputs": {"distributions": [{"doc_id": "ira", "excluded": excluded, "ordinary": ordinary, "exclusion_reason": "qcd", **more}]}}
        return ira_basis._limits_of_a_person([], {"form_8606": {"schema": ira_basis.SCHEMA, "by_taxpayer": {"primary": sheet}}, "schedule_1_support": {"rows": [{"line": "20", "amount": 3000}]}}, {})
    assert "at most 7,000.00 may" in said(10000)[0] and said(7000, 3000) == [] and said(5000, 5000) == [ira_basis.PART_TO_CHARITY]
    assert said(5000, 15000, paid_to_charity=8000) == [] and "at most 3,000.00 may" in said(5000, 15000, paid_to_charity=6000)[0] and "at most 1,000.00 may" in said(5000, 15000, paid_to_charity=8000, earlier_deductions=4000)[0]
    assert said(5000, 15000, paid_to_charity=50000) == [], "compute_individual_8606 stops it"


@pytest.mark.parametrize("form, facts, amount, noted", [("W-2", None, 7000, True), ("Form W-2 copy B", {}, 7000, True), ("W-2", {"retirement_plan": False}, 7000, False), ("W-2", None, 0, False), ("W-2G", None, 7000, False), ("1099-R", None, 7000, False)])
def test_a_w2_without_box_13_is_said_beside_an_ira_deduction(form, facts, amount, noted):
    record = SimpleNamespace(doc_id="pay", key_boxes=(), skipped=None, form_type=form, form_facts=facts)
    notes = ira_basis.retirement_notes([record], {"schedule_1_support": {"rows": [{"line": "20", "amount": amount}]}})
    assert ["does not say if box 13" in note for note in notes] == [True] * noted


@pytest.mark.parametrize("more", [{"paid_to_charity": 50000}, {"earlier_deductions": "4,000"}])
def test_a_worksheet_refuses_an_impossible_gift(more):
    row = {"doc_id": "ira", "excluded": 5000, "ordinary": 15000, "converted": 0, "excluded_taxable": 0, "exclusion_reason": "qcd", "paid_on": "2025-09-01", **more}
    owner = {"beginning_basis": 0, "accounts": [], "distributions": [row], "nondeductible_contrib_current": 0, "contributions_by_year_end": 0}
    sheet = {"form_8606": {"schema": ira_basis.SCHEMA, "by_taxpayer": {"primary": {"inputs": owner}}}}
    assert ira_basis._limits_of_a_person([], sheet, {}) == [], "one message is enough"
    assert "paid_to_charity is" in ira_basis._charity_amounts_problem(row, 20000)


def test_a_worksheet_row_can_say_what_went_to_the_charity():
    sheet = {"schema": ira_basis.SCHEMA, "by_taxpayer": {"primary": {"inputs": {"distributions": [{"doc_id": "ira", "excluded": 5000, "exclusion_reason": "qcd"}]}}}}
    assert "Nobody recorded in earlier_deductions" in ira_basis.retirement_notes([], {"form_8606": sheet})[0]
    sheet["by_taxpayer"]["primary"]["inputs"]["distributions"][0]["earlier_deductions"] = 0
    assert "Nobody recorded" not in ira_basis.retirement_notes([], {"form_8606": sheet})[0]


def test_the_deductions_come_off_after_the_yearly_limit():
    """Pub. 590-B, Appendix D: 120,000 went to charities, the limit is 108,000 and 5,000 was deducted. At most 103,000 stays out."""
    law = {"federal": {"qualified_charitable_distribution": {"annual_limit": 108000}}}
    paid = [_paid(kind="traditional_ira", retirement_gross=120000, retirement_taxable=120000)]
    def said(taxable, deducted=5000):
        return ira_basis._limits_of_a_person(paid, {"retirement_support": {"rows": [_row(reason="qcd", taxable=taxable, earlier_deductions=0)]}, "schedule_1_support": {"rows": [{"line": "20", "amount": deducted}]}}, law)
    assert "at most 103,000.00 may" in said(12000)[0] and said(17000) == [] and said(12000, 0) == [] and len(said(11000, 0)) == 1


@pytest.mark.parametrize("paper, taxables, problem, worked", [
    ({"taxable": 32000}, [0], True, False), ({"taxable": 0}, [0], False, True), ({"taxable": 700}, [300, 400], False, True), ({"taxable": 400}, [300, 400], False, True), ({"note": "x"}, [0], False, False), ([], [0], False, False), ({"taxable": True}, [0], False, False)])
def test_the_worksheet_of_a_row_has_the_same_amount(tmp_path, paper, taxables, problem, worked):
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews/a.json").write_text(json.dumps(paper))
    result = {"retirement_support": {"rows": [_row(taxable=taxable, source_ref="reviews/a.json") for taxable in taxables]}}
    differ, same = T._papers_that_differ(result, tmp_path)
    assert (bool(differ), bool(same)) == (problem, worked)
    assert T._papers_that_differ(result, None) == ([], set()) and T._papers_that_differ({"retirement_support": {"rows": [_row(source_ref="../a.json"), _row(source_ref="reviews/no.json"), 5]}}, tmp_path) == ([], set())


def test_a_worksheet_that_agrees_answers_for_the_charity(tmp_path):
    (tmp_path / "reviews").mkdir()
    record = {"doc_id": "ira", "file": "documents/ira.pdf", "form_type": "1099-R", "payer": "Trust", "person": "primary", "skipped": None, "retirement_kind": "traditional_ira", "key_boxes": {GROSS: 10000, TAXABLE: 10000}}
    result = {"meta": {"tax_year": 2025}, "form_1040": {}, "schedule_1_support": {"rows": [{"line": "20", "amount": 3000}]},
              "retirement_support": {"rows": [_row(doc_id="ira", reason="qcd", destination=None, paid_on="2025-09-01", taxable=7000, source_ref="reviews/a.json")]}}
    for shown, stops in ((7000, False), (6000, True), (None, True)):
        (tmp_path / "reviews/a.json").write_text(json.dumps({"taxable": shown}))
        report = T.evaluate(T.load_ledger({"records": [record]}), result, ["documents/ira.pdf"], profile={"primary": {"dob": "1950-03-31"}}, source_workspace=tmp_path)
        assert ("paid_to_charity" in T.render_markdown(report)) is stops and ("has another taxable amount" in T.render_markdown(report)) is (shown == 6000)


HSA_LAW = {"federal": {"hsa_limits": {"self_only": 4300, "family": 8550, "catch_up_55_plus": 1000}}}


def _hsa(form, line_8=0, listed=(), records=(), profile=None, status="Single", **sections):
    result = {"meta": {"tax_year": 2025, "filing_status": status}, "form_1040": {"line_8_schedule1_other": line_8}, "form_8889_hsa": form,
              "schedule_1_support": {"rows": [{"line": line, "amount": amount} for line, amount in listed]}, **sections}
    ledger = T.load_ledger({"records": [{"doc_id": f"d{number}", "file": f"documents/d{number}.pdf", "form_type": kind, "payer": "Bank", "person": person, "skipped": None, "key_boxes": boxes}
                                        for number, (kind, person, boxes) in enumerate(records)]})
    return source_boxes.hsa_problems(ledger, result, {"hsa_detail": {"coverage_type": "self_only", "eligible_months": 12}, "primary": {"dob": "1985-06-07"}, **(profile or {})}, HSA_LAW)


OUT = {"line_14a_distributions": 15000, "line_15_qualified_medical": 5000, "line_16_taxable_distributions": 10000}


@pytest.mark.parametrize("form, case, problem", [
    (OUT, {"line_8": 12000}, "does not show it"), (OUT, {"line_8": 12000, "listed": [("Line 8f", 10000)]}, ""),  # another income of 12,000 hid it
    ({**OUT, "line_17a_exception": "age_65"}, {"line_8": 10000, "profile": {"primary": {"dob": "1960-12-01"}}}, "became 65 in this year"),
    ({**OUT, "line_17a_exception": "age_65", "taxable_before_65": 0}, {"line_8": 10000, "profile": {"primary": {"dob": "1960-12-01"}}}, ""),
    (OUT, {"line_8": 10000}, ""), (OUT, {}, "does not show it"), (OUT, {"line_8": 9000}, "does not show it"), (OUT, {"line_8": 4000, "listed": [("8f", 10000)]}, ""), (OUT, {"line_8": 4000, "listed": [("8z", 10000)]}, "does not show it"),
    ({"line_14a_distributions": 15000, "line_14c_qualified_medical": 5000, "line_15_taxable_distributions": 10000}, {"line_8": 10000}, ""),
    ({**OUT, "line_16_taxable_distributions": 0}, {}, "10,000.00, and it has 0.00"), ({**OUT, "line_14b_rollovers": 10000, "line_16_taxable_distributions": 0}, {}, ""), ({"line_14a_distributions": 0}, {}, ""),
    ({"line_14a_distributions": 2000, "line_15_qualified_medical": 2500}, {}, ""),
    # A workpaper builds line 8 from its own field, and two more lines have their own source.
    (OUT, {"line_8": 10000, "schedule_1_other_income": {"computed_tax_year": 2025, "remaining_income": 0}}, "does not show it"), (OUT, {"schedule_1_other_income": {"computed_tax_year": 2025, "remaining_income": 10000}}, ""),
    (OUT, {"schedule_1_government_benefits": {"computed_tax_year": 2025, "other_income": 10000}}, ""),
    (OUT, {"form_1040": {"line_8_schedule1_other": 10000, "taxable_state_refund": 3000}}, "does not show it"), (OUT, {"form_1040": {"line_8_schedule1_other": 10000, "taxable_state_refund": -3000}}, ""), (OUT, {"form_1040": {"line_8_schedule1_other": 8000, "taxable_state_refund": -3000}}, "does not show it"),
    ({**OUT, "line_17b_additional_tax": 2000}, {"line_8": 10000}, ""), ({**OUT, "line_17b_additional_tax": 500}, {"line_8": 10000}, "is 20% of"), ({**OUT, "line_17a_exception": "disability"}, {"line_8": 10000}, ""),
    ({**OUT, "line_17a_exception": "disability", "line_17b_additional_tax": 900}, {"line_8": 10000}, ""), ({**OUT, "line_17a_exception": "disability", "line_17b_additional_tax": 2100}, {"line_8": 10000}, "is 20% of"),
    ({**OUT, "line_17a_exception": "sick"}, {"line_8": 10000}, "must be one of"), ({**OUT, "line_17a_exception": "age_65"}, {"line_8": 10000}, "names the age of 65"),
    ({**OUT, "line_17a_exception": "age_65"}, {"line_8": 10000, "profile": {"primary": {"dob": "1950-06-07"}}}, ""), ({**OUT, "line_17a_exception": "age_65"}, {"line_8": 10000, "profile": {"primary": {}}}, "names the age of 65"),
    ({**OUT, "line_17a_exception": "age_65"}, {"line_8": 10000, "status": "MFJ", "profile": {"spouse": {"dob": "1950-06-07"}}, "records": [("1099-SA", "spouse", {"hsa_distributions": 15000})]}, ""), (5, {}, "must be an object")])
def test_hsa_money_without_a_medical_bill_is_income(form, case, problem):
    """15,000 without a bill was taxable on Form 8889, and stood on no line of the return."""
    said = " ".join(_hsa(form, **case)[0])
    assert problem in said and bool(said) is bool(problem), said


def _paid_in(own=4300, employer=0, deduction=None):
    return {"line_2_contributions": own, "line_9_employer_contributions": employer, "line_13_hsa_deduction": own if deduction is None else deduction}


@pytest.mark.parametrize("form, claimed, case, problem", [
    (_paid_in(), 4300, {}, ""), (_paid_in(), 0, {}, "or it is lost"), (_paid_in(deduction=0), 0, {}, "it is 4,300.00"), (_paid_in(deduction=0), 4300, {}, "or it is lost"), (_paid_in(own=0, employer=4300), 0, {}, ""),
    (_paid_in(own=0, employer=4300, deduction=4300), 4300, {}, "Only that can be deducted"), (_paid_in(own=4300), 4300, {"records": [("W-2", "primary", {"hsa_contributions": 1000})]}, "code W shows 1,000.00"),
    (_paid_in(own=3300, employer=1000), 3300, {"records": [("W-2", "primary", {"hsa_contributions": 1000})]}, ""), (_paid_in(own=4300, employer=1000), 4300, {}, "it is 3,300.00"),
    (_paid_in(own=4300), 4300, {"months": 6}, "it is 2,150.00"), (_paid_in(own=4300, deduction=2150), 2150, {"months": 6}, ""), (_paid_in(own=4300), 4300, {"months": None}, "for how many months"), (_paid_in(own=4300), 4300, {"cover": None}, "with which cover"),
    ({**_paid_in(own=1000, deduction=0), "line_10_funding_distribution": 4300}, 0, {}, ""), ({**_paid_in(own=1000), "line_10_funding_distribution": 4300}, 1000, {}, "it is 0.00"),
    # Six months of family cover and six of the other: 6 x (8,550 + 4,300) / 12.
    (_paid_in(own=8000, deduction=6425), 6425, {"cover": "self_only", "family": 6}, ""), (_paid_in(own=8000), 8000, {"cover": "family", "family": 6}, "it is 6,425.00"), (_paid_in(own=8000), 8000, {"cover": "family", "family": 13}, "a whole number"),
    (_paid_in(own=8000), 8000, {"cover": "family", "family": 6, "last": True}, ""), (_paid_in(own=8000, deduction=6425), 6425, {"cover": "self_only", "family": 6, "last": True}, ""), (_paid_in(own=5000), 5000, {"cover": "family", "family": 6, "share": .5}, "it is 4,287.50"),
    (_paid_in(own=100), 100, {"cover": "family", "family": 0, "months": 0}, "it is 0.00"),
    (_paid_in(own=4300), 4300, {"months": 6, "last": True}, ""), (_paid_in(own=5300), 5300, {"dob": "1965-06-07"}, ""), (_paid_in(own=5300), 5300, {}, "it is 4,300.00"), (_paid_in(own=5300), 5300, {"dob": None}, "record the birth date"),
    (_paid_in(own=8550), 8550, {"cover": "family"}, ""), (_paid_in(own=8550), 8550, {"cover": "family", "share": .5}, "it is 4,275.00"), (_paid_in(own=4300), 4300, {"cover": "both"}, "cannot be worked out"), (_paid_in(own=4300), 4300, {"law": {}}, "Fetch federal.hsa_limits")])
def test_the_hsa_deduction_is_that_of_the_form(form, claimed, case, problem, monkeypatch):
    """The calculator had 4,300, and the return had nothing, or the money of the employer."""
    if "law" in case:
        monkeypatch.setitem(globals(), "HSA_LAW", case["law"])
    detail = {"coverage_type": case.get("cover", "self_only"), "eligible_months": case.get("months", 12), "last_month_rule": case.get("last", False), "family_limit_share": case.get("share"), "family_months": case.get("family")}
    said = " ".join(_hsa(form, listed=[("13", claimed)] if claimed else [], records=case.get("records", ()), profile={"hsa_detail": detail, "primary": {"dob": case.get("dob", "1985-06-07")}})[0])
    assert problem in said and bool(said) is bool(problem), said


def test_what_is_over_the_hsa_limit_is_said():
    stops, [note] = _hsa(_paid_in(own=5000, deduction=4300), listed=[("13", 4300)])
    assert stops == [] and "700.00 was paid over the limit" in note
    both = [("5498-SA", who, {"hsa_contributions": 4300}) for who in ("primary", "spouse")]
    stops, [note] = _hsa(_paid_in(own=8600), listed=[("13", 8600)], records=both, status="MFJ")
    assert stops == [] and "one form for each spouse" in note
    older = {"primary": {"dob": "1985-06-07"}, "spouse": {"dob": "1965-06-07"}}
    assert _hsa(_paid_in(own=5300), listed=[("13", 5300)], records=[("5498-SA", "spouse", {"hsa_contributions": 5300})], status="MFJ", profile=older) == ([], [])
    assert "it is 4,300.00" in _hsa(_paid_in(own=5300), listed=[("13", 5300)], records=[("5498-SA", "primary", {"hsa_contributions": 5300})], status="MFJ", profile=older)[0][0]


def test_an_hsa_of_a_joint_return_without_a_paper_has_its_limit():
    """The owner was not known, and the check was left out: 4,300 passed for four months of cover."""
    older = {"primary": {"dob": "1985-06-07"}, "spouse": {"dob": "1965-06-07"}}
    assert "it is 1,433.33" in _hsa(_paid_in(), listed=[("13", 4300)], status="MFJ", profile={"hsa_detail": {"coverage_type": "self_only", "eligible_months": 4}, "spouse": {"dob": "1985-06-07"}})[0][0]
    for paid in (4300, 5300):
        assert _hsa(_paid_in(own=paid), listed=[("13", paid)], status="MFJ", profile=older)[0] == []
    assert "record a paper of each one" in _hsa(_paid_in(own=5400), listed=[("13", 5400)], status="MFJ", profile=older)[0][0]
    assert "a paper of each" not in _hsa(_paid_in(own=4000, deduction=3000), listed=[("13", 3000)], status="MFJ", profile=older)[0][0]


def test_money_of_the_employer_over_the_limit_is_said():
    half = {"hsa_detail": {"coverage_type": "self_only", "eligible_months": 6}}
    stops, [note] = _hsa(_paid_in(own=0, employer=4300), profile=half)
    assert stops == [] and "2,150.00 of it came from the employer" in note and _hsa(_paid_in(own=0, employer=2150), profile=half) == ([], [])
    stops, [note] = _hsa(_paid_in(own=0, employer=4300), profile={"hsa_detail": {}})
    assert stops == [] and "does not say for how many months" in note


def test_no_federal_return_has_no_form_8889():
    assert source_boxes.hsa_problems([], {"florida_state": {}}, {}, {}) == ([], []) and T.evaluate([], {"florida_state": {}}, [], profile={}).failed is False


def test_the_tie_out_asks_form_8889():
    result = {"meta": {"tax_year": 2025}, "form_1040": {}, "form_8889_hsa": {**OUT, **_paid_in(own=5000, deduction=4300)}, "schedule_1_support": {"rows": [{"line": "13", "amount": 4300}]}}
    ledger = T.load_ledger({"records": [_bank("hsa", form_type="1099-SA", key_boxes={"hsa_distributions": 15000})]})
    report = T.evaluate(ledger, result, [ledger[0].file], profile={"hsa_detail": {"coverage_type": "self_only", "eligible_months": 12}}, tax_law=HSA_LAW)
    assert "line 8f) does not show it" in T.render_markdown(report) and "700.00 was paid over the limit" in " ".join(report.advisories)


def test_the_twenty_percent_stands_on_line_23():
    from agents.lib.tax_computations import _typed_other_taxes
    result = {"form_8889_hsa": {**OUT, "line_17b_additional_tax": 0}}
    assert source_boxes.hsa_additional_tax(result) == 2000 and source_boxes.hsa_additional_tax({}) == 0
    assert source_boxes.hsa_additional_tax({"form_8889_hsa": {**OUT, "line_17a_exception": "death"}}) == 0
    assert source_boxes.hsa_additional_tax({"form_8889_hsa": {**OUT, "line_17a_exception": "age_65", "line_17b_additional_tax": 400}}) == 400
    assert source_boxes.hsa_additional_tax({"form_8889_hsa": {**OUT, "line_17a_exception": "age_65", "taxable_before_65": 4000}}) == 800
    law = {"federal": {"niit": {"rate": .038, "threshold": {"single": 200000}}}}
    said = [_typed_other_taxes({"line_23_other_taxes": held, "line_11_agi": 50000}, law, "Single", 0, 0, 0, False, 2000) for held in (0, 2000)]
    assert "Form 8889 line 17b" in said[0][0][0] and said[1] == ([], [])
    from agents.lib import return_builder
    lines = {"line_23_other_taxes": 0, "line_11_agi": 50000}
    result = {**result, "meta": {"tax_year": 2025, "filing_status": "Single"}, "form_1040": lines}
    with pytest.raises(return_builder.Blocked, match="Form 8889 line 17b"):
        return_builder._check_the_typed_lines(result, lines, [], {}, law, None, None)
    return_builder._check_the_typed_lines({**result, "form_8889_hsa": {}}, lines, [], {}, law, None, None)

