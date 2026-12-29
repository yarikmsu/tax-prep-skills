"""A record is held to the labelled boxes of its own paper: the box, the sale and the year. A misreading that every record repeats agrees with every record."""
import json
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

def _paid(doc="plan", kind="pension", **boxes):
    return SimpleNamespace(doc_id=doc, key_boxes=tuple(boxes.items()), skipped=None, retirement_kind=kind)


def _row(**changes):
    return {"doc_id": "plan", "taxable": 0, "reason": "rollover", "destination": "traditional_ira", "source_ref": "reviews/plan.md", **changes}


@pytest.mark.parametrize("row, expected, problem", [
    (None, 32000, ""), (_row(), 0, ""), (_row(destination="roth_ira"), None, "goes into a Roth"), (_row(destination=None), None, "needs its destination"),
    (_row(reason="simplified_method", taxable=30500), 30500, ""), (_row(taxable=40001), None, "from 0 to box 1"), (_row(taxable=-1), None, "from 0 to box 1"),
    (_row(taxable=True), None, "from 0 to box 1"), (_row(reason="code G"), None, "reason must be one of"), (_row(source_ref=" "), None, "source_ref"),
    (_row(reason="qcd"), None, "only from an IRA"), (_row(doc_id="other"), None, "no active record")])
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
                                         "retirement_kind": "pension", "key_boxes": {GROSS: 40000, TAXABLE: 32000}}]})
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

